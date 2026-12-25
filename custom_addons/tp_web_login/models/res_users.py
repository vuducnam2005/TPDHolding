"""Explicit HR lock using native inactive users, password checks and session tokens.

Passkey sign-in stays native (auth_passkey + vendored py_webauthn): this module
only validates the request shape and maps native AccessDenied reasons to safe
Vietnamese messages that never reveal whether an account exists.
"""
import contextlib
import datetime
import json
import logging
import threading

from odoo import api, fields, models
from odoo.exceptions import AccessDenied, AccessError, UserError
from odoo.http import request
from odoo.modules.registry import Registry
from odoo.tools import SQL, config

from odoo.addons.auth_passkey._vendor.webauthn.helpers import (
    exceptions as webauthn_errors,
)

_logger = logging.getLogger(__name__)

LOCKED_MESSAGE = 'Tài khoản đã bị khóa. Vui lòng gửi phản hồi.'

_WEAK_PASSWORDS_LOWER = frozenset({
    '123456', '1234567', '12345678', '123456789', '1234567890',
    '123456a@', '123456@a', '123456ab', '123123', '123123123',
    '111111', '11111111', '000000', '00000000', '654321', '87654321',
    'password', 'password1', 'password123', 'p@ssw0rd', 'pass@123',
    'qwerty', 'qwerty123', 'qwertyuiop', 'admin', 'admin123', 'admin@123',
    'abc123', 'abc12345', 'abcd1234', 'iloveyou', 'welcome', 'welcome123',
    'tpdholding', 'tpdholding123', 'tanphat', 'tanphat123', 'tanphat@123',
})
_RATE_LIMIT_WINDOW_SEC = 600
_RATE_LIMIT_LOCK = threading.Lock()


def ensure_login_rate_limit_table(cr) -> None:
    cr.execute(
        """
        CREATE TABLE IF NOT EXISTS tp_gioi_han_dang_nhap (
            bucket_key VARCHAR(160) PRIMARY KEY,
            failures INTEGER NOT NULL DEFAULT 0,
            window_start TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
            last_failure TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT (now() AT TIME ZONE 'utc'),
            blocked_until TIMESTAMP WITHOUT TIME ZONE
        )
        """
    )


def _progressive_cooldown_seconds(failures: int, threshold: int, base_delay: int) -> int:
    if failures < threshold:
        return 0
    over = failures - threshold
    if over >= 10:
        return max(base_delay * 10, 600)
    if over >= 4:
        return max(base_delay * 3, 180)
    return max(base_delay, 60)

PASSKEY_MESSAGES = {
    'unknown': 'Khóa truy cập này không còn hiệu lực trên hệ thống (đã bị thu hồi hoặc được tạo ở địa chỉ khác). Hãy đăng nhập bằng mật khẩu, rồi đăng ký khóa mới trong Tài khoản & Bảo mật.',
    'challenge': 'Phiên xác thực bằng khóa truy cập đã hết hạn hoặc đã được dùng. Hãy bấm lại “Đăng nhập bằng khóa truy cập”.',
    'origin': 'Khóa truy cập không khớp với địa chỉ hệ thống hiện tại. Hãy mở đúng địa chỉ chính thức; nếu khóa được tạo ở địa chỉ cũ, hãy đăng nhập bằng mật khẩu và đăng ký khóa mới.',
    'verification': 'Thiết bị chưa xác minh được bạn (vân tay, khuôn mặt hoặc mã PIN). Hãy thử lại và hoàn tất bước xác minh trên thiết bị.',
    'counter': 'Khóa truy cập bị từ chối vì bộ đếm xác thực bất thường. Hãy đăng nhập bằng mật khẩu, thu hồi khóa này và đăng ký khóa mới.',
    'cooldown': 'Đã có nhiều lần đăng nhập không thành công. Vui lòng chờ ít phút rồi thử lại.',
    'rejected': 'Không đăng nhập được bằng khóa truy cập này. Hãy thử lại hoặc đăng nhập bằng mật khẩu.',
}
# Native (untranslated) py_webauthn / auth_passkey reasons -> safe message key.
_PASSKEY_REASONS = (
    ('Cannot find a challenge for this session', 'challenge'),
    ('Client data challenge was not expected challenge', 'challenge'),
    ('Unexpected client data origin', 'origin'),
    ('Unexpected RP ID hash', 'origin'),
    ('User verification is required', 'verification'),
    ('User was not present', 'verification'),
    ('Response sign count of', 'counter'),
    # Native login cooldown (per source address, never per account), English or Vietnamese.
    ('Too many login failures', 'cooldown'),
    ('Bạn đã đăng nhập thất bại quá nhiều lần', 'cooldown'),
)
# Malformed assertions must end as a rejected login, never as a server error.
PASSKEY_PAYLOAD_ERRORS = (
    ValueError, KeyError, TypeError,
    webauthn_errors.InvalidJSONStructure,
    webauthn_errors.InvalidAuthenticatorDataStructure,
    webauthn_errors.InvalidCBORData,
    webauthn_errors.InvalidBackupFlags,
    webauthn_errors.InvalidPublicKeyStructure,
    webauthn_errors.UnsupportedPublicKeyType,
    webauthn_errors.UnsupportedAlgorithm,
    webauthn_errors.UnsupportedPublicKey,
    webauthn_errors.UnsupportedEC2Curve,
)


