"""Readable audit descriptions, cascade deduplication and password-confirmed removal from the working list."""
from collections import defaultdict
import re
from zoneinfo import ZoneInfo

from markupsafe import Markup, escape

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from odoo.addons.tp_organization.models.employee_audit import TpHrEmployeeAudit

_HIDE = object()
_VN_TZ = ZoneInfo('Asia/Ho_Chi_Minh')
_TECH_REASON = re.compile(r'^Cập nhật tài khoản/hồ sơ qua [a-z_.]+ #\d+$')
_PUNCT_ONLY_REASON = re.compile(r'^[\s.,;:\-_]*$')
_AUDIT_MODEL_PRIO = {
    'hr.employee': 5,
    'res.users': 4,
    'hr.version': 3,
    'resource.resource': 2,
    'res.partner': 1,
}
_LABELS = {
    'name': 'họ và tên', 'login': 'tên đăng nhập', 'email': 'email', 'phone': 'số điện thoại',
    'mobile': 'điện thoại di động', 'active': 'tình trạng tài khoản', 'tp_hr_locked': 'khóa tài khoản',
    'department_id': 'phòng ban', 'job_id': 'chức vụ', 'job_title': 'chức danh',
    'company_id': 'công ty', 'company_ids': 'phạm vi công ty', 'lang': 'ngôn ngữ', 'tz': 'múi giờ',
    'user_id': 'tài khoản của nhân viên', 'partner_id': 'liên hệ tài khoản',
    'resource_id': 'liên kết hồ sơ làm việc', 'employee_id': 'liên kết nhân viên',
    'work_contact_id': 'liên hệ công việc', 'work_email': 'email công việc',
    'work_phone': 'điện thoại công việc', 'mobile_phone': 'điện thoại di động',
    'parent_id': 'quản lý trực tiếp', 'work_location_id': 'nơi làm việc',
    'tp_employment_kind': 'loại hình lao động', 'signature': 'chữ ký email',
    'private_phone': 'điện thoại cá nhân', 'private_email': 'email cá nhân',
    'private_street': 'địa chỉ thường trú', 'private_street2': 'địa chỉ chi tiết',
    'private_city': 'tỉnh / thành phố', 'private_state_id': 'tỉnh / thành',
    'private_country_id': 'quốc gia', 'emergency_contact': 'người liên hệ khẩn cấp',
    'emergency_phone': 'SĐT liên hệ khẩn cấp', 'marital': 'tình trạng hôn nhân',
    'spouse_complete_name': 'họ tên vợ / chồng', 'spouse_birthdate': 'ngày sinh vợ / chồng',
    'children': 'số con', 'sex': 'giới tính', 'birthday': 'ngày sinh',
    'place_of_birth': 'nơi sinh', 'country_of_birth': 'quốc gia sinh',
    'identification_id': 'số CCCD / CMND', 'ssnid': 'mã số BHXH', 'passport_id': 'số hộ chiếu',
    'certificate': 'trình độ học vấn', 'study_field': 'chuyên ngành', 'study_school': 'trường đào tạo',
    'distance_home_work': 'khoảng cách đi làm', 'additional_note': 'ghi chú bổ sung',
    'tp_personal_defaults_confirmed': 'xác nhận thông tin cá nhân',
}
_RELATIONAL_MODELS = {
    'department_id': 'hr.department',
    'job_id': 'hr.job',
    'company_id': 'res.company',
    'company_ids': 'res.company',
    'user_id': 'res.users',
    'partner_id': 'res.partner',
    'work_contact_id': 'res.partner',
    'parent_id': 'hr.employee',
    'employee_id': 'hr.employee',
    'work_location_id': 'hr.work.location',
    'private_country_id': 'res.country',
    'private_state_id': 'res.country.state',
}
_SELECTION_TRANSLATIONS = {
    'single': 'Độc thân',
    'married': 'Đã kết hôn',
    'cohabitant': 'Sống chung',
    'widower': 'Góa',
    'divorced': 'Ly hôn',
    'male': 'Nam',
    'female': 'Nữ',
    'other': 'Khác',
    'graduate': 'Đại học',
    'bachelor': 'Cử nhân / Kỹ sư',
    'master': 'Thạc sĩ',
    'doctor': 'Tiến sĩ',
    'long_term': 'Dài hạn',
    'short_term': 'Ngắn hạn',
    'outsourced': 'Thuê ngoài / Khoán',
}


def _person_bucket_key(emp_ref, acc_ref, row_id, acc_to_emp):
    eff_emp = emp_ref or (acc_to_emp.get(acc_ref, 0) if acc_ref else 0)
    if eff_emp:
        return f'emp:{eff_emp}'
    if acc_ref:
        return f'usr:{acc_ref}'
    return f'id:{row_id}'


