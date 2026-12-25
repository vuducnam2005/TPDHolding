# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Server-side configuration, secret isolation, usage throttling and audit log for Trợ lý AI TANPHAT ONE."""
import json
import os
import re
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import urlparse, urlunparse

import psycopg2

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import config

DEFAULT_BASE_URL = 'https://generativelanguage.googleapis.com/v1beta/openai'
DEFAULT_TIMEOUT_SECONDS = 18
MIN_TIMEOUT_SECONDS = 5
MAX_TIMEOUT_SECONDS = 45
DEFAULT_MAX_TURNS_PER_MIN = 20
DEFAULT_RETENTION_DAYS = 30

PARAM_ENABLED = 'tp_ai.enabled'
PARAM_BASE_URL = 'tp_ai.base_url'
PARAM_MODEL_PRIMARY = 'tp_ai.model_primary'
PARAM_MODEL_FALLBACK = 'tp_ai.model_fallback'
PARAM_TIMEOUT = 'tp_ai.timeout_seconds'
PARAM_MAX_RPM = 'tp_ai.max_turns_per_min'
PARAM_RETENTION_DAYS = 'tp_ai.retention_days'


def _workspace_secret_paths():
    """Return candidate paths for server-local secret JSON outside Git."""
    candidates = []
    explicit = os.environ.get('TP_AI_SECRETS_FILE', '').strip()
    if explicit:
        candidates.append(Path(explicit))
    # Inside server Docker (/workspace) and Windows local repo (<root>/.local)
    here = Path(__file__).resolve()
    repo_root = here.parents[3] if len(here.parents) > 3 else here.parent
    candidates.append(repo_root / '.local' / 'ai_secrets.json')
    candidates.append(Path('/workspace/.local/ai_secrets.json'))
    seen = []
    for p in candidates:
        sp = str(p)
        if sp not in seen:
            seen.append(sp)
    return [Path(p) for p in seen]


def _read_secret_file():
    for path in _workspace_secret_paths():
        try:
            if path.is_file():
                data = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    return data, str(path)
        except (OSError, ValueError):
            continue
    return {}, ''


def _secret_file_target():
    """Choose the single authoritative writable target for server-local secret JSON."""
    explicit = os.environ.get('TP_AI_SECRETS_FILE', '').strip()
    if explicit:
        return Path(explicit)
    paths = _workspace_secret_paths()
    return next((p for p in paths if p.parent.exists()), paths[0])


def _secret_file_writable(target):
    try:
        if target.is_file():
            return os.access(target, os.W_OK) and os.access(target.parent, os.W_OK)
        if target.parent.exists():
            return os.access(target.parent, os.W_OK)
        return os.access(target.parent.parent, os.W_OK)
    except OSError:
        return False