def passkey_failure_reason(error):
    """Classify a native passkey failure without exposing its raw text."""
    message = error.args[0] if error.args and isinstance(error.args[0], str) else ''
    for reason, text in PASSKEY_MESSAGES.items():
        if message == text:
            return reason
    for prefix, reason in _PASSKEY_REASONS:
        if message.startswith(prefix):
            return reason
    return 'rejected'


def passkey_credential_id(credential):
    """Credential id of a well-formed WebAuthn assertion, else None."""
    response = credential.get('webauthn_response')
    if not isinstance(response, str) or not response or len(response) > 65536:
        return None
    try:
        payload = json.loads(response)
    except ValueError:
        return None
    credential_id = payload.get('id') if isinstance(payload, dict) else None
    if isinstance(credential_id, str) and 0 < len(credential_id) <= 1024:
        return credential_id
    return None


class ResUsers(models.Model):
    _inherit = 'res.users'

    tp_hr_locked = fields.Boolean(copy=False, readonly=True, groups='base.group_system')
    tp_lock_revision = fields.Integer(default=0, copy=False, readonly=True, groups='base.group_system')

    def init(self):
        super().init()
        ensure_login_rate_limit_table(self.env.cr)

    def _tp_normalize_login_bucket(self, user) -> str:
        if isinstance(user, int) and user > 0:
            rec = self.sudo().with_context(active_test=False).browse(user)
            raw = rec.login if rec.exists() else str(user)
        elif isinstance(user, str):
            raw = user
        else:
            raw = ''
        cleaned = raw.strip().lower()[:128]
        return f'acct:{cleaned}' if cleaned else ''

    def _tp_rate_limit_buckets_memory(self):
        reg = self.env.registry
        store = getattr(reg, '_login_failures', None)
        if store is None:
            store = reg._login_failures = {}
        return store

    def _tp_check_or_update_buckets(self, buckets, thresholds, base_delay: int, *, op: str) -> bool:
        """Check ('check'), record failure ('fail'), or clear IP ('reset_ip') across rate-limit buckets."""
        now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
        window_td = datetime.timedelta(seconds=_RATE_LIMIT_WINDOW_SEC)

        if config.get('test_enable'):
            with _RATE_LIMIT_LOCK:
                store = self._tp_rate_limit_buckets_memory()
                if op == 'check':
                    for b_key, thresh in buckets:
                        entry = store.get(b_key)
                        if not entry or len(entry) < 2:
                            continue
                        failures, prev_ts = entry[0], entry[1]
                        blocked_until = entry[2] if len(entry) >= 3 else None
                        if blocked_until and now < blocked_until:
                            return True
                        if failures >= thresh and (now - prev_ts) < datetime.timedelta(seconds=base_delay):
                            return True
                    return False
                if op == 'fail':
                    for b_key, thresh in buckets:
                        entry = store.get(b_key)
                        if entry and len(entry) >= 2 and (now - entry[1]) <= window_td:
                            new_failures = int(entry[0]) + 1
                        else:
                            new_failures = 1
                        cd_sec = _progressive_cooldown_seconds(new_failures, thresh, base_delay)
                        blocked_until = (now + datetime.timedelta(seconds=cd_sec)) if cd_sec > 0 else None
                        store[b_key] = (new_failures, now, blocked_until)
                    return False
                if op == 'reset_ip':
                    for b_key, _thresh in buckets:
                        if b_key.startswith('ip:'):
                            store.pop(b_key, None)
                    return False
            return False

        # Live runtime (DEV / Production): persist via autonomous PostgreSQL cursor so rollbacks never erase failures.
        with contextlib.suppress(Exception), Registry(self.env.cr.dbname).cursor() as rl_cr:
            keys = [b_key for b_key, _ in buckets]
            if not keys:
                return False
            if op == 'check':
                rl_cr.execute(
                    """
                    SELECT bucket_key, failures, last_failure, blocked_until
                      FROM tp_gioi_han_dang_nhap
                     WHERE bucket_key IN %s
                    """,
                    (tuple(keys),),
                )
                for _b_key, _failures, _last_f, blocked_until in rl_cr.fetchall():
                    if blocked_until and now < blocked_until:
                        return True
                return False
            if op == 'fail':
                for b_key, thresh in buckets:
                    rl_cr.execute(
                        'SELECT failures, last_failure FROM tp_gioi_han_dang_nhap WHERE bucket_key = %s FOR UPDATE',
                        (b_key,),
                    )
                    row = rl_cr.fetchone()
                    if row and row[1] and (now - row[1]) <= window_td:
                        new_failures = int(row[0] or 0) + 1
                    else:
                        new_failures = 1
                    cd_sec = _progressive_cooldown_seconds(new_failures, thresh, base_delay)
                    blocked_until = (now + datetime.timedelta(seconds=cd_sec)) if cd_sec > 0 else None
                    rl_cr.execute(
                        """
                        INSERT INTO tp_gioi_han_dang_nhap (bucket_key, failures, window_start, last_failure, blocked_until)
                        VALUES (%s, %s, %s, %s, %s)
                        ON CONFLICT (bucket_key) DO UPDATE
                           SET failures = EXCLUDED.failures,
                               last_failure = EXCLUDED.last_failure,
                               blocked_until = EXCLUDED.blocked_until
                        """,
                        (b_key, new_failures, now, now, blocked_until),
                    )
                rl_cr.commit()
                return False
            if op == 'reset_ip':
                ip_keys = [k for k in keys if k.startswith('ip:')]
                if ip_keys:
                    rl_cr.execute('DELETE FROM tp_gioi_han_dang_nhap WHERE bucket_key IN %s', (tuple(ip_keys),))
                    rl_cr.commit()
                return False
        return False

    @contextlib.contextmanager
    def _assert_can_auth(self, user=None):
        """Dual-axis progressive cooldown (per source IP + per target login) stopping spray & rotating-IP brute force."""
        if not request:
            yield
            return

        cfg = self.env['ir.config_parameter'].sudo()
        min_failures = cfg.get_int('base.login_cooldown_after', 5)
        if min_failures <= 0:
            yield
            return
        base_delay = cfg.get_int('base.login_cooldown_duration') or 60

        source_ip = (request.httprequest.remote_addr or 'unknown').strip()[:64]
        ip_thresh = min(min_failures, 8)
        acct_thresh = max(min_failures, 10) if min_failures >= 5 else min_failures

        buckets = [(f'ip:{source_ip}', ip_thresh)]
        acct_key = self._tp_normalize_login_bucket(user)
        if acct_key:
            buckets.append((acct_key, acct_thresh))

        if self._tp_check_or_update_buckets(buckets, (ip_thresh, acct_thresh), base_delay, op='check'):
            _logger.warning(
                'SEC-EXT-HARDEN-001: Login throttled for ip=%s target=%s on db=%s',
                source_ip, acct_key or '?', self.env.cr.dbname,
            )
            raise AccessDenied(PASSKEY_MESSAGES['cooldown'])

        try:
            yield
        except AccessDenied:
            self._tp_check_or_update_buckets(buckets, (ip_thresh, acct_thresh), base_delay, op='fail')
            raise

        self._tp_check_or_update_buckets(buckets, (ip_thresh, acct_thresh), base_delay, op='reset_ip')

    @api.model
    def _tp_check_password_reset_rate_limit(self, login=None) -> bool:
        """Throttle anonymous password-reset submissions per IP and target login (returns True if throttled)."""
        if not request:
            return False
        source_ip = (request.httprequest.remote_addr or 'unknown').strip()[:64]
        buckets = [(f'rst_ip:{source_ip}', 5)]
        if isinstance(login, str) and login.strip():
            buckets.append((f'rst_acct:{login.strip().lower()[:120]}', 3))
        if self._tp_check_or_update_buckets(buckets, (5, 3), 120, op='check'):
            return True
        self._tp_check_or_update_buckets(buckets, (5, 3), 120, op='fail')
        return False

    @api.model
    def _tp_validate_password_strength(self, new_password, login=None) -> None:
        """Reject short, trivial, or login-matching passwords on user self-service password flows."""
        if not isinstance(new_password, str):
            raise UserError(self.env._('Vui lòng nhập mật khẩu hợp lệ.'))
        pw = new_password.strip()
        if len(pw) < 8:
            raise UserError(self.env._('Mật khẩu mới phải có tối thiểu 8 ký tự.'))
        pw_lower = pw.lower()
        if pw_lower in _WEAK_PASSWORDS_LOWER or len(set(pw)) <= 2:
            raise UserError(self.env._('Mật khẩu này quá phổ biến hoặc dễ đoán. Vui lòng chọn mật khẩu mạnh hơn.'))
        check_login = (login or (self.login if len(self) == 1 else '') or '').strip().lower()
        if check_login:
            local_part = check_login.split('@', 1)[0]
            if pw_lower == check_login or (len(local_part) >= 3 and pw_lower == local_part):
                raise UserError(self.env._('Mật khẩu mới không được trùng với tên đăng nhập hoặc tài khoản email.'))

    def change_password(self, old_passwd, new_passwd):
        self._tp_validate_password_strength(
            new_passwd,
            login=self.env.user.login if self.env.user else None,
        )
        return super().change_password(old_passwd, new_passwd)

    @api.model
    def signup(self, values, token=None):
        if isinstance(values, dict) and 'password' in values:
            self._tp_validate_password_strength(values.get('password'), login=values.get('login'))
        return super().signup(values, token=token)

    def _tp_set_account_lock(self, locked, reason):
        self.ensure_one()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(self.env._('Chỉ Quản trị viên hệ thống được khóa hoặc mở tài khoản.'))
        self.check_access('write')
        if not isinstance(locked, bool) or not isinstance(reason, str) or not reason.strip():
            raise UserError(self.env._('Vui lòng nhập lý do khóa hoặc mở tài khoản.'))
        protected = {self.env.uid}
        for xmlid in ('base.user_root', 'base.user_admin', 'base.public_user', 'base.template_portal_user', 'base.default_user'):
            record = self.env.ref(xmlid, raise_if_not_found=False)
            if record:
                protected.add(record.id)
        if self.id in protected or self.share:
            raise UserError(self.env._('Không được khóa/mở chính mình hoặc tài khoản hệ thống được bảo vệ.'))
        # Lock is global to the user: an operator must control every company affected.
        if set(self.company_ids.ids) - set(self.env.companies.ids):
            raise AccessError(self.env._('Tài khoản có công ty ngoài phạm vi đang quản lý.'))
        self.env.cr.execute('SELECT id FROM res_users WHERE id=%s FOR UPDATE', [self.id])
        self.invalidate_recordset(['active', 'tp_hr_locked', 'tp_lock_revision'])
        if (locked and not self.active) or (not locked and self.active and not self.tp_hr_locked):
            raise UserError(self.env._('Tình trạng tài khoản đã thay đổi. Vui lòng tải lại hồ sơ.'))
        self.write({'active': not locked, 'tp_hr_locked': locked, 'tp_lock_revision': self.tp_lock_revision + 1})

    def _get_session_token_fields(self):
        # A lock/unlock cycle must not revive a session issued before the lock.
        return super()._get_session_token_fields() | {'tp_lock_revision'}

    def _check_credentials(self, credential, env):
        if credential.get('type') == 'webauthn':
            if not passkey_credential_id(credential):
                raise AccessDenied(PASSKEY_MESSAGES['rejected'])
            try:
                result = super()._check_credentials(credential, env)
            except AccessDenied as error:
                raise AccessDenied(PASSKEY_MESSAGES[passkey_failure_reason(error)]) from None
            except PASSKEY_PAYLOAD_ERRORS:
                raise AccessDenied(PASSKEY_MESSAGES['rejected']) from None
        else:
            if (
                isinstance(credential, dict)
                and credential.get('type') == 'password'
                and isinstance(credential.get('password'), str)
            ):
                trimmed_pw = credential['password'].strip()
                if trimmed_pw != credential['password']:
                    credential = {**credential, 'password': trimmed_pw}
            result = super()._check_credentials(credential, env)
        if self.sudo().tp_hr_locked:
            raise AccessDenied(LOCKED_MESSAGE)
        return result

    def _tp_passkey_locked_owner(self, owner, credential, user_agent_env):
        """Same order as passwords: prove possession of the key, then disclose the lock.

        A valid assertion raises LOCKED_MESSAGE from _check_credentials; this
        method never returns normally, so a locked owner is never logged in.
        """
        with self._assert_can_auth(user=owner.login):
            owner.with_user(owner).sudo()._check_credentials(credential, user_agent_env)
        raise AccessDenied(PASSKEY_MESSAGES['rejected'])

    def _tp_passkey_login(self, credential, user_agent_env):
        credential_id = passkey_credential_id(credential)
        if not credential_id:
            _logger.info("Passkey login rejected: reason=malformed")
            raise AccessDenied(PASSKEY_MESSAGES['rejected'])
        self.env.cr.execute(SQL(
            "SELECT create_uid FROM auth_passkey_key WHERE credential_identifier = %s", credential_id,
        ))
        row = self.env.cr.fetchone()
        owner = self.sudo().with_context(active_test=False).browse(row[0] if row and row[0] else [])
        try:
            if owner and not owner.active and owner.tp_hr_locked:
                self._tp_passkey_locked_owner(owner, credential, user_agent_env)
            return super()._login(credential, user_agent_env)
        except AccessDenied as error:
            if error.args and error.args[0] == LOCKED_MESSAGE:
                raise
            reason = passkey_failure_reason(error) if owner else 'unknown'
            _logger.info("Passkey login rejected: reason=%s", reason)
            raise AccessDenied(PASSKEY_MESSAGES[reason]) from None

    def _login(self, credential, user_agent_env):
        if credential.get('type') == 'webauthn':
            return self._tp_passkey_login(credential, user_agent_env)
        # Auto-trim accidental leading/trailing whitespace on login & password inputs.
        credential = dict(credential)
        for key in ('login', 'password'):
            if isinstance(credential.get(key), str):
                credential[key] = credential[key].strip()
        # Native login ignores inactive users. Check only explicitly HR-locked
        # identities here, inside native rate limiting; never activate them.
        candidate = self.sudo().with_context(active_test=False).search([
            ('login', '=', credential.get('login')), ('active', '=', False), ('tp_hr_locked', '=', True),
        ], limit=1)
        if candidate:
            with self._assert_can_auth(user=credential.get('login')):
                candidate.with_user(candidate).sudo()._check_credentials(credential, user_agent_env)
            raise AccessDenied()
        return super()._login(credential, user_agent_env)
