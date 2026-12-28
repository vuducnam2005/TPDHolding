# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Thông báo hệ thống / nội bộ (tp.announcement) với snapshot người nhận, phiên bản, thu hồi và realtime bus."""
import datetime
import hashlib
import html as html_lib
import json
import re
import uuid
from collections import defaultdict

from psycopg2 import IntegrityError

from odoo import SUPERUSER_ID, Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import OrderedSet

from .announcement_files import (
    ERROR_MESSAGES,
    MAX_FILES,
    MAX_TOTAL_BYTES,
    attachment_content_present,
    inspect_upload,
    public_limits,
    sanitize_filename,
    serialize_attachment,
)
from .announcement_grant import (
    check_eligible_internal_account,
    effective_publish_authority,
    eligible_internal_users_in_company,
    employee_for_user_in_company,
    fmt_dt,
    fmt_dt_iso,
    internal_ctx,
    is_announcement_admin,
    is_internal_env,
    parse_local_dt_to_utc,
    sanitize_announcement_content,
)
from odoo.addons.tp_request.models.request_common import (
    fold_text,
)

STAGED_UPLOAD_RETENTION_DAYS = 3


def _dept_display_label(dept):
    if not dept:
        return ''
    if hasattr(dept, 'tp_qualified_name'):
        return dept.tp_qualified_name() or dept.name or ''
    return dept.name or ''

CATEGORY_OPTIONS = [
    ('general', 'Thông báo chung'),
    ('policy', 'Quy định / Chính sách'),
    ('schedule', 'Lịch họp / Công tác'),
    ('system', 'Thông báo hệ thống'),
]
CATEGORY_LABELS = dict(CATEGORY_OPTIONS)

PRIORITY_OPTIONS = [
    ('normal', 'Thông thường'),
    ('important', 'Quan trọng'),
]
PRIORITY_LABELS = dict(PRIORITY_OPTIONS)

SCOPE_OPTIONS = [
    ('users', 'Cá nhân'),
    ('departments', 'Phòng ban'),
    ('company', 'Toàn công ty'),
]
SCOPE_LABELS = dict(SCOPE_OPTIONS)

STATE_OPTIONS = [
    ('draft', 'Nháp'),
    ('published', 'Đã phát hành'),
    ('superseded', 'Đã cập nhật phiên bản'),
    ('revoked', 'Đã thu hồi'),
]
STATE_LABELS = dict(STATE_OPTIONS)

HISTORY_ACTION_OPTIONS = [
    ('publish', 'Phát hành'),
    ('revise', 'Cập nhật phiên bản'),
    ('revoke', 'Thu hồi'),
    ('admin_intervene', 'Admin can thiệp'),
    ('takeover', 'Tiếp quản bản nháp'),
    ('grant_create', 'Cấp quyền phát'),
    ('grant_update', 'Sửa quyền phát'),
    ('grant_extend', 'Gia hạn quyền phát'),
    ('grant_revoke', 'Thu hồi quyền phát'),
    ('migration', 'Chốt dữ liệu nâng cấp'),
]
HISTORY_ACTION_LABELS = dict(HISTORY_ACTION_OPTIONS)

_PROTECTED_CLIENT_WRITE_FIELDS = frozenset({
    'state', 'version', 'required_ack_version', 'published_at', 'published_by_id',
    'last_revised_at', 'last_revised_by_id', 'revoked_at', 'revoked_by_id',
    'revoke_reason', 'revocation_admin_reason', 'issuer_user_id', 'issuing_department_id',
    'recipient_ids', 'version_ids', 'history_ids', 'publish_token',
    'scope_summary_snapshot', 'excluded_snapshot_json', 'attachment_ids', 'draft_token',
})


class IrAttachment(models.Model):
    _inherit = 'ir.attachment'

    tp_upload_key = fields.Char(
        string='Khóa tải lên Thông báo', copy=False, index='btree_not_null',
        help='Mã do trình duyệt tạo cho mỗi lần chọn tệp; dùng để thử lại mà không tạo tệp trùng.',
    )
    tp_ann_stage_id = fields.Many2one(
        'tp.announcement', string='Đang chuẩn bị cho thông báo', copy=False,
        index='btree_not_null', ondelete='set null',
        help='Tệp tải lên cho phiên bản mới của đúng thông báo này, chưa được áp dụng.',
    )

    @api.autovacuum
    def _gc_tp_announcement_staged_uploads(self):
        """Remove staged version uploads abandoned for longer than the retention window.

        Only rows created by the announcement staging flow (res_id unset + tp_ann_stage_id set) are
        considered; Odoo's filestore GC removes the bytes later and keeps files still referenced.
        """
        limit_dt = fields.Datetime.now() - datetime.timedelta(days=STAGED_UPLOAD_RETENTION_DAYS)
        stale = self.sudo().search([
            ('res_model', '=', 'tp.announcement.version'),
            ('res_id', '=', False),
            ('tp_ann_stage_id', '!=', False),
            ('create_date', '<', limit_dt),
        ], limit=500)
        if stale:
            stale.unlink()

    def _inaccessible_comodel_records(self, model_and_ids, operation):
        blocked = set(super()._inaccessible_comodel_records(model_and_ids, operation))
        for res_model, res_id in blocked:
            yield res_model, res_id
        if self.env.su:
            return
        user = self.env.user
        for res_model in ('tp.announcement', 'tp.announcement.version'):
            res_ids = OrderedSet(filter(None, model_and_ids.get(res_model) or ()))
            if not res_ids:
                continue
            for res_id in res_ids:
                if (res_model, res_id) in blocked:
                    continue
                if res_model == 'tp.announcement':
                    rec = self.env['tp.announcement'].sudo().browse(res_id).exists()
                    if not rec:
                        yield res_model, res_id
                        continue
                    allowed = rec._tp_can_manage(lock=False) if operation != 'read' else rec._tp_can_download_attachment(user)
                    if operation != 'read' and rec.state != 'draft':
                        allowed = False
                    if not allowed:
                        yield res_model, res_id
                else:
                    ver = self.env['tp.announcement.version'].sudo().browse(res_id).exists()
                    if not ver or not ver.announcement_id:
                        yield res_model, res_id
                        continue
                    allowed = (operation == 'read') and ver.announcement_id._tp_can_download_attachment(user)
                    if not allowed:
                        yield res_model, res_id


