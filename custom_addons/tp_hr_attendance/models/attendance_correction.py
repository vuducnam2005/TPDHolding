"""Attendance correction requests: owner drafts, an admin approves or returns (HR-ATTENDANCE-001 S3).

Every submitted request, from any department, goes to the company's admins as resolved by
tp_admin_delegation: the Original Admin(s) (CHG-20261119-005) and, since CHG-20261119-012, delegated
Full Admins with a live grant in that company (full admin rights except granting/revoking admin
rights). HR managers and department heads never approve by themselves.
Reason, evidence and review notes are private: only the requester, the admins and HR managers
(read-only, after submission) can read them. Every transition is a backend action that locks the row
first, so a retried or concurrent approval never applies twice.
"""
import hashlib
import json
import logging
import math
import re
from datetime import time

from psycopg2.errors import UniqueViolation

from odoo import api, fields, models
from odoo.exceptions import AccessError, ConcurrencyError, UserError, ValidationError

from .attendance_common import (
    ADVISORY_KEY,
    DEFAULT_TZ,
    internal,
    is_internal,
    is_original_admin,
    local_to_utc,
    local_today,
    normalize_location,
    require_original_admin,
    resolve_direct_manager_att,
    system_admin_users,
    utc_to_local,
)
from .attendance_logic import WEEKDAY_FULL_LABELS

_logger = logging.getLogger(__name__)

STATES = [
    ('draft', 'Nháp'), ('submitted', 'Chờ duyệt'), ('withdrawn', 'Đã thu hồi'),
    ('approved', 'Đã duyệt'), ('returned', 'Trả lại'), ('rejected', 'Từ chối'),
    ('cancelled', 'Đã hủy'), ('invalidated', 'Đã vô hiệu lực'),
]
OPERATION_KINDS = [
    ('adjust', 'Điều chỉnh / sửa giờ'),
    ('clear_day', 'Xóa công ngày'),
]
SUPPLEMENT_KINDS = [
    ('adjust', 'Điều chỉnh công'),
    ('missing_in', 'Quên chấm vào'),
    ('missing_out', 'Quên chấm ra'),
    ('missing_both', 'Thiếu cả vào và ra'),
]
SOURCE_KIND_LABELS = {
    'enti': 'Đồng bộ máy chấm công',
    'device': 'Máy chấm công trực tiếp',
    'correction': 'Điều chỉnh / sửa công đã duyệt',
    'excel': 'Tổng hợp phiên vào-ra',
    'api': 'Máy chấm công',
}
CORRECTION_BUS_TYPE = 'tp_hr_attendance/correction_updated'
OWNER_FIELDS = {'work_date', 'requested_in', 'requested_out', 'supplement_kind', 'reason', 'evidence_file', 'evidence_name'}
# Derived on create from the session user's employee; client values are recomputed, never trusted.
DERIVED_FIELDS = {'employee_id', 'company_id', 'department_id', 'employee_code', 'employee_name'}
# Values the web client may echo back for a new record; anything else on a system field is refused.
NEUTRAL = {'state': 'draft', 'name': 'Mới', 'version': 1, 'operation_kind': 'adjust', 'supplement_kind': 'adjust'}
NO_REVIEWER = (
    'Hồ sơ nhân sự chưa có Quản lý trực tiếp hợp lệ để nhận đơn. '
    'Bạn có thể lưu nháp và liên hệ bộ phận Nhân sự hoặc Admin hệ thống để cập nhật quản lý trực tiếp.'
)