class AuditCleanup(models.Model):
    _inherit = 'tp.hr.employee.audit'

    active = fields.Boolean(default=True, readonly=True)
    hidden_by_id = fields.Many2one('res.users', readonly=True, ondelete='set null')
    hidden_at = fields.Datetime(readonly=True)
    time_display = fields.Char('Thời gian', compute='_compute_time_display')
    person_display = fields.Char('Nhân viên', compute='_compute_person_display')
    reason_display = fields.Text('Nội dung thay đổi', compute='_compute_reason_display')
    change_details_html = fields.Html(
        'Chi tiết thay đổi',
        compute='_compute_change_details_html',
        sanitize=False,
    )

    @api.depends('create_date')
    def _compute_time_display(self):
        for row in self:
            if not row.create_date:
                row.time_display = ''
                continue
            dt_utc = row.create_date.replace(tzinfo=ZoneInfo('UTC'))
            row.time_display = dt_utc.astimezone(_VN_TZ).strftime('%d/%m/%Y %H:%M')

    @api.depends('employee_name', 'account_ref', 'account_login')
    def _compute_person_display(self):
        missing_acc_ids = list({
            int(r.account_ref)
            for r in self
            if not (r.employee_name or '').strip() and r.account_ref
        })
        user_names = {}
        if missing_acc_ids:
            users = self.env['res.users'].sudo().with_context(active_test=False).browse(missing_acc_ids).exists()
            user_names = {u.id: (u.name or u.login or '') for u in users}
        for row in self:
            name = (row.employee_name or '').strip()
            if not name and row.account_ref:
                name = (user_names.get(int(row.account_ref)) or '').strip()
            if not name and row.account_login:
                name = row.account_login.strip()
            row.person_display = name or '—'

    def _merged_profile_snapshots_by_id(self):
        """Return merged snapshot dicts across same-transaction cascade siblings (including hidden ones)."""
        profile_rows = [r for r in self if r.action == 'account_profile_change']
        if not profile_rows:
            return {}
        timestamps = list({r.create_date for r in profile_rows if r.create_date})
        sibling_by_ts = defaultdict(list)
        if timestamps:
            siblings = self.sudo().with_context(active_test=False).search_read(
                [
                    ('action', '=', 'account_profile_change'),
                    ('create_date', 'in', timestamps),
                ],
                ['id', 'create_date', 'company_id', 'actor_id', 'employee_ref', 'account_ref', 'snapshot'],
            )
            for s in siblings:
                comp_id = s['company_id'][0] if isinstance(s['company_id'], (list, tuple)) else (s['company_id'] or 0)
                act_id = s['actor_id'][0] if isinstance(s['actor_id'], (list, tuple)) else (s['actor_id'] or 0)
                sibling_by_ts[(s['create_date'], comp_id, act_id)].append(s)

        acc_maps = {}
        grouped = defaultdict(list)
        for ts_key, items in sibling_by_ts.items():
            acc_to_emp = {
                int(it['account_ref']): int(it['employee_ref'])
                for it in items
                if it.get('account_ref') and it.get('employee_ref')
            }
            acc_maps[ts_key] = acc_to_emp
            for it in items:
                pkey = _person_bucket_key(
                    int(it.get('employee_ref') or 0),
                    int(it.get('account_ref') or 0),
                    it['id'],
                    acc_to_emp,
                )
                grouped[(ts_key, pkey)].append(it)

        result = {}
        for row in profile_rows:
            own_snap = dict(row.snapshot or {})
            if not row.create_date:
                result[row.id] = own_snap
                continue
            ts_key = (row.create_date, row.company_id.id or 0, row.actor_id.id or 0)
            acc_to_emp = acc_maps.get(ts_key, {})
            pkey = _person_bucket_key(row.employee_ref or 0, row.account_ref or 0, row.id, acc_to_emp)
            cluster = grouped.get((ts_key, pkey))
            if not cluster or len(cluster) <= 1:
                result[row.id] = own_snap
                continue
            ordered = sorted(
                cluster,
                key=lambda it: (
                    _AUDIT_MODEL_PRIO.get((it.get('snapshot') or {}).get('model', ''), 0),
                    it['id'],
                ),
            )
            merged_changes = {}
            image_changed = False
            credential_changed = False
            primary_model = own_snap.get('model', '')
            for it in ordered:
                snap = it.get('snapshot') or {}
                image_changed = image_changed or bool(snap.get('image_changed'))
                credential_changed = credential_changed or bool(snap.get('credential_changed'))
                if snap.get('model'):
                    primary_model = snap['model']
                for k, diff in (snap.get('changes') or {}).items():
                    if k.startswith('image_') or k == 'tp_personal_defaults_confirmed':
                        continue
                    if k not in merged_changes:
                        merged_changes[k] = dict(diff) if isinstance(diff, dict) else {'before': None, 'after': diff}
                    elif isinstance(diff, dict):
                        # Higher-priority items come later in `ordered`, so their `before` is more authoritative.
                        merged_changes[k]['before'] = diff.get('before')
                        merged_changes[k]['after'] = diff.get('after')
            for primary_field, synced_field in (
                ('work_email', 'email'),
                ('work_phone', 'phone'),
                ('mobile_phone', 'mobile'),
            ):
                if (
                    primary_field in merged_changes
                    and synced_field in merged_changes
                    and merged_changes[synced_field].get('after') == merged_changes[primary_field].get('after')
                ):
                    merged_changes.pop(synced_field, None)
            result[row.id] = {
                **own_snap,
                'model': primary_model,
                'changes': merged_changes,
                'image_changed': image_changed,
                'credential_changed': credential_changed,
            }
        return result

    def _field_label(self, key, model_name=''):
        label = _LABELS.get(key)
        if label:
            return label
        model = self.env.get(model_name or '')
        field = model._fields.get(key) if model is not None else None
        return field.string if field else 'thông tin hồ sơ'

    @api.depends('reason', 'snapshot', 'action')
    def _compute_reason_display(self):
        merged_map = self._merged_profile_snapshots_by_id()
        for row in self:
            raw_reason = (row.reason or '').strip()
            if row.action != 'account_profile_change' or not _TECH_REASON.fullmatch(raw_reason):
                if _PUNCT_ONLY_REASON.fullmatch(raw_reason):
                    if row.action == 'account_lock':
                        login_note = f' ({row.account_login})' if row.account_login else ''
                        row.reason_display = f'Khóa tài khoản đăng nhập{login_note}.'
                    elif row.action == 'account_unlock':
                        login_note = f' ({row.account_login})' if row.account_login else ''
                        row.reason_display = f'Mở khóa tài khoản đăng nhập{login_note}.'
                    else:
                        row.reason_display = raw_reason or '—'
                else:
                    row.reason_display = row.reason
                continue
            data = merged_map.get(row.id) if row.id else (row.snapshot or {})
            if data is None:
                data = row.snapshot or {}
            changes = data.get('changes') or {}
            labels = []
            for key in changes:
                if key.startswith('image_') or key == 'tp_personal_defaults_confirmed':
                    continue
                label = self._field_label(key, data.get('model', ''))
                if label not in labels:
                    labels.append(label)
            if data.get('image_changed') and 'ảnh đại diện' not in labels:
                labels.append('ảnh đại diện')
            if data.get('credential_changed') and 'thông tin đăng nhập hoặc xác thực' not in labels:
                labels.append('thông tin đăng nhập hoặc xác thực')
            row.reason_display = (
                'Cập nhật ' + ', '.join(labels) + '.'
                if labels
                else 'Đồng bộ thông tin giữa hồ sơ nhân viên và tài khoản.'
            )

    def _format_audit_value(self, key, val):
        if isinstance(val, bool):
            if key == 'active':
                return 'Đang hoạt động' if val else 'Ngừng hoạt động'
            if key == 'tp_hr_locked':
                return 'Đã khóa' if val else 'Không khóa'
            if val is True:
                return 'Có'
        if val is None or val is False or val == '' or val == []:
            return 'Chưa khai báo'
        rel_model = _RELATIONAL_MODELS.get(key)
        if rel_model and rel_model in self.env:
            ids = [int(x) for x in val if isinstance(x, int) or (isinstance(x, str) and x.isdigit())] if isinstance(val, list) else (
                [int(val)] if isinstance(val, int) else []
            )
            if not ids:
                return 'Chưa khai báo'
            recs = self.env[rel_model].sudo().with_context(active_test=False).browse(ids).exists()
            names = [r.display_name or getattr(r, 'name', '') or f'#{r.id}' for r in recs]
            return ', '.join(names) if names else ', '.join(f'#{i}' for i in ids)
        if isinstance(val, list):
            return ', '.join(str(x) for x in val) if val else 'Chưa khai báo'
        sval = str(val)
        return _SELECTION_TRANSLATIONS.get(sval, sval)

    @api.depends('reason', 'snapshot', 'action', 'employee_code', 'new_code', 'account_login')
    def _compute_change_details_html(self):
        merged_map = self._merged_profile_snapshots_by_id()
        for row in self:
            diff_rows = []
            snap = merged_map.get(row.id, row.snapshot or {}) if row.action == 'account_profile_change' else (row.snapshot or {})

            if row.action == 'account_profile_change':
                changes = snap.get('changes') or {}
                model_name = snap.get('model', '')
                for key, diff in changes.items():
                    if key.startswith('image_') or key == 'tp_personal_defaults_confirmed':
                        continue
                    label = self._field_label(key, model_name).capitalize()
                    before_txt = self._format_audit_value(key, diff.get('before') if isinstance(diff, dict) else None)
                    after_txt = self._format_audit_value(key, diff.get('after') if isinstance(diff, dict) else diff)
                    diff_rows.append((label, before_txt, after_txt))
                if snap.get('image_changed'):
                    diff_rows.append(('Ảnh đại diện', 'Ảnh trước đó', 'Đã cập nhật ảnh mới'))
                if snap.get('credential_changed'):
                    diff_rows.append(('Bảo mật đăng nhập', 'Đã thiết lập', 'Đã cập nhật mật khẩu / xác thực'))
            elif row.action == 'login_change':
                old_login = snap.get('old_login') or '—'
                new_login = snap.get('new_login') or row.account_login or '—'
                diff_rows.append(('Tên đăng nhập', str(old_login), str(new_login)))
            elif row.action == 'code_correction':
                diff_rows.append(('Mã nhân viên', row.employee_code or '—', row.new_code or '—'))
            elif row.action in ('account_lock', 'account_unlock'):
                before_state = 'Đã khóa' if (snap.get('before') or {}).get('tp_hr_locked') else 'Đang hoạt động'
                after_state = 'Đã khóa' if row.action == 'account_lock' else 'Đang hoạt động'
                diff_rows.append(('Trạng thái tài khoản', before_state, after_state))
            elif row.action == 'department_transfer':
                old_dept = self._format_audit_value('department_id', (snap.get('before') or {}).get('department'))
                new_dept = self._format_audit_value('department_id', (snap.get('after') or {}).get('department'))
                diff_rows.append(('Phòng ban', old_dept, new_dept))
            elif row.action == 'role_change':
                role_map = {'head': 'Trưởng phòng', 'staff': 'Nhân viên'}
                new_role = role_map.get(snap.get('new_role'), snap.get('new_role') or 'Đã cập nhật')
                diff_rows.append(('Vai trò nghiệp vụ', 'Trước khi đổi', str(new_role)))

            if not diff_rows:
                row.change_details_html = Markup(
                    '<div class="o_tp_ant_diff_empty">Không có trường dữ liệu chi tiết bổ sung.</div>'
                )
                continue

            body_parts = []
            for label, before_val, after_val in diff_rows:
                body_parts.append(
                    Markup(
                        '<tr>'
                        '<td class="o_tp_ant_diff_field">{label}</td>'
                        '<td class="o_tp_ant_diff_before">{before}</td>'
                        '<td class="o_tp_ant_diff_after">{after}</td>'
                        '</tr>'
                    ).format(
                        label=escape(label),
                        before=escape(before_val),
                        after=escape(after_val),
                    )
                )
            row.change_details_html = Markup(
                '<div class="o_tp_ant_diff_wrap">'
                '<table class="o_tp_ant_diff_table">'
                '<thead><tr>'
                '<th>Thông tin thay đổi</th>'
                '<th>Trước khi sửa</th>'
                '<th>Sau khi sửa</th>'
                '</tr></thead>'
                '<tbody>'
            ) + Markup('').join(body_parts) + Markup('</tbody></table></div>')

    @api.model
    def _tp_deduplicate_cascade_audit(self):
        """Idempotently hide redundant same-transaction cascade account_profile_change rows.

        Never physically deletes audit rows or alters immutable fields/tombstones.
        """
        active_rows = self.sudo().search([('active', '=', True)], order='id asc')
        if not active_rows:
            return 0
        by_ts = defaultdict(list)
        for row in active_rows:
            by_ts[(row.create_date, row.company_id.id or 0, row.actor_id.id or 0)].append(row)

        to_hide = self.sudo().browse()
        for _ts_key, ts_rows in by_ts.items():
            if len(ts_rows) <= 1:
                continue
            acc_to_emp = {
                r.account_ref: r.employee_ref
                for r in ts_rows
                if r.account_ref and r.employee_ref
            }
            by_person = defaultdict(list)
            for r in ts_rows:
                pkey = _person_bucket_key(r.employee_ref or 0, r.account_ref or 0, r.id, acc_to_emp)
                by_person[pkey].append(r)

            for _pkey, cluster in by_person.items():
                if len(cluster) <= 1:
                    continue
                dedicated = [r for r in cluster if r.action != 'account_profile_change']
                profiles = [r for r in cluster if r.action == 'account_profile_change']
                if dedicated:
                    for r in profiles:
                        to_hide |= r
                elif len(profiles) > 1:
                    winner = max(
                        profiles,
                        key=lambda r: (
                            _AUDIT_MODEL_PRIO.get((r.snapshot or {}).get('model', ''), 0),
                            bool(r.employee_ref),
                            len((r.snapshot or {}).get('changes') or {}),
                            r.id,
                        ),
                    )
                    for r in profiles:
                        if r.id != winner.id:
                            to_hide |= r

        if to_hide:
            to_hide.with_context(_tp_hide_audit=_HIDE).write({
                'active': False,
                'hidden_at': fields.Datetime.now(),
            })
        return len(to_hide)

    @api.model
    def _tp_removed_identities(self, company_id, source_codes=(), employee_codes=()):
        # Hidden deletion rows remain tombstones: imports must not recreate deleted people.
        return super(AuditCleanup, self.with_context(active_test=False))._tp_removed_identities(company_id, source_codes, employee_codes)

    def _tp_cleanup_rights(self):
        actor = self.env.user
        if not actor.active or actor.share or not actor.has_group('base.group_system'):
            raise AccessError(self.env._('Chỉ admin được xóa nhật ký khỏi danh sách.'))
        if hasattr(actor, '_tp_has_live_admin_grant') and not (
                actor._tp_is_original_admin() or actor._tp_has_live_admin_grant()):
            raise AccessError(self.env._('Quyền quản trị không còn hiệu lực.'))
        self.check_access('read')
        if any(row.company_id not in self.env.companies for row in self):
            raise AccessError(self.env._('Có nhật ký ngoài phạm vi công ty được phép.'))

    def action_hide_from_list(self):
        self._tp_cleanup_rights()
        if not self:
            raise UserError(self.env._('Vui lòng chọn ít nhất một dòng nhật ký.'))
        wizard = self.env['tp.hr.audit.cleanup'].create({'audit_ids': [fields.Command.set(self.ids)]})
        return {'type': 'ir.actions.act_window', 'name': 'Xóa nhật ký khỏi danh sách',
                'res_model': wizard._name, 'res_id': wizard.id, 'view_mode': 'form', 'target': 'new',
                'context': {'dialog_size': 'medium'}}

    def write(self, vals):
        if self.env.context.get('_tp_hide_audit') is _HIDE and set(vals) <= {'active', 'hidden_by_id', 'hidden_at'}:
            # Skip only the immutable base audit write, preserving native ORM validation.
            return super(TpHrEmployeeAudit, self).write(vals)
        return super().write(vals)


