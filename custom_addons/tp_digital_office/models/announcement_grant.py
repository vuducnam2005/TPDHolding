# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Phân quyền phát thông báo nội bộ (tp.announcement.grant) & helper bảo mật dùng chung."""
import datetime
import html
import re
from zoneinfo import ZoneInfo

from lxml import etree
from lxml import html as lxml_html

from odoo import SUPERUSER_ID, Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import html2plaintext

from odoo.addons.tp_request.models.request_common import (
    active_internal_users,
    fold_text,
    format_dt_local,
    is_live_admin_user,
)

# Process-local sentinel; never trust string/boolean flags passed via client RPC context.
_INTERNAL_GUARD_KEY = '_tp_ann_internal_guard'
_INTERNAL_SENTINEL = object()

_SYSTEM_BOT_LOGINS = frozenset({'__system__', 'odoobot', 'public', 'portaltemplate'})

_ALLOWED_HTML_TAGS = frozenset({
    'p', 'br', 'strong', 'b', 'em', 'i', 'u', 's',
    'ul', 'ol', 'li', 'blockquote', 'h3', 'h4', 'a', 'div', 'span',
})
_BLOCKED_HTML_TAGS = (
    'script', 'style', 'iframe', 'frame', 'frameset', 'object', 'embed',
    'applet', 'svg', 'math', 'form', 'input', 'button', 'textarea', 'select',
    'meta', 'link', 'base', 'img', 'video', 'audio', 'source',
)
_SAFE_URL_SCHEMES = ('http://', 'https://', 'mailto:')


def internal_ctx(env_or_rec):
    """Attach process-local internal write sentinel to an Environment or recordset."""
    return env_or_rec.with_context(**{_INTERNAL_GUARD_KEY: _INTERNAL_SENTINEL})


def fmt_dt(env, dt_val):
    """Format naive UTC datetime into user/Vietnam local display string."""
    tz = (env.user.tz if env and env.user else None) or 'Asia/Ho_Chi_Minh'
    return format_dt_local(dt_val, tz_name=tz)


def fmt_dt_iso(env, dt_val):
    """Format naive UTC datetime as HTML datetime-local string in user's timezone."""
    if not dt_val:
        return ''
    tz = ZoneInfo((env.user.tz if env and env.user else None) or 'Asia/Ho_Chi_Minh')
    return dt_val.replace(tzinfo=datetime.UTC).astimezone(tz).strftime('%Y-%m-%dT%H:%M')


def parse_local_dt_to_utc(env, raw_val, field_label='Thời gian'):
    """Parse browser datetime-local string (user TZ) to naive UTC datetime."""
    if not raw_val:
        return False
    if isinstance(raw_val, datetime.datetime):
        return raw_val
    text = str(raw_val).strip().replace('T', ' ')
    if len(text) == 16:
        text += ':00'
    for fmt in ('%Y-%m-%d %H:%M:%S', '%Y-%m-%d %H:%M', '%Y-%m-%d'):
        try:
            parsed = datetime.datetime.strptime(text[:19], fmt)
            if fmt == '%Y-%m-%d':
                parsed = parsed.replace(hour=23, minute=59, second=59)
            tz = ZoneInfo((env.user.tz if env and env.user else None) or 'Asia/Ho_Chi_Minh')
            return parsed.replace(tzinfo=tz).astimezone(datetime.UTC).replace(tzinfo=None)
        except ValueError:
            continue
    raise ValidationError(_('%s: định dạng ngày giờ không hợp lệ.', field_label))


def is_internal_env(env):
    """Return True only when called from trusted backend code using _INTERNAL_SENTINEL."""
    return env.context.get(_INTERNAL_GUARD_KEY) is _INTERNAL_SENTINEL


def is_announcement_admin(user, company=None, lock=False):
    """Announcement ADMINISTRATION (ANN-ADMIN-003): live Original/System Admin only.

    A Delegated (Full) Admin is never an announcement administrator: no company-wide list,
    no grant ledger, no admin log, no takeover/intervention on other people's announcements
    and no reading of private announcements not addressed to them. Identified through
    ``_tp_is_original_admin()`` (group ``tp_admin_delegation.group_original_admin`` and no live
    delegation grant), never by login, id or ``base.group_system`` alone.
    """
    if not is_live_admin_user(user, company=company, lock=lock):
        return False
    is_original = getattr(user.sudo(), '_tp_is_original_admin', None)
    return bool(is_original and is_original(company=company, lock=lock))


def is_delegated_publisher_admin(user, company=None, lock=False):
    """True for a live Delegated Full Admin (keeps company-wide publishing, no administration)."""
    return bool(is_live_admin_user(user, company=company, lock=lock)) and not is_announcement_admin(
        user, company=company, lock=False,
    )