def _write_secret_file(updates):
    """Persist technical AI settings/secrets strictly into server-local gitignored JSON."""
    target = _secret_file_target()
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        current = {}
        if target.is_file():
            try:
                loaded = json.loads(target.read_text(encoding='utf-8'))
                if isinstance(loaded, dict):
                    current = loaded
            except (OSError, ValueError):
                current = {}
        current.update(updates)
        tmp_path = target.with_suffix('.tmp')
        tmp_path.write_text(json.dumps(current, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
        os.replace(tmp_path, target)
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
    except OSError:
        raise ValidationError(_(
            'Không thể ghi tệp cấu hình bí mật AI trên máy chủ (thư mục đang ở chế độ chỉ đọc hoặc thiếu quyền ghi). '
            'Vui lòng kiểm tra mount cấu hình bí mật trên server.',
        )) from None
    return str(target)


_BLOCKED_SSRF_HOSTS = frozenset({
    '169.254.169.254',
    'metadata.google.internal',
    'tp-postgres',
    'tp-dev-postgres',
    'tp-device-gateway',
    'tp-dev-device-gateway',
})
_BLOCKED_SSRF_PORTS = frozenset({9, 22, 25, 445, 3389, 5432, 5433, 5434, 55432, 6379, 8091, 8092, 20241})


def _normalize_base_url(raw_url):
    """Normalize OpenAI-compatible base URL: strip trailing endpoint suffixes, collapse /v1/v1, and block internal SSRF targets."""
    url = (raw_url or '').strip().rstrip('/')
    if not url:
        return ''
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or not parsed.hostname:
        raise ValidationError(_('Base URL kết nối dịch vụ AI không hợp lệ (chỉ chấp nhận http/https có tên miền rõ ràng).'))
    if parsed.username or parsed.password:
        raise ValidationError(_('Không đặt thông tin xác thực trực tiếp trong Base URL.'))
    host_low = parsed.hostname.strip().lower()
    if host_low in _BLOCKED_SSRF_HOSTS or host_low.startswith('169.254.') or host_low.startswith('fe80:'):
        raise ValidationError(_('Base URL trỏ tới địa chỉ hạ tầng nội bộ bị cấm vì lý do bảo mật (SSRF Guard).'))
    try:
        port_num = parsed.port
    except ValueError:
        raise ValidationError(_('Cổng kết nối trong Base URL không hợp lệ.')) from None
    if port_num in _BLOCKED_SSRF_PORTS:
        raise ValidationError(_('Cổng kết nối trong Base URL thuộc dịch vụ cơ sở dữ liệu/hạ tầng nội bộ bị cấm.'))
    if parsed.query or parsed.fragment:
        raise ValidationError(_('Base URL không được chứa query string hoặc tham số khóa bí mật.'))
    if any(tok in url.lower() for tok in ('key=', 'api_key=', 'token=')):
        raise ValidationError(_('Không đặt khóa truy cập trực tiếp trong URL.'))
    path = re.sub(r'/{2,}', '/', parsed.path or '').rstrip('/')
    # Strip accidental OpenAI endpoint suffixes so caller never sends .../chat/completions/chat/completions
    for suffix in ('/chat/completions', '/completions', '/models'):
        if path.lower().endswith(suffix):
            path = path[:-len(suffix)].rstrip('/')
    # Collapse repeated /v1 segments (e.g. /v1/v1 -> /v1)
    path = re.sub(r'(?:/v1){2,}(?=/|$)', '/v1', path, flags=re.I)
    return urlunparse((parsed.scheme, parsed.netloc, path, '', '', '')).rstrip('/')


def _validate_base_url(raw_url):
    return _normalize_base_url(raw_url)


def _mask_api_key(key):
    raw = (key or '').strip()
    if not raw:
        return ''
    if len(raw) <= 8:
        return '*' * len(raw)
    return f'{raw[:4]}...{raw[-4:]}'


def _as_bool(val, default=False):
    if isinstance(val, bool):
        return val
    if val is None or not str(val).strip():
        return default
    return str(val).strip().lower() in ('1', 'true', 'yes', 'on')


def _as_int(val, default, low, high):
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, num))