def float_clock(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0 or value >= 24:
        return None
    total_seconds = round((value or 0.0) * 3600)
    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if not 0 <= hours < 24:
        return None
    return time(hours, minutes, seconds)


def dt_clock(value):
    if not value:
        return ''
    local = utc_to_local(value)
    return local.strftime('%H:%M:%S' if local.second else '%H:%M')


def clock_label(value):
    clock = float_clock(value)
    if not clock:
        return ''
    return clock.strftime('%H:%M:%S' if clock.second else '%H:%M')


def _exact_cell_clock(clock_str, dt_val):
    if not clock_str:
        return ''
    if dt_val:
        local_dt = utc_to_local(dt_val)
        if local_dt and local_dt.strftime('%H:%M') == clock_str[:5]:
            return local_dt.strftime('%H:%M:%S')
    return clock_str if len(clock_str) >= 8 else f'{clock_str}:00'


def out_label(value):
    """Clock of a requested out time; ``''`` when it was left empty (a valid out is always after 00:00)."""
    return clock_label(value) if value else ''


def _neutral(key, value):
    if not value:
        return True
    if isinstance(value, list) and all(isinstance(cmd, (list, tuple)) and cmd and cmd[0] in (5, 6) and not cmd[-1] for cmd in value):
        return True
    return value == NEUTRAL.get(key)


class AttendanceCorrection(models.Model):
    _name = 'tp.hr.attendance.correction'
    _table = 'tp_dieu_chinh_cham_cong'
    _description = 'Đề nghị điều chỉnh công'
    _order = 'id desc'
    _check_company_auto = True
    _one_pending_day = models.UniqueIndex("(employee_id, work_date) WHERE state = 'submitted'", 'Ngày này đã có đề nghị chờ duyệt.')
    _one_create_token = models.UniqueIndex("(employee_id, split_part(create_token, ':', 1)) WHERE create_token IS NOT NULL")

    name = fields.Char('Mã phiếu', readonly=True, copy=False, default='Mới')
    employee_id = fields.Many2one('hr.employee', 'Nhân viên', required=True, readonly=True, index=True, ondelete='restrict',
                                  default=lambda self: self._tp_own_employee())
    company_id = fields.Many2one('res.company', 'Công ty', required=True, readonly=True, index=True,
                                 default=lambda self: self.env.company)
    department_id = fields.Many2one('hr.department', 'Phòng', readonly=True, index=True,
                                    default=lambda self: self._tp_own_employee().department_id)
    employee_code = fields.Char('Mã TP', readonly=True, default=lambda self: self._tp_own_employee().tp_employee_code)
    employee_name = fields.Char('Người đề nghị', readonly=True, default=lambda self: self._tp_own_employee().name)
    work_date = fields.Date('Ngày công', required=True, index=True)
    operation_kind = fields.Selection(
        OPERATION_KINDS, 'Loại thao tác', default='adjust', required=True, readonly=True, index=True, copy=False,
    )
    supplement_kind = fields.Selection(
        SUPPLEMENT_KINDS, 'Loại bổ sung / điều chỉnh', default='adjust', required=True, index=True, copy=False,
    )
    requested_in = fields.Float('Giờ vào đúng')
    # Empty only on an admin direct edit (DEC-068) or explicit clear_day (DEC-078); see _tp_validate.
    requested_out = fields.Float('Giờ ra đúng')
    current_in = fields.Char('Giờ vào đang ghi', readonly=True, copy=False)
    current_out = fields.Char('Giờ ra đang ghi', readonly=True, copy=False)
    reason = fields.Text('Giải trình', copy=False)
    evidence_file = fields.Binary('Minh chứng', attachment=True, copy=False)
    evidence_name = fields.Char('Tên tệp minh chứng', copy=False)
    create_token = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    last_save_token = fields.Char(readonly=True, copy=False, groups='base.group_no_one')
    state = fields.Selection(STATES, 'Trạng thái', default='draft', required=True, readonly=True, index=True, copy=False)
    submitted_at = fields.Datetime('Gửi lúc', readonly=True, copy=False)
    withdrawn_by_id = fields.Many2one('res.users', 'Người thu hồi', readonly=True, copy=False)
    withdrawn_at = fields.Datetime('Thu hồi lúc', readonly=True, copy=False)
    withdraw_reason = fields.Text('Lý do thu hồi', readonly=True, copy=False)
    reviewer_id = fields.Many2one('res.users', 'Người xử lý', readonly=True, copy=False)
    reviewed_at = fields.Datetime('Xử lý lúc', readonly=True, copy=False)
    review_note = fields.Text('Ý kiến người xử lý', readonly=True, copy=False)
    direct_manager_user_id = fields.Many2one('res.users', 'Quản lý trực tiếp', readonly=True, index=True, copy=False)
    reviewer_user_ids = fields.Many2many('res.users', 'tp_lk_dieu_chinh_cham_cong_nguoi_duyet', 'correction_id', 'user_id',
                                         'Người nhận duyệt', readonly=True, copy=False)
    all_reviewer_user_ids = fields.Many2many('res.users', 'tp_lk_dieu_chinh_cham_cong_tat_ca_nguoi_duyet', 'correction_id', 'user_id',
                                             'Lịch sử người nhận duyệt', readonly=True, copy=False)
    invalidated_by_id = fields.Many2one('res.users', 'Người vô hiệu lực', readonly=True, copy=False)
    invalidated_at = fields.Datetime('Vô hiệu lực lúc', readonly=True, copy=False)
    invalidate_reason = fields.Text('Lý do vô hiệu lực', readonly=True, copy=False)
    day_id = fields.Many2one('tp.hr.attendance.day', 'Ngày công tổng hợp', readonly=True, copy=False, ondelete='set null')
    session_id = fields.Many2one('tp.hr.attendance.session', 'Phiên ghi nhận sau duyệt', readonly=True, copy=False, ondelete='set null')
    replaced_times = fields.Char('Giờ gốc được thay', readonly=True, copy=False)
    location = fields.Char('Địa điểm', copy=False)
    replaced_location = fields.Char('Địa điểm cũ', readonly=True, copy=False)
    admin_edit = fields.Boolean('Admin hệ thống thao tác trực tiếp', readonly=True, copy=False,
                                help='Bản ghi do Admin hệ thống sửa hoặc xóa công trực tiếp, không qua đề nghị của nhân viên (DEC-068/DEC-076/DEC-078).')
    suppress_note = fields.Boolean('Ẩn ghi chú điều chỉnh trên bảng công', readonly=True, default=False, copy=False)
    before_snapshot = fields.Json('Dữ liệu trước thao tác', readonly=True, copy=False)
    after_snapshot = fields.Json('Dữ liệu sau thao tác', readonly=True, copy=False)
    source_ref = fields.Char('Tham chiếu nguồn dữ liệu', readonly=True, copy=False)
    version = fields.Integer('Phiên bản', default=1, readonly=True, copy=False)

    tp_is_owner = fields.Boolean(compute='_compute_tp_flags')
    tp_can_review = fields.Boolean(compute='_compute_tp_flags')
    tp_can_withdraw = fields.Boolean(compute='_compute_tp_flags')
    tp_has_reviewer = fields.Boolean(compute='_compute_tp_flags')

    @api.depends('state', 'work_date', 'employee_id', 'department_id', 'company_id')
    @api.depends_context('uid')
    def _compute_tp_flags(self):
        for record in self:
            company = record.company_id
            emp = record.sudo().employee_id
            owner = emp.user_id if emp else self.env.user
            record.tp_is_owner = owner == self.env.user
            is_live_rev = record._tp_is_live_reviewer(user=self.env.user) if record.state == 'submitted' else False
            record.tp_can_review = bool(
                record.state == 'submitted' and owner != self.env.user
                and company in self.env.companies and is_live_rev)
            record.tp_can_withdraw = bool(owner == self.env.user and record.state == 'submitted')
            mgr_info = resolve_direct_manager_att(self.env, emp, company) if (emp and company) else {'state': 'missing'}
            record.tp_has_reviewer = bool(mgr_info['state'] == 'ok')

    @api.depends('name', 'employee_name', 'work_date')
    def _compute_display_name(self):
        for record in self:
            day = record.work_date.strftime('%d/%m/%Y') if record.work_date else ''
            record.display_name = ' · '.join(part for part in (record.name, record.employee_name, day) if part)

    # ------------------------------------------------------------ helpers
    @api.model
    def _tp_own_employee(self, company=None):
        company = company or self.env.company
        if company not in self.env.companies:
            raise AccessError(self.env._('Công ty nằm ngoài phiên đăng nhập hiện tại.'))
        return self.env['hr.employee'].sudo().search([('user_id', '=', self.env.uid), ('company_id', '=', company.id)], limit=1)

    @api.model
    def _tp_reviewers_for(self, company, department=None, owner=None, employee=None):
        """DEC-081 unified routing: Direct Manager + System Admins + Supreme Admin (deduplicated, never self).

        Business/Delegated Admins (``admin_level='admin'``) are NOT included unless they ARE the
        requester's direct manager.
        """
        users = self.env['res.users']
        if not company:
            return users
        emp = employee
        if not emp and owner:
            emp = self.env['hr.employee'].sudo().search([
                ('user_id', '=', owner.id), ('company_id', '=', company.id),
            ], limit=1)
        mgr_u = self.env['res.users']
        if emp:
            mgr_info = resolve_direct_manager_att(self.env, emp, company)
            if mgr_info['state'] == 'ok':
                mgr_u = mgr_info['user']
        sys_admins = system_admin_users(self.env, company)
        pool = mgr_u | sys_admins
        return pool - owner if owner else pool

    def _tp_is_live_reviewer(self, user=None, lock=False):
        """Live check: active System Admin / Supreme Admin OR live Direct Manager of employee; never self."""
        self.ensure_one()
        user = (user or self.env.user).sudo().with_context(active_test=False)
        company = self.company_id
        if not company or not user.active or user.share or user.id == 1:
            return False
        if 'tp_hr_locked' in user._fields and user.tp_hr_locked:
            return False
        if company not in user.company_ids:
            return False
        emp = self.sudo().employee_id
        if emp and emp.user_id and emp.user_id.id == user.id:
            return False
        if is_original_admin(self.with_user(user.id).env, company, lock=lock):
            return True
        if emp:
            mgr = resolve_direct_manager_att(self.env, emp, company)
            return bool(mgr['state'] == 'ok' and mgr['user'].id == user.id)
        return False

    def _tp_sync_reviewers(self):
        """Stored recipient list = Direct Manager + System Admins + Supreme Admin, never the requester."""
        for record in internal(self):
            if record.state == 'draft':
                wanted = record.env['res.users']
            else:
                wanted = self._tp_reviewers_for(
                    record.company_id, record.department_id, record.employee_id.user_id, employee=record.employee_id,
                )
            vals = {}
            if set(wanted.ids) != set(record.reviewer_user_ids.ids):
                vals['reviewer_user_ids'] = [(6, 0, wanted.ids)]
            all_ids = set(record.all_reviewer_user_ids.ids) | set(wanted.ids)
            if record.reviewer_id:
                all_ids.add(record.reviewer_id.id)
            if all_ids != set(record.all_reviewer_user_ids.ids):
                vals['all_reviewer_user_ids'] = [(6, 0, sorted(all_ids))]
            if vals:
                record.write(vals)

    @api.model
    def _tp_refresh_reviewers(self, companies=None):
        domain = [('state', '!=', 'draft')]
        if companies:
            domain.append(('company_id', 'in', companies.ids))
        internal(self).search(domain)._tp_sync_reviewers()

    def _tp_lock_rows(self):
        if self.ids:
            self.env.cr.execute('SELECT id FROM tp_dieu_chinh_cham_cong WHERE id IN %s FOR UPDATE', [tuple(self.ids)])
        self.invalidate_recordset()

    def _tp_check_owner(self):
        for record in self:
            if record.sudo().employee_id.user_id != self.env.user:
                raise AccessError(self.env._('Chỉ người đề nghị được thao tác trên phiếu của mình.'))

    def _tp_validate(self):
        today = local_today(DEFAULT_TZ)
        for record in self:
            if record.work_date and record.work_date > today:
                raise ValidationError(self.env._('Không đề nghị hoặc điều chỉnh công cho ngày chưa đến.'))
            if record.operation_kind == 'clear_day':
                if not record.admin_edit:
                    raise AccessError(self.env._('Chỉ Admin hệ thống được thực hiện thao tác xóa công ngày.'))
                continue
            start, end = float_clock(record.requested_in), float_clock(record.requested_out)
            if start is None or end is None:
                raise ValidationError(self.env._('Giờ vào/ra phải nằm trong ngày (00:00–23:59).'))
            # Admin direct edit OR 'missing_in' supplement without recorded out may leave requested_out empty (0.0).
            allow_open_out = bool(record.admin_edit or record.supplement_kind == 'missing_in')
            if (record.requested_out or not allow_open_out) and end <= start:
                raise ValidationError(self.env._('Giờ ra phải sau giờ vào trong cùng ngày công.'))

    def _tp_log(self, action, **detail):
        """Technical trace in the rotated server log (ATT-PRUNE-001 removed the dedicated log table).

        The business history stays on the record itself (state, reviewer, times, before/after values);
        reasons, evidence and personal details are never written to the server log.
        """
        for record in self:
            _logger.info(
                'Attendance correction %s (id=%s) %s: state=%s version=%s by uid=%s',
                record.name, record.id, action, record.state, record.version, self.env.uid,
            )

    def _tp_notify_bus(self, event):
        """Notify owner and company admins via bus without leaking private reason/evidence."""
        Bus = self.env['bus.bus'].sudo()
        for record in self.sudo():
            owner = record.employee_id.user_id
            admins = self._tp_reviewers_for(record.company_id, record.department_id, owner, employee=record.employee_id)
            recipients = (owner | admins).filtered(lambda u: u.active)
            payload = {
                'correction_id': record.id,
                'name': record.name or '',
                'state': record.state,
                'operation_kind': record.operation_kind,
                'work_date': record.work_date.isoformat() if record.work_date else '',
                'event': event,
            }
            for user in recipients:
                Bus._sendone(user, CORRECTION_BUS_TYPE, payload)
            if event in ('approve', 'delete') and record.work_date:
                group = self.env.ref('base.group_user', raise_if_not_found=False)
                if group:
                    Bus._sendone(group, 'tp_hr_attendance/updated', {
                        'at': fields.Datetime.now().isoformat(),
                        'dates': [record.work_date.isoformat()],
                    })

    # --------------------------------------------------------------- CRUD
    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self):
            for vals in vals_list:
                for key in set(vals) - OWNER_FIELDS - DERIVED_FIELDS:
                    if not _neutral(key, vals.pop(key)):
                        raise AccessError(self.env._('Trạng thái và kết quả duyệt chỉ đổi qua nút Gửi duyệt / Duyệt / Trả lại / Hủy.'))
                company = self.env['res.company'].browse(vals['company_id']) if vals.get('company_id') else self.env.company
                employee = self._tp_own_employee(company)
                if not employee:
                    raise UserError(self.env._('Tài khoản chưa gắn hồ sơ nhân viên trong công ty này; cần admin/HR gắn hồ sơ, không tự ghép theo tên.'))
                if vals.get('employee_id') and vals['employee_id'] != employee.id:
                    raise AccessError(self.env._('Chỉ được tạo đề nghị điều chỉnh công cho chính mình.'))
                vals.update(employee_id=employee.id, company_id=employee.company_id.id, department_id=employee.department_id.id,
                            employee_code=employee.tp_employee_code, employee_name=employee.name)
        records = super().create(vals_list)
        records._tp_validate()
        for record in records:
            internal(record).write({'name': f'ĐC{record.id:05d}'})
        records._tp_log('correction_create')
        return records

    def write(self, vals):
        if is_internal(self):
            return super().write(vals)
        self.check_access('write')
        self._tp_lock_rows()
        if set(vals) - OWNER_FIELDS:
            raise AccessError(self.env._('Trạng thái và kết quả duyệt chỉ đổi qua nút Gửi duyệt / Duyệt / Trả lại / Hủy.'))
        self._tp_check_owner()
        if any(record.state not in ('draft', 'returned') for record in self):
            raise UserError(self.env._('Phiếu đã gửi hoặc đã xử lý nên không sửa được; hủy phiếu và tạo phiếu mới nếu cần.'))
        result = super().write(vals)
        self._tp_validate()
        return result

    def unlink(self):
        self.check_access('unlink')
        self._tp_lock_rows()
        self._tp_check_owner()
        if any(record.state != 'draft' for record in self):
            raise UserError(self.env._('Chỉ xóa được phiếu nháp; phiếu đã gửi giữ lịch sử, dùng Hủy phiếu.'))
        self._tp_log('correction_unlink')
        return super().unlink()

    def copy(self, default=None):
        raise UserError(self.env._('Tạo phiếu mới thay vì nhân bản phiếu điều chỉnh.'))

    def export_data(self, fields_to_export):
        # Reviewers and HR handle requests on screen; exports stay with the requester's own rows.
        if any(record.sudo().employee_id.user_id != self.env.user for record in self):
            raise AccessError(self.env._('Chỉ được xuất đề nghị điều chỉnh của chính mình.'))
        return super().export_data(fields_to_export)

    # -------------------------------------------------------- transitions
    @api.model
    def tp_save_and_submit(self, vals, correction_id=False, submit=True, operation_token=False):
        """Create or update owner's correction and optionally submit in one atomic transaction."""
        clean_vals = {k: v for k, v in dict(vals or {}).items() if k in OWNER_FIELDS}
        if operation_token and (not isinstance(operation_token, str) or not re.fullmatch(r'[0-9a-f]{16}', operation_token)):
            raise ValidationError(self.env._('Mã thao tác lưu không hợp lệ.'))
        for key in ('requested_in', 'requested_out'):
            if correction_id and key not in clean_vals:
                continue
            value = clean_vals.get(key)
            if isinstance(value, bool) or float_clock(value) is None:
                raise ValidationError(self.env._('Nhập đủ giờ vào và giờ ra hợp lệ (00:00–23:59).'))
        operation_key = False
        if operation_token:
            contents = json.dumps([bool(submit), clean_vals], sort_keys=True, default=str)
            operation_key = f'{operation_token}:{hashlib.sha256(contents.encode()).hexdigest()}'
        try:
            with self.env.cr.savepoint():
                if correction_id:
                    record = self.browse(int(correction_id)).exists()
                    if not record:
                        raise UserError(self.env._('Không tìm thấy đề nghị điều chỉnh công.'))
                    record.check_access('read')
                    record._tp_check_owner()
                    record._tp_lock_rows()
                    previous = record.sudo().last_save_token if operation_token else False
                    if not previous or not previous.startswith(f'{operation_token}:'):
                        previous = False
                        record.write(clean_vals)
                        if operation_key:
                            internal(record).write({'last_save_token': operation_key})
                else:
                    record = self.browse()
                    if operation_token:
                        employee = self._tp_own_employee()
                        record = self.sudo().search([
                            ('employee_id', '=', employee.id), ('create_token', '=like', f'{operation_token}:%'),
                        ], limit=1).with_env(self.env)
                    previous = False
                    if record:
                        record.check_access('read')
                        previous = record.sudo().create_token
                    else:
                        record = self.create(clean_vals)
                        if operation_key:
                            internal(record).write({'create_token': operation_key})
                if previous and previous != operation_key:
                    raise UserError(self.env._('Thao tác trước đã được ghi nhận. Tải lại để xem phiếu trước khi sửa hoặc gửi duyệt.'))
                if submit and not previous:
                    record.action_submit()
        except UniqueViolation as error:
            if error.diag.constraint_name == self._one_create_token.full_name(self):
                # Start with a fresh snapshot when the same creation token commits concurrently.
                message = 'Concurrent correction creation'
                raise ConcurrencyError(message) from error
            raise
        return {
            'id': record.id,
            'name': record.name,
            'state': record.state,
            'work_date': record.work_date.isoformat() if record.work_date else '',
        }

    def action_submit(self):
        self.check_access('read')
        self._tp_check_owner()
        self._tp_lock_rows()
        for record in self:
            self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, record.company_id.id])
            if record.state not in ('draft', 'returned'):
                raise UserError(self.env._('Phiếu %(name)s đã gửi hoặc đã xử lý.', name=record.name))
            record._tp_validate()
            if not (record.reason or '').strip():
                raise UserError(self.env._('Nhập giải trình trước khi gửi duyệt.'))
            # DEC-081 (§1 & §6): Mandatory Direct Manager check — NEVER silently bypass to System Admins!
            mgr_info = resolve_direct_manager_att(self.env, record.employee_id, record.company_id)
            if mgr_info['state'] != 'ok' or not mgr_info['user'] or mgr_info['user'].id == self.env.uid:
                raise UserError(mgr_info['message'] or self.env._(NO_REVIEWER))
            reviewers = self._tp_reviewers_for(
                record.company_id, record.department_id, self.env.user, employee=record.employee_id,
            )
            if not reviewers:
                raise UserError(self.env._(NO_REVIEWER))
            if self.sudo().search_count([('id', '!=', record.id), ('employee_id', '=', record.employee_id.id),
                                         ('work_date', '=', record.work_date), ('state', '=', 'submitted')]):
                raise UserError(self.env._('Ngày này đã có phiếu đang chờ duyệt; chờ kết quả hoặc thu hồi phiếu đó.'))
            day = self.env['tp.hr.attendance.day'].sudo().search(
                [('employee_id', '=', record.employee_id.id), ('work_date', '=', record.work_date)], limit=1)
            all_rev = sorted(set(record.all_reviewer_user_ids.ids) | set(reviewers.ids))
            internal(record).write({
                'state': 'submitted', 'submitted_at': fields.Datetime.now(), 'version': record.version + 1,
                'current_in': day.in_time or False, 'current_out': day.out_time or False, 'day_id': day.id or False,
                'direct_manager_user_id': mgr_info['user'].id,
                'reviewer_user_ids': [(6, 0, reviewers.ids)],
                'all_reviewer_user_ids': [(6, 0, all_rev)],
                'reviewer_id': False, 'reviewed_at': False, 'review_note': False,
            })
            record._tp_log('correction_submit', reviewers=reviewers.ids)
            record._tp_notify_bus('submit')
        return True

    def action_withdraw(self, reason=None):
        """Owner withdraws a submitted request before admin review; never allowed once approved."""
        self.check_access('read')
        self._tp_check_owner()
        self._tp_lock_rows()
        clean_reason = (reason or '').strip()
        for record in self:
            if record.state != 'submitted':
                raise UserError(self.env._('Chỉ thu hồi được phiếu %(name)s khi đang chờ admin duyệt.', name=record.name))
            internal(record).write({
                'state': 'withdrawn',
                'withdrawn_by_id': self.env.user.id,
                'withdrawn_at': fields.Datetime.now(),
                'withdraw_reason': clean_reason or False,
                'version': record.version + 1,
            })
            record._tp_log('correction_withdraw')
            record._tp_notify_bus('withdraw')
        return True

    def action_reopen_draft(self):
        """Owner reopens a withdrawn request back to draft for editing and resubmission."""
        self.check_access('read')
        self._tp_check_owner()
        self._tp_lock_rows()
        for record in self:
            if record.state != 'withdrawn':
                raise UserError(self.env._('Chỉ mở lại thành nháp được phiếu đã thu hồi.'))
            internal(record).write({'state': 'draft', 'version': record.version + 1})
            record._tp_log('correction_reopen')
            record._tp_notify_bus('reopen')
        return True

    def action_cancel(self):
        self.check_access('read')
        self._tp_check_owner()
        self._tp_lock_rows()
        for record in self:
            if record.state not in ('draft', 'returned'):
                raise UserError(self.env._('Phiếu %(name)s đang chờ duyệt hoặc đã xử lý; dùng Thu hồi đề nghị nếu muốn rút lại.', name=record.name))
            internal(record).write({'state': 'cancelled', 'version': record.version + 1})
            record._tp_log('correction_cancel')
            record._tp_notify_bus('cancel')
        return True

    def _tp_check_reviewer(self):
        self.ensure_one()
        self.check_access('read')
        if self.sudo().employee_id.user_id == self.env.user:
            raise AccessError(self.env._('Không tự duyệt hoặc trả đề nghị của chính mình.'))
        if not self._tp_is_live_reviewer(user=self.env.user, lock=True):
            raise AccessError(self.env._(
                'Chỉ Quản lý trực tiếp của nhân viên, Admin hệ thống hoặc Admin tối cao mới có quyền xử lý '
                'đơn bổ sung / điều chỉnh công này. Admin nghiệp vụ không có quyền duyệt nếu không phải Quản lý trực tiếp.',
            ))

    def _tp_already_decided_message(self):
        self.ensure_one()
        state_lbl = dict(STATES).get(self.state, self.state)
        actor = self.reviewer_id.sudo().name if self.reviewer_id else ''
        if actor and self.state in ('approved', 'returned', 'rejected'):
            return self.env._('Phiếu đã được %(actor)s xử lý (%(state)s) trước thao tác này.', actor=actor, state=state_lbl)
        return self.env._('Phiếu không còn chờ duyệt (trạng thái hiện tại: %s).', state_lbl)

    def action_reject(self, note=None):
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_rows()
        if self.state != 'submitted':
            raise UserError(self._tp_already_decided_message())
        self._tp_check_reviewer()
        if not (note or '').strip():
            raise UserError(self.env._('Nhập lý do từ chối trước khi xác nhận.'))
        internal(self).write({
            'state': 'rejected', 'reviewer_id': self.env.user.id, 'reviewed_at': fields.Datetime.now(),
            'review_note': note.strip(), 'version': self.version + 1,
        })
        self._tp_sync_reviewers()
        self._tp_log('correction_reject')
        self._tp_notify_bus('reject')
        return True

    def action_invalidate(self, reason=None):
        """System Admin invalidates an approved adjustment/supplement, cleanly reverting derived day session."""
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_rows()
        if not is_original_admin(self.env, self.company_id, lock=True):
            raise AccessError(self.env._('Chỉ Admin hệ thống mới có quyền vô hiệu lực phiếu đã duyệt.'))
        if self.sudo().employee_id.user_id == self.env.user:
            raise AccessError(self.env._('Không tự vô hiệu lực phiếu do chính mình gửi.'))
        if self.state != 'approved':
            raise UserError(self.env._('Chỉ vô hiệu lực được phiếu đang ở trạng thái Đã duyệt.'))
        if self.operation_kind == 'clear_day':
            raise UserError(self.env._('Không thể vô hiệu lực thao tác xóa công trực tiếp qua luồng đơn.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(self.env._('Bắt buộc nhập lý do vô hiệu lực.'))
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, self.company_id.id])
        # Check if a newer clear_day tombstone exists on this date (NEVER revive deleted punches!)
        has_clear_day = bool(self.sudo().search_count([
            ('company_id', '=', self.company_id.id),
            ('employee_id', '=', self.employee_id.id),
            ('work_date', '=', self.work_date),
            ('state', '=', 'approved'),
            ('operation_kind', '=', 'clear_day'),
        ]))
        Session = internal(self.env['tp.hr.attendance.session']).with_context(active_test=False)
        if self.session_id and self.session_id.active:
            internal(self.session_id).write({'active': False, 'superseded_reason': f'Vô hiệu lực {self.name}: {clean_reason}'})
        if not has_clear_day:
            prior = Session.search([
                ('employee_id', '=', self.employee_id.id),
                ('work_date', '=', self.work_date),
                ('active', '=', False),
                ('superseded_by_id', '=', self.id),
            ])
            if prior:
                prior.write({'active': True, 'superseded_by_id': False, 'superseded_reason': False})
        internal(self).write({
            'state': 'invalidated',
            'invalidated_by_id': self.env.user.id,
            'invalidated_at': fields.Datetime.now(),
            'invalidate_reason': clean_reason,
            'version': self.version + 1,
        })
        self.env['tp.hr.attendance.day']._tp_refresh(self.company_id, {(self.employee_id.id, self.work_date)})
        self._tp_log('correction_invalidate')
        self._tp_notify_bus('invalidate')
        return True

    def action_return(self, note=None):
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_rows()
        if self.state != 'submitted':
            raise UserError(self._tp_already_decided_message())
        self._tp_check_reviewer()
        if not (note or '').strip():
            raise UserError(self.env._('Nhập lý do trả lại để người đề nghị bổ sung.'))
        internal(self).write({'state': 'returned', 'reviewer_id': self.env.user.id, 'reviewed_at': fields.Datetime.now(),
                              'review_note': note.strip(), 'version': self.version + 1})
        self._tp_sync_reviewers()
        self._tp_log('correction_return')
        self._tp_notify_bus('return')
        return True

    def action_approve(self, note=None):
        """Apply the requested in/out as the day's session, keep the replaced punches inactive, log everything.

        Runs in one transaction behind the request row lock and the company import lock; a second
        approval (retry, double click, other reviewer) finds the state changed and is refused. A newer
        admin edit/delete recorded after this request was submitted also blocks silent overwrite. Any
        error rolls the whole transaction back, so the request never shows Approved without the
        session/day rows it produced.
        """
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_rows()
        if self.state != 'submitted':
            raise UserError(self._tp_already_decided_message())
        self._tp_check_reviewer()
        self._tp_validate()
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, self.company_id.id])
        newer = self.sudo().search([
            ('company_id', '=', self.company_id.id),
            ('employee_id', '=', self.employee_id.id),
            ('work_date', '=', self.work_date),
            ('state', '=', 'approved'),
            ('id', '!=', self.id),
        ], order='reviewed_at desc, id desc', limit=1)
        if newer and self.submitted_at and (
            (newer.reviewed_at and newer.reviewed_at > self.submitted_at)
            or (newer.reviewed_at == self.submitted_at and newer.id > self.id)
        ):
            act_label = 'xóa công ngày' if newer.operation_kind == 'clear_day' else 'điều chỉnh công'
            at_str = utc_to_local(newer.reviewed_at).strftime('%H:%M:%S %d/%m/%Y') if newer.reviewed_at else ''
            raise UserError(self.env._(
                'Ngày công %(day)s đã có quyết định mới hơn (%(code)s — %(act)s lúc %(at)s) sau khi phiếu này được gửi. '
                'Không tự ghi đè quyết định mới hơn; vui lòng kiểm tra bảng công và trả lại phiếu nếu không còn phù hợp.',
                day=self.work_date.strftime('%d/%m/%Y'),
                code=newer.name,
                act=act_label,
                at=at_str,
            ))
        self._tp_apply_requested_times(note, 'correction_approve')
        self._tp_notify_bus('approve')
        return True

    def _tp_apply_requested_times(self, note, log_action, **log_detail):
        """Make the requested in/out the day's active session (shared by approval and the admin direct edit).

        Caller has checked the right to act. Takes the company attendance lock, supersedes the other sessions
        of that day (kept inactive, linked to this record), refreshes the day summary and records the old times.
        """
        self.ensure_one()
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, self.company_id.id])
        note = (note or '').strip()
        check_in = local_to_utc(self.work_date, float_clock(self.requested_in), DEFAULT_TZ)
        # An empty out (admin edit only) makes no session: a session needs both times. The day then shows the in
        # alone (like a half-punched machine day) until the machine gives an out (enti.day._tp_fill_open_correction).
        check_out = local_to_utc(self.work_date, float_clock(self.requested_out), DEFAULT_TZ) if self.requested_out else False
        Session = internal(self.env['tp.hr.attendance.session']).with_context(active_test=False)
        existing = Session.search([('employee_id', '=', self.employee_id.id), ('work_date', '=', self.work_date)], order='check_in')
        same = existing.filtered(lambda session: check_out and session.check_in == check_in and session.check_out == check_out)[:1]
        replaced = existing.filtered(lambda session: session.active and session != same)
        sources = dict(Session._fields['source'].selection)
        original = [{'in': dt_clock(session.check_in), 'out': dt_clock(session.check_out),
                     'source': session.source, 'session': session.id} for session in replaced]
        if replaced:
            replaced.write({'active': False, 'superseded_by_id': self.id})
        if same:
            if not same.active:
                same.write({
                    'active': True, 'source': 'correction', 'correction_id': self.id,
                    'superseded_by_id': False, 'superseded_reason': False,
                })
            elif same.source != 'correction':
                same.write({'source': 'correction', 'correction_id': self.id})
            session = same
        elif check_out:
            session = Session.create({
                'employee_id': self.employee_id.id, 'company_id': self.company_id.id, 'work_date': self.work_date,
                'check_in': check_in, 'check_out': check_out, 'source': 'correction', 'correction_id': self.id,
            })
        else:
            session = Session.browse()
        day = self.env['tp.hr.attendance.day']._tp_refresh(self.company_id, {(self.employee_id.id, self.work_date)})
        old_location = ''
        if day:
            target_day = day[:1]
            default_loc = self.env['tp.hr.attendance.source']._tp_default_location(self.company_id)
            old_location = (target_day.location_name or '').strip() if target_day.location_override else (
                default_loc or (target_day.location_name or '').strip()
            )
            if self.admin_edit:
                apply_location_all = bool(log_detail.get('apply_location_all'))
                eff_location = (self.location or '').strip() if self.location else ''
                internal(target_day).write({
                    'location_name': eff_location or False,
                    'location_override': bool(not apply_location_all and eff_location != default_loc),
                })
        else:
            old_location = self.env['tp.hr.attendance.source']._tp_default_location(self.company_id)
        acted_at = fields.Datetime.now()
        target_day = day[:1] if day else self.env['tp.hr.attendance.day']
        after_snapshot = {
            'operation_kind': 'adjust',
            'in': clock_label(self.requested_in),
            'out': out_label(self.requested_out),
            'location': (self.location or '').strip() if self.admin_edit else (target_day.location_name or ''),
            'day_id': target_day.id or False,
            'session_id': session.id or False,
            'recorded_hours': round(target_day.recorded_hours, 2) if target_day else 0.0,
            'units': round(target_day.units, 2) if target_day else 0.0,
            'units_state': target_day.units_state if target_day else '',
            'data_state': target_day.data_state if target_day else '',
        }
        vals = {
            'state': 'approved', 'reviewer_id': self.env.user.id, 'reviewed_at': acted_at, 'review_note': note or False,
            'version': self.version + 1, 'session_id': session.id or False, 'day_id': target_day.id or False,
            'replaced_times': '; '.join(f"{item['in']}–{item['out']} ({sources.get(item['source'], item['source'])})" for item in original) or False,
            'replaced_location': old_location or False,
            'after_snapshot': after_snapshot,
        }
        internal(self).write(vals)
        self._tp_sync_reviewers()
        self._tp_log(log_action)
        return True

    # ------------------------------------------------ admin direct edit & delete
    @api.model
    def _tp_is_edit_admin(self, company):
        """Display hint: session user is a System Admin of ``company`` (no lock; actions re-check)."""
        return is_original_admin(self.env, company)

    @api.model
    def _tp_own_employee_ids(self, company):
        return self.env['hr.employee'].sudo().with_context(active_test=False).search(
            [('user_id', '=', self.env.uid), ('company_id', '=', company.id)]).ids

    @api.model
    def _tp_can_admin_edit(self, company, employee):
        """Display hint for the day dialog and My Attendance: System Admins edit/delete both self and others (DEC-076)."""
        return bool(employee and is_original_admin(self.env, company))

    @api.model
    def _tp_admin_edit_target(self, employee_id, work_date):
        """Shared checks of admin edit/delete: System Admin right, employee of the session company, valid date."""
        company = self.env.company
        if not is_original_admin(self.env, company):
            require_original_admin(self.env, company)
        employee = self.env['hr.employee'].sudo().with_context(active_test=False).browse(int(employee_id or 0)).exists()
        if not employee or employee.company_id != company:
            raise UserError(self.env._('Không tìm thấy nhân viên trong công ty đang chọn.'))
        if employee.user_id:
            from odoo.addons.tp_admin_delegation.models.guards import can_manage_account_target
            if not can_manage_account_target(self.env, employee.user_id, allow_self=True):
                raise AccessError(self.env._('Admin hệ thống được phân quyền không thể sửa hoặc xóa chấm công của Admin hệ thống tối cao.'))
        try:
            day_date = fields.Date.to_date(work_date) if work_date else False
        except (TypeError, ValueError):
            day_date = False
        if not day_date:
            raise ValidationError(self.env._('Chọn ngày công cần xử lý.'))
        return company, employee, day_date

    @api.model
    def _tp_day_state_snapshot(self, company, employee, day_date):
        """Inspect canonical and source state for one employee-day; computes optimistic-lock digest."""
        today = local_today(DEFAULT_TZ)
        Day = self.env['tp.hr.attendance.day']
        cell = {}
        if day_date <= today:
            cells, _leave = Day._tp_presence(company, [employee.id], day_date, day_date, today)
            cell = cells.get((employee.id, day_date)) or {}
        day = Day.sudo().search([('employee_id', '=', employee.id), ('work_date', '=', day_date)], limit=1)
        sessions = self.env['tp.hr.attendance.session'].sudo().search([
            ('employee_id', '=', employee.id), ('work_date', '=', day_date), ('active', '=', True),
        ], order='check_in, id')
        events = self.env['tp.hr.attendance.event'].sudo().search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id),
            ('state', '=', 'mapped'), ('local_date', '=', day_date),
        ], order='timestamp, id')
        enti_days = self.env['tp.hr.attendance.enti.day'].sudo().search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id), ('work_date', '=', day_date),
            ('state', 'in', ('applied', 'superseded_correction')),
        ], order='id')
        latest_approved = self.sudo().search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id),
            ('work_date', '=', day_date), ('state', '=', 'approved'),
        ], order='reviewed_at desc, id desc', limit=1)
        pending = self.sudo().search([
            ('employee_id', '=', employee.id), ('work_date', '=', day_date), ('state', '=', 'submitted'),
        ], limit=1)

        is_cleared = bool(latest_approved and latest_approved.operation_kind == 'clear_day')
        has_punched_day = bool(day and (day.in_time or day.out_time or day.source_kind not in ('enti', 'device')))
        has_deletable_data = bool(
            day_date <= today and not is_cleared and (
                cell.get('in') or cell.get('out') or sessions or has_punched_day
                or events or (latest_approved and latest_approved.operation_kind != 'clear_day')
            ),
        )
        in_exact = _exact_cell_clock(cell.get('in') or '', cell.get('in_at'))
        out_exact = _exact_cell_clock(cell.get('out') or '', cell.get('out_at'))
        source_kind = cell.get('source') or (day.source_kind if day else '') or ('correction' if latest_approved else '')
        source_label = SOURCE_KIND_LABELS.get(source_kind, '')
        source_parts = []
        if sessions:
            source_parts.append('sessions:' + ','.join(str(s.id) for s in sessions))
        if day:
            source_parts.append(f'day:{day.id}({day.source_kind or "excel"})')
        if enti_days:
            source_parts.append('enti:' + ','.join(str(r.id) for r in enti_days))
        if events:
            source_parts.append('events:' + ','.join(str(e.id) for e in events))
        if latest_approved:
            source_parts.append(f'corr:{latest_approved.name}')
        source_ref = ' | '.join(source_parts)

        before_snapshot = {
            'state': cell.get('state') or '',
            'state_label': cell.get('label') or '',
            'in': cell.get('in') or '',
            'out': cell.get('out') or '',
            'in_exact': in_exact,
            'out_exact': out_exact,
            'source': source_kind,
            'day_id': day.id if day else False,
            'recorded_hours': round(day.recorded_hours, 2) if day else 0.0,
            'units': round(day.units, 2) if day else 0.0,
            'units_state': day.units_state if day else '',
            'late': cell.get('late'),
            'early': cell.get('early'),
            'location': cell.get('location') or '',
            'sessions': [
                {'id': s.id, 'in': dt_clock(s.check_in), 'out': dt_clock(s.check_out), 'source': s.source}
                for s in sessions
            ],
            'events': [
                {'id': e.id, 'at': dt_clock(e.timestamp), 'direction': e.direction}
                for e in events
            ],
            'enti_day_ids': enti_days.ids,
            'latest_correction': {
                'id': latest_approved.id,
                'name': latest_approved.name,
                'operation_kind': latest_approved.operation_kind,
            } if latest_approved else False,
        }
        digest_payload = {
            'c': company.id, 'e': employee.id, 'd': day_date.isoformat(),
            'day': [day.id, day.version, day.in_time or '', day.out_time or '', day.source_kind or '', day.data_state or ''] if day else None,
            'sessions': [(s.id, s.check_in.isoformat(), s.check_out.isoformat(), s.source) for s in sessions],
            'events': [(e.id, e.timestamp.isoformat(), e.direction) for e in events],
            'enti': [(r.id, r.vao_dau or '', r.ra_cuoi or '', r.state) for r in enti_days],
            'corr': [latest_approved.id, latest_approved.version, latest_approved.operation_kind] if latest_approved else None,
            'pending': pending.id if pending else 0,
        }
        state_digest = hashlib.sha256(json.dumps(digest_payload, sort_keys=True).encode()).hexdigest()[:24]
        return {
            'today': today, 'cell': cell, 'day': day, 'sessions': sessions,
            'events': events, 'enti_days': enti_days, 'latest_approved': latest_approved,
            'pending': pending, 'is_cleared': is_cleared,
            'has_deletable_data': has_deletable_data, 'in_exact': in_exact, 'out_exact': out_exact,
            'source_kind': source_kind, 'source_label': source_label, 'source_ref': source_ref,
            'before_snapshot': before_snapshot, 'state_digest': state_digest,
        }

    @api.model
    def tp_admin_edit_info(self, employee_id, work_date):
        """What the "Sửa chấm công" / "Xóa công ngày này" dialogs show for one employee-day."""
        company, employee, day_date = self._tp_admin_edit_target(employee_id, work_date)
        snap = self._tp_day_state_snapshot(company, employee, day_date)
        today = snap['today']
        cell = snap['cell']
        day = snap['day']
        default_location = self.env['tp.hr.attendance.source']._tp_default_location(company)
        if day and day.location_override:
            current_location = day.location_name or ''
        else:
            current_location = (default_location or cell.get('location') or (day.location_name if day else '') or '')
        now_local = utc_to_local(fields.Datetime.now()) if day_date == today else None
        tz_ctx = self.with_context(tz=DEFAULT_TZ)
        history_records = self.sudo().search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id),
            ('work_date', '=', day_date), ('state', '=', 'approved'),
        ], order='reviewed_at desc, id desc', limit=10)
        history = []
        for rec in history_records:
            is_clear = rec.operation_kind == 'clear_day'
            acted = fields.Datetime.context_timestamp(tz_ctx, rec.reviewed_at).strftime('%H:%M %d/%m/%Y') if rec.reviewed_at else ''
            history.append({
                'id': rec.id,
                'name': rec.name or '',
                'operation_kind': rec.operation_kind,
                'action_label': (
                    'Admin hệ thống đã xóa công' if is_clear
                    else ('Admin hệ thống đã sửa' if rec.admin_edit else 'Đề nghị điều chỉnh đã duyệt')
                ),
                'actor': rec.reviewer_id.name or rec.create_uid.name or '',
                'acted_at': acted,
                'in': '' if is_clear else clock_label(rec.requested_in),
                'out': '' if is_clear else out_label(rec.requested_out),
                'replaced_times': rec.replaced_times or '',
                'reason': rec.reason or '',
            })
        latest_approved = snap['latest_approved']
        return {
            'employee': {'id': employee.id, 'name': employee.name or '', 'code': employee.tp_employee_code or ''},
            'date': day_date.isoformat(),
            'date_display': day_date.strftime('%d/%m/%Y'),
            'weekday_full': WEEKDAY_FULL_LABELS[day_date.weekday()],
            'today': today.isoformat(),
            'future': day_date > today,
            # Today: times after this clock have not happened yet (the server re-checks on save).
            'now': now_local.strftime('%H:%M:%S' if now_local.second else '%H:%M') if now_local else '',
            'now_full': now_local.strftime('%H:%M:%S') if now_local else '',
            'in': cell.get('in') or '', 'out': cell.get('out') or '',
            'in_exact': snap['in_exact'],
            'out_exact': snap['out_exact'],
            'location': current_location,
            'default_location': default_location,
            'location_override': bool(day and day.location_override),
            'manual_note': (day.manual_note or '') if day else '',
            'day_note': cell.get('day_note') or '',
            'note_suppressed': bool(day and day.note_suppressed),
            'late_minutes': cell.get('late'),
            'late_override_set': bool(day and day.late_override_set),
            'late_override_minutes': int(day.late_override_minutes or 0) if (day and day.late_override_set) else None,
            'suppress_note': bool(latest_approved and latest_approved.suppress_note),
            'state_label': cell.get('label') or '',
            'source_label': snap['source_label'],
            'corrected': cell.get('source') == 'correction' and not snap['is_cleared'],
            'is_cleared': snap['is_cleared'],
            'cleared_reason': (latest_approved.reason or '') if snap['is_cleared'] else '',
            'can_delete': bool(snap['has_deletable_data'] and not snap['pending']),
            'has_deletable_data': snap['has_deletable_data'],
            'state_digest': snap['state_digest'],
            'pending': snap['pending'].name or '',
            'history': history,
        }

    @api.model
    def tp_admin_edit_day(
        self, employee_id, work_date, requested_in, requested_out, reason,
        operation_token=False, location=None, apply_location_all=False, expected_digest=False,
        manual_note=None, clear_day_note=False, late_minutes=None, clear_late_override=False,
        suppress_adjustment_note=None,
    ):
        """System Admin sets any employee's in/out for one day directly (DEC-068 / DEC-076 / DEC-078).

        Stored as an approved correction flagged ``admin_edit`` (author = reviewer = the admin), so the
        existing guarantees hold: ENTI sync never overwrites the times set here, the old times stay as
        inactive sessions and the employee sees the record and reason. The out may be left empty (``False``/``None``/``''``): the day shows the in alone (today:
        still working) and the machine's out completes it when it arrives. Empty in+out NEVER simulates
        deletion; use ``tp_admin_delete_day`` explicitly.
        """
        require_original_admin(self.env, self.env.company)  # under the delegation lock: a concurrent revoke serializes
        if operation_token and (not isinstance(operation_token, str) or not re.fullmatch(r'[0-9a-f]{16}', operation_token)):
            raise ValidationError(self.env._('Mã thao tác lưu không hợp lệ.'))
        company, employee, day_date = self._tp_admin_edit_target(employee_id, work_date)
        in_empty = requested_in is None or requested_in is False or (isinstance(requested_in, str) and not requested_in.strip())
        out_empty = requested_out is None or requested_out is False or (isinstance(requested_out, str) and not requested_out.strip())
        if in_empty and out_empty:
            raise ValidationError(self.env._('Không để trống cả giờ vào và giờ ra để xóa công; dùng thao tác "Xóa công ngày này".'))
        start = None if in_empty or isinstance(requested_in, bool) else float_clock(requested_in)
        if start is None:
            raise ValidationError(self.env._('Nhập giờ vào hợp lệ (00:00–23:59).'))
        # Empty = no out yet. A number 0 is not empty: it is refused below as an out not after the in.
        if out_empty:
            requested_out = False
        else:
            end = None if isinstance(requested_out, bool) else float_clock(requested_out)
            if end is None:
                raise ValidationError(self.env._('Giờ ra không hợp lệ (00:00–23:59); để trống nếu chưa có giờ ra.'))
            if end <= start:
                # Checked here: a stored out of 0 would read as "no out".
                raise ValidationError(self.env._('Giờ ra phải sau giờ vào trong cùng ngày công.'))
        today = local_today(DEFAULT_TZ)
        if day_date > today:
            raise ValidationError(self.env._('Không đề nghị hoặc điều chỉnh công cho ngày chưa đến.'))
        if day_date == today:
            now = utc_to_local(fields.Datetime.now())
            now_clock = time(now.hour, now.minute, now.second)
            now_str = now_clock.strftime('%H:%M:%S' if now_clock.second else '%H:%M')
            if start > now_clock:
                raise ValidationError(self.env._('Giờ vào %(clock)s chưa đến (bây giờ %(now)s).',
                                                 clock=clock_label(requested_in), now=now_str))
            if requested_out and float_clock(requested_out) > now_clock:
                raise ValidationError(self.env._(
                    'Giờ ra %(clock)s chưa đến (bây giờ %(now)s). Chọn "Chưa ra": giờ ra lấy theo máy chấm công khi nhân viên chấm ra.',
                    clock=clock_label(requested_out), now=now_str))
        reason = (reason or '').strip()
        if not reason:
            raise UserError(self.env._('Nhập lý do sửa công; lý do được lưu cùng lịch sử và nhân viên xem được.'))
        parsed_late = None
        if late_minutes is not None and late_minutes is not False and str(late_minutes).strip() != '':
            if isinstance(late_minutes, bool):
                raise ValidationError(self.env._('Số phút đi muộn phải là số nguyên không âm.'))
            try:
                parsed_late = int(late_minutes)
            except (TypeError, ValueError):
                raise ValidationError(self.env._('Số phút đi muộn phải là số nguyên không âm.')) from None
            if parsed_late < 0 or parsed_late > 1440:
                raise ValidationError(self.env._('Số phút đi muộn phải từ 0 đến 1440 phút.'))
        clean_manual_note = None
        if manual_note is not None:
            clean_manual_note = str(manual_note).strip()
            if len(clean_manual_note) > 500:
                raise ValidationError(self.env._('Ghi chú ngày tối đa 500 ký tự.'))
        # Serialize with the automatic sync, approvals and concurrent admin edits/deletes.
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, company.id])
        apply_all = bool(apply_location_all)
        default_location = self.env['tp.hr.attendance.source']._tp_default_location(company)
        day = self.env['tp.hr.attendance.day'].sudo().search([('employee_id', '=', employee.id), ('work_date', '=', day_date)], limit=1)
        if location is not None:
            clean_location = normalize_location(self.env, location)
        elif day and day.location_override:
            clean_location = (day.location_name or '').strip()
        else:
            clean_location = default_location or ((day.location_name or '').strip() if day else '')
        payload_sig = hashlib.sha256(json.dumps({
            'op': 'adjust', 'd': day_date.isoformat(),
            'in': clock_label(requested_in), 'out': out_label(requested_out),
            'r': reason, 'loc': clean_location, 'all': apply_all,
        }, sort_keys=True).encode()).hexdigest()[:12]
        token_value = f'{operation_token}:admin_edit:{payload_sig}' if operation_token else False
        Sudo = self.sudo()
        if operation_token:
            done = Sudo.search([('employee_id', '=', employee.id), ('create_token', '=like', f'{operation_token}:%')], limit=1)
            if done:
                if done.create_token in (token_value, f'{operation_token}:admin_edit'):
                    res = done._tp_admin_edit_result()
                    res['applied_location_all'] = apply_all
                    return res
                raise UserError(self.env._('Mã thao tác đã được dùng cho một thay đổi khác; vui lòng tải lại hộp thoại trước khi thử lại.'))
        snap = self._tp_day_state_snapshot(company, employee, day_date)
        if expected_digest and expected_digest != snap['state_digest']:
            raise UserError(self.env._(
                'Dữ liệu công ngày %(day)s đã thay đổi sau khi bạn mở hộp thoại; vui lòng tải lại trước khi lưu.',
                day=day_date.strftime('%d/%m/%Y'),
            ))
        if snap['pending']:
            raise UserError(self.env._('Ngày này đang có đề nghị %(name)s chờ duyệt; duyệt hoặc trả lại phiếu đó trước khi sửa trực tiếp.',
                                       name=snap['pending'].name))
        try:
            with self.env.cr.savepoint():
                # Born approved (never a draft or a pending request): author and reviewer are this admin.
                record = internal(self).create({
                    'employee_id': employee.id, 'company_id': company.id, 'department_id': employee.department_id.id,
                    'employee_code': employee.tp_employee_code, 'employee_name': employee.name, 'work_date': day_date,
                    'operation_kind': 'adjust',
                    'requested_in': requested_in, 'requested_out': requested_out, 'reason': reason, 'admin_edit': True,
                    'location': clean_location or False,
                    'state': 'approved', 'reviewer_id': self.env.user.id, 'reviewed_at': fields.Datetime.now(),
                    'current_in': snap['before_snapshot']['in'] or False,
                    'current_out': snap['before_snapshot']['out'] or False,
                    'day_id': day.id or False,
                    'before_snapshot': snap['before_snapshot'],
                    'source_ref': snap['source_ref'] or False,
                    'create_token': token_value,
                })
        except UniqueViolation as error:
            if error.diag.constraint_name == self._one_create_token.full_name(self):
                message = 'Concurrent admin attendance edit'
                raise ConcurrencyError(message) from error
            raise
        record = record.with_env(self.env)
        record._tp_apply_requested_times(
            reason, 'correction_admin_edit', admin_edit=True,
            location=clean_location, apply_location_all=apply_all,
        )
        target_day = record.sudo().day_id
        day_extra = {}
        if clear_day_note:
            day_extra.update({'manual_note': False, 'note_suppressed': True})
        elif clean_manual_note is not None:
            day_extra['manual_note'] = clean_manual_note or False
            if clean_manual_note:
                day_extra['note_suppressed'] = False
        if clear_late_override:
            day_extra.update({'late_override_set': False, 'late_override_minutes': 0})
        elif parsed_late is not None:
            day_extra.update({'late_override_set': True, 'late_override_minutes': parsed_late})
        if target_day and day_extra:
            internal(target_day).write(day_extra)
        if clear_day_note or suppress_adjustment_note is True:
            internal(record).write({'suppress_note': True})
        elif suppress_adjustment_note is False:
            internal(record).write({'suppress_note': False})
        if apply_all:
            Source = self.env['tp.hr.attendance.source'].sudo()
            if Source.search([('company_id', '=', company.id)], limit=1):
                self.env['tp.hr.attendance.source'].tp_set_source_location(clean_location, apply_all=True)
            else:
                days = self.env['tp.hr.attendance.day'].sudo().search([
                    ('company_id', '=', company.id), ('source_kind', 'in', ('enti', 'device', 'correction')),
                ])
                if days:
                    internal(days).write({'location_name': clean_location or False, 'location_override': False})
        record._tp_notify_bus('approve')
        res = record._tp_admin_edit_result()
        res['applied_location_all'] = apply_all
        return res

    def _tp_admin_edit_result(self):
        self.ensure_one()
        record = self.sudo()
        return {
            'id': record.id, 'name': record.name, 'state': record.state,
            'operation_kind': record.operation_kind,
            'work_date': record.work_date.isoformat() if record.work_date else '',
            'in': '' if record.operation_kind == 'clear_day' else clock_label(record.requested_in),
            'out': '' if record.operation_kind == 'clear_day' else out_label(record.requested_out),
            'location': record.location or '',
            'replaced_times': record.replaced_times or '',
        }

    @api.model
    def tp_admin_delete_day(self, employee_id, work_date, reason, operation_token=False, expected_digest=False):
        """System Admin explicitly deletes one employee's attendance for one day (DEC-078).

        Creates an approved ``clear_day`` tombstone in ``tp.hr.attendance.correction``:
        - Deactivates active sessions (kept inactive with ``superseded_by_id``; never physically deleted).
        - Marks ENTI day records as ``superseded_correction`` (raw ENTI evidence preserved; ENTI never restores).
        - Drops the canonical ``tp.hr.attendance.day`` summary.
        - Suppresses raw device events in ``_tp_presence`` without deleting immutable event history.
        - Never invents leave/rest; post-delete state follows existing schedule rules (``no_punch_state``).
        - Subsequent authorized ``tp_admin_edit_day`` creates a newer ``adjust`` record and cleanly takes over.
        """
        require_original_admin(self.env, self.env.company)  # under delegation lock: concurrent revoke takes effect immediately
        if operation_token and (not isinstance(operation_token, str) or not re.fullmatch(r'[0-9a-f]{16}', operation_token)):
            raise ValidationError(self.env._('Mã thao tác xóa không hợp lệ.'))
        company, employee, day_date = self._tp_admin_edit_target(employee_id, work_date)
        today = local_today(DEFAULT_TZ)
        if day_date > today:
            raise ValidationError(self.env._('Không xóa công cho ngày tương lai.'))
        reason = (reason or '').strip()
        if not reason:
            raise UserError(self.env._('Nhập lý do xóa công; lý do được lưu vào nhật ký kiểm toán và nhân viên xem được.'))
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, company.id])
        payload_sig = hashlib.sha256(json.dumps(
            {'op': 'clear_day', 'd': day_date.isoformat(), 'r': reason},
            sort_keys=True,
        ).encode()).hexdigest()[:12]
        token_value = f'{operation_token}:admin_delete:{payload_sig}' if operation_token else False
        Sudo = self.sudo()
        if operation_token:
            done = Sudo.search([('employee_id', '=', employee.id), ('create_token', '=like', f'{operation_token}:%')], limit=1)
            if done:
                if done.create_token == token_value:
                    return done._tp_admin_delete_result()
                raise UserError(self.env._('Mã thao tác đã được dùng cho một thay đổi khác; vui lòng tải lại hộp thoại trước khi thử lại.'))
        snap = self._tp_day_state_snapshot(company, employee, day_date)
        if expected_digest and expected_digest != snap['state_digest']:
            raise UserError(self.env._(
                'Dữ liệu công ngày %(day)s đã thay đổi sau khi bạn mở hộp thoại; vui lòng tải lại trước khi xác nhận xóa.',
                day=day_date.strftime('%d/%m/%Y'),
            ))
        if snap['pending']:
            raise UserError(self.env._(
                'Ngày này đang có đề nghị %(name)s chờ duyệt; duyệt hoặc trả lại phiếu đó trước khi xóa công trực tiếp.',
                name=snap['pending'].name,
            ))
        if snap['is_cleared']:
            raise UserError(self.env._('Công ngày %(day)s đã được xóa trước đó.', day=day_date.strftime('%d/%m/%Y')))
        if not snap['has_deletable_data']:
            raise UserError(self.env._('Ngày %(day)s không có dữ liệu chấm công để xóa.', day=day_date.strftime('%d/%m/%Y')))
        try:
            with self.env.cr.savepoint():
                record = internal(self).create({
                    'employee_id': employee.id,
                    'company_id': company.id,
                    'department_id': employee.department_id.id,
                    'employee_code': employee.tp_employee_code,
                    'employee_name': employee.name,
                    'work_date': day_date,
                    'operation_kind': 'clear_day',
                    'requested_in': False,
                    'requested_out': False,
                    'reason': reason,
                    'admin_edit': True,
                    'state': 'approved',
                    'reviewer_id': self.env.user.id,
                    'reviewed_at': fields.Datetime.now(),
                    'current_in': snap['before_snapshot']['in'] or False,
                    'current_out': snap['before_snapshot']['out'] or False,
                    'before_snapshot': snap['before_snapshot'],
                    'source_ref': snap['source_ref'] or False,
                    'create_token': token_value,
                })
        except UniqueViolation as error:
            if error.diag.constraint_name == self._one_create_token.full_name(self):
                message = 'Concurrent admin attendance delete'
                raise ConcurrencyError(message) from error
            raise
        record = record.with_env(self.env)
        record._tp_apply_clear_day(reason, snap)
        record._tp_notify_bus('delete')
        return record._tp_admin_delete_result()

    def _tp_apply_clear_day(self, reason, snap):
        """Apply explicit day-deletion tombstone inside the active transaction & advisory lock."""
        self.ensure_one()
        sessions = snap['sessions']
        enti_days = snap['enti_days']
        Session = self.env['tp.hr.attendance.session']
        sources = dict(Session._fields['source'].selection)
        original = [
            {'in': dt_clock(s.check_in), 'out': dt_clock(s.check_out), 'source': s.source, 'session': s.id}
            for s in sessions
        ]
        if sessions:
            internal(sessions).write({
                'active': False,
                'superseded_by_id': self.id,
                'superseded_reason': self.env._('Admin hệ thống xóa công ngày (%(name)s)', name=self.name),
            })
        if enti_days:
            internal(enti_days).write({'state': 'superseded_correction'})
        Day = self.env['tp.hr.attendance.day']
        old_location = ''
        if snap['day']:
            old_location = (snap['day'].location_name or '').strip()
        Day._tp_refresh(self.company_id, {(self.employee_id.id, self.work_date)})
        today = local_today(DEFAULT_TZ)
        after_cells, _leave = Day._tp_presence(self.company_id, [self.employee_id.id], self.work_date, self.work_date, today)
        after_cell = after_cells.get((self.employee_id.id, self.work_date)) or {}
        after_snapshot = {
            'operation_kind': 'clear_day',
            'state': after_cell.get('state') or '',
            'state_label': after_cell.get('label') or '',
            'in': '',
            'out': '',
            'recorded_hours': 0.0,
            'units': 0.0,
            'late': None,
            'early': None,
            'cleared': True,
        }
        if original:
            replaced_times = '; '.join(
                f"{item['in']}–{item['out']} ({sources.get(item['source'], item['source'])})" for item in original
            )
        else:
            b = snap['before_snapshot']
            if b.get('in_exact') or b.get('out_exact'):
                src_txt = SOURCE_KIND_LABELS.get(b.get('source') or '', b.get('source') or '')
                span = f"{b.get('in_exact') or '—'}–{b.get('out_exact') or '—'}"
                replaced_times = f'{span} ({src_txt})' if src_txt else span
            else:
                replaced_times = ''
        acted_at = fields.Datetime.now()
        vals = {
            'state': 'approved',
            'reviewer_id': self.env.user.id,
            'reviewed_at': acted_at,
            'review_note': reason,
            'version': self.version + 1,
            'session_id': False,
            'day_id': False,
            'replaced_times': replaced_times or False,
            'replaced_location': old_location or False,
            'after_snapshot': after_snapshot,
        }
        internal(self).write(vals)
        self._tp_sync_reviewers()
        self._tp_log('correction_admin_delete')
        return True

    def _tp_admin_delete_result(self):
        self.ensure_one()
        record = self.sudo()
        after = record.after_snapshot or {}
        return {
            'id': record.id,
            'name': record.name,
            'state': record.state,
            'operation_kind': record.operation_kind,
            'work_date': record.work_date.isoformat() if record.work_date else '',
            'deleted': True,
            'in': '',
            'out': '',
            'after_state': after.get('state') or '',
            'after_state_label': after.get('state_label') or '',
            'replaced_times': record.replaced_times or '',
        }

    # ------------------------------------------------------------ dialogs
    def _tp_wizard(self, decision):
        self.ensure_one()
        self._tp_check_reviewer()
        title = self.env._('Duyệt đề nghị') if decision == 'approve' else self.env._('Trả lại đề nghị')
        return {
            'type': 'ir.actions.act_window', 'name': title, 'res_model': 'tp.hr.attendance.review.wizard', 'view_mode': 'form',
            'views': [[False, 'form']], 'target': 'new',
            'context': {'default_correction_id': self.id, 'default_decision': decision},
        }

    def action_open_approve(self):
        return self._tp_wizard('approve')

    def action_open_return(self):
        return self._tp_wizard('return')

    def action_open_withdraw(self):
        self.ensure_one()
        self._tp_check_owner()
        return {
            'type': 'ir.actions.act_window', 'name': self.env._('Thu hồi đề nghị'),
            'res_model': 'tp.hr.attendance.withdraw.wizard', 'view_mode': 'form',
            'views': [[False, 'form']], 'target': 'new',
            'context': {'default_correction_id': self.id},
        }