def is_technical_or_system_bot(env, user):
    """Return True for Odoobot, root/superuser, portal, public or system bot accounts."""
    if not user:
        return True
    if user.id == SUPERUSER_ID or user.share or not user.has_group('base.group_user'):
        return True
    login = (user.login or '').strip().lower()
    if login in _SYSTEM_BOT_LOGINS:
        return True
    for xmlid in ('base.user_root', 'base.public_user', 'base.default_user'):
        ref = env.ref(xmlid, raise_if_not_found=False)
        if ref and user.id == ref.id:
            return True
    return False


def check_eligible_internal_account(env, user, company=None):
    """Check whether `user` can hold publish grants or receive internal announcements.

    Returns (ok: bool, reason_code: str, reason_label: str).
    """
    if not user or not user.exists():
        return (False, 'no_account', 'Chưa có tài khoản đăng nhập')
    if not user.active:
        return (False, 'inactive', 'Tài khoản đã ngừng hoạt động')
    if bool(getattr(user, 'tp_hr_locked', False)):
        return (False, 'locked', 'Tài khoản đang bị khóa')
    if is_technical_or_system_bot(env, user):
        return (False, 'non_internal', 'Tài khoản hệ thống/portal/public không thuộc đối tượng nội bộ')
    if company and company not in user.company_ids:
        return (False, 'wrong_company', 'Tài khoản không thuộc công ty đang thao tác')
    return (True, '', '')


def eligible_internal_users_in_company(env, company):
    """Return recordset of eligible active internal users belonging to `company`."""
    Users = env['res.users'].sudo()
    candidates = Users.search([
        ('active', '=', True),
        ('share', '=', False),
        ('company_ids', 'in', [company.id]),
    ], order='name asc, id asc')
    candidates = active_internal_users(candidates, company=company)
    valid_ids = [
        u.id for u in candidates
        if not bool(getattr(u, 'tp_hr_locked', False)) and not is_technical_or_system_bot(env, u)
    ]
    return Users.browse(valid_ids)


def employee_for_user_in_company(env, user, company):
    """Return active hr.employee linked to (user, company) or empty recordset."""
    if not user or not company:
        return env['hr.employee']
    return env['hr.employee'].sudo().search([
        ('user_id', '=', user.id),
        ('company_id', '=', company.id),
        ('active', '=', True),
    ], limit=1, order='id asc')


def sanitize_announcement_content(body_raw='', body_html_raw=''):
    """Normalize and strictly sanitize announcement text & HTML against XSS.

    Returns (plain_text, safe_html).
    """
    raw_html = (body_html_raw or '').strip()
    raw_text = (body_raw or '').replace('\r\n', '\n').replace('\r', '\n').strip()

    if raw_html:
        safe_html = _sanitize_html_fragment(raw_html)
        plain = re.sub(r'\n{3,}', '\n\n', html2plaintext(safe_html or '')).strip()
        if not plain and raw_text:
            plain = raw_text
            safe_html = _plain_text_to_safe_html(raw_text)
        return (plain, safe_html)

    if not raw_text:
        return ('', '')
    return (raw_text, _plain_text_to_safe_html(raw_text))


def _plain_text_to_safe_html(text):
    paragraphs = re.split(r'\n{2,}', text)
    chunks = []
    for para in paragraphs:
        lines = [html.escape(line) for line in para.split('\n')]
        chunks.append(f'<p>{"<br/>".join(lines)}</p>')
    return ''.join(chunks)


def _sanitize_html_fragment(raw_html):
    wrapper = f'<div data-tp-ann-root="1">{raw_html}</div>'
    try:
        root = lxml_html.fragment_fromstring(wrapper, create_parent=False)
    except (etree.Error, ValueError, TypeError):
        return _plain_text_to_safe_html(re.sub(r'<[^>]+>', '', raw_html))

    for bad_tag in _BLOCKED_HTML_TAGS:
        for el in list(root.xpath(f'.//{bad_tag}')):
            parent = el.getparent()
            if parent is not None:
                if el.tail:
                    prev = el.getprevious()
                    if prev is not None:
                        prev.tail = (prev.tail or '') + el.tail
                    else:
                        parent.text = (parent.text or '') + el.tail
                parent.remove(el)

    for el in list(reversed(list(root.iter()))):
        if el is root:
            continue
        tag = (el.tag or '').lower() if isinstance(el.tag, str) else ''
        if tag not in _ALLOWED_HTML_TAGS:
            el.drop_tag()
            continue

        if tag == 'a':
            href = (el.attrib.get('href') or '').strip()
            el.attrib.clear()
            lower_href = href.lower()
            if href and any(lower_href.startswith(scheme) for scheme in _SAFE_URL_SCHEMES):
                el.attrib['href'] = href
                el.attrib['target'] = '_blank'
                el.attrib['rel'] = 'noopener noreferrer'
            else:
                el.drop_tag()
        else:
            el.attrib.clear()

    return ''.join(
        [html.escape(root.text or '')]
        + [lxml_html.tostring(child, encoding='unicode', method='html') for child in root],
    ).strip()