class AuditCleanupWizard(models.TransientModel):
    _name = 'tp.hr.audit.cleanup'
    _table = 'tp_tam_xoa_nhat_ky_nhan_su'
    _description = 'Xác nhận xóa nhật ký khỏi danh sách'

    audit_ids = fields.Many2many('tp.hr.employee.audit', readonly=True, relation='tp_lk_tam_xoa_nhat_ky_nhan_su_nhat_ky', column1='tp_hr_audit_cleanup_id', column2='tp_hr_employee_audit_id')
    count = fields.Integer(compute='_compute_count', string='Số dòng đã chọn')
    password = fields.Char(store=False, string='Mật khẩu của bạn')

    @api.depends('audit_ids')
    def _compute_count(self):
        for wizard in self:
            wizard.count = len(wizard.audit_ids)

    def action_confirm(self):
        self.ensure_one()
        if not request or request.session.uid != self.env.uid:
            raise AccessError(self.env._('Phiên đăng nhập không hợp lệ.'))
        self.check_access('write')
        if self.create_uid.id != self.env.uid:
            raise AccessError(self.env._('Chỉ được xác nhận yêu cầu do chính bạn tạo.'))
        rows = self.audit_ids.exists()
        rows._tp_cleanup_rights()
        password = self.env.context.get('password')
        if not isinstance(password, str) or not password:
            raise UserError(self.env._('Vui lòng nhập mật khẩu của tài khoản đang đăng nhập.'))
        failure = self.env['hr.employee']._tp_verify_admin_password(password)
        if failure:
            raise UserError(failure)
        rows._tp_cleanup_rights()
        rows.sudo().with_context(_tp_hide_audit=_HIDE).write({
            'active': False, 'hidden_by_id': self.env.uid, 'hidden_at': fields.Datetime.now(),
        })
        return {'type': 'ir.actions.client', 'tag': 'reload'}