class AttendanceWithdrawWizard(models.TransientModel):
    _name = 'tp.hr.attendance.withdraw.wizard'
    _table = 'tp_tam_thu_hoi_dieu_chinh_cham_cong'
    _description = 'Thu hồi đề nghị điều chỉnh công'

    correction_id = fields.Many2one('tp.hr.attendance.correction', 'Phiếu', required=True, readonly=True, ondelete='cascade')
    reason = fields.Text('Lý do thu hồi (không bắt buộc)')

    def action_confirm(self):
        self.ensure_one()
        self.correction_id.action_withdraw(reason=self.reason)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'message': self.env._('Đã thu hồi'), 'sticky': False,
                       'next': {'type': 'ir.actions.act_window_close'}},
        }


class AttendanceReviewWizard(models.TransientModel):
    _name = 'tp.hr.attendance.review.wizard'
    _table = 'tp_tam_duyet_dieu_chinh_cham_cong'
    _description = 'Duyệt / trả đề nghị điều chỉnh công'

    correction_id = fields.Many2one('tp.hr.attendance.correction', 'Phiếu', required=True, readonly=True, ondelete='cascade')
    decision = fields.Selection([('approve', 'Duyệt'), ('return', 'Trả lại')], 'Quyết định', required=True, readonly=True)
    note = fields.Text('Ý kiến / lý do')
    employee_name = fields.Char(related='correction_id.employee_name', string='Người đề nghị')
    work_date = fields.Date(related='correction_id.work_date', string='Ngày công')
    current_in = fields.Char(related='correction_id.current_in', string='Giờ vào đang ghi')
    current_out = fields.Char(related='correction_id.current_out', string='Giờ ra đang ghi')
    requested_in = fields.Float(related='correction_id.requested_in', string='Giờ vào đề nghị')
    requested_out = fields.Float(related='correction_id.requested_out', string='Giờ ra đề nghị')

    def action_confirm(self):
        """Run the existing transition; the notice reaches the browser only after the transaction commits."""
        self.ensure_one()
        request = self.correction_id
        if self.decision == 'approve':
            request.action_approve(note=self.note)
            message = self.env._('Đã duyệt %(name)s và lưu giờ vào/ra vào bảng công.', name=request.name)
        else:
            request.action_return(note=self.note)
            message = self.env._('Đã trả lại %(name)s cho người đề nghị bổ sung.', name=request.name)
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'message': message, 'sticky': False, 'next': {'type': 'ir.actions.act_window_close'}},
        }