def effective_publish_authority(env, user, company=None, lock=False):
    """Compute caller's live publishing and management authority for announcements.

    Never relies on cached browser flags or legacy HR/dept manager auto-rights.
    """
    comp = company or env.company
    if not user or not user.exists():
        return _empty_authority(comp)

    ok_acct, _code, _reason = check_eligible_internal_account(env, user, comp)
    if not ok_acct:
        return _empty_authority(comp)

    if lock:
        env.cr.execute('SELECT id FROM res_users WHERE id = %s FOR SHARE', [user.id])

    is_live = bool(is_live_admin_user(user, company=comp, lock=lock))
    is_sysadmin = is_live and bool(is_announcement_admin(user, company=comp, lock=False))
    is_delegated = is_live and not is_sysadmin
    # Both live admin kinds keep their existing unrestricted PUBLISHING; only the original/system
    # admin administers the module (ANN-ADMIN-003).
    unrestricted = is_live

    now = fields.Datetime.now()
    Grant = env['tp.announcement.grant'].sudo()
    if lock:
        env.cr.execute(
            """
            SELECT id FROM tp_quyen_phat_thong_bao
            WHERE user_id = %s AND company_id = %s AND COALESCE(revoked, false) = false
            FOR SHARE
            """,
            [user.id, comp.id],
        )

    active_grants = Grant.search([
        ('user_id', '=', user.id),
        ('company_id', '=', comp.id),
        ('revoked', '=', False),
        ('date_start', '<=', now),
        '|', ('date_end', '=', False), ('date_end', '>', now),
    ], order='id desc')

    has_grant = bool(active_grants)
    user_grants = active_grants.filtered(lambda g: g.allow_users)
    dept_grants = active_grants.filtered(lambda g: g.allow_departments)
    comp_grants = active_grants.filtered(lambda g: g.allow_company)

    users_unrestricted = unrestricted or any(not g.limit_by_department for g in user_grants)
    depts_unrestricted = unrestricted or any(not g.limit_by_department for g in dept_grants)

    allowed_user_dept_ids = sorted({
        d.id for g in user_grants for d in g.department_ids
        if d.company_id.id == comp.id and d.active
    })
    allowed_dept_scope_ids = sorted({
        d.id for g in dept_grants for d in g.department_ids
        if d.company_id.id == comp.id and d.active
    })
    union_dept_ids = sorted(set(allowed_user_dept_ids) | set(allowed_dept_scope_ids))

    return {
        'company_id': comp.id,
        # ``is_admin`` means ANNOUNCEMENT ADMINISTRATOR (original/system admin) since ANN-ADMIN-003.
        'is_admin': is_sysadmin,
        'is_announcement_admin': is_sysadmin,
        'is_original_admin': is_sysadmin,
        'is_live_admin': is_live,
        'is_delegated_admin': is_delegated,
        'publish_unrestricted': unrestricted,
        'has_grant': has_grant,
        'can_publish': unrestricted or has_grant,
        'can_manage_all': is_sysadmin,
        'can_manage_grants': is_sysadmin,
        'can_view_audit': is_sysadmin,
        'can_takeover': is_sysadmin,
        'allow_users': unrestricted or bool(user_grants),
        'allow_departments': unrestricted or bool(dept_grants),
        'allow_company': unrestricted or bool(comp_grants),
        'users_limit_by_department': not users_unrestricted,
        'allowed_user_department_ids': [] if users_unrestricted else allowed_user_dept_ids,
        'depts_limit_by_department': not depts_unrestricted,
        'allowed_dept_scope_ids': [] if depts_unrestricted else allowed_dept_scope_ids,
        'limit_by_department': (not unrestricted) and not (users_unrestricted and depts_unrestricted),
        'allowed_department_ids': [] if unrestricted else union_dept_ids,
        'grant_ids': active_grants.ids,
    }