class TpAiAuditLog(models.Model):
    _name = 'tp.ai.audit.log'
    _table = 'tp_nhat_ky_tro_ly_ai'
    _description = 'Nhật ký chẩn đoán kỹ thuật Trợ lý AI (Chỉ Admin gốc)'
    _order = 'id desc'
    _check_company_auto = True

    request_id = fields.Char('Mã phiên gọi', required=True, readonly=True, index=True)
    user_id = fields.Many2one('res.users', 'Người dùng', readonly=True, index=True, ondelete='set null')
    company_id = fields.Many2one('res.company', 'Công ty', readonly=True, index=True, ondelete='set null')
    surface = fields.Char('Màn hình', readonly=True)
    requested_model = fields.Char('Model yêu cầu', readonly=True)
    response_model = fields.Char('Model phản hồi', readonly=True)
    fallback_used = fields.Boolean('Dùng model dự phòng', readonly=True, default=False)
    attempt_count = fields.Integer('Số lượt thử', readonly=True, default=1)
    http_status = fields.Integer('Mã trạng thái HTTP', readonly=True)
    duration_ms = fields.Integer('Thời gian phản hồi (ms)', readonly=True)
    tool_names = fields.Char('Công cụ đã gọi', readonly=True)
    access_result = fields.Char('Kết quả kiểm quyền', readonly=True)
    success = fields.Boolean('Thành công', readonly=True, default=False)
    error_code = fields.Char('Mã lỗi chuẩn hóa', readonly=True)
    prompt_tokens = fields.Integer('Prompt tokens', readonly=True)
    completion_tokens = fields.Integer('Completion tokens', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            raise AccessError(_('Nhật ký kỹ thuật AI chỉ được ghi từ backend hệ thống.'))
        return super().create(vals_list)

    def write(self, vals):
        raise AccessError(_('Không được phép chỉnh sửa nhật ký chẩn đoán AI.'))

    def unlink(self):
        if not self.env.su:
            raise AccessError(_('Không được phép xóa thủ công nhật ký chẩn đoán AI.'))
        return super().unlink()


class TpAiUsageCounter(models.Model):
    _name = 'tp.ai.usage.counter'
    _table = 'tp_dem_su_dung_tro_ly_ai'
    _description = 'Bộ đếm giới hạn tần suất sử dụng Trợ lý AI'
    _order = 'bucket_date desc, id desc'

    user_id = fields.Many2one('res.users', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True, index=True, ondelete='cascade')
    bucket_date = fields.Date(required=True, index=True)
    turn_count = fields.Integer(default=0)
    window_started_at = fields.Datetime()
    window_count = fields.Integer(default=0)

    _uniq_user_day = models.UniqueIndex('(user_id, company_id, bucket_date)')

    @api.model
    def _tp_check_and_increment(self, user, company, max_per_min):
        """Enforce per-user per-minute rate cap atomically inside PostgreSQL."""
        today = fields.Date.context_today(self)
        now = fields.Datetime.now()
        Rec = self.sudo()
        rec = Rec.search([
            ('user_id', '=', user.id),
            ('company_id', '=', company.id),
            ('bucket_date', '=', today),
        ], limit=1)
        if not rec:
            try:
                with self.env.cr.savepoint():
                    rec = Rec.create({
                        'user_id': user.id,
                        'company_id': company.id,
                        'bucket_date': today,
                        'turn_count': 0,
                        'window_started_at': now,
                        'window_count': 0,
                    })
            except (psycopg2.Error, ValidationError):
                rec = Rec.search([
                    ('user_id', '=', user.id),
                    ('company_id', '=', company.id),
                    ('bucket_date', '=', today),
                ], limit=1)
        if rec and not self.env.cr.readonly:
            self.env.cr.execute('SELECT id FROM tp_dem_su_dung_tro_ly_ai WHERE id = %s FOR UPDATE', [rec.id])
            rec.invalidate_recordset()
        window_start = rec.window_started_at or now
        if (now - window_start).total_seconds() >= 60:
            rec.write({
                'window_started_at': now,
                'window_count': 1,
                'turn_count': rec.turn_count + 1,
            })
        else:
            if rec.window_count >= max_per_min:
                return False
            rec.write({
                'window_count': rec.window_count + 1,
                'turn_count': rec.turn_count + 1,
            })
        return True


class TpAiAssistantRoot(models.AbstractModel):
    _name = 'tp.ai.assistant'
    _description = 'Trợ lý AI TPD Holding — Tra cứu Nhân sự & Chấm công có Kiểm soát Quyền (RBAC)'


class TpAiAssistantConfig(models.AbstractModel):
    _inherit = 'tp.ai.assistant'

    @api.model
    def _tp_is_original_admin(self, user=None):
        """Strictly require Original Admin (DEC-054/DEC-062); never base.group_system or delegated admin."""
        target = (user or self.env.user).sudo().with_context(active_test=False)
        if not target or not target.active or target.share:
            return False
        # Also support co-equal System Admin check via DEC-076 (`_tp_is_system_admin` / `group_original_admin`).
        if hasattr(target, '_tp_is_system_admin'):
            return bool(target._tp_is_system_admin())
        if hasattr(target, '_tp_is_original_admin'):
            return bool(target._tp_is_original_admin())
        return False

    @api.model
    def _tp_require_original_admin(self):
        if not self._tp_is_original_admin():
            raise AccessError(_('Chỉ Admin gốc mới có quyền xem hoặc thay đổi cấu hình kỹ thuật và chẩn đoán Trợ lý AI.'))

    @api.model
    def _tp_runtime_config(self):
        """Resolve runtime configuration: ENV > server-local JSON > non-secret ir.config_parameter."""
        Param = self.env['ir.config_parameter'].sudo()
        file_cfg, file_path = _read_secret_file()

        def pick(env_name, file_key, param_key=None, default=''):
            env_val = os.environ.get(env_name, '').strip()
            if env_val:
                return env_val, 'env'
            if file_key in file_cfg and file_cfg[file_key] not in (None, ''):
                return file_cfg[file_key], 'secret_file'
            if param_key:
                val = Param.get_param(param_key, '')
                if val:
                    return val, 'param'
            return default, 'default'

        enabled_val, enabled_src = pick('TP_AI_ENABLED', 'enabled', PARAM_ENABLED, False)
        base_url_val, base_src = pick('TP_AI_BASE_URL', 'base_url', PARAM_BASE_URL, DEFAULT_BASE_URL)
        # API key is NEVER read from or stored plaintext in ir.config_parameter.
        api_key_val, key_src = pick('TP_AI_API_KEY', 'api_key', None, '')
        primary_val, primary_src = pick('TP_AI_MODEL_PRIMARY', 'model_primary', PARAM_MODEL_PRIMARY, '')
        fallback_val, fallback_src = pick('TP_AI_MODEL_FALLBACK', 'model_fallback', PARAM_MODEL_FALLBACK, '')
        timeout_val, _ = pick('TP_AI_TIMEOUT_SECONDS', 'timeout_seconds', PARAM_TIMEOUT, DEFAULT_TIMEOUT_SECONDS)
        rpm_val, _ = pick('TP_AI_MAX_TURNS_PER_MIN', 'max_turns_per_min', PARAM_MAX_RPM, DEFAULT_MAX_TURNS_PER_MIN)
        ret_val, _ = pick('TP_AI_RETENTION_DAYS', 'retention_days', PARAM_RETENTION_DAYS, DEFAULT_RETENTION_DAYS)

        try:
            clean_url = _validate_base_url(str(base_url_val or ''))
        except ValidationError:
            clean_url = ''

        return {
            'enabled': _as_bool(enabled_val, False),
            'base_url': clean_url,
            'api_key': str(api_key_val or '').strip(),
            'model_primary': str(primary_val or '').strip(),
            'model_fallback': str(fallback_val or '').strip(),
            'timeout_seconds': _as_int(timeout_val, DEFAULT_TIMEOUT_SECONDS, MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS),
            'max_turns_per_min': _as_int(rpm_val, DEFAULT_MAX_TURNS_PER_MIN, 3, 120),
            'retention_days': _as_int(ret_val, DEFAULT_RETENTION_DAYS, 1, 365),
            'sources': {
                'enabled': enabled_src,
                'base_url': base_src,
                'api_key': key_src,
                'model_primary': primary_src,
                'model_fallback': fallback_src,
                'secret_file_present': bool(file_path),
                'secret_file_path': file_path or str(_secret_file_target()),
            },
        }

    @api.model
    def _tp_neutralize_status(self):
        """Inspect DEV/REVIEW neutralization guard state without mutating database."""
        Param = self.env['ir.config_parameter'].sudo()
        env_mode = (os.environ.get('TP_ENV_MODE') or 'production').strip().lower()
        allow_sandbox = (Param.get_param('tp_ai.allow_dev_sandbox') or '').strip().lower() in ('1', 'true', 'yes')
        is_dev_mode = env_mode in ('dev', 'review', 'dev_review', 'staging')
        ai_neutralized = (Param.get_param('tp_ai.neutralized') or '').strip().lower() in ('1', 'true', 'yes')
        db_neutralized = (
            not config.get('test_enable')
            and (Param.get_param('database.is_neutralized') or '').strip().lower() in ('1', 'true', 'yes')
        )
        blocked = (not allow_sandbox) and (is_dev_mode or ai_neutralized or db_neutralized)
        reason = ''
        if blocked:
            if is_dev_mode:
                reason = _('Môi trường DEV/REVIEW mặc định khóa gọi AI ngoài (có thể mở kiểm thử có kiểm soát bằng tp_ai.allow_dev_sandbox).')
            else:
                reason = _('Cơ sở dữ liệu đang ở trạng thái neutralize khóa gọi AI ngoài.')
        return {
            'env_mode': env_mode,
            'allow_dev_sandbox': allow_sandbox,
            'is_dev_mode': is_dev_mode,
            'ai_neutralized': ai_neutralized,
            'db_neutralized': db_neutralized,
            'blocked': blocked,
            'reason': reason,
        }

    @api.model
    def _tp_log_ai_audit(self, *, request_id, surface, requested_model, response_model, fallback_used,
                         attempt_count, http_status, duration_ms, tool_names, success, error_code,
                         prompt_tokens=0, completion_tokens=0, access_result='ok'):
        """Record minimal non-PII diagnostic entry under su(); never fail business flow on audit hiccup."""
        try:
            self.env['tp.ai.audit.log'].sudo().create({
                'request_id': request_id or f'ai-{int(time.time() * 1000)}',
                'user_id': self.env.user.id if self.env.user else False,
                'company_id': self.env.company.id if self.env.company else False,
                'surface': (surface or '')[:40],
                'requested_model': (requested_model or '')[:120],
                'response_model': (response_model or '')[:120],
                'fallback_used': bool(fallback_used),
                'attempt_count': int(attempt_count or 1),
                'http_status': int(http_status or 0),
                'duration_ms': int(duration_ms or 0),
                'tool_names': ', '.join(sorted(set(tool_names or [])))[:200],
                'access_result': (access_result or 'ok')[:32],
                'success': bool(success),
                'error_code': (error_code or '')[:64],
                'prompt_tokens': int(prompt_tokens or 0),
                'completion_tokens': int(completion_tokens or 0),
            })
        except (psycopg2.Error, AccessError, ValidationError, ValueError):
            pass

    @api.model
    def tp_get_ai_admin_config(self):
        """System Admin ONLY: read masked AI gateway configuration & sanitized diagnostics."""
        self._tp_require_original_admin()
        cfg = self._tp_runtime_config()
        neut = self._tp_neutralize_status()
        target_path = _secret_file_target()
        env_overrides = {
            key: bool(os.environ.get(key, '').strip())
            for key in ('TP_AI_ENABLED', 'TP_AI_BASE_URL', 'TP_AI_API_KEY', 'TP_AI_MODEL_PRIMARY', 'TP_AI_MODEL_FALLBACK')
        }
        if neut['blocked']:
            cfg_status = 'disabled_dev'
        elif not cfg['enabled']:
            cfg_status = 'disabled'
        elif not cfg['base_url'] or not cfg['api_key']:
            cfg_status = 'not_configured'
        elif not cfg['model_primary']:
            cfg_status = 'model_unconfigured'
        else:
            cfg_status = 'ready'

        logs = self.env['tp.ai.audit.log'].sudo().search([], limit=30, order='id desc')
        since_24h = fields.Datetime.now() - timedelta(hours=24)
        recent_count = self.env['tp.ai.audit.log'].sudo().search_count([('create_date', '>=', since_24h)])
        fail_count = self.env['tp.ai.audit.log'].sudo().search_count([('create_date', '>=', since_24h), ('success', '=', False)])
        return {
            'enabled': cfg['enabled'],
            'base_url': cfg['base_url'],
            'model_primary': cfg['model_primary'],
            'model_fallback': cfg['model_fallback'],
            'timeout_seconds': cfg['timeout_seconds'],
            'max_turns_per_min': cfg['max_turns_per_min'],
            'retention_days': cfg['retention_days'],
            'has_api_key': bool(cfg['api_key']),
            'api_key_masked': _mask_api_key(cfg['api_key']),
            'sources': cfg['sources'],
            'env_overrides': env_overrides,
            'env_override_active': any(env_overrides.values()),
            'env_mode': neut['env_mode'],
            'neutralize': neut,
            'config_status': cfg_status,
            'secret_file_path': cfg['sources'].get('secret_file_path') or str(target_path),
            'secret_file_writable': _secret_file_writable(target_path),
            'stats': {
                'calls_24h': recent_count,
                'errors_24h': fail_count,
            },
            'audit_logs': [
                {
                    'id': row.id,
                    'request_id': row.request_id,
                    'created_at': fields.Datetime.to_string(row.create_date) if row.create_date else '',
                    'user_name': row.user_id.name if row.user_id else '',
                    'surface': row.surface or '',
                    'requested_model': row.requested_model or '',
                    'response_model': row.response_model or '',
                    'fallback_used': bool(row.fallback_used),
                    'attempt_count': row.attempt_count,
                    'http_status': row.http_status,
                    'duration_ms': row.duration_ms,
                    'tool_names': row.tool_names or '',
                    'access_result': row.access_result or 'ok',
                    'success': bool(row.success),
                    'error_code': row.error_code or '',
                }
                for row in logs
            ],
        }

    @api.model
    def tp_save_ai_admin_config(self, vals):
        """Original Admin ONLY: save gateway config; key writes ONLY to gitignored secret JSON, never ir.config_parameter."""
        self._tp_require_original_admin()
        if not isinstance(vals, dict):
            raise ValidationError(_('Dữ liệu cấu hình không hợp lệ.'))

        clean_url = _validate_base_url(vals.get('base_url', ''))
        enabled = bool(vals.get('enabled'))
        model_primary = str(vals.get('model_primary') or '').strip()[:120]
        model_fallback = str(vals.get('model_fallback') or '').strip()[:120]
        timeout_seconds = _as_int(vals.get('timeout_seconds'), DEFAULT_TIMEOUT_SECONDS, MIN_TIMEOUT_SECONDS, MAX_TIMEOUT_SECONDS)
        max_rpm = _as_int(vals.get('max_turns_per_min'), DEFAULT_MAX_TURNS_PER_MIN, 3, 120)
        retention_days = _as_int(vals.get('retention_days'), DEFAULT_RETENTION_DAYS, 1, 365)

        if any(tok in model_primary or tok in model_fallback for tok in (' ', '\n', '\r', '?')):
            raise ValidationError(_('Mã model không được chứa khoảng trắng hoặc ký tự điều khiển.'))

        secret_updates = {
            'enabled': enabled,
            'base_url': clean_url,
            'model_primary': model_primary,
            'model_fallback': model_fallback,
            'timeout_seconds': timeout_seconds,
            'max_turns_per_min': max_rpm,
            'retention_days': retention_days,
        }
        new_key = str(vals.get('api_key') or '').strip()
        if vals.get('clear_api_key'):
            secret_updates['api_key'] = ''
        elif new_key:
            secret_updates['api_key'] = new_key

        # Persist to server-local secret file FIRST (atomic); fails cleanly with ValidationError on read-only mounts.
        _write_secret_file(secret_updates)

        # Mirror only non-secret settings to ir.config_parameter using Odoo 20 native set_str (NEVER api_key!).
        Param = self.env['ir.config_parameter'].sudo()
        Param.set_str(PARAM_ENABLED, '1' if enabled else '0')
        Param.set_str(PARAM_BASE_URL, clean_url)
        Param.set_str(PARAM_MODEL_PRIMARY, model_primary)
        Param.set_str(PARAM_MODEL_FALLBACK, model_fallback)
        Param.set_str(PARAM_TIMEOUT, str(timeout_seconds))
        Param.set_str(PARAM_MAX_RPM, str(max_rpm))
        Param.set_str(PARAM_RETENTION_DAYS, str(retention_days))

        return self.tp_get_ai_admin_config()