class AttendanceEvidence(models.Model):
    _inherit = 'ir.attachment'

    def _tp_check_evidence_edit(self, request_ids):
        requests = self.env['tp.hr.attendance.correction'].browse(request_ids)
        requests.check_access('read')
        requests._tp_check_owner()
        requests._tp_lock_rows()
        if any(record.state not in ('draft', 'returned') for record in requests):
            raise AccessError(self.env._('Minh chứng chỉ sửa khi phiếu nháp hoặc được trả lại.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('res_model') == 'tp.hr.attendance.correction' and (vals.get('public') or vals.get('access_token')):
                raise AccessError(self.env._('Minh chứng điều chỉnh công chỉ xem theo quyền phiếu, không chia sẻ công khai.'))
            if vals.get('res_model') == 'tp.hr.attendance.correction' and vals.get('res_id'):
                self._tp_check_evidence_edit([vals['res_id']])
        return super().create(vals_list)

    def write(self, vals):
        protected = self.sudo().filtered(lambda a: a.res_model == 'tp.hr.attendance.correction')
        if protected and (vals.get('public') or vals.get('access_token') or set(vals) & {'res_model', 'res_id', 'res_field'}):
            raise AccessError(self.env._('Không công khai hoặc chuyển minh chứng điều chỉnh sang nguồn khác.'))
        if protected:
            self._tp_check_evidence_edit(protected.mapped('res_id'))
        if vals.get('res_model') == 'tp.hr.attendance.correction' and vals.get('res_id'):
            self._tp_check_evidence_edit([vals['res_id']])
        if vals.get('res_model') == 'tp.hr.attendance.correction' and (vals.get('public') or vals.get('access_token') or any(a.public or a.access_token for a in self.sudo())):
            raise AccessError(self.env._('Minh chứng điều chỉnh công không được công khai hoặc có token.'))
        return super().write(vals)

    def unlink(self):
        protected = self.sudo().filtered(lambda a: a.res_model == 'tp.hr.attendance.correction')
        if protected:
            self._tp_check_evidence_edit(protected.mapped('res_id'))
        return super().unlink()

    def generate_access_token(self):
        if any(a.res_model == 'tp.hr.attendance.correction' for a in self.sudo()):
            raise AccessError(self.env._('Minh chứng điều chỉnh công không được tạo token chia sẻ.'))
        return super().generate_access_token()