def _empty_authority(company):
    return {
        'company_id': company.id if company else False,
        'is_admin': False,
        'is_announcement_admin': False,
        'is_original_admin': False,
        'is_live_admin': False,
        'is_delegated_admin': False,
        'publish_unrestricted': False,
        'has_grant': False,
        'can_publish': False,
        'can_manage_all': False,
        'can_manage_grants': False,
        'can_view_audit': False,
        'can_takeover': False,
        'allow_users': False,
        'allow_departments': False,
        'allow_company': False,
        'users_limit_by_department': True,
        'allowed_user_department_ids': [],
        'depts_limit_by_department': True,
        'allowed_dept_scope_ids': [],
        'limit_by_department': True,
        'allowed_department_ids': [],
        'grant_ids': [],
    }


class TpAnnouncementGrant(models.Model):
    """Bảng cấp và thu hồi quyền phát thông báo nội bộ theo phạm vi & thời hạn."""

    _name = 'tp.announcement.grant'
    _table = 'tp_quyen_phat_thong_bao'
    _description = 'Quyền phát thông báo nội bộ'
    _order = 'id desc'

    name = fields.Char(string='Mã cấp quyền', required=True, copy=False, default='Cấp quyền')
    company_id = fields.Many2one(
        'res.company', string='Công ty áp dụng', required=True,
        default=lambda self: self.env.company, index=True,
    )
    user_id = fields.Many2one('res.users', string='Người được cấp', required=True, index=True)
    employee_id = fields.Many2one(
        'hr.employee', string='Nhân viên',
        compute='_compute_employee_id', store=True,
    )
    allow_users = fields.Boolean(string='Phạm vi Cá nhân', default=False)
    allow_departments = fields.Boolean(string='Phạm vi Phòng ban', default=False)
    allow_company = fields.Boolean(string='Phạm vi Toàn công ty', default=False)
    limit_by_department = fields.Boolean(string='Giới hạn theo phòng ban được chọn', default=True)
    department_ids = fields.Many2many(
        'hr.department', 'tp_lk_quyen_phat_thong_bao_phong_ban', 'grant_id', 'department_id',
        string='Phòng ban được phép gửi',
    )
    date_start = fields.Datetime(string='Hiệu lực từ', required=True, default=fields.Datetime.now)
    date_end = fields.Datetime(string='Hết hạn lúc')
    grant_reason = fields.Text(string='Ghi chú / Lý do cấp quyền', required=True)
    granted_by_id = fields.Many2one(
        'res.users', string='Người cấp', required=True,
        default=lambda self: self.env.user, readonly=True,
    )
    granted_at = fields.Datetime(
        string='Thời điểm cấp', required=True,
        default=fields.Datetime.now, readonly=True,
    )
    revoked = fields.Boolean(string='Đã thu hồi', default=False, index=True)
    revoked_by_id = fields.Many2one('res.users', string='Người thu hồi', readonly=True)
    revoked_at = fields.Datetime(string='Thời điểm thu hồi', readonly=True)
    revoke_reason = fields.Text(string='Lý do thu hồi')
    state = fields.Selection([
        ('scheduled', 'Chưa đến hiệu lực'),
        ('active', 'Còn hiệu lực'),
        ('expired', 'Hết hạn'),
        ('revoked', 'Đã thu hồi'),
    ], string='Trạng thái', compute='_compute_state')

    @api.depends('user_id', 'company_id')
    def _compute_employee_id(self):
        for rec in self:
            rec.employee_id = employee_for_user_in_company(self.env, rec.user_id, rec.company_id)

    @api.depends('revoked', 'date_start', 'date_end')
    def _compute_state(self):
        now = fields.Datetime.now()
        for rec in self:
            if rec.revoked:
                rec.state = 'revoked'
            elif rec.date_start and rec.date_start > now:
                rec.state = 'scheduled'
            elif rec.date_end and rec.date_end <= now:
                rec.state = 'expired'
            else:
                rec.state = 'active'

    @api.constrains(
        'allow_users', 'allow_departments', 'allow_company', 'limit_by_department',
        'department_ids', 'date_start', 'date_end', 'company_id', 'user_id', 'grant_reason',
    )
    def _check_grant_constraints(self):
        for rec in self:
            if not (rec.allow_users or rec.allow_departments or rec.allow_company):
                raise ValidationError(_('Phải chọn ít nhất một phạm vi phát thông báo (Cá nhân, Phòng ban hoặc Toàn công ty).'))
            if not (rec.grant_reason or '').strip():
                raise ValidationError(_('Vui lòng nhập lý do hoặc ghi chú khi cấp quyền phát thông báo.'))
            if rec.date_end and rec.date_start and rec.date_end <= rec.date_start:
                raise ValidationError(_('Thời điểm hết hạn phải sau thời điểm bắt đầu hiệu lực.'))
            ok_acct, _code, reason = check_eligible_internal_account(self.env, rec.user_id, rec.company_id)
            if not ok_acct:
                raise ValidationError(_('Tài khoản được cấp quyền không hợp lệ: %s.', reason))
            wrong_dept = rec.department_ids.filtered(lambda d: d.company_id != rec.company_id)
            if wrong_dept:
                raise ValidationError(_('Phòng ban được phép gửi phải thuộc đúng công ty áp dụng.'))
            if rec.limit_by_department and (rec.allow_departments or rec.allow_users) and not rec.department_ids:
                raise ValidationError(_('Khi giới hạn theo phòng ban, vui lòng chọn ít nhất một phòng ban được phép gửi.'))

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal_env(self.env):
            raise AccessError(_('Vui lòng thao tác cấp quyền phát thông báo qua quy trình quản trị hợp lệ.'))
        for vals in vals_list:
            if not vals.get('name') or vals.get('name') == 'Cấp quyền':
                vals['name'] = self.env['ir.sequence'].sudo().next_by_code('tp.announcement.grant') or 'CAP-TB-0001'
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal_env(self.env):
            raise AccessError(_('Không thể sửa trực tiếp bản ghi quyền phát thông báo; hãy dùng thao tác quản trị hợp lệ.'))
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Không được phép xóa lịch sử cấp quyền phát thông báo. Hãy dùng chức năng Thu hồi kèm lý do.'))

    @api.model
    def _assert_admin_actor(self, target_user=None, lock=True):
        """Grant ledger is managed ONLY by the live Original/System Admin (ANN-ADMIN-003).

        Delegated admins are refused here even when calling the RPC directly.
        """
        actor = self.env.user
        company = self.env.company
        if not is_announcement_admin(actor, company=company, lock=lock):
            raise AccessError(_('Chỉ Admin hệ thống (Admin gốc) mới được quản lý Quyền phát thông báo.'))
        if target_user and lock:
            self.env.cr.execute('SELECT id FROM res_users WHERE id = %s FOR UPDATE', [target_user.id])
        return actor, company

    @api.model
    def _grant_scope_text(self, rec):
        parts = []
        if rec.allow_users:
            parts.append('Cá nhân')
        if rec.allow_departments:
            parts.append('Phòng ban')
        if rec.allow_company:
            parts.append('Toàn công ty')
        scope = ', '.join(parts) or '—'
        if rec.limit_by_department and (rec.allow_users or rec.allow_departments):
            depts = ', '.join(rec.department_ids.sorted('name').mapped('name')) or '—'
            scope += f' · giới hạn phòng: {depts}'
        return scope

    @api.model
    def _grant_snapshot(self, rec):
        return {
            'Phạm vi': self._grant_scope_text(rec),
            'Hiệu lực từ': fmt_dt(self.env, rec.date_start) if rec.date_start else '—',
            'Hết hạn': fmt_dt(self.env, rec.date_end) if rec.date_end else 'Không thời hạn',
        }

    @api.model
    def _grant_log(self, rec, action_type, reason='', summary='', detail=''):
        self.env['tp.announcement.history']._tp_log(
            action_type,
            company=rec.company_id,
            grant=rec,
            subject_user=rec.user_id,
            object_label=f'{rec.name} · {rec.user_id.name}',
            reason=reason,
            summary=summary,
            detail=detail,
        )

    @api.model
    def _parse_dt_input(self, raw_val):
        return parse_local_dt_to_utc(self.env, raw_val, 'Thời gian hiệu lực')

    @api.model
    def _notify_user_permission_changed(self, user, grant_id, action_kind):
        if not user:
            return
        user_id = user.id

        def _send():
            with self.pool.cursor() as cr:
                benv = api.Environment(cr, SUPERUSER_ID, {})
                target_u = benv['res.users'].browse(user_id).exists()
                if target_u:
                    benv['bus.bus']._sendone(target_u, 'tp_digital_office/announcement_updated', {
                        'type': f'grant_{action_kind}',
                        'grant_id': grant_id,
                    })

        self.env.cr.postcommit.add(_send)

    @api.model
    def _serialize_grant(self, rec):
        emp = employee_for_user_in_company(self.env, rec.user_id, rec.company_id)
        scopes = []
        if rec.allow_users:
            scopes.append({'key': 'users', 'label': 'Cá nhân'})
        if rec.allow_departments:
            scopes.append({'key': 'departments', 'label': 'Phòng ban'})
        if rec.allow_company:
            scopes.append({'key': 'company', 'label': 'Toàn công ty'})
        status_map = {
            'active': 'Còn hiệu lực',
            'scheduled': 'Chưa đến hiệu lực',
            'expired': 'Hết hạn',
            'revoked': 'Đã thu hồi',
        }
        return {
            'id': rec.id,
            'code': rec.name,
            'user_id': rec.user_id.id,
            'user_name': rec.user_id.name,
            'user_login': rec.user_id.login,
            'employee_code': getattr(emp, 'tp_employee_code', False) or '',
            'user_department_name': emp.department_id.name if emp and emp.department_id else '',
            'company_id': rec.company_id.id,
            'company_name': rec.company_id.name,
            'allow_users': bool(rec.allow_users),
            'allow_departments': bool(rec.allow_departments),
            'allow_company': bool(rec.allow_company),
            'limit_by_department': bool(rec.limit_by_department),
            'scopes': scopes,
            'scope_label': ', '.join(s['label'] for s in scopes),
            'department_ids': rec.department_ids.ids,
            'departments': [{'id': d.id, 'name': d.name} for d in rec.department_ids.sorted('name')],
            'department_summary': (
                'Toàn công ty' if rec.allow_company and not (rec.allow_users or rec.allow_departments)
                else (
                    ', '.join(rec.department_ids.sorted('name').mapped('name'))
                    if rec.limit_by_department and rec.department_ids
                    else ('Không giới hạn phòng ban' if not rec.limit_by_department else 'Chưa chọn phòng ban')
                )
            ),
            'date_start': fmt_dt(self.env, rec.date_start),
            'date_start_iso': fmt_dt_iso(self.env, rec.date_start),
            'date_end': fmt_dt(self.env, rec.date_end) if rec.date_end else 'Không thời hạn',
            'date_end_iso': fmt_dt_iso(self.env, rec.date_end),
            'grant_reason': rec.grant_reason or '',
            'granted_by_id': rec.granted_by_id.id,
            'granted_by_name': rec.granted_by_id.name,
            'granted_at': fmt_dt(self.env, rec.granted_at),
            'revoked': bool(rec.revoked),
            'revoked_by_name': rec.revoked_by_id.name if rec.revoked_by_id else '',
            'revoked_at': fmt_dt(self.env, rec.revoked_at) if rec.revoked_at else '',
            'revoke_reason': rec.revoke_reason or '',
            'state': rec.state,
            'state_label': status_map.get(rec.state, rec.state),
        }

    @api.model
    def tp_announcement_grant_list_data(self, filters=None):
        """System-admin-only list, filter & pagination for grant ledger."""
        _actor, company = self._assert_admin_actor(lock=True)
        filters = filters or {}
        search_q = fold_text((filters.get('search') or '').strip())
        status_filter = (filters.get('status') or 'all').strip()
        scope_filter = (filters.get('scope') or 'all').strip()
        dept_filter = int(filters.get('department_id') or 0)
        page = max(1, int(filters.get('page') or 1))
        page_size = min(100, max(5, int(filters.get('page_size') or 20)))

        Grant = self.env['tp.announcement.grant'].sudo()
        all_rows = Grant.search([('company_id', '=', company.id)], order='id desc')

        counts = {'all': 0, 'active': 0, 'scheduled': 0, 'expired': 0, 'revoked': 0}
        matched = []
        for rec in all_rows:
            st = rec.state
            counts['all'] += 1
            counts[st] = counts.get(st, 0) + 1

            if status_filter != 'all' and st != status_filter:
                continue
            if (scope_filter == 'users' and not rec.allow_users) or (scope_filter == 'departments' and not rec.allow_departments):
                continue
            if scope_filter == 'company' and not rec.allow_company:
                continue
            if dept_filter:
                emp = employee_for_user_in_company(self.env, rec.user_id, company)
                if dept_filter not in rec.department_ids.ids and (not emp or emp.department_id.id != dept_filter):
                    continue

            row = self._serialize_grant(rec)
            if search_q:
                hay = fold_text(' '.join([
                    row['user_name'], row['user_login'], row['employee_code'],
                    row['department_summary'], row['grant_reason'], row['granted_by_name'],
                ]))
                if search_q not in hay:
                    continue
            matched.append(row)

        total = len(matched)
        start_idx = (page - 1) * page_size
        page_items = matched[start_idx:start_idx + page_size]

        eligible_users = eligible_internal_users_in_company(self.env, company)
        user_options = []
        for u in eligible_users:
            emp = employee_for_user_in_company(self.env, u, company)
            user_options.append({
                'id': u.id,
                'name': u.name,
                'login': u.login,
                'employee_code': getattr(emp, 'tp_employee_code', False) or '',
                'department_id': emp.department_id.id if emp and emp.department_id else False,
                'department_name': emp.department_id.name if emp and emp.department_id else '',
            })

        depts = self.env['hr.department'].sudo().search([
            ('company_id', '=', company.id), ('active', '=', True),
        ], order='name asc')

        return {
            'items': page_items,
            'total': total,
            'page': page,
            'page_size': page_size,
            'counts': counts,
            'company': {'id': company.id, 'name': company.name},
            'user_options': user_options,
            'department_options': [{'id': d.id, 'name': d.name} for d in depts],
        }

    @api.model
    def tp_save_announcement_grant(self, payload):
        """Create or update an active/scheduled announcement grant (Admin only)."""
        payload = payload or {}
        # Authorise before validating anything, so a non-admin learns nothing from the payload checks.
        self._assert_admin_actor(lock=False)
        grant_id = int(payload.get('id') or 0)
        Grant = self.env['tp.announcement.grant'].sudo()

        target_uid = int(payload.get('user_id') or 0)
        target_user = self.env['res.users'].sudo().browse(target_uid).exists()
        if not target_user:
            raise ValidationError(_('Vui lòng chọn người được cấp quyền hợp lệ.'))

        actor, company = self._assert_admin_actor(target_user=target_user, lock=True)

        allow_users = bool(payload.get('allow_users'))
        allow_departments = bool(payload.get('allow_departments'))
        allow_company = bool(payload.get('allow_company'))
        limit_by_department = bool(payload.get('limit_by_department', True))
        if allow_company and not (allow_users or allow_departments):
            limit_by_department = False

        dept_ids = [int(d) for d in (payload.get('department_ids') or []) if int(d)]
        date_start = self._parse_dt_input(payload.get('date_start')) or fields.Datetime.now()
        date_end = self._parse_dt_input(payload.get('date_end'))
        reason = (payload.get('grant_reason') or '').strip()

        vals = {
            'company_id': company.id,
            'user_id': target_user.id,
            'allow_users': allow_users,
            'allow_departments': allow_departments,
            'allow_company': allow_company,
            'limit_by_department': limit_by_department,
            'department_ids': [Command.set(dept_ids)],
            'date_start': date_start,
            'date_end': date_end,
            'grant_reason': reason,
        }

        if grant_id:
            rec = Grant.browse(grant_id).exists()
            if not rec or rec.company_id != company:
                raise UserError(_('Không tìm thấy bản ghi cấp quyền.'))
            self.env.cr.execute('SELECT id FROM tp_quyen_phat_thong_bao WHERE id = %s FOR UPDATE', [rec.id])
            rec.invalidate_recordset()
            if rec.revoked:
                raise UserError(_('Không thể chỉnh sửa bản cấp quyền đã bị thu hồi; hãy tạo cấp quyền mới.'))
            if rec.user_id != target_user:
                raise ValidationError(_('Không đổi người được cấp trên bản cấp quyền đã có; hãy thu hồi và cấp mới.'))
            change_reason = (payload.get('change_reason') or '').strip()
            if not change_reason:
                raise ValidationError(_('Vui lòng nhập lý do thay đổi quyền phát thông báo.'))
            before = self._grant_snapshot(rec)
            old_end = rec.date_end
            vals.pop('grant_reason', None)  # the original grant note is kept; the change reason goes to the log
            internal_ctx(rec).write(vals)
            after = self._grant_snapshot(rec)
            changes = [f'{k}: {before[k]} → {after[k]}' for k in before if before[k] != after[k]]
            if not changes:
                return {'ok': True, 'unchanged': True, 'grant': self._serialize_grant(rec)}
            only_end = all(k == 'Hết hạn' for k in before if before[k] != after[k])
            extended = only_end and (not rec.date_end or (old_end and rec.date_end > old_end))
            self._grant_log(
                rec, 'grant_extend' if extended else 'grant_update', reason=change_reason,
                summary='Gia hạn quyền phát thông báo' if extended else 'Sửa phạm vi/hiệu lực quyền phát thông báo',
                detail='\n'.join(changes),
            )
            self._notify_user_permission_changed(target_user, rec.id, 'updated')
            return {'ok': True, 'grant': self._serialize_grant(rec)}

        if not reason:
            raise ValidationError(_('Vui lòng nhập lý do hoặc ghi chú khi cấp quyền phát thông báo.'))
        vals.update({
            'granted_by_id': actor.id,
            'granted_at': fields.Datetime.now(),
        })
        rec = internal_ctx(Grant).create(vals)
        snap = self._grant_snapshot(rec)
        self._grant_log(
            rec, 'grant_create', reason=reason, summary='Cấp quyền phát thông báo',
            detail='\n'.join(f'{k}: {v}' for k, v in snap.items()),
        )
        self._notify_user_permission_changed(target_user, rec.id, 'granted')
        return {'ok': True, 'grant': self._serialize_grant(rec)}

    @api.model
    def tp_extend_announcement_grant(self, grant_id, date_end=False, reason=''):
        """Extend (or make open-ended) a non-revoked grant with a mandatory reason."""
        _actor, company = self._assert_admin_actor(lock=True)
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError(_('Vui lòng nhập lý do gia hạn quyền phát thông báo.'))
        rec = self.env['tp.announcement.grant'].sudo().browse(int(grant_id or 0)).exists()
        if not rec or rec.company_id != company:
            raise UserError(_('Không tìm thấy bản ghi cấp quyền cần gia hạn.'))
        self.env.cr.execute('SELECT id FROM tp_quyen_phat_thong_bao WHERE id = %s FOR UPDATE', [rec.id])
        rec.invalidate_recordset()
        if rec.revoked:
            raise UserError(_('Quyền đã bị thu hồi; hãy cấp quyền mới thay vì gia hạn.'))
        new_end = self._parse_dt_input(date_end)
        now = fields.Datetime.now()
        if new_end and new_end <= now:
            raise ValidationError(_('Thời điểm hết hạn mới phải sau thời điểm hiện tại.'))
        if new_end and rec.date_end and new_end <= rec.date_end:
            raise ValidationError(_('Gia hạn phải lùi thời điểm hết hạn về sau hạn hiện tại.'))
        if not new_end and not rec.date_end:
            raise ValidationError(_('Quyền này đang không thời hạn, không cần gia hạn.'))
        before = self._grant_snapshot(rec)['Hết hạn']
        internal_ctx(rec).write({'date_end': new_end})
        after = self._grant_snapshot(rec)['Hết hạn']
        self._grant_log(
            rec, 'grant_extend', reason=clean_reason, summary='Gia hạn quyền phát thông báo',
            detail=f'Hết hạn: {before} → {after}',
        )
        self._notify_user_permission_changed(rec.user_id, rec.id, 'updated')
        return {'ok': True, 'grant': self._serialize_grant(rec)}

    @api.model
    def tp_announcement_grant_history(self, grant_id):
        """Read-only change history of one grant (system admin only)."""
        _actor, company = self._assert_admin_actor(lock=False)
        rec = self.env['tp.announcement.grant'].sudo().browse(int(grant_id or 0)).exists()
        if not rec or rec.company_id != company:
            raise UserError(_('Không tìm thấy bản ghi cấp quyền.'))
        rows = self.env['tp.announcement.history'].sudo().search([('grant_id', '=', rec.id)], order='id desc')
        return {
            'grant': self._serialize_grant(rec),
            'items': [self.env['tp.announcement.history']._tp_serialize_log(h) for h in rows],
        }

    @api.model
    def tp_my_announcement_grants(self):
        """Caller's OWN publish scope (any internal user): grants that are active or scheduled."""
        user = self.env.user
        company = self.env.company
        rows = self.env['tp.announcement.grant'].sudo().search([
            ('user_id', '=', user.id), ('company_id', '=', company.id), ('revoked', '=', False),
        ], order='id desc')
        items = [self._serialize_grant(r) for r in rows if r.state in ('active', 'scheduled')]
        for it in items:
            # Holders see their own scope, not the admin's internal note.
            it.pop('grant_reason', None)
        return {'items': items}

    @api.model
    def tp_revoke_announcement_grant(self, grant_id, reason=''):
        """Immediately revoke a grant with mandatory reason while preserving history."""
        actor, company = self._assert_admin_actor(lock=True)
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError(_('Vui lòng nhập lý do thu hồi quyền phát thông báo.'))

        Grant = self.env['tp.announcement.grant'].sudo()
        rec = Grant.browse(int(grant_id or 0)).exists()
        if not rec or rec.company_id != company:
            raise UserError(_('Không tìm thấy bản ghi cấp quyền cần thu hồi.'))

        self.env.cr.execute('SELECT id FROM tp_quyen_phat_thong_bao WHERE id = %s FOR UPDATE', [rec.id])
        self._assert_admin_actor(target_user=rec.user_id, lock=True)
        if rec.revoked:
            raise UserError(_('Quyền phát thông báo này đã được thu hồi trước đó.'))

        internal_ctx(rec).write({
            'revoked': True,
            'revoked_by_id': actor.id,
            'revoked_at': fields.Datetime.now(),
            'revoke_reason': clean_reason,
        })
        self._grant_log(
            rec, 'grant_revoke', reason=clean_reason, summary='Thu hồi quyền phát thông báo',
            detail=f'Phạm vi bị thu hồi: {self._grant_scope_text(rec)}',
        )
        self._notify_user_permission_changed(rec.user_id, rec.id, 'revoked')
        return {'ok': True, 'grant': self._serialize_grant(rec)}