class TpAnnouncement(models.Model):
    """Thông báo nội bộ có phạm vi kiểm quyền chặt, snapshot người nhận, phiên bản và thu hồi."""

    _name = 'tp.announcement'
    _table = 'tp_thong_bao'
    _description = 'Thông báo nội bộ'
    _order = 'published_at desc, id desc'

    name = fields.Char(string='Tiêu đề', required=True)
    code = fields.Char(string='Mã thông báo', copy=False, readonly=True, index=True)
    company_id = fields.Many2one(
        'res.company', string='Công ty', required=True,
        default=lambda self: self.env.company, index=True,
    )
    category = fields.Selection(CATEGORY_OPTIONS, string='Nhóm thông báo', default='general', required=True)
    priority = fields.Selection(PRIORITY_OPTIONS, string='Mức độ', default='normal', required=True)
    issuer_user_id = fields.Many2one(
        'res.users', string='Người phát', required=True,
        default=lambda self: self.env.user, readonly=True, index=True,
    )
    issuing_department_id = fields.Many2one(
        'hr.department', string='Đơn vị phát', readonly=True,
    )
    audience_scope = fields.Selection(SCOPE_OPTIONS, string='Phạm vi nhận', default='users', required=True)
    target_user_ids = fields.Many2many(
        'res.users', 'tp_lk_thong_bao_nguoi_dung_nhan', 'announcement_id', 'user_id',
        string='Người nhận cụ thể',
    )
    target_department_ids = fields.Many2many(
        'hr.department', 'tp_lk_thong_bao_phong_ban_nhan', 'announcement_id', 'department_id',
        string='Phòng ban nhận',
    )
    include_child_depts = fields.Boolean(string='Bao gồm phòng ban trực thuộc', default=False)
    body = fields.Text(string='Nội dung thông báo', required=True)
    body_html = fields.Text(string='Nội dung hiển thị đã làm sạch')
    require_ack = fields.Boolean(string='Yêu cầu xác nhận đã đọc', default=False)
    ack_deadline = fields.Datetime(string='Hạn xác nhận')
    effective_date = fields.Date(string='Ngày hiệu lực', default=fields.Date.context_today)
    attachment_ids = fields.Many2many(
        'ir.attachment', 'tp_lk_thong_bao_tep', 'announcement_id', 'attachment_id',
        string='Tài liệu đính kèm',
    )
    state = fields.Selection(STATE_OPTIONS, string='Trạng thái', default='draft', required=True, index=True)
    version = fields.Integer(string='Phiên bản', default=1, required=True)
    required_ack_version = fields.Integer(string='Phiên bản bắt buộc xác nhận', default=0)
    publish_token = fields.Char(string='Mã chống phát trùng', copy=False)
    draft_token = fields.Char(string='Mã chống tạo nháp trùng', copy=False, index='btree_not_null')
    published_at = fields.Datetime(string='Thời điểm phát hành', index=True)
    published_by_id = fields.Many2one('res.users', string='Người nhấn phát hành')
    last_revised_at = fields.Datetime(string='Cập nhật gần nhất')
    last_revised_by_id = fields.Many2one('res.users', string='Người cập nhật')
    revoked_at = fields.Datetime(string='Thời điểm thu hồi')
    revoked_by_id = fields.Many2one('res.users', string='Người thu hồi')
    revoke_reason = fields.Text(string='Lý do thu hồi')
    revocation_admin_reason = fields.Text(string='Ghi chú xử lý admin')
    scope_summary_snapshot = fields.Char(string='Tóm tắt phạm vi khi phát')
    excluded_snapshot_json = fields.Text(string='Danh sách nhân sự không thể nhận (snapshot)')
    recipient_ids = fields.One2many('tp.announcement.recipient', 'announcement_id', string='Danh sách người nhận')
    version_ids = fields.One2many('tp.announcement.version', 'announcement_id', string='Lịch sử phiên bản')
    history_ids = fields.One2many('tp.announcement.history', 'announcement_id', string='Nhật ký thao tác')
    ack_ids = fields.One2many('tp.announcement.ack', 'announcement_id', string='Lịch sử xác nhận đã đọc')

    _code_company_uniq = models.Constraint(
        'UNIQUE(code, company_id)',
        'Mã thông báo phải là duy nhất trong công ty.',
    )
    _publish_token_uniq = models.Constraint(
        'UNIQUE(publish_token)',
        'Thao tác phát hành đã được ghi nhận trước đó.',
    )
    _draft_token_uniq = models.Constraint(
        'UNIQUE(draft_token)',
        'Bản nháp này đã được tạo trước đó.',
    )

    @api.constrains('require_ack', 'ack_deadline', 'company_id', 'target_department_ids')
    def _check_announcement_integrity(self):
        for rec in self:
            wrong_depts = rec.target_department_ids.filtered(lambda d: d.company_id != rec.company_id)
            if wrong_depts:
                raise ValidationError(_('Phòng ban nhận phải thuộc cùng công ty với thông báo.'))

    # ------------------------------------------------------------------
    # Low-level ORM guards
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        trusted = is_internal_env(self.env)
        now = fields.Datetime.now()
        created_vals = []

        for vals in vals_list:
            v = dict(vals)
            company = self.env['res.company'].sudo().browse(v.get('company_id') or self.env.company.id).exists() or self.env.company
            actor = self.env.user

            if not trusted:
                # Raw ORM create: allow ONLY live admin (e.g. automated fixtures in other addons).
                if not is_announcement_admin(actor, company=company, lock=True):
                    raise AccessError(_('Bạn không có quyền tạo thông báo nội bộ.'))
                # Server determines issuer identity; do not allow spoofing issuer_user_id unless superuser.
                if not self.env.su:
                    v['issuer_user_id'] = actor.id
                    emp = employee_for_user_in_company(self.env, actor, company)
                    v['issuing_department_id'] = emp.department_id.id if emp and emp.department_id else False

            issuer = self.env['res.users'].sudo().browse(v.get('issuer_user_id') or actor.id).exists() or actor
            if not v.get('issuing_department_id'):
                emp = employee_for_user_in_company(self.env, issuer, company)
                v['issuing_department_id'] = emp.department_id.id if emp and emp.department_id else False

            plain_body, safe_html = sanitize_announcement_content(v.get('body', ''), v.get('body_html', ''))
            v['body'] = plain_body or v.get('body', '')
            v['body_html'] = safe_html

            if not v.get('code'):
                v['code'] = self.env['ir.sequence'].sudo().next_by_code('tp.announcement') or 'TBNB-0001'

            want_published = v.get('state') == 'published' and not trusted
            if want_published:
                # Admin fixture creating published row directly -> publish atomically with snapshot
                v['state'] = 'published'
                v['published_at'] = v.get('published_at') or now
                v['published_by_id'] = v.get('published_by_id') or issuer.id
                v['version'] = max(1, int(v.get('version') or 1))
                v['required_ack_version'] = v['version'] if v.get('require_ack') else 0
            elif not trusted:
                v['state'] = 'draft'

            created_vals.append(v)

        records = super().create(created_vals)

        for rec, orig_vals in zip(records, created_vals):
            if not trusted and orig_vals.get('state') == 'published':
                rec.sudo()._tp_snapshot_for_direct_publish(actor=self.env.user)
        return records

    def _tp_snapshot_for_direct_publish(self, actor):
        """Ensure admin-created published ORM records still produce immutable snapshots & v1 history."""
        self.ensure_one()
        res_data = self._tp_resolve_recipients(
            self.company_id, self.audience_scope,
            self.target_user_ids, self.target_department_ids,
            bool(self.include_child_depts), self.issuer_user_id,
        )
        internal_ctx(self.sudo()).write({
            'scope_summary_snapshot': res_data['summary_text'],
            'excluded_snapshot_json': json.dumps(res_data['excluded'], ensure_ascii=False),
        })
        self._tp_write_recipient_rows(res_data['recipients'])
        self._tp_create_version_snapshot(
            version_num=self.version,
            actor=actor,
            reason='Phát hành khởi tạo',
            major_reack=bool(self.require_ack),
        )
        self._tp_add_history('publish', actor=actor, reason='Phát hành trực tiếp', summary=res_data['summary_text'])

    def write(self, vals):
        if is_internal_env(self.env):
            return super().write(vals)

        protected = set(vals.keys()) & _PROTECTED_CLIENT_WRITE_FIELDS
        if protected:
            raise AccessError(_('Không thể chỉnh sửa trực tiếp trạng thái, phiên bản hoặc người phát thông báo; hãy dùng thao tác hợp lệ.'))

        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Thông báo đã phát hành hoặc đã thu hồi không được sửa trực tiếp; hãy tạo phiên bản mới có lý do.'))
            if not rec._tp_can_manage(lock=True):
                raise AccessError(_('Bạn không còn quyền chỉnh sửa bản nháp thông báo này.'))

        v = dict(vals)
        if 'body' in v or 'body_html' in v:
            plain, safe_html = sanitize_announcement_content(v.get('body', ''), v.get('body_html', ''))
            v['body'] = plain
            v['body_html'] = safe_html
        return super().write(v)

    def unlink(self):
        for rec in self:
            if rec.state != 'draft':
                raise UserError(_('Không thể xóa thông báo đã phát hành hoặc đã thu hồi. Hãy dùng chức năng Thu hồi kèm lý do.'))
            if not rec._tp_can_manage(lock=True):
                raise AccessError(_('Bạn không có quyền xóa bản nháp thông báo này.'))
        return super().unlink()

    # ------------------------------------------------------------------
    # Access helpers & authority checks
    # ------------------------------------------------------------------
    def _tp_user_authority(self, user=None, lock=False):
        u = user or self.env.user
        company = self.company_id if len(self) == 1 and self.company_id else self.env.company
        return effective_publish_authority(self.env, u, company=company, lock=lock)

    def _tp_assert_scope_authority(self, authority, company, scope, target_users, target_depts, include_child_depts):
        if not authority.get('can_publish'):
            raise AccessError(_('Bạn không có quyền phát thông báo (quyền chưa được cấp, đã hết hạn hoặc đã bị thu hồi).'))

        if scope == 'users':
            if not authority.get('allow_users'):
                raise AccessError(_('Bạn chưa được cấp quyền phát thông báo theo phạm vi Cá nhân.'))
            if authority.get('users_limit_by_department'):
                allowed = set(authority.get('allowed_user_department_ids') or [])
                for tu in target_users:
                    emp = employee_for_user_in_company(self.env, tu, company)
                    dept_id = emp.department_id.id if emp and emp.department_id else False
                    if not dept_id or dept_id not in allowed:
                        raise AccessError(_('Người nhận "%s" nằm ngoài phòng ban bạn được phép gửi thông báo.', tu.name))

        elif scope == 'departments':
            if not authority.get('allow_departments'):
                raise AccessError(_('Bạn chưa được cấp quyền phát thông báo theo phạm vi Phòng ban.'))
            if authority.get('depts_limit_by_department'):
                allowed = set(authority.get('allowed_dept_scope_ids') or [])
                outside = target_depts.filtered(lambda d: d.id not in allowed)
                if outside:
                    raise AccessError(_('Phòng ban "%s" nằm ngoài phạm vi phòng ban được cấp quyền.', ', '.join(outside.mapped('name'))))
                if include_child_depts and target_depts:
                    expanded = self.env['hr.department'].sudo().search([
                        ('id', 'child_of', target_depts.ids),
                        ('company_id', '=', company.id),
                        ('active', '=', True),
                    ])
                    outside_child = expanded.filtered(lambda d: d.id not in allowed)
                    if outside_child:
                        raise AccessError(_(
                            'Phòng ban trực thuộc "%s" vượt quá phạm vi phòng ban bạn được phép gửi.',
                            ', '.join(outside_child.mapped('name')),
                        ))

        elif scope == 'company':
            if not authority.get('allow_company'):
                raise AccessError(_('Bạn không có quyền phát thông báo Toàn công ty (quyền Cá nhân/Phòng ban không tự suy ra Toàn công ty).'))
        else:
            raise ValidationError(_('Phạm vi người nhận không hợp lệ.'))

    def _tp_can_manage(self, user=None, lock=False):
        """OWNER management (edit/upload/publish/delete draft, revise/revoke own published).

        No admin bypass since ANN-ADMIN-003: the system admin acts on other people's
        announcements only through takeover (drafts) or a logged intervention (published).
        """
        self.ensure_one()
        u = user or self.env.user
        ok_acct, _c, _r = check_eligible_internal_account(self.env, u, self.company_id)
        if not ok_acct:
            return False
        if self.issuer_user_id.id != u.id:
            return False
        auth = effective_publish_authority(self.env, u, company=self.company_id, lock=lock)
        if not auth['can_publish']:
            return False
        # Still check that user's live grant still covers this announcement's scope if published
        try:
            self._tp_assert_scope_authority(
                auth, self.company_id, self.audience_scope,
                self.target_user_ids, self.target_department_ids, bool(self.include_child_depts),
            )
            return True
        except (AccessError, ValidationError):
            return self.state == 'draft'

    def _tp_is_sysadmin(self, user=None, lock=False):
        self.ensure_one()
        u = user or self.env.user
        company = self.company_id or self.env.company
        return bool(is_announcement_admin(u, company=company, lock=lock))

    def _tp_can_intervene(self, user=None, lock=False):
        """System admin acting on SOMEONE ELSE's published announcement (new version / revoke)."""
        self.ensure_one()
        u = user or self.env.user
        return (
            self.state == 'published'
            and self.issuer_user_id.id != u.id
            and self._tp_is_sysadmin(u, lock=lock)
        )

    def _tp_can_revise_or_revoke(self, user=None, lock=False):
        self.ensure_one()
        u = user or self.env.user
        if self.state != 'published':
            return False
        if self.issuer_user_id.id == u.id:
            return self._tp_can_manage(user=u, lock=lock)
        return self._tp_can_intervene(user=u, lock=lock)

    def _tp_issuer_lost_authority(self, cache=None):
        """True when the issuer is locked/inactive/outside company or no longer holds publish rights."""
        self.ensure_one()
        issuer = self.issuer_user_id
        key = (issuer.id, self.company_id.id)
        if cache is not None and key in cache:
            return cache[key]
        ok_acct, _c, _r = check_eligible_internal_account(self.env, issuer, self.company_id)
        lost = (not ok_acct) or not effective_publish_authority(
            self.env, issuer, company=self.company_id, lock=False,
        )['can_publish']
        if cache is not None:
            cache[key] = lost
        return lost

    def _tp_needs_takeover(self, cache=None):
        self.ensure_one()
        return self.state in ('draft', 'published') and self._tp_issuer_lost_authority(cache=cache)

    def _tp_is_user_recipient(self, user=None):
        self.ensure_one()
        u = user or self.env.user
        ok_acct, _c, _r = check_eligible_internal_account(self.env, u, self.company_id)
        if not ok_acct:
            return False
        return bool(self.env['tp.announcement.recipient'].sudo().search_count([
            ('announcement_id', '=', self.id),
            ('user_id', '=', u.id),
        ]))

    def _tp_can_read(self, user=None):
        self.ensure_one()
        u = user or self.env.user
        ok_acct, _c, _r = check_eligible_internal_account(self.env, u, self.company_id)
        if not ok_acct:
            return False
        if is_announcement_admin(u, company=self.company_id, lock=False):
            return True
        if self.issuer_user_id.id == u.id:
            return True
        if self.state == 'draft':
            return False
        return self._tp_is_user_recipient(u)

    def _tp_can_download_attachment(self, user=None):
        self.ensure_one()
        u = user or self.env.user
        if not self._tp_can_read(u):
            return False
        if self.state == 'revoked':
            return is_announcement_admin(u, company=self.company_id, lock=False) or self.issuer_user_id.id == u.id
        return True

    def _tp_is_user_in_audience(self, user=None):
        """PERSONAL published read gate used by Home global search & AI read tools.

        Strictly the caller's own context (snapshotted recipient or issuer). Administration
        visibility of the system admin never leaks into personal search/AI answers.
        """
        self.ensure_one()
        u = user or self.env.user
        if self.state != 'published':
            return False
        ok_acct, _c, _r = check_eligible_internal_account(self.env, u, self.company_id)
        if not ok_acct:
            return False
        return self.issuer_user_id.id == u.id or self._tp_is_user_recipient(u)

    def _tp_is_tracking_allowed(self, user=None):
        self.ensure_one()
        u = user or self.env.user
        ok_acct, _c, _r = check_eligible_internal_account(self.env, u, self.company_id)
        if not ok_acct:
            return False
        return is_announcement_admin(u, company=self.company_id, lock=False) or self.issuer_user_id.id == u.id

    def _tp_attach_uploaded_file(self, attachment):
        """Attach an uploaded file ONLY when announcement is still draft."""
        self.ensure_one()
        if self.state != 'draft':
            raise AccessError(_('Không thể thêm tệp trực tiếp vào thông báo đã phát hành hoặc đã thu hồi. Hãy dùng Cập nhật phiên bản mới.'))
        if not self._tp_can_manage(lock=True):
            raise AccessError(_('Bạn không có quyền đính kèm tệp vào thông báo này.'))
        internal_ctx(self.sudo()).write({'attachment_ids': [Command.link(attachment.id)]})

    # ------------------------------------------------------------------
    # Attachments: one policy for upload, draft, revision and publish
    # ------------------------------------------------------------------
    def _tp_attachment_url(self, att):
        self.ensure_one()
        return f'/tp_digital_office/attachment/tp.announcement/{self.id}/{att.id}'

    def _tp_live_attachments(self):
        """Attachments currently part of this announcement (never removed/staged rows)."""
        self.ensure_one()
        return self.sudo().attachment_ids.filtered(
            lambda a: a.res_model == 'tp.announcement' and a.res_id == self.id,
        ).sorted('id')

    def _tp_serialize_attachments(self):
        self.ensure_one()
        return [serialize_attachment(a, self._tp_attachment_url(a)) for a in self._tp_live_attachments()]

    def _tp_check_attachment_capacity(self, current, new_size):
        """Raise when adding one file of ``new_size`` bytes would exceed count/total limits."""
        if len(current) + 1 > MAX_FILES:
            raise ValidationError(ERROR_MESSAGES['too_many'])
        if sum(current.mapped('file_size')) + int(new_size or 0) > MAX_TOTAL_BYTES:
            raise ValidationError(ERROR_MESSAGES['total_too_large'])

    def _tp_store_upload(self, filename, raw, upload_key='', stage=False):
        """Persist one uploaded file for a draft (``stage=False``) or a pending revision (``stage=True``).

        Called by the multipart controller after the request body was size-bounded. Locks the
        announcement row so concurrent uploads cannot exceed the file count/total limits.
        Returns ``(attachment, info)`` where ``info`` carries idempotency/duplicate hints.
        """
        self.ensure_one()
        user = self.env.user
        rec = self.sudo()
        self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec.id])
        rec.invalidate_recordset(['state', 'attachment_ids'])
        key = (upload_key or '').strip()[:64]
        Att = self.env['ir.attachment'].sudo()

        # Permission first: callers without rights learn nothing about the record state.
        if stage:
            if not rec._tp_can_revise_or_revoke(user=user, lock=True):
                raise AccessError(_('Bạn không còn quyền cập nhật tệp của thông báo này.'))
            if rec.state != 'published':
                raise UserError(_('Chỉ thông báo đang phát hành mới tải tệp cho phiên bản mới.'))
            pool_domain = [
                ('res_model', '=', 'tp.announcement.version'), ('res_id', '=', False),
                ('tp_ann_stage_id', '=', rec.id), ('create_uid', '=', user.id),
            ]
        else:
            if not rec._tp_can_manage(user=user, lock=True):
                raise AccessError(_('Bạn không còn quyền đính kèm tệp vào bản nháp này.'))
            if rec.state != 'draft':
                raise UserError(_('Không thể thêm tệp trực tiếp vào thông báo đã phát hành hoặc đã thu hồi. Hãy dùng Cập nhật phiên bản.'))
            pool_domain = [('res_model', '=', 'tp.announcement'), ('res_id', '=', rec.id)]

        if key:
            existing = Att.search(pool_domain + [('tp_upload_key', '=', key)], limit=1)
            if existing and (stage or existing.id in rec.attachment_ids.ids):
                return existing, {'already_uploaded': True, 'same_content_as': ''}

        safe_name = sanitize_filename(filename)
        verdict = inspect_upload(safe_name, raw)
        if not verdict['ok']:
            raise ValidationError(verdict['error'])
        current = Att.search(pool_domain) if stage else rec._tp_live_attachments()
        if stage:
            current |= rec._tp_live_attachments()
        self._tp_check_attachment_capacity(current, len(raw))

        att = Att.with_context(image_no_postprocess=True).create({
            'name': safe_name,
            'raw': raw,
            'mimetype': verdict['mimetype'],
            'res_model': 'tp.announcement.version' if stage else 'tp.announcement',
            'res_id': False if stage else rec.id,
            'tp_upload_key': key or False,
            'tp_ann_stage_id': rec.id if stage else False,
        })
        if stage:
            # Staged rows are private to the uploader (Odoo rule for unlinked attachments).
            self.env.cr.execute('UPDATE ir_attachment SET create_uid = %s WHERE id = %s', [user.id, att.id])
            att.invalidate_recordset(['create_uid'])
        else:
            internal_ctx(rec).write({'attachment_ids': [Command.link(att.id)]})
        twin = current.filtered(lambda a: a.checksum and a.checksum == att.checksum)[:1]
        return att, {'already_uploaded': False, 'same_content_as': twin.name if twin else ''}

    @api.model
    def tp_announcement_upload_status(self, ann_id, upload_keys, stage=False):
        """Report which client upload keys are already stored, so a retry after a lost response
        does not upload the same file twice. Read-only."""
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        user = self.env.user
        allowed = rec and (rec._tp_can_revise_or_revoke(user=user) if stage else rec._tp_can_manage(user=user))
        if not rec or rec.company_id not in user.company_ids or not allowed:
            raise AccessError(_('Bạn không có quyền xem trạng thái tệp của thông báo này.'))
        keys = [str(k)[:64] for k in (upload_keys or []) if k][:200]
        if not keys:
            return {'items': {}}
        if stage:
            domain = [('res_model', '=', 'tp.announcement.version'), ('res_id', '=', False),
                      ('tp_ann_stage_id', '=', rec.id), ('create_uid', '=', user.id)]
        else:
            domain = [('id', 'in', rec._tp_live_attachments().ids)]
        found = self.env['ir.attachment'].sudo().search(domain + [('tp_upload_key', 'in', keys)])
        items = {}
        for att in found:
            url = '' if stage else rec._tp_attachment_url(att)
            items[att.tp_upload_key] = serialize_attachment(att, url)
        return {'items': items}

    def _tp_verify_attachments_for_publish(self, expected_ids=None):
        """Fail loudly before publishing if files are missing, foreign, over limit or differ from the UI."""
        self.ensure_one()
        rec = self.sudo()
        linked = rec.attachment_ids
        foreign = linked.filtered(lambda a: not (a.res_model == 'tp.announcement' and a.res_id == rec.id))
        if foreign:
            raise ValidationError(_(
                'Tệp "%s" không thuộc bản nháp này. Vui lòng bỏ tệp và tải lại.',
                ', '.join(foreign.mapped('name')),
            ))
        missing = linked.filtered(lambda a: not attachment_content_present(a))
        if missing:
            raise ValidationError(_(
                'Không còn dữ liệu của tệp: %s. Vui lòng bỏ tệp này và tải lại trước khi phát.',
                ', '.join(missing.mapped('name')),
            ))
        if len(linked) > MAX_FILES:
            raise ValidationError(ERROR_MESSAGES['too_many'])
        if sum(linked.mapped('file_size')) > MAX_TOTAL_BYTES:
            raise ValidationError(ERROR_MESSAGES['total_too_large'])
        if expected_ids is not None:
            expected = {int(x) for x in expected_ids if int(x or 0)}
            actual = set(linked.ids)
            if expected != actual:
                Att = self.env['ir.attachment'].sudo()
                lost = Att.browse(sorted(expected - actual)).exists().mapped('name')
                extra = linked.filtered(lambda a: a.id not in expected).mapped('name')
                parts = []
                if expected - actual:
                    parts.append(_('máy chủ không có %(n)s tệp bạn đang thấy%(names)s',
                                   n=len(expected - actual), names=f' ({", ".join(lost)})' if lost else ''))
                if extra:
                    parts.append(_('máy chủ có thêm tệp %s', ', '.join(extra)))
                raise ValidationError(_(
                    'Danh sách tệp đính kèm đã thay đổi: %s. Vui lòng mở lại bản nháp để kiểm tra trước khi phát.',
                    '; '.join(parts),
                ))
        return linked

    # ------------------------------------------------------------------
    # Recipient resolution, preview & snapshot
    # ------------------------------------------------------------------
    @api.model
    def _tp_resolve_recipients(self, company, scope, target_users, target_depts, include_child_depts, issuer_user):
        """Resolve exact eligible internal users & report matched excluded employees."""
        recipient_by_uid = {}
        excluded_list = []
        seen_excluded_emp = set()
        dept_names_matched = set()

        def _add_valid_user(u, emp=None):
            if emp is None:
                emp = employee_for_user_in_company(self.env, u, company)
            dept = emp.department_id if emp and emp.department_id else False
            if dept and dept.name:
                dept_names_matched.add(_dept_display_label(dept))
            if u.id in recipient_by_uid:
                return
            recipient_by_uid[u.id] = {
                'user_id': u.id,
                'user_name': u.name,
                'employee_id': emp.id if emp else False,
                'employee_code': getattr(emp, 'tp_employee_code', False) or '',
                'employee_name': emp.name if emp else u.name,
                'department_id': dept.id if dept else False,
                'department_name': _dept_display_label(dept) if dept else 'Chưa gắn phòng ban',
            }

        def _add_excluded_emp(emp, reason_code, reason_label):
            if emp.id in seen_excluded_emp:
                return
            seen_excluded_emp.add(emp.id)
            excluded_list.append({
                'employee_id': emp.id,
                'name': emp.name,
                'employee_code': getattr(emp, 'tp_employee_code', False) or '',
                'department_name': _dept_display_label(emp.department_id) if emp.department_id else 'Chưa gắn phòng ban',
                'reason_code': reason_code,
                'reason_label': reason_label,
            })

        Emp = self.env['hr.employee'].sudo()

        if scope == 'users':
            for u in target_users:
                ok_acct, rcode, rlabel = check_eligible_internal_account(self.env, u, company)
                emp = employee_for_user_in_company(self.env, u, company)
                if not ok_acct:
                    excluded_list.append({
                        'employee_id': emp.id if emp else False,
                        'name': emp.name if emp else u.name,
                        'employee_code': getattr(emp, 'tp_employee_code', False) or '',
                        'department_name': emp.department_id.name if emp and emp.department_id else '',
                        'reason_code': rcode,
                        'reason_label': rlabel,
                    })
                    continue
                _add_valid_user(u, emp=emp)

        elif scope == 'departments':
            resolved_depts = target_depts.filtered(lambda d: d.company_id == company and d.active)
            if include_child_depts and resolved_depts:
                resolved_depts = self.env['hr.department'].sudo().search([
                    ('id', 'child_of', resolved_depts.ids),
                    ('company_id', '=', company.id),
                    ('active', '=', True),
                ], order='name asc')
            for d in resolved_depts:
                dept_names_matched.add(d.name)
            emps = Emp.search([
                ('company_id', '=', company.id),
                ('active', '=', True),
                ('department_id', 'in', resolved_depts.ids or [0]),
            ], order='name asc, id asc')
            for emp in emps:
                if emp.user_id and issuer_user and emp.user_id.id == issuer_user.id:
                    continue
                if not emp.user_id:
                    _add_excluded_emp(emp, 'no_account', 'Nhân viên chưa có tài khoản đăng nhập')
                    continue
                ok_acct, rcode, rlabel = check_eligible_internal_account(self.env, emp.user_id, company)
                if not ok_acct:
                    _add_excluded_emp(emp, rcode, rlabel)
                    continue
                _add_valid_user(emp.user_id, emp=emp)

        elif scope == 'company':
            valid_users = eligible_internal_users_in_company(self.env, company)
            for u in valid_users:
                if issuer_user and u.id == issuer_user.id:
                    continue
                _add_valid_user(u)
            all_company_emps = Emp.search([
                ('company_id', '=', company.id),
                ('active', '=', True),
            ], order='name asc, id asc')
            for emp in all_company_emps:
                if emp.user_id and issuer_user and emp.user_id.id == issuer_user.id:
                    continue
                if not emp.user_id:
                    _add_excluded_emp(emp, 'no_account', 'Nhân viên chưa có tài khoản đăng nhập')
                    continue
                ok_acct, rcode, rlabel = check_eligible_internal_account(self.env, emp.user_id, company)
                if not ok_acct:
                    _add_excluded_emp(emp, rcode, rlabel)

        recipients = sorted(recipient_by_uid.values(), key=lambda r: (fold_text(r['user_name']), r['user_id']))
        dept_count = len([d for d in dept_names_matched if d and d != 'Chưa gắn phòng ban'])

        if scope == 'company':
            summary_text = f'Thông báo này sẽ được gửi đến {len(recipients)} tài khoản hợp lệ toàn công ty ({company.name}).'
        elif scope == 'departments':
            summary_text = f'Thông báo này sẽ được gửi đến {len(recipients)} người thuộc {dept_count} phòng ban.'
        else:
            summary_text = f'Thông báo này sẽ được gửi đến {len(recipients)} người được chọn.'

        sig_payload = '|'.join(str(r['user_id']) for r in recipients)
        signature = hashlib.sha256(sig_payload.encode('utf-8')).hexdigest()

        return {
            'recipient_count': len(recipients),
            'department_count': dept_count,
            'department_names': sorted(dept_names_matched),
            'recipients': recipients,
            'excluded_count': len(excluded_list),
            'excluded': excluded_list,
            'summary_text': summary_text,
            'signature': signature,
        }

    def _tp_write_recipient_rows(self, recipients_data):
        self.ensure_one()
        Recipient = self.env['tp.announcement.recipient'].sudo()
        existing_uids = set(self.recipient_ids.mapped('user_id').ids)
        to_create = []
        for row in recipients_data:
            if row['user_id'] in existing_uids:
                continue
            to_create.append({
                'announcement_id': self.id,
                'user_id': row['user_id'],
                'user_name_snap': row['user_name'],
                'employee_id': row['employee_id'],
                'employee_code_snap': row['employee_code'],
                'employee_name_snap': row['employee_name'],
                'department_id': row['department_id'],
                'department_name_snap': row['department_name'],
                'seen_version': 0,
                'ack_version': 0,
            })
        if to_create:
            internal_ctx(Recipient).create(to_create)

    def _tp_create_version_snapshot(self, version_num, actor, reason='', major_reack=False):
        self.ensure_one()
        Version = self.env['tp.announcement.version'].sudo()
        ver = internal_ctx(Version).create({
            'announcement_id': self.id,
            'version': version_num,
            'name': self.name,
            'category': self.category,
            'priority': self.priority,
            'body': self.body,
            'body_html': self.body_html,
            'require_ack': bool(self.require_ack),
            'ack_deadline': self.ack_deadline,
            'major_reack': bool(major_reack),
            'change_reason': (reason or '').strip(),
            'actor_id': actor.id,
            'created_at': fields.Datetime.now(),
            'attachment_meta_json': json.dumps([
                {
                    'id': a.id,
                    'name': a.name,
                    'mimetype': a.mimetype or '',
                    'file_size': a.file_size or 0,
                    'checksum': a.checksum or '',
                }
                for a in self._tp_live_attachments()
            ], ensure_ascii=False),
        })
        copied_att_ids = []
        # Same bytes as the live file (no image resize); Odoo dedupes the stored file by checksum.
        for att in self._tp_live_attachments().with_context(image_no_postprocess=True):
            copy_att = att.copy({
                'res_model': 'tp.announcement.version',
                'res_id': ver.id,
            })
            copied_att_ids.append(copy_att.id)
        if copied_att_ids:
            internal_ctx(ver).write({'attachment_ids': [Command.set(copied_att_ids)]})
        return ver

    def _tp_add_history(self, action_type, actor=None, reason='', summary='', detail='', subject_user=None):
        self.ensure_one()
        self.env['tp.announcement.history']._tp_log(
            action_type,
            actor=actor or self.env.user,
            company=self.company_id,
            announcement=self,
            subject_user=subject_user,
            reason=reason,
            summary=summary,
            detail=detail,
        )

    def _tp_emit_bus_update(self, event_type, target_user_ids=None, include_admins=True):
        """Schedule realtime bus notification AFTER PostgreSQL transaction commits."""
        self.ensure_one()
        user_ids = set()
        if target_user_ids is None:
            target_user_ids = self.recipient_ids.mapped('user_id').ids
        if target_user_ids:
            user_ids.update(int(uid) for uid in target_user_ids if uid)
        if self.issuer_user_id:
            user_ids.add(self.issuer_user_id.id)
        if include_admins:
            for u in eligible_internal_users_in_company(self.env, self.company_id):
                if is_announcement_admin(u, company=self.company_id, lock=False):
                    user_ids.add(u.id)

        if not user_ids:
            return
        payload = {
            'type': event_type,
            'announcement_id': self.id,
            'version': self.version,
            'state': self.state,
            'priority': self.priority,
            'company_id': self.company_id.id,
        }
        uid_list = sorted(user_ids)

        def _send():
            with self.pool.cursor() as cr:
                benv = api.Environment(cr, SUPERUSER_ID, {})
                targets = benv['res.users'].browse(uid_list).exists()
                for target_u in targets:
                    benv['bus.bus']._sendone(target_u, 'tp_digital_office/announcement_updated', payload)

        self.env.cr.postcommit.add(_send)

    # ------------------------------------------------------------------
    # Validation helper (FORM-VALIDATION-001 compatible errors)
    # ------------------------------------------------------------------
    @api.model
    def _tp_parse_dt_optional(self, raw_val, field_label='Hạn xác nhận'):
        return parse_local_dt_to_utc(self.env, raw_val, field_label)

    def _tp_validate_announcement_payload(self, vals, company, for_publish=False):
        name = (vals.get('name') or '').strip()
        if not name:
            raise ValidationError(_('Tiêu đề thông báo là bắt buộc. Vui lòng nhập tiêu đề rõ ràng.'))

        plain_body, safe_html = sanitize_announcement_content(vals.get('body', ''), vals.get('body_html', ''))
        if not plain_body:
            raise ValidationError(_('Nội dung thông báo là bắt buộc. Vui lòng nhập nội dung chi tiết.'))

        scope = vals.get('audience_scope') or 'users'
        if scope not in SCOPE_LABELS:
            raise ValidationError(_('Phạm vi nhận không hợp lệ. Vui lòng chọn Cá nhân, Phòng ban hoặc Toàn công ty.'))

        target_user_ids = [int(x) for x in (vals.get('target_user_ids') or []) if int(x)]
        target_dept_ids = [int(x) for x in (vals.get('target_department_ids') or []) if int(x)]
        include_child_depts = bool(vals.get('include_child_depts', False))

        if for_publish:
            if scope == 'users' and not target_user_ids:
                raise ValidationError(_('Phạm vi Cá nhân yêu cầu chọn ít nhất 1 người nhận hợp lệ.'))
            if scope == 'departments' and not target_dept_ids:
                raise ValidationError(_('Phạm vi Phòng ban yêu cầu chọn ít nhất 1 phòng ban.'))

        require_ack = bool(vals.get('require_ack', False))
        ack_deadline = self._tp_parse_dt_optional(vals.get('ack_deadline'), 'Hạn xác nhận') if require_ack else False
        if require_ack and ack_deadline and ack_deadline <= fields.Datetime.now():
            raise ValidationError(_('Hạn xác nhận phải sau thời điểm hiện tại.'))

        target_users = self.env['res.users'].sudo().browse(target_user_ids).exists()
        target_depts = self.env['hr.department'].sudo().browse(target_dept_ids).exists()
        wrong_depts = target_depts.filtered(lambda d: d.company_id != company)
        if wrong_depts:
            raise ValidationError(_('Phòng ban "%s" không thuộc công ty đang thao tác.', ', '.join(wrong_depts.mapped('name'))))

        return {
            'name': name,
            'body': plain_body,
            'body_html': safe_html,
            'category': vals.get('category') if vals.get('category') in CATEGORY_LABELS else 'general',
            'priority': vals.get('priority') if vals.get('priority') in PRIORITY_LABELS else 'normal',
            'audience_scope': scope,
            'target_users': target_users,
            'target_depts': target_depts,
            'include_child_depts': include_child_depts if scope == 'departments' else False,
            'require_ack': require_ack,
            'ack_deadline': ack_deadline,
            'effective_date': vals.get('effective_date') or fields.Date.context_today(self),
        }

    # ------------------------------------------------------------------
    # RPCs: Compose Context, Search Candidates, Preview, Save, Publish
    # ------------------------------------------------------------------
    @api.model
    def tp_announcement_compose_context(self):
        user = self.env.user
        company = self.env.company
        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        emp = employee_for_user_in_company(self.env, user, company)

        Dept = self.env['hr.department'].sudo()
        dept_domain = [('company_id', '=', company.id), ('active', '=', True)]
        if auth['depts_limit_by_department'] and not auth['publish_unrestricted']:
            dept_domain.append(('id', 'in', auth['allowed_dept_scope_ids'] or [0]))

        depts = Dept.search(dept_domain, order='name asc')
        child_map = defaultdict(list)
        all_company_depts = Dept.search([('company_id', '=', company.id), ('active', '=', True)], order='name asc')
        for d in all_company_depts:
            if d.parent_id:
                child_map[d.parent_id.id].append({'id': d.id, 'name': _dept_display_label(d)})

        return {
            'authority': auth,
            'company': {'id': company.id, 'name': company.name},
            'issuer': {
                'user_id': user.id,
                'name': user.name,
                'employee_code': getattr(emp, 'tp_employee_code', False) or '',
                'department_id': emp.department_id.id if emp and emp.department_id else False,
                'department_name': _dept_display_label(emp.department_id) if emp and emp.department_id else 'Ban điều hành / Chung',
            },
            'departments': [
                {
                    'id': d.id,
                    'name': _dept_display_label(d),
                    'subsidiary_name': d.tp_subsidiary_id.name if getattr(d, 'tp_subsidiary_id', False) else '',
                    'has_children': bool(child_map.get(d.id)),
                    'child_names': [c['name'] for c in child_map.get(d.id, [])],
                }
                for d in depts
            ],
            'categories': [{'key': k, 'label': v} for k, v in CATEGORY_OPTIONS],
            'priorities': [{'key': k, 'label': v} for k, v in PRIORITY_OPTIONS],
            'limits': public_limits(),
        }

    @api.model
    def tp_search_recipient_candidates(self, query='', department_id=False, limit=40):
        user = self.env.user
        company = self.env.company
        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        if not auth['can_publish'] or not auth['allow_users']:
            return {'items': [], 'total': 0}

        q_fold = fold_text((query or '').strip())
        dept_id = int(department_id or 0)
        allowed_depts = set(auth['allowed_user_department_ids'] or [])
        restrict = auth['users_limit_by_department'] and not auth['publish_unrestricted']

        candidates = eligible_internal_users_in_company(self.env, company)
        items = []
        for u in candidates:
            emp = employee_for_user_in_company(self.env, u, company)
            ed_id = emp.department_id.id if emp and emp.department_id else False
            ed_name = _dept_display_label(emp.department_id) if emp and emp.department_id else 'Chưa gắn phòng ban'
            emp_code = getattr(emp, 'tp_employee_code', False) or ''
            if restrict and (not ed_id or ed_id not in allowed_depts):
                continue
            if dept_id and ed_id != dept_id:
                continue
            if q_fold:
                hay = fold_text(f'{u.name} {u.login} {emp_code} {ed_name}')
                if q_fold not in hay:
                    continue
            items.append({
                'user_id': u.id,
                'name': u.name,
                'login': u.login,
                'employee_code': emp_code,
                'department_id': ed_id,
                'department_name': ed_name,
            })
            if len(items) >= int(limit or 40):
                break
        return {'items': items, 'total': len(items)}

    @api.model
    def tp_preview_recipients(self, payload):
        payload = payload or {}
        user = self.env.user
        company = self.env.company
        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        scope = payload.get('audience_scope') or 'users'
        target_users = self.env['res.users'].sudo().browse(
            [int(x) for x in (payload.get('target_user_ids') or []) if int(x)],
        ).exists()
        target_depts = self.env['hr.department'].sudo().browse(
            [int(x) for x in (payload.get('target_department_ids') or []) if int(x)],
        ).exists()
        include_child = bool(payload.get('include_child_depts', False))

        self._tp_assert_scope_authority(auth, company, scope, target_users, target_depts, include_child)
        if scope == 'users' and not target_users:
            raise ValidationError(_('Vui lòng chọn ít nhất 1 người nhận để xem trước.'))
        if scope == 'departments' and not target_depts:
            raise ValidationError(_('Vui lòng chọn ít nhất 1 phòng ban để xem trước.'))

        return self._tp_resolve_recipients(company, scope, target_users, target_depts, include_child, user)

    @api.model
    def tp_save_announcement(self, vals, publish_now=False):
        vals = vals or {}
        user = self.env.user
        company = self.env.company
        ann_id = int(vals.get('id') or 0)

        token = str(vals.get('publish_token') or '').strip()
        if publish_now and ann_id and token:
            prior = self.sudo().browse(ann_id).exists()
            if (prior and prior.state == 'published' and prior.publish_token == token
                    and prior.company_id == company and prior._tp_can_read(user)):
                # Retry after a lost publish response: report the earlier result, never publish twice.
                return {**prior.with_user(user).action_publish(publish_token=token), 'id': prior.id}

        auth = effective_publish_authority(self.env, user, company=company, lock=True)
        parsed = self._tp_validate_announcement_payload(vals, company, for_publish=bool(publish_now))

        self._tp_assert_scope_authority(
            auth, company, parsed['audience_scope'],
            parsed['target_users'], parsed['target_depts'], parsed['include_child_depts'],
        )

        emp = employee_for_user_in_company(self.env, user, company)
        write_vals = {
            'name': parsed['name'],
            'company_id': company.id,
            'category': parsed['category'],
            'priority': parsed['priority'],
            'audience_scope': parsed['audience_scope'],
            'target_user_ids': [Command.set(parsed['target_users'].ids)],
            'target_department_ids': [Command.set(parsed['target_depts'].ids)],
            'include_child_depts': parsed['include_child_depts'],
            'body': parsed['body'],
            'body_html': parsed['body_html'],
            'require_ack': parsed['require_ack'],
            'ack_deadline': parsed['ack_deadline'],
            'effective_date': parsed['effective_date'],
        }

        draft_token = str(vals.get('draft_token') or '').strip()[:64]
        if not ann_id and draft_token:
            # Retry after a lost response: update the draft created by the first attempt.
            prior = self.sudo().search([
                ('draft_token', '=', draft_token),
                ('issuer_user_id', '=', user.id),
                ('company_id', '=', company.id),
            ], limit=1)
            if prior:
                ann_id = prior.id

        if ann_id:
            rec = self.sudo().browse(ann_id).exists()
            if not rec or rec.company_id != company:
                raise UserError(_('Không tìm thấy thông báo.'))
            self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec.id])
            if rec.state != 'draft':
                raise UserError(_('Thông báo đã phát hành hoặc đã thu hồi; hãy dùng Cập nhật phiên bản mới.'))
            if not rec._tp_can_manage(user=user, lock=True):
                raise AccessError(_('Bạn không có quyền chỉnh sửa bản nháp thông báo này.'))
            internal_ctx(rec).write(write_vals)
        else:
            write_vals.update({
                'issuer_user_id': user.id,
                'issuing_department_id': emp.department_id.id if emp and emp.department_id else False,
                'state': 'draft',
                'draft_token': draft_token or False,
            })
            rec = internal_ctx(self.sudo()).create(write_vals)

        pub_res = {}
        if publish_now:
            pub_res = rec.with_user(user).action_publish(
                publish_token=vals.get('publish_token'),
                expected_signature=vals.get('expected_signature'),
                confirm_drift=bool(vals.get('confirm_drift', False)),
                expected_attachment_ids=vals.get('expected_attachment_ids'),
            )
            if not pub_res.get('ok'):
                return {**pub_res, 'id': rec.id, 'code': rec.code, 'state': rec.state}

        return {
            'ok': True,
            'id': rec.id,
            'code': rec.code,
            'state': rec.state,
            'version': rec.version,
            'published_at': fmt_dt(self.env, rec.published_at) if rec.published_at else '',
            'saved_at': fmt_dt(self.env, rec.write_date) if rec.write_date else '',
            'attachments': rec._tp_serialize_attachments(),
            # Counts the server actually published (the success message must not trust the pre-check).
            **{k: pub_res[k] for k in ('recipient_count', 'attachment_count', 'already_published') if k in pub_res},
        }

    @api.model
    def tp_announcement_publish_check(self, ann_id, expected_attachment_ids=None):
        """Read-only pre-publish check for the confirmation dialog: authority, mandatory data,
        attachments (exist, belong to this draft, match the UI) and the exact recipient summary."""
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        user = self.env.user
        if not rec or rec.company_id != self.env.company:
            raise UserError(_('Không tìm thấy bản nháp thông báo.'))
        if rec.state != 'draft':
            raise UserError(_('Chỉ bản nháp mới có thể phát hành.'))
        auth = effective_publish_authority(self.env, user, company=rec.company_id, lock=False)
        if rec.issuer_user_id.id != user.id:
            raise AccessError(_('Bạn không có quyền phát hành bản nháp thông báo của người khác. Admin hệ thống cần Tiếp quản bản nháp trước.'))
        self._tp_assert_scope_authority(
            auth, rec.company_id, rec.audience_scope,
            rec.target_user_ids, rec.target_department_ids, bool(rec.include_child_depts),
        )
        if not (rec.name or '').strip() or not (rec.body or '').strip():
            raise ValidationError(_('Tiêu đề và nội dung thông báo là bắt buộc trước khi phát hành.'))
        if rec.audience_scope == 'users' and not rec.target_user_ids:
            raise ValidationError(_('Phạm vi Cá nhân yêu cầu chọn ít nhất 1 người nhận.'))
        if rec.audience_scope == 'departments' and not rec.target_department_ids:
            raise ValidationError(_('Phạm vi Phòng ban yêu cầu chọn ít nhất 1 phòng ban.'))
        linked = rec._tp_verify_attachments_for_publish(expected_attachment_ids)
        resolved = self._tp_resolve_recipients(
            rec.company_id, rec.audience_scope, rec.target_user_ids, rec.target_department_ids,
            bool(rec.include_child_depts), rec.issuer_user_id,
        )
        if resolved['recipient_count'] <= 0:
            raise ValidationError(_('Không có tài khoản người nhận hợp lệ trong phạm vi đã chọn. Không thể phát thông báo trống người nhận.'))
        return {
            'ok': True,
            'id': rec.id,
            'name': rec.name,
            'priority': rec.priority,
            'require_ack': bool(rec.require_ack),
            'preview': resolved,
            'attachments': rec._tp_serialize_attachments(),
            'attachment_count': len(linked),
            'attachment_total_bytes': sum(linked.mapped('file_size')),
        }

    @api.model
    def tp_announcement_render_preview(self, payload):
        """Composer-only preview: sanitized body and recipient summary. Writes nothing (no draft,
        no recipient rows, no seen/ack, no bus)."""
        payload = payload or {}
        user = self.env.user
        company = self.env.company
        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        if not auth['can_publish']:
            raise AccessError(_('Bạn không có quyền phát thông báo.'))
        _plain, safe_html = sanitize_announcement_content(payload.get('body', ''), payload.get('body_html', ''))
        recipients = None
        recipient_error = ''
        try:
            recipients = self.tp_preview_recipients(payload)
        except (AccessError, ValidationError, UserError) as exc:
            recipient_error = str(exc.args[0] if exc.args else exc)
        emp = employee_for_user_in_company(self.env, user, company)
        return {
            'body_html': safe_html,
            'issuer_name': user.name,
            'issuing_department_name': emp.department_id.name if emp and emp.department_id else 'Ban điều hành / Chung',
            'recipients': recipients,
            'recipient_error': recipient_error,
        }

    def action_publish(self, publish_token=None, expected_signature=None, confirm_drift=False, expected_attachment_ids=None):
        self.ensure_one()
        rec_su = self.sudo()
        self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec_su.id])

        user = self.env.user
        company = rec_su.company_id

        # Idempotent double-submit check
        if rec_su.state == 'published':
            if publish_token and rec_su.publish_token == publish_token:
                return {
                    'ok': True,
                    'already_published': True,
                    'id': rec_su.id,
                    'code': rec_su.code,
                    'state': rec_su.state,
                    'recipient_count': len(rec_su.recipient_ids),
                    'summary_text': rec_su.scope_summary_snapshot or '',
                    'attachment_count': len(rec_su._tp_live_attachments()),
                }
            raise UserError(_('Thông báo này đã được phát hành trước đó.'))

        if rec_su.state != 'draft':
            raise UserError(_('Chỉ thông báo ở trạng thái Nháp mới có thể phát hành.'))

        auth = effective_publish_authority(self.env, user, company=company, lock=True)
        if rec_su.issuer_user_id.id != user.id:
            raise AccessError(_('Bạn không có quyền phát hành bản nháp thông báo của người khác. Admin hệ thống cần Tiếp quản bản nháp trước.'))

        self._tp_assert_scope_authority(
            auth, company, rec_su.audience_scope,
            rec_su.target_user_ids, rec_su.target_department_ids, bool(rec_su.include_child_depts),
        )

        # Re-validate mandatory data at publish moment
        if not (rec_su.name or '').strip() or not (rec_su.body or '').strip():
            raise ValidationError(_('Tiêu đề và nội dung thông báo là bắt buộc trước khi phát hành.'))
        if rec_su.audience_scope == 'users' and not rec_su.target_user_ids:
            raise ValidationError(_('Phạm vi Cá nhân yêu cầu chọn ít nhất 1 người nhận.'))
        if rec_su.audience_scope == 'departments' and not rec_su.target_department_ids:
            raise ValidationError(_('Phạm vi Phòng ban yêu cầu chọn ít nhất 1 phòng ban.'))
        if rec_su.require_ack and rec_su.ack_deadline and rec_su.ack_deadline <= fields.Datetime.now():
            raise ValidationError(_('Hạn xác nhận phải sau thời điểm hiện tại.'))
        # Files are checked before anything is written: never "published" with a missing document.
        linked_atts = rec_su._tp_verify_attachments_for_publish(expected_attachment_ids)

        resolved = self._tp_resolve_recipients(
            company, rec_su.audience_scope,
            rec_su.target_user_ids, rec_su.target_department_ids,
            bool(rec_su.include_child_depts), rec_su.issuer_user_id,
        )
        if resolved['recipient_count'] <= 0:
            raise ValidationError(_('Không có tài khoản người nhận hợp lệ trong phạm vi đã chọn. Không thể phát thông báo trống người nhận.'))

        if expected_signature and expected_signature != resolved['signature'] and not confirm_drift:
            return {
                'ok': False,
                'drift_detected': True,
                'message': 'Danh sách người nhận thực tế vừa thay đổi so với bản xem trước. Vui lòng kiểm tra lại và xác nhận phát.',
                'preview': resolved,
            }

        tok = (publish_token or '').strip() or uuid.uuid4().hex
        if publish_token:
            existing = self.sudo().search([('publish_token', '=', tok)], limit=1)
            if existing:
                return {
                    'ok': True,
                    'already_published': True,
                    'id': existing.id,
                    'code': existing.code,
                    'state': existing.state,
                }

        now = fields.Datetime.now()
        internal_ctx(rec_su).write({
            'state': 'published',
            'version': 1,
            'required_ack_version': 1 if rec_su.require_ack else 0,
            'published_at': now,
            'published_by_id': user.id,
            'publish_token': tok,
            'scope_summary_snapshot': resolved['summary_text'],
            'excluded_snapshot_json': json.dumps(resolved['excluded'], ensure_ascii=False),
        })
        rec_su._tp_write_recipient_rows(resolved['recipients'])
        rec_su._tp_create_version_snapshot(
            version_num=1,
            actor=user,
            reason='Phát hành thông báo',
            major_reack=bool(rec_su.require_ack),
        )
        rec_su._tp_add_history('publish', actor=user, reason='Phát hành chính thức', summary=resolved['summary_text'])
        rec_su._tp_emit_bus_update('announcement_published')

        return {
            'ok': True,
            'id': rec_su.id,
            'code': rec_su.code,
            'state': rec_su.state,
            'version': rec_su.version,
            'recipient_count': resolved['recipient_count'],
            'excluded_count': resolved['excluded_count'],
            'summary_text': resolved['summary_text'],
            'attachment_count': len(linked_atts),
        }

    # ------------------------------------------------------------------
    # Revise published version & Revoke
    # ------------------------------------------------------------------
    def action_revise_published(self, vals=None, major_reack=False, reason=''):
        self.ensure_one()
        rec_su = self.sudo()
        self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec_su.id])

        user = self.env.user
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError(_('Vui lòng nhập lý do cập nhật phiên bản thông báo.'))
        if rec_su.state != 'published':
            raise UserError(_('Chỉ có thể cập nhật phiên bản cho thông báo đang phát hành.'))

        is_intervention = rec_su._tp_can_intervene(user=user, lock=True)
        if not is_intervention and not (rec_su.issuer_user_id.id == user.id and rec_su._tp_can_manage(user=user, lock=True)):
            raise AccessError(_('Bạn không còn quyền cập nhật thông báo đã phát hành này.'))

        vals = dict(vals or {})
        for forbidden_audience_key in ('audience_scope', 'target_user_ids', 'target_department_ids', 'include_child_depts', 'company_id'):
            if forbidden_audience_key in vals:
                raise ValidationError(_('Không được thay đổi phạm vi người nhận của thông báo đã phát hành. Hãy thu hồi và phát thông báo mới nếu cần đổi đối tượng.'))

        new_name = (vals.get('name') if 'name' in vals else rec_su.name or '').strip()
        if not new_name:
            raise ValidationError(_('Tiêu đề thông báo không được để trống.'))

        plain_body, safe_html = sanitize_announcement_content(
            vals.get('body') if ('body' in vals or 'body_html' in vals) else rec_su.body,
            vals.get('body_html') if ('body_html' in vals or 'body' in vals) else rec_su.body_html,
        )
        if not plain_body:
            raise ValidationError(_('Nội dung thông báo không được để trống.'))

        new_require_ack = bool(vals.get('require_ack')) if 'require_ack' in vals else bool(rec_su.require_ack)
        new_ack_deadline = (
            self._tp_parse_dt_optional(vals.get('ack_deadline'), 'Hạn xác nhận')
            if 'ack_deadline' in vals else rec_su.ack_deadline
        )
        if not new_require_ack:
            new_ack_deadline = False
        elif new_ack_deadline and new_ack_deadline <= fields.Datetime.now():
            raise ValidationError(_('Hạn xác nhận phải sau thời điểm hiện tại.'))

        # Controlled attachment changes: keep/remove current files, add files staged for THIS announcement.
        Att = self.env['ir.attachment'].sudo()
        live = rec_su._tp_live_attachments()
        add_ids = [int(a) for a in (vals.get('attachment_add_ids') or []) if int(a)]
        staged = Att.browse()
        if add_ids:
            staged = Att.search([
                ('id', 'in', add_ids),
                ('res_model', '=', 'tp.announcement.version'),
                ('res_id', '=', False),
                ('tp_ann_stage_id', '=', rec_su.id),
                ('create_uid', '=', user.id),
            ])
            unknown = set(add_ids) - set(staged.ids)
            if unknown:
                raise ValidationError(_('Có tệp mới không thuộc phiên bản đang chuẩn bị của thông báo này hoặc đã bị bỏ. Vui lòng tải lại tệp.'))
            missing_new = staged.filtered(lambda a: not attachment_content_present(a))
            if missing_new:
                raise ValidationError(_('Không còn dữ liệu của tệp mới: %s. Vui lòng tải lại.', ', '.join(missing_new.mapped('name'))))
        remove_ids = {int(a) for a in (vals.get('attachment_remove_ids') or []) if int(a)}
        removed = live.filtered(lambda a: a.id in remove_ids)
        kept = live - removed
        missing_kept = kept.filtered(lambda a: not attachment_content_present(a))
        if missing_kept:
            raise ValidationError(_('Không còn dữ liệu của tệp: %s. Hãy bỏ tệp này ở phiên bản mới.', ', '.join(missing_kept.mapped('name'))))
        final_atts = kept | staged
        if len(final_atts) > MAX_FILES:
            raise ValidationError(ERROR_MESSAGES['too_many'])
        if sum(final_atts.mapped('file_size')) > MAX_TOTAL_BYTES:
            raise ValidationError(ERROR_MESSAGES['total_too_large'])
        att_commands = [Command.unlink(a.id) for a in removed]
        if staged:
            staged.write({'res_model': 'tp.announcement', 'res_id': rec_su.id, 'tp_ann_stage_id': False})
            att_commands += [Command.link(a.id) for a in staged]

        # Backfill v1 snapshot if legacy record had none before updating
        if not rec_su.version_ids:
            rec_su._tp_create_version_snapshot(
                version_num=rec_su.version,
                actor=rec_su.published_by_id or rec_su.issuer_user_id,
                reason='Phiên bản gốc',
                major_reack=bool(rec_su.require_ack),
            )

        new_ver = rec_su.version + 1
        old_req_ack_ver = rec_su.required_ack_version or 0
        if new_require_ack and (bool(major_reack) or old_req_ack_ver == 0):
            next_req_ack_ver = new_ver
        elif not new_require_ack:
            next_req_ack_ver = 0
        else:
            next_req_ack_ver = old_req_ack_ver

        now = fields.Datetime.now()
        write_vals = {
            'name': new_name,
            'category': vals.get('category') if vals.get('category') in CATEGORY_LABELS else rec_su.category,
            'priority': vals.get('priority') if vals.get('priority') in PRIORITY_LABELS else rec_su.priority,
            'body': plain_body,
            'body_html': safe_html,
            'require_ack': new_require_ack,
            'ack_deadline': new_ack_deadline,
            'version': new_ver,
            'required_ack_version': next_req_ack_ver,
            'last_revised_at': now,
            'last_revised_by_id': user.id,
        }
        if att_commands:
            write_vals['attachment_ids'] = att_commands

        internal_ctx(rec_su).write(write_vals)
        rec_su._tp_create_version_snapshot(
            version_num=new_ver,
            actor=user,
            reason=clean_reason,
            major_reack=bool(major_reack and new_require_ack),
        )
        if removed:
            # Older versions keep their own copies; drop the live row so no direct URL
            # (/web/content or the announcement route) still serves a file removed from v{new}.
            removed.unlink()
        action_kind = 'admin_intervene' if is_intervention else 'revise'
        rec_su._tp_add_history(
            action_kind, actor=user, reason=clean_reason,
            summary=(
                (f'Admin hệ thống can thiệp: cập nhật lên phiên bản v{new_ver}' if is_intervention
                 else f'Cập nhật lên phiên bản v{new_ver}')
                + (' (yêu cầu xác nhận lại)' if major_reack and new_require_ack else '')
            ),
            subject_user=rec_su.issuer_user_id if is_intervention else None,
        )
        rec_su._tp_emit_bus_update('announcement_revised')

        return {
            'ok': True,
            'id': rec_su.id,
            'version': new_ver,
            'required_ack_version': next_req_ack_ver,
            'attachment_count': len(final_atts),
        }

    def action_revoke(self, reason=''):
        self.ensure_one()
        rec_su = self.sudo()
        self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec_su.id])

        user = self.env.user
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError(_('Vui lòng nhập lý do thu hồi thông báo.'))
        if rec_su.state != 'published':
            raise UserError(_('Chỉ thông báo đang phát hành mới có thể thu hồi.'))

        is_intervention = rec_su._tp_can_intervene(user=user, lock=True)
        if not is_intervention and not (rec_su.issuer_user_id.id == user.id and rec_su._tp_can_manage(user=user, lock=True)):
            raise AccessError(_('Bạn không còn quyền thu hồi thông báo này.'))

        now = fields.Datetime.now()
        internal_ctx(rec_su).write({
            'state': 'revoked',
            'revoked_at': now,
            'revoked_by_id': user.id,
            'revoke_reason': clean_reason,
        })
        rec_su._tp_add_history(
            'admin_intervene' if is_intervention else 'revoke', actor=user, reason=clean_reason,
            summary='Admin hệ thống can thiệp: thu hồi thông báo' if is_intervention else 'Đã thu hồi thông báo',
            subject_user=rec_su.issuer_user_id if is_intervention else None,
        )
        rec_su._tp_emit_bus_update('announcement_revoked')
        return {'ok': True, 'id': rec_su.id, 'state': 'revoked'}

    @api.model
    def tp_delete_draft(self, ann_id):
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        if not rec or rec.company_id != self.env.company:
            raise UserError(_('Không tìm thấy bản nháp cần xóa.'))
        rec.with_user(self.env.user).unlink()
        return {'ok': True}

    @api.model
    def tp_remove_draft_attachment(self, ann_id, att_id):
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        if not rec or rec.company_id != self.env.company:
            raise UserError(_('Không tìm thấy thông báo.'))
        if rec.state != 'draft':
            raise UserError(_('Chỉ bản nháp mới được gỡ trực tiếp tài liệu đính kèm.'))
        self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec.id])
        if not rec._tp_can_manage(user=self.env.user, lock=True):
            raise AccessError(_('Bạn không có quyền chỉnh sửa tài liệu của bản nháp này.'))
        att = rec._tp_live_attachments().filtered(lambda a: a.id == int(att_id or 0))
        if not att:
            # Already removed (e.g. retry after a lost response): report the current list.
            return {'ok': True, 'already_removed': True, 'attachments': rec._tp_serialize_attachments()}
        internal_ctx(rec).write({'attachment_ids': [Command.unlink(att.id)]})
        # Drafts have no version copies; the file store keeps bytes still referenced elsewhere.
        att.unlink()
        return {'ok': True, 'attachments': rec._tp_serialize_attachments()}

    @api.model
    def tp_discard_staged_upload(self, ann_id, att_id):
        """Drop a file staged for a not-yet-saved revision (uploader only)."""
        att = self.env['ir.attachment'].sudo().search([
            ('id', '=', int(att_id or 0)),
            ('res_model', '=', 'tp.announcement.version'),
            ('res_id', '=', False),
            ('tp_ann_stage_id', '=', int(ann_id or 0)),
            ('create_uid', '=', self.env.user.id),
        ], limit=1)
        if att:
            att.unlink()
        return {'ok': True}

    def action_takeover(self, reason=''):
        """System admin takes over a DRAFT whose author is locked or lost publish rights.

        Published announcements are never re-owned (the issuer shown to recipients stays true);
        they are handled by a logged intervention (new version / revoke with reason).
        """
        self.ensure_one()
        rec_su = self.sudo()
        self.env.cr.execute('SELECT id FROM tp_thong_bao WHERE id = %s FOR UPDATE', [rec_su.id])
        rec_su.invalidate_recordset()
        user = self.env.user
        if not rec_su._tp_is_sysadmin(user, lock=True):
            raise AccessError(_('Chỉ Admin hệ thống (Admin gốc) mới được tiếp quản thông báo.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise ValidationError(_('Vui lòng nhập lý do tiếp quản bản nháp.'))
        if rec_su.state != 'draft':
            raise UserError(_('Chỉ tiếp quản bản nháp. Thông báo đã phát được xử lý bằng Cập nhật phiên bản hoặc Thu hồi kèm lý do.'))
        if rec_su.issuer_user_id.id == user.id:
            raise UserError(_('Bản nháp này đã thuộc về bạn.'))
        if not rec_su._tp_needs_takeover():
            raise UserError(_('Người soạn vẫn còn quyền phát; chỉ tiếp quản khi người soạn bị khóa hoặc mất quyền phát.'))
        old_issuer = rec_su.issuer_user_id
        emp = employee_for_user_in_company(self.env, user, rec_su.company_id)
        internal_ctx(rec_su).write({
            'issuer_user_id': user.id,
            'issuing_department_id': emp.department_id.id if emp and emp.department_id else False,
            'draft_token': False,
        })
        rec_su._tp_add_history(
            'takeover', actor=user, reason=clean_reason,
            summary=f'Tiếp quản bản nháp của {old_issuer.name}', subject_user=old_issuer,
        )
        rec_su._tp_emit_bus_update('announcement_takeover', target_user_ids=[old_issuer.id], include_admins=True)
        return {'ok': True, 'id': rec_su.id, 'issuer_user_id': user.id}

    @api.model
    def tp_takeover_announcement(self, ann_id, reason=''):
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        if not rec or rec.company_id != self.env.company:
            raise UserError(_('Không tìm thấy bản nháp cần tiếp quản.'))
        return rec.with_user(self.env.user).action_takeover(reason=reason)

    @api.model
    def tp_announcement_admin_log(self, filters=None):
        """Module-wide administration log (system admin only, read-only, newest first)."""
        user = self.env.user
        company = self.env.company
        if not is_announcement_admin(user, company=company, lock=False):
            raise AccessError(_('Chỉ Admin hệ thống (Admin gốc) mới được xem Nhật ký quản trị thông báo.'))
        filters = filters or {}
        Hist = self.env['tp.announcement.history'].sudo()
        domain = ['|', ('company_id', '=', company.id), '&', ('company_id', '=', False),
                  ('announcement_id.company_id', '=', company.id)]
        actor_id = int(filters.get('actor_id') or 0)
        if actor_id:
            domain.append(('actor_id', '=', actor_id))
        action_f = (filters.get('action') or 'all').strip()
        if action_f == 'grant':
            domain.append(('action_type', 'like', 'grant_'))
        elif action_f == 'announcement':
            domain.append(('action_type', 'not like', 'grant_'))
        elif action_f in HISTORY_ACTION_LABELS:
            domain.append(('action_type', '=', action_f))
        dt_from = self._tp_parse_date_filter(filters.get('date_from'), end_of_day=False)
        dt_to = self._tp_parse_date_filter(filters.get('date_to'), end_of_day=True)
        if dt_from:
            domain.append(('created_at', '>=', dt_from))
        if dt_to:
            domain.append(('created_at', '<=', dt_to))
        rows = Hist.search(domain, order='id desc')
        q_fold = fold_text((filters.get('search') or '').strip())
        if q_fold:
            rows = rows.filtered(lambda h: q_fold in fold_text(' '.join([
                h.object_label or '', h.announcement_id.name or '', h.announcement_id.code or '',
                h.actor_name_snap or '', h.reason or '', h.summary or '', h.detail or '',
                h.subject_user_id.name or '',
            ])))
        page = max(1, int(filters.get('page') or 1))
        page_size = min(100, max(10, int(filters.get('page_size') or 30)))
        total = len(rows)
        max_page = max(1, -(-total // page_size))
        page = min(page, max_page)
        start = (page - 1) * page_size
        actors = {}
        for h in Hist.search([('company_id', '=', company.id)]):
            if h.actor_id:
                actors[h.actor_id.id] = h.actor_name_snap or h.actor_id.name
        return {
            'items': [Hist._tp_serialize_log(h) for h in rows[start:start + page_size]],
            'total': total,
            'page': page,
            'page_size': page_size,
            'filter_options': {
                'actors': sorted([{'id': k, 'name': v} for k, v in actors.items()], key=lambda x: fold_text(x['name'])),
                'actions': [{'key': k, 'label': v} for k, v in HISTORY_ACTION_OPTIONS if k != 'migration'],
            },
        }

    # ------------------------------------------------------------------
    # Explicit Read & Acknowledgement Actions (strictly separated!)
    # ------------------------------------------------------------------
    @api.model
    def tp_mark_announcement_seen(self, ann_id):
        """Explicit POST RPC called ONLY after detail view finishes rendering."""
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        user = self.env.user
        if not rec or not rec._tp_can_read(user):
            raise AccessError(_('Bạn không có quyền truy cập thông báo này.'))
        if rec.state != 'published':
            return {'ok': True, 'recipient': False, 'seen_version': 0}

        rrow = self.env['tp.announcement.recipient'].sudo().search([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
        ], limit=1)
        if not rrow:
            return {'ok': True, 'recipient': False, 'seen_version': 0}

        self.env.cr.execute('SELECT id FROM tp_nguoi_nhan_thong_bao WHERE id = %s FOR UPDATE', [rrow.id])
        now = fields.Datetime.now()
        changed = rrow.seen_version < rec.version
        vals = {'last_seen_at': now}
        if not rrow.first_seen_at:
            vals['first_seen_at'] = now
        if changed:
            vals['seen_version'] = rec.version
        internal_ctx(rrow).write(vals)

        if changed:
            rec._tp_emit_bus_update('announcement_seen', target_user_ids=[user.id], include_admins=False)

        return {
            'ok': True,
            'recipient': True,
            'seen_version': rrow.seen_version,
            'first_seen_at': fmt_dt(self.env, rrow.first_seen_at),
            'last_seen_at': fmt_dt(self.env, rrow.last_seen_at),
        }

    @api.model
    def tp_acknowledge_announcement(self, ann_id, ack_token=None):
        """Explicit user action to confirm reading the current required version."""
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        user = self.env.user
        if not rec or not rec._tp_can_read(user):
            raise AccessError(_('Bạn không có quyền xác nhận thông báo này.'))
        if rec.state != 'published':
            raise UserError(_('Thông báo không còn ở trạng thái phát hành để xác nhận.'))
        if not rec.require_ack:
            raise UserError(_('Thông báo này không yêu cầu xác nhận đã đọc.'))

        rrow = self.env['tp.announcement.recipient'].sudo().search([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
        ], limit=1)
        if not rrow:
            raise AccessError(_('Bạn không nằm trong danh sách người nhận cần xác nhận thông báo này.'))

        self.env.cr.execute('SELECT id FROM tp_nguoi_nhan_thong_bao WHERE id = %s FOR UPDATE', [rrow.id])
        token = (ack_token or '').strip() or uuid.uuid4().hex
        Ack = self.env['tp.announcement.ack'].sudo()

        existing_ver = Ack.search([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
            ('version', '=', rec.version),
        ], limit=1)
        existing_tok = Ack.search([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
            ('ack_token', '=', token),
        ], limit=1)
        if existing_ver or existing_tok:
            ack_rec = existing_ver or existing_tok
            return {
                'ok': True,
                'already_acked': True,
                'acked_version': ack_rec.version,
                'acked_at': fmt_dt(self.env, ack_rec.acked_at),
            }

        now = fields.Datetime.now()
        try:
            with self.env.cr.savepoint():
                ack_rec = internal_ctx(Ack).create({
                    'announcement_id': rec.id,
                    'user_id': user.id,
                    'version': rec.version,
                    'acked_at': now,
                    'ack_token': token,
                    'employee_code_snap': rrow.employee_code_snap,
                    'department_name_snap': rrow.department_name_snap,
                })
        except IntegrityError:
            ack_rec = Ack.search([
                ('announcement_id', '=', rec.id),
                ('user_id', '=', user.id),
                ('version', '=', rec.version),
            ], limit=1)
            return {
                'ok': True,
                'already_acked': True,
                'acked_version': ack_rec.version if ack_rec else rec.version,
                'acked_at': fmt_dt(self.env, ack_rec.acked_at) if ack_rec else '',
            }

        r_vals = {
            'ack_version': rec.version,
            'acked_at': now,
            'last_seen_at': now,
        }
        if not rrow.first_seen_at:
            r_vals['first_seen_at'] = now
        if rrow.seen_version < rec.version:
            r_vals['seen_version'] = rec.version
        internal_ctx(rrow).write(r_vals)
        rec._tp_emit_bus_update('announcement_acked', target_user_ids=[user.id], include_admins=True)

        return {
            'ok': True,
            'already_acked': False,
            'acked_version': rec.version,
            'acked_at': fmt_dt(self.env, now),
        }

    # ------------------------------------------------------------------
    # Read-only Data APIs: List, Detail, Tracking, Bell/Home KPI
    # ------------------------------------------------------------------
    @api.model
    def _tp_parse_date_filter(self, raw_val, end_of_day=False):
        if not raw_val:
            return False
        text = str(raw_val).strip()
        try:
            d = datetime.date.fromisoformat(text[:10])
        except ValueError:
            return False
        t = datetime.time(23, 59, 59) if end_of_day else datetime.time(0, 0, 0)
        return datetime.datetime.combine(d, t)

    @api.model
    def _tp_compute_row_flags(self, rec, rrow):
        is_revoked = rec.state == 'revoked'
        is_recipient = bool(rrow)
        is_unread = (rec.state == 'published') and is_recipient and (rrow.seen_version < rec.version)
        req_ver = rec.required_ack_version or (rec.version if rec.require_ack else 0)
        need_ack = (rec.state == 'published') and is_recipient and bool(rec.require_ack) and (rrow.ack_version < req_ver)
        is_acked = is_recipient and bool(rec.require_ack) and (rrow.ack_version >= req_ver)
        return {
            'is_revoked': is_revoked,
            'is_recipient': is_recipient,
            'is_unread': is_unread,
            'need_ack': need_ack,
            'is_acked': is_acked,
        }

    @api.model
    def _tp_plain_excerpt(self, rec, limit=240):
        """Readable one-paragraph excerpt from the sanitized HTML (no markdown-style * markers)."""
        source = rec.body_html or ''
        if source:
            text = html_lib.unescape(re.sub(r'<[^>]+>', ' ', source))
        else:
            text = rec.body or ''
        text = re.sub(r'\s+', ' ', text).strip()
        return text if len(text) <= limit else text[:limit].rstrip() + '…'

    @api.model
    def _tp_audience_label(self, rec, full=False):
        """Short audience description for the issuer/admin tables (never shown to plain recipients)."""
        def _join(names):
            if full or len(names) <= 2:
                return ', '.join(names)
            return f"{', '.join(names[:2])} +{len(names) - 2}"

        if rec.audience_scope == 'company':
            return f'Toàn công ty ({rec.company_id.name})' if full else 'Toàn công ty'
        if rec.audience_scope == 'departments':
            names = rec.target_department_ids.sorted('name').mapped('name')
            suffix = ' (gồm phòng trực thuộc)' if rec.include_child_depts else ''
            return f'Phòng ban: {_join(names) or "—"}{suffix}'
        names = rec.target_user_ids.sorted('name').mapped('name')
        return f'Cá nhân: {_join(names) or "—"}'

    @api.model
    def _tp_serialize_list_card(self, rec, rrow=None, is_admin=False, user=None, takeover_cache=None):
        u = user or self.env.user
        flags = self._tp_compute_row_flags(rec, rrow)
        is_issuer = rec.issuer_user_id.id == u.id
        is_revoked_tombstone = flags['is_revoked'] and (not is_admin) and not is_issuer
        plain_excerpt = (
            f'Thông báo này đã được thu hồi. Lý do: {rec.revoke_reason or "Không còn hiệu lực"}.'
            if is_revoked_tombstone else self._tp_plain_excerpt(rec)
        )
        can_track = is_admin or is_issuer

        recip_rows = rec.recipient_ids.sudo()
        total_recips = len(recip_rows)
        seen_count = sum(1 for r in recip_rows if r.seen_version >= rec.version)
        req_ver = rec.required_ack_version or (rec.version if rec.require_ack else 0)
        acked_count = sum(1 for r in recip_rows if rec.require_ack and r.ack_version >= req_ver)
        now = fields.Datetime.now()
        needs_takeover = bool(is_admin and not is_issuer and takeover_cache is not None
                              and rec._tp_needs_takeover(cache=takeover_cache))

        return {
            'id': rec.id,
            'code': rec.code,
            'name': rec.name,
            'category': rec.category,
            'category_label': CATEGORY_LABELS.get(rec.category, rec.category),
            'priority': rec.priority,
            'priority_label': PRIORITY_LABELS.get(rec.priority, rec.priority),
            'audience_scope': rec.audience_scope,
            'audience_scope_label': SCOPE_LABELS.get(rec.audience_scope, rec.audience_scope),
            'issuer_user_id': rec.issuer_user_id.id,
            'issuer_name': rec.issuer_user_id.name,
            'issuing_department_name': rec.issuing_department_id.name if rec.issuing_department_id else 'Ban điều hành / Chung',
            'state': rec.state,
            'state_label': STATE_LABELS.get(rec.state, rec.state),
            'version': rec.version,
            'is_superseded': rec.state == 'superseded' or (rec.state != 'draft' and rec.version > 1),
            'require_ack': bool(rec.require_ack),
            'ack_deadline': fmt_dt(self.env, rec.ack_deadline) if rec.ack_deadline else '',
            'is_overdue': bool(flags['need_ack'] and rec.ack_deadline and rec.ack_deadline < now),
            'published_at': fmt_dt(self.env, rec.published_at) if rec.published_at else '',
            'updated_at': fmt_dt(self.env, rec.write_date) if rec.write_date else '',
            'created_at': fmt_dt(self.env, rec.create_date) if rec.create_date else '',
            'revoked_at': fmt_dt(self.env, rec.revoked_at) if rec.revoked_at else '',
            'revoke_reason': rec.revoke_reason or '',
            'excerpt': plain_excerpt,
            'attachment_count': 0 if is_revoked_tombstone else len(rec._tp_live_attachments()),
            'audience_label': self._tp_audience_label(rec) if can_track else '',
            'audience_full': self._tp_audience_label(rec, full=True) if can_track else '',
            'is_recipient': flags['is_recipient'],
            'is_unread': flags['is_unread'],
            'is_seen': flags['is_recipient'] and (not flags['is_unread']) and rec.state == 'published',
            'need_ack': flags['need_ack'],
            'is_acked': flags['is_acked'],
            'acked_at': fmt_dt(self.env, rrow.acked_at) if flags['is_acked'] and rrow and rrow.acked_at else '',
            'total_recipients': total_recips,
            'seen_count': seen_count,
            'acked_count': acked_count,
            'scope_summary': rec.scope_summary_snapshot or '',
            'is_issuer': is_issuer,
            'can_manage': rec._tp_can_manage(user=u, lock=False),
            'needs_takeover': needs_takeover,
            'can_takeover': needs_takeover and rec.state == 'draft',
        }

    @api.model
    def _tp_nav_counts(self, user, company, auth):
        """Sidebar badges & visibility. Personal counts never include admin-only visibility."""
        Recip = self.env['tp.announcement.recipient'].sudo()
        rrows = Recip.search([('company_id', '=', company.id), ('user_id', '=', user.id)])
        now = fields.Datetime.now()
        unread = need_ack = overdue = 0
        for rr in rrows:
            a = rr.announcement_id
            if a.state != 'published':
                continue
            f = self._tp_compute_row_flags(a, rr)
            if f['is_unread']:
                unread += 1
            if f['need_ack']:
                need_ack += 1
                if a.ack_deadline and a.ack_deadline < now:
                    overdue += 1
        Ann = self.env['tp.announcement'].sudo()
        own = [('company_id', '=', company.id), ('issuer_user_id', '=', user.id)]
        draft_count = Ann.search_count(own + [('state', '=', 'draft')])
        sent_count = Ann.search_count(own + [('state', '!=', 'draft')])
        nav = {
            'unread_count': unread,
            'need_ack_count': need_ack,
            'overdue_count': overdue,
            'draft_count': draft_count,
            'sent_count': sent_count,
            'can_publish': bool(auth['can_publish']),
            'show_publish_group': bool(auth['can_publish'] or draft_count or sent_count),
            'is_announcement_admin': bool(auth['is_admin']),
            'is_delegated_admin': bool(auth.get('is_delegated_admin')),
            'can_manage_grants': bool(auth['can_manage_grants']),
            'can_view_audit': bool(auth.get('can_view_audit')),
            'has_grant': bool(auth['has_grant']),
            'takeover_count': 0,
        }
        if auth['is_admin']:
            cache = {}
            others = Ann.search([
                ('company_id', '=', company.id),
                ('state', 'in', ('draft', 'published')),
                ('issuer_user_id', '!=', user.id),
            ])
            nav['takeover_count'] = sum(1 for a in others if a._tp_needs_takeover(cache=cache))
        return nav, rrows

    @api.model
    def tp_announcement_nav_data(self):
        """Lightweight sidebar payload (badges + which groups to show)."""
        user = self.env.user
        company = self.env.company
        ok_acct, _c, reason = check_eligible_internal_account(self.env, user, company)
        if not ok_acct:
            raise AccessError(_('Tài khoản hiện tại không đủ điều kiện truy cập: %s.', reason))
        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        nav, _rrows = self._tp_nav_counts(user, company, auth)
        return {'nav': nav, 'authority': auth}

    _LIST_MODES = ('inbox', 'ack', 'drafts', 'sent', 'all')
    _LIST_TABS = {
        'inbox': ('all', 'unread', 'read'),
        'ack': ('pending', 'overdue', 'acked'),
        'drafts': ('all',),
        'sent': ('all', 'active', 'revoked', 'superseded'),
        'all': ('all', 'draft', 'published', 'revoked', 'takeover'),
    }

    @api.model
    def tp_announcement_list_data(self, filters=None):
        """Workspace lists (ANN-ADMIN-003).

        Modes: ``inbox`` (alias ``my``) personal received, ``ack`` personal acknowledgements,
        ``drafts`` / ``sent`` own items, ``all`` company-wide administration (system admin only).
        """
        filters = filters or {}
        user = self.env.user
        company = self.env.company
        ok_acct, _c, reason = check_eligible_internal_account(self.env, user, company)
        if not ok_acct:
            raise AccessError(_('Tài khoản hiện tại không đủ điều kiện truy cập: %s.', reason))

        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        mode = (filters.get('mode') or 'inbox').strip()
        mode = {'my': 'inbox'}.get(mode, mode)
        if mode == 'all' and not auth['is_admin']:
            raise AccessError(_('Chỉ Admin hệ thống (Admin gốc) mới được xem Toàn bộ thông báo.'))
        if mode not in self._LIST_MODES:
            mode = 'inbox'
        is_admin_mode = mode == 'all'

        tab = (filters.get('tab') or '').strip()
        if mode == 'inbox' and not tab:
            legacy = (filters.get('read_state') or 'all').strip()
            tab = legacy if legacy in ('unread', 'read') else 'all'
        if tab not in self._LIST_TABS[mode]:
            tab = self._LIST_TABS[mode][0]

        nav, my_rrows = self._tp_nav_counts(user, company, auth)
        rrow_by_ann_id = {r.announcement_id.id: r for r in my_rrows}
        Ann = self.env['tp.announcement'].sudo()

        if mode in ('inbox', 'ack'):
            domain = [
                ('company_id', '=', company.id),
                ('state', 'in', ('published', 'revoked')),
                ('id', 'in', list(rrow_by_ann_id.keys()) or [0]),
            ]
            if mode == 'ack':
                domain.append(('require_ack', '=', True))
        elif mode == 'drafts':
            domain = [('company_id', '=', company.id), ('issuer_user_id', '=', user.id), ('state', '=', 'draft')]
        elif mode == 'sent':
            domain = [('company_id', '=', company.id), ('issuer_user_id', '=', user.id), ('state', '!=', 'draft')]
        else:
            domain = [('company_id', '=', company.id)]
        candidates = Ann.search(domain, order='published_at desc, id desc')

        q_fold = fold_text((filters.get('search') or '').strip())
        category_f = (filters.get('category') or 'all').strip()
        priority_f = (filters.get('priority') or 'all').strip()
        status_f = (filters.get('status') or 'all').strip()
        scope_f = (filters.get('scope') or 'all').strip()
        issuer_id_f = int(filters.get('issuer_id') or 0)
        dept_id_f = int(filters.get('department_id') or 0)
        ack_state = (filters.get('ack_state') or 'all').strip()
        dt_from = self._tp_parse_date_filter(filters.get('date_from'), end_of_day=False)
        dt_to = self._tp_parse_date_filter(filters.get('date_to'), end_of_day=True)
        page = max(1, int(filters.get('page') or 1))
        page_size = min(50, max(5, int(filters.get('page_size') or 15)))
        now = fields.Datetime.now()
        takeover_cache = {} if is_admin_mode else None

        issuers_seen = {}
        depts_seen = {}
        tab_counts = dict.fromkeys(self._LIST_TABS[mode], 0)
        matched = []
        for rec in candidates:
            issuers_seen[rec.issuer_user_id.id] = rec.issuer_user_id.name
            if rec.issuing_department_id:
                depts_seen[rec.issuing_department_id.id] = rec.issuing_department_id.name
            rrow = rrow_by_ann_id.get(rec.id)
            flags = self._tp_compute_row_flags(rec, rrow)

            if status_f != 'all' and rec.state != status_f:
                continue
            if category_f != 'all' and rec.category != category_f:
                continue
            if priority_f != 'all' and rec.priority != priority_f:
                continue
            if scope_f != 'all' and rec.audience_scope != scope_f:
                continue
            if issuer_id_f and rec.issuer_user_id.id != issuer_id_f:
                continue
            if dept_id_f and rec.issuing_department_id.id != dept_id_f:
                continue
            if (ack_state == 'need_ack' and not flags['need_ack']) or (ack_state == 'acked' and not flags['is_acked']):
                continue
            if ack_state == 'no_ack' and rec.require_ack:
                continue
            cmp_dt = rec.published_at or rec.create_date
            if dt_from and cmp_dt and cmp_dt < dt_from:
                continue
            if dt_to and cmp_dt and cmp_dt > dt_to:
                continue
            if q_fold:
                tombstone = rec.state == 'revoked' and not is_admin_mode and rec.issuer_user_id.id != user.id
                text = (rec.revoke_reason or '') if tombstone else self._tp_plain_excerpt(rec, limit=2000)
                hay = fold_text(' '.join([
                    rec.code or '', rec.name or '', rec.issuer_user_id.name or '',
                    rec.issuing_department_id.name or '', text,
                ]))
                if q_fold not in hay:
                    continue

            # Which in-page tabs this row belongs to (counts ignore the active tab).
            is_overdue = bool(flags['need_ack'] and rec.ack_deadline and rec.ack_deadline < now)
            if mode == 'inbox':
                keys = ['all', 'unread' if flags['is_unread'] else ('read' if rec.state == 'published' else None)]
            elif mode == 'ack':
                keys = ['pending' if flags['need_ack'] else None, 'overdue' if is_overdue else None,
                        'acked' if flags['is_acked'] else None]
            elif mode == 'sent':
                keys = ['all', {'published': 'active', 'revoked': 'revoked'}.get(rec.state),
                        'superseded' if (rec.state == 'superseded' or rec.version > 1) else None]
            elif mode == 'all':
                keys = ['all', rec.state if rec.state in ('draft', 'published', 'revoked') else None,
                        'takeover' if (rec.issuer_user_id.id != user.id
                                       and rec._tp_needs_takeover(cache=takeover_cache)) else None]
            else:
                keys = ['all']
            keys = [k for k in keys if k]
            for k in keys:
                tab_counts[k] = tab_counts.get(k, 0) + 1
            if tab not in keys:
                continue

            if mode == 'ack' and tab in ('pending', 'overdue'):
                deadline = rec.ack_deadline.timestamp() if rec.ack_deadline else float('inf')
                sort_key = (deadline, -rec.id)
            elif mode == 'inbox':
                cmp_ts = cmp_dt.timestamp() if cmp_dt else 0
                sort_key = (0 if flags['is_unread'] else 1, -cmp_ts, -rec.id)
            elif mode == 'drafts':
                sort_key = (-(rec.write_date.timestamp() if rec.write_date else 0), -rec.id)
            else:
                sort_key = (-(cmp_dt.timestamp() if cmp_dt else 0), -rec.id)
            matched.append((sort_key, rec, rrow))

        matched.sort(key=lambda t: t[0])
        total = len(matched)
        max_page = max(1, -(-total // page_size))
        page = min(page, max_page)
        start = (page - 1) * page_size
        # Serialize only the visible page (recipient counters are per row and not needed for others).
        page_items = [
            self._tp_serialize_list_card(
                t[1], rrow=t[2], is_admin=is_admin_mode, user=user, takeover_cache=takeover_cache,
            )
            for t in matched[start:start + page_size]
        ]

        return {
            'mode': mode,
            'tab': tab,
            'tab_counts': tab_counts,
            'items': page_items,
            'total': total,
            'page': page,
            'page_size': page_size,
            'unread_count': nav['unread_count'],
            'need_ack_count': nav['need_ack_count'],
            'nav': nav,
            'can_show_sent_tab': nav['show_publish_group'],
            'authority': auth,
            'filter_options': {
                'categories': [{'key': k, 'label': v} for k, v in CATEGORY_OPTIONS],
                'priorities': [{'key': k, 'label': v} for k, v in PRIORITY_OPTIONS],
                'scopes': [{'key': k, 'label': v} for k, v in SCOPE_OPTIONS],
                'issuers': sorted(
                    [{'id': k, 'name': v} for k, v in issuers_seen.items()],
                    key=lambda x: fold_text(x['name']),
                ),
                'departments': sorted(
                    [{'id': k, 'name': v} for k, v in depts_seen.items()],
                    key=lambda x: fold_text(x['name']),
                ),
            },
        }

    @api.model
    def _tp_target_user_rows(self, rec):
        """Chip data for the composer when a draft is reopened (issuer/admin only)."""
        rows = []
        for u in rec.target_user_ids:
            emp = employee_for_user_in_company(self.env, u, rec.company_id)
            rows.append({
                'user_id': u.id,
                'name': u.name,
                'login': u.login,
                'employee_code': (getattr(emp, 'tp_employee_code', False) or '') if emp else '',
                'department_name': emp.department_id.name if emp and emp.department_id else 'Chưa gắn phòng ban',
            })
        return rows

    @api.model
    def tp_announcement_detail_data(self, ann_id):
        """Pure READ-ONLY detail payload (NEVER mutates seen or ack state!)."""
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy thông báo.'))

        user = self.env.user
        if not rec._tp_can_read(user):
            raise AccessError(_('Bạn không có quyền đọc thông báo này.'))

        auth = effective_publish_authority(self.env, user, company=rec.company_id, lock=False)
        is_admin = auth['is_admin']
        is_issuer = rec.issuer_user_id.id == user.id
        can_see_full_when_revoked = is_admin or is_issuer
        is_revoked_tombstone = (rec.state == 'revoked') and (not can_see_full_when_revoked)

        rrow = self.env['tp.announcement.recipient'].sudo().search([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
        ], limit=1)
        flags = self._tp_compute_row_flags(rec, rrow)

        req_ver = rec.required_ack_version or (rec.version if rec.require_ack else 0)
        had_prev_ack = bool(self.env['tp.announcement.ack'].sudo().search_count([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
            ('version', '<', rec.version),
        ]))

        if is_revoked_tombstone:
            safe_html = f'<p><strong>Thông báo này đã được thu hồi</strong> vào {fmt_dt(self.env, rec.revoked_at)}.</p>'
            if rec.revoke_reason:
                plain_r, html_r = sanitize_announcement_content(f'Lý do thu hồi: {rec.revoke_reason}')
                safe_html += html_r
                plain_body = f'Thông báo này đã được thu hồi. {plain_r}'
            else:
                plain_body = 'Thông báo này đã được thu hồi.'
            attachments = []
            versions = []
        else:
            plain_body = rec.body or ''
            _p, safe_html = sanitize_announcement_content(rec.body or '', rec.body_html or '')
            attachments = rec._tp_serialize_attachments()
            versions = [
                {
                    'id': v.id,
                    'version': v.version,
                    'name': v.name,
                    'priority': v.priority,
                    'priority_label': PRIORITY_LABELS.get(v.priority, v.priority),
                    'body': v.body or '',
                    'body_html': sanitize_announcement_content(v.body or '', v.body_html or '')[1],
                    'change_reason': v.change_reason or '',
                    'major_reack': bool(v.major_reack),
                    'actor_name': v.actor_id.name if v.actor_id else '',
                    'created_at': fmt_dt(self.env, v.created_at),
                    'attachments': [
                        serialize_attachment(va, f'/tp_digital_office/attachment/tp.announcement.version/{v.id}/{va.id}')
                        for va in v.attachment_ids.sudo().sorted('id')
                    ],
                }
                for v in rec.version_ids.sudo().sorted('version', reverse=True)
            ]

        can_view_tracking = rec._tp_is_tracking_allowed(user)
        history_items = []
        if can_view_tracking:
            Hist = self.env['tp.announcement.history']
            history_items = [Hist._tp_serialize_log(h) for h in rec.history_ids.sudo().sorted('id', reverse=True)]
        needs_takeover = bool(is_admin and not is_issuer and rec._tp_needs_takeover())
        can_revise = rec._tp_can_revise_or_revoke(user=user, lock=False)

        my_ack = self.env['tp.announcement.ack'].sudo().search([
            ('announcement_id', '=', rec.id),
            ('user_id', '=', user.id),
            ('version', '=', rec.version),
        ], limit=1)

        excluded_info = []
        if can_view_tracking and rec.excluded_snapshot_json:
            try:
                excluded_info = json.loads(rec.excluded_snapshot_json)
            except (json.JSONDecodeError, TypeError, ValueError):
                excluded_info = []

        return {
            'id': rec.id,
            'code': rec.code,
            'name': rec.name,
            'company_id': rec.company_id.id,
            'company_name': rec.company_id.name,
            'category': rec.category,
            'category_label': CATEGORY_LABELS.get(rec.category, rec.category),
            'priority': rec.priority,
            'priority_label': PRIORITY_LABELS.get(rec.priority, rec.priority),
            'audience_scope': rec.audience_scope,
            'audience_scope_label': SCOPE_LABELS.get(rec.audience_scope, rec.audience_scope),
            'target_user_ids': rec.target_user_ids.ids if can_view_tracking else [],
            'target_department_ids': rec.target_department_ids.ids if can_view_tracking else [],
            'target_users': self._tp_target_user_rows(rec) if can_view_tracking else [],
            'include_child_depts': bool(rec.include_child_depts),
            'issuer_user_id': rec.issuer_user_id.id,
            'issuer_name': rec.issuer_user_id.name,
            'issuing_department_name': rec.issuing_department_id.name if rec.issuing_department_id else 'Ban điều hành / Chung',
            'state': rec.state,
            'state_label': STATE_LABELS.get(rec.state, rec.state),
            'version': rec.version,
            'required_ack_version': req_ver,
            'require_ack': bool(rec.require_ack),
            'ack_deadline': fmt_dt(self.env, rec.ack_deadline) if rec.ack_deadline else '',
            'ack_deadline_iso': fmt_dt_iso(self.env, rec.ack_deadline),
            'effective_date': rec.effective_date.strftime('%d/%m/%Y') if rec.effective_date else '',
            'published_at': fmt_dt(self.env, rec.published_at) if rec.published_at else '',
            'last_revised_at': fmt_dt(self.env, rec.last_revised_at) if rec.last_revised_at else '',
            'last_revised_by_name': rec.last_revised_by_id.name if rec.last_revised_by_id else '',
            'revoked_at': fmt_dt(self.env, rec.revoked_at) if rec.revoked_at else '',
            'revoked_by_name': rec.revoked_by_id.name if rec.revoked_by_id else '',
            'revoke_reason': rec.revoke_reason or '',
            'is_revoked_tombstone': is_revoked_tombstone,
            'body': plain_body,
            'body_html': safe_html,
            'attachments': attachments,
            'versions': versions,
            'history': history_items,
            'excluded_recipients': excluded_info,
            'scope_summary': rec.scope_summary_snapshot or '',
            'is_recipient': flags['is_recipient'],
            'is_unread': flags['is_unread'],
            'is_seen': bool(rrow and rrow.seen_version >= rec.version),
            'seen_at': fmt_dt(self.env, rrow.last_seen_at) if rrow and rrow.last_seen_at and rrow.seen_version >= rec.version else '',
            'need_ack': flags['need_ack'],
            'is_acked': flags['is_acked'],
            'acked_at': fmt_dt(self.env, my_ack.acked_at) if my_ack else (fmt_dt(self.env, rrow.acked_at) if flags['is_acked'] and rrow and rrow.acked_at else ''),
            'had_previous_version_ack': had_prev_ack,
            'can_manage': rec._tp_can_manage(user=user, lock=False),
            'is_issuer': is_issuer,
            'can_edit_draft': rec.state == 'draft' and is_issuer and rec._tp_can_manage(user=user, lock=False),
            'can_revise': can_revise,
            'can_revoke': can_revise,
            'is_intervention': bool(can_revise and not is_issuer),
            'needs_takeover': needs_takeover,
            'can_takeover': needs_takeover and rec.state == 'draft',
            'is_admin_view': bool(is_admin and not is_issuer and not flags['is_recipient']),
            'can_view_tracking': can_view_tracking,
            'authority': auth,
            'limits': public_limits(),
            'audience_label': self._tp_audience_label(rec) if can_view_tracking else '',
        }

    @api.model
    def tp_get_recipient_tracking(self, ann_id, filters=None):
        """Paginated & filtered recipient seen/ack tracking (Sender/Admin ONLY!)."""
        rec = self.sudo().browse(int(ann_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy thông báo.'))
        if not rec._tp_is_tracking_allowed(self.env.user):
            raise AccessError(_('Chỉ người phát hành hoặc Quản trị viên mới được xem báo cáo tiếp nhận của người nhận.'))

        filters = filters or {}
        q_fold = fold_text((filters.get('search') or '').strip())
        dept_filter = (filters.get('department') or 'all').strip()
        seen_filter = (filters.get('seen_status') or 'all').strip()
        ack_filter = (filters.get('ack_status') or 'all').strip()
        page = max(1, int(filters.get('page') or 1))
        page_size = min(100, max(5, int(filters.get('page_size') or 20)))

        rrows = self.env['tp.announcement.recipient'].sudo().search([
            ('announcement_id', '=', rec.id),
        ], order='user_name_snap asc, id asc')

        req_ver = rec.required_ack_version or (rec.version if rec.require_ack else 0)
        depts = sorted({r.department_name_snap for r in rrows if r.department_name_snap})

        total_recips = len(rrows)
        seen_count = 0
        acked_count = 0
        unacked_users_compat = []
        matched = []

        for r in rrows:
            is_seen = r.seen_version >= rec.version
            is_acked = bool(rec.require_ack) and (r.ack_version >= req_ver)
            if is_seen:
                seen_count += 1
            if is_acked:
                acked_count += 1
            elif rec.require_ack:
                unacked_users_compat.append({
                    'user_id': r.user_id.id,
                    'name': r.user_name_snap,
                    'employee_code': r.employee_code_snap or '',
                    'department_name': r.department_name_snap or '',
                })

            if dept_filter != 'all' and r.department_name_snap != dept_filter:
                continue
            if (seen_filter == 'seen' and not is_seen) or (seen_filter == 'unseen' and is_seen):
                continue
            if (ack_filter == 'acked' and not is_acked) or (ack_filter == 'unacked' and (is_acked or not rec.require_ack)):
                continue

            if q_fold:
                hay = fold_text(f'{r.user_name_snap} {r.employee_code_snap or ""} {r.department_name_snap or ""}')
                if q_fold not in hay:
                    continue

            matched.append({
                'id': r.id,
                'user_id': r.user_id.id,
                'user_name': r.user_name_snap,
                'employee_code': r.employee_code_snap or '',
                'department_name': r.department_name_snap or '',
                'seen': is_seen,
                'seen_version': r.seen_version,
                'seen_at': fmt_dt(self.env, r.last_seen_at) if r.last_seen_at else '',
                'first_seen_at': fmt_dt(self.env, r.first_seen_at) if r.first_seen_at else '',
                'require_ack': bool(rec.require_ack),
                'acked': is_acked,
                'ack_version': r.ack_version,
                'acked_at': fmt_dt(self.env, r.acked_at) if is_acked and r.acked_at else '',
            })

        total_filtered = len(matched)
        start = (page - 1) * page_size
        return {
            'announcement_id': rec.id,
            'version': rec.version,
            'require_ack': bool(rec.require_ack),
            'total_recipients': total_recips,
            'seen_count': seen_count,
            'unseen_count': max(0, total_recips - seen_count),
            'acked_count': acked_count,
            'unacked_count': max(0, total_recips - acked_count) if rec.require_ack else 0,
            'total': total_filtered,
            'page': page,
            'page_size': page_size,
            'items': matched[start:start + page_size],
            'department_options': depts,
            'unacked_users': unacked_users_compat,
        }

    @api.model
    def tp_get_ack_tracking(self, ann_id):
        """Backward-compatible wrapper around tp_get_recipient_tracking."""
        return self.tp_get_recipient_tracking(ann_id, filters={'page_size': 100})

    @api.model
    def tp_announcement_bell_data(self, limit=8):
        """Lightweight summary for Home KPI card & Common Notification Bell."""
        user = self.env.user
        company = self.env.company
        ok_acct, _c, _r = check_eligible_internal_account(self.env, user, company)
        if not ok_acct:
            return {
                'unread_count': 0,
                'need_ack_count': 0,
                'total_received': 0,
                'items': [],
                'can_publish': False,
            }

        auth = effective_publish_authority(self.env, user, company=company, lock=False)
        rrows = self.env['tp.announcement.recipient'].sudo().search([
            ('company_id', '=', company.id),
            ('user_id', '=', user.id),
        ])

        unread_count = 0
        need_ack_count = 0
        pub_rows = []
        for rr in rrows:
            ann = rr.announcement_id
            if ann.state != 'published':
                continue
            flags = self._tp_compute_row_flags(ann, rr)
            if flags['is_unread']:
                unread_count += 1
            if flags['need_ack']:
                need_ack_count += 1
            pub_rows.append((flags['is_unread'], ann.published_at or ann.create_date, ann.id, ann, flags))

        pub_rows.sort(key=lambda t: (0 if t[0] else 1, -(t[1].timestamp() if t[1] else 0), -t[2]))
        items = []
        for _u, _dt, _id, ann, flags in pub_rows[:max(1, min(20, int(limit or 8)))]:
            items.append({
                'id': ann.id,
                'code': ann.code,
                'name': ann.name,
                'priority': ann.priority,
                'priority_label': PRIORITY_LABELS.get(ann.priority, ann.priority),
                'issuer_name': ann.issuer_user_id.name,
                'issuing_department_name': ann.issuing_department_id.name if ann.issuing_department_id else '',
                'published_at': fmt_dt(self.env, ann.published_at) if ann.published_at else '',
                'is_unread': flags['is_unread'],
                'need_ack': flags['need_ack'],
                'url': f'/app/van-phong-so/thong-bao/{ann.id}',
            })

        return {
            'unread_count': unread_count,
            'need_ack_count': need_ack_count,
            'total_received': len(pub_rows),
            'items': items,
            'can_publish': auth['can_publish'],
        }

    @api.model
    def tp_announcement_kpi_summary(self, company_id=None):
        """Company-scoped KPI summary consumed dynamically by tp_web_home without circular dependency."""
        company = self.env['res.company'].sudo().browse(int(company_id)).exists() if company_id else self.env.company
        user = self.env.user
        ok_acct, _c, _r = check_eligible_internal_account(self.env, user, company)
        if not ok_acct:
            return {'unread_count': 0, 'need_ack_count': 0, 'total_received': 0}

        rrows = self.env['tp.announcement.recipient'].sudo().search([
            ('company_id', '=', company.id),
            ('user_id', '=', user.id),
        ])
        unread = 0
        need_ack = 0
        total = 0
        for rr in rrows:
            ann = rr.announcement_id
            if ann.state != 'published':
                continue
            total += 1
            if rr.seen_version < ann.version:
                unread += 1
            req_ver = ann.required_ack_version or (ann.version if ann.require_ack else 0)
            if ann.require_ack and rr.ack_version < req_ver:
                need_ack += 1

        return {
            'unread_count': unread,
            'need_ack_count': need_ack,
            'total_received': total,
        }


class TpAnnouncementRecipient(models.Model):
    """Snapshot danh sách người nhận tại thời điểm phát hành."""

    _name = 'tp.announcement.recipient'
    _table = 'tp_nguoi_nhan_thong_bao'
    _description = 'Người nhận thông báo (Snapshot)'
    _order = 'id asc'

    announcement_id = fields.Many2one('tp.announcement', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='announcement_id.company_id', store=True, index=True)
    user_id = fields.Many2one('res.users', string='Tài khoản nhận', required=True, index=True)
    user_name_snap = fields.Char(string='Họ tên khi phát', required=True)
    employee_id = fields.Many2one('hr.employee', string='Nhân viên')
    employee_code_snap = fields.Char(string='Mã nhân viên khi phát')
    employee_name_snap = fields.Char(string='Tên nhân viên khi phát')
    department_id = fields.Many2one('hr.department', string='Phòng ban khi phát')
    department_name_snap = fields.Char(string='Tên phòng ban khi phát', required=True)
    seen_version = fields.Integer(string='Phiên bản đã xem', default=0, index=True)
    first_seen_at = fields.Datetime(string='Xem lần đầu lúc')
    last_seen_at = fields.Datetime(string='Đã xem lúc')
    ack_version = fields.Integer(string='Phiên bản đã xác nhận', default=0, index=True)
    acked_at = fields.Datetime(string='Xác nhận lúc')
    migration_note = fields.Char(string='Ghi chú migration')

    _ann_user_uniq = models.Constraint(
        'UNIQUE(announcement_id, user_id)',
        'Mỗi tài khoản chỉ nằm một lần trong danh sách người nhận của thông báo.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal_env(self.env):
            raise AccessError(_('Không thể tạo trực tiếp bản ghi người nhận thông báo.'))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal_env(self.env):
            raise AccessError(_('Không thể sửa trực tiếp trạng thái người nhận thông báo.'))
        return super().write(vals)

    def unlink(self):
        if not is_internal_env(self.env):
            raise UserError(_('Không thể xóa danh sách người nhận đã chốt của thông báo.'))
        return super().unlink()


class TpAnnouncementAck(models.Model):
    """Lịch sử xác nhận đã đọc theo từng phiên bản (bất biến)."""

    _name = 'tp.announcement.ack'
    _table = 'tp_xac_nhan_doc_thong_bao'
    _description = 'Xác nhận đã đọc thông báo theo phiên bản'
    _order = 'acked_at desc, id desc'

    announcement_id = fields.Many2one('tp.announcement', required=True, ondelete='cascade', index=True)
    user_id = fields.Many2one('res.users', required=True, index=True)
    version = fields.Integer(required=True)
    acked_at = fields.Datetime(required=True)
    ack_token = fields.Char(index=True)
    employee_code_snap = fields.Char(string='Mã nhân viên lúc xác nhận')
    department_name_snap = fields.Char(string='Phòng ban lúc xác nhận')

    _user_version_uniq = models.Constraint(
        'UNIQUE(announcement_id, user_id, version)',
        'Mỗi nhân sự chỉ xác nhận một lần cho mỗi phiên bản thông báo.',
    )
    _ack_token_uniq = models.Constraint(
        'UNIQUE(announcement_id, user_id, ack_token)',
        'Thao tác xác nhận đã đọc đã được ghi nhận.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal_env(self.env):
            raise AccessError(_('Vui lòng xác nhận đã đọc qua nút Xác nhận trên thông báo.'))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal_env(self.env):
            raise AccessError(_('Lịch sử xác nhận đã đọc không được phép chỉnh sửa.'))
        return super().write(vals)

    def unlink(self):
        if not is_internal_env(self.env):
            raise UserError(_('Không được phép xóa lịch sử xác nhận đã đọc.'))
        return super().unlink()


class TpAnnouncementVersion(models.Model):
    """Bản chụp bất biến từng phiên bản nội dung & tài liệu của thông báo."""

    _name = 'tp.announcement.version'
    _table = 'tp_phien_ban_thong_bao'
    _description = 'Phiên bản thông báo nội bộ'
    _order = 'version desc, id desc'

    announcement_id = fields.Many2one('tp.announcement', required=True, ondelete='cascade', index=True)
    version = fields.Integer(required=True)
    name = fields.Char(required=True)
    category = fields.Selection(CATEGORY_OPTIONS, required=True)
    priority = fields.Selection(PRIORITY_OPTIONS, default='normal', required=True)
    body = fields.Text(required=True)
    body_html = fields.Text()
    require_ack = fields.Boolean(default=False)
    ack_deadline = fields.Datetime()
    major_reack = fields.Boolean(default=False)
    change_reason = fields.Text()
    actor_id = fields.Many2one('res.users', string='Người thực hiện')
    created_at = fields.Datetime(required=True, default=fields.Datetime.now)
    is_legacy_snapshot = fields.Boolean(default=False)
    attachment_meta_json = fields.Text()
    attachment_ids = fields.Many2many(
        'ir.attachment', 'tp_lk_phien_ban_thong_bao_tep', 'version_id', 'attachment_id',
        string='Tệp đính kèm phiên bản',
    )

    _ann_ver_uniq = models.Constraint(
        'UNIQUE(announcement_id, version)',
        'Số phiên bản của thông báo phải là duy nhất.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal_env(self.env):
            raise AccessError(_('Phiên bản thông báo chỉ được tạo qua quy trình phát hành/cập nhật.'))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal_env(self.env):
            raise AccessError(_('Không thể sửa lịch sử phiên bản thông báo.'))
        return super().write(vals)

    def unlink(self):
        if not is_internal_env(self.env):
            raise UserError(_('Không thể xóa lịch sử phiên bản thông báo.'))
        return super().unlink()


class TpAnnouncementHistory(models.Model):
    """Nhật ký phát hành, cập nhật, thu hồi, can thiệp, tiếp quản và sổ cấp quyền (bất biến)."""

    _name = 'tp.announcement.history'
    _table = 'tp_lich_su_thong_bao'
    _description = 'Lịch sử thao tác thông báo'
    _order = 'id desc'

    # Optional since ANN-ADMIN-003: grant-ledger entries have no announcement. ``set null`` keeps the
    # log row (with its object label) even if a taken-over draft is later deleted by its owner.
    announcement_id = fields.Many2one('tp.announcement', ondelete='set null', index=True)
    company_id = fields.Many2one('res.company', string='Công ty', index=True)
    grant_id = fields.Many2one('tp.announcement.grant', string='Bản cấp quyền', ondelete='set null', index=True)
    subject_user_id = fields.Many2one('res.users', string='Người liên quan')
    object_label = fields.Char(string='Đối tượng')
    action_type = fields.Selection(HISTORY_ACTION_OPTIONS, required=True, index=True)
    version = fields.Integer(default=1)
    actor_id = fields.Many2one('res.users', string='Người thực hiện', index=True)
    actor_name_snap = fields.Char(string='Tên người thực hiện')
    created_at = fields.Datetime(required=True, default=fields.Datetime.now, index=True)
    reason = fields.Text()
    summary = fields.Char()
    detail = fields.Text(string='Thay đổi')

    @api.model
    def _tp_log(self, action_type, actor=None, company=None, announcement=None, grant=None,
                subject_user=None, object_label='', reason='', summary='', detail=''):
        """Append one immutable log row (trusted backend callers only)."""
        u = actor or self.env.user
        comp = company or (announcement and announcement.company_id) or (grant and grant.company_id) or self.env.company
        if announcement and not object_label:
            object_label = ' · '.join(p for p in (announcement.code or '', announcement.name or '') if p)
        return internal_ctx(self.sudo()).create({
            'announcement_id': announcement.id if announcement else False,
            'company_id': comp.id if comp else False,
            'grant_id': grant.id if grant else False,
            'subject_user_id': subject_user.id if subject_user else False,
            'object_label': (object_label or '')[:250],
            'action_type': action_type,
            'version': announcement.version if announcement else 0,
            'actor_id': u.id,
            'actor_name_snap': u.name,
            'created_at': fields.Datetime.now(),
            'reason': (reason or '').strip(),
            'summary': (summary or '').strip()[:250],
            'detail': (detail or '').strip(),
        })

    @api.model
    def _tp_serialize_log(self, h):
        ann = h.announcement_id
        return {
            'id': h.id,
            'action_type': h.action_type,
            'action_label': HISTORY_ACTION_LABELS.get(h.action_type, h.action_type),
            'action_group': 'grant' if (h.action_type or '').startswith('grant_') else 'announcement',
            'version': h.version,
            'actor_id': h.actor_id.id or False,
            'actor_name': h.actor_name_snap or (h.actor_id.name if h.actor_id else ''),
            'created_at': fmt_dt(self.env, h.created_at),
            'reason': h.reason or '',
            'summary': h.summary or '',
            'detail': h.detail or '',
            'object_label': h.object_label or (' · '.join(p for p in (ann.code or '', ann.name or '') if p) if ann else ''),
            'announcement_id': ann.id or False,
            'grant_id': h.grant_id.id or False,
            'subject_user_name': h.subject_user_id.name if h.subject_user_id else '',
        }

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal_env(self.env):
            raise AccessError(_('Nhật ký thao tác thông báo không thể tạo thủ công.'))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal_env(self.env):
            raise AccessError(_('Nhật ký thao tác thông báo không được phép chỉnh sửa.'))
        return super().write(vals)

    def unlink(self):
        if not is_internal_env(self.env):
            raise UserError(_('Không được phép xóa nhật ký thao tác thông báo.'))
        return super().unlink()
