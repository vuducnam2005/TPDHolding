# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Core request record, frozen sequential approval steps, attachment guard and UI RPCs."""
import json
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

from markupsafe import Markup, escape

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL

from .request_common import (
    ADMIN_LEVEL_RULES,
    ALL_ATTENDANCE_HANDLER_KINDS,
    ALL_REQUIRED_LABEL,
    APPROVAL_POLICIES,
    APPROVAL_STATES,
    APPROVER_RULES,
    ATT_SUPPLEMENT_KINDS,
    ATTENDANCE_BRIDGE_HANDLER_KINDS,
    CUSTOM_FIELD_TYPES,
    DEFAULT_CATEGORY_BY_HANDLER,
    DEFAULT_TZ,
    DIRECT_MANAGER_SOURCES,
    EXECUTION_STATES,
    EXECUTOR_MODES,
    EXPENSE_KINDS,
    FINANCIAL_SETTLEMENT_STATES,
    FOLLOWER_EDIT_POLICIES,
    FOLLOWER_SOURCE_LABELS,
    HANDLER_KINDS,
    INTERNAL,
    IT_CATEGORIES,
    IT_IMPACTS,
    LEAVE_KINDS,
    LEAVE_UNITS,
    OLD_EQUIP_CONDITIONS,
    ONE_OF_SELECTED_LABEL,
    PRIORITIES,
    REQUEST_CATEGORIES,
    SAFE_RELATION_MODELS,
    STEP_DECISION_MODES,
    STEP_STATES,
    SUBMITTER_SCOPES,
    SWAP_KINDS,
    TRIP_KINDS,
    TYPE_APPROVER_RULE_KEYS,
    active_internal_users,
    add_company_working_hours,
    compute_business_trip_details,
    compute_early_leave_details,
    compute_late_arrival_details,
    compute_leave_workdays,
    compute_overtime_details,
    compute_shift_swap_details,
    delegated_admin_users,
    elapsed_company_working_hours,
    evaluate_visible_condition,
    fold_text,
    format_date_vn,
    format_dt_local,
    has_sensitive_password_pattern,
    internal,
    is_bridge,
    is_internal,
    is_live_admin_user,
    is_original_admin_user,
    is_request_manager,
    local_date_range_to_utc_bounds,
    lock_rows,
    original_admin_users,
    parse_hhmm_strict,
    require_request_manager,
    resolve_company_working_schedule,
    resolve_department_head,
    resolve_direct_manager,
    user_identity_rows,
)
from .request_type import (
    CATEGORY_LABELS,
    SYSTEM_ADMIN_NOTICE,
    instance_rule_label,
    route_status_label,
)

OWNER_EDITABLE_FIELDS = frozenset({
    'title',
    'description',
    'priority',
    'needed_date',
    'project_id',
    'follower_user_ids',
    'equipment_id',
    'equipment_category_id',
    'equipment_quantity',
    'equipment_desired_spec',
    'equipment_issue_detail',
    'it_category',
    'it_device_id',
    'it_urgency_impact',
    'att_work_date',
    'att_requested_in',
    'att_requested_out',
    'att_supplement_kind',
    'leave_kind',
    'leave_unit',
    'leave_date_from',
    'leave_date_to',
    'leave_days_count',
    'leave_handover_employee_id',
    'leave_handover_note',
    'late_date',
    'late_expected_time',
    'early_date',
    'early_expected_time',
    'trip_kind',
    'trip_destination',
    'trip_transport',
    'ot_date',
    'ot_time_from',
    'ot_time_to',
    'ot_work_content',
    'swap_kind',
    'swap_from_date',
    'swap_to_date',
    'swap_from_shift',
    'swap_to_shift',
    'expense_kind',
    'requested_amount',
    'beneficiary_note',
    'custom_values_json',
    'attachment_ids',
})

SYSTEM_GUARDED_FIELDS = frozenset({
    'code',
    'requester_user_id',
    'requester_employee_id',
    'department_id',
    'company_id',
    'requester_name_snap',
    'requester_code_snap',
    'department_name_snap',
    'equipment_name_snap',
    'approval_state',
    'execution_state',
    'version',
    'type_config_version',
    'submitted_at',
    'approved_at',
    'due_at',
    'current_step_id',
    'current_approver_ids',
    'all_approver_ids',
    'executor_user_ids',
    'assigned_executor_id',
    'execution_due_at',
    'execution_started_at',
    'execution_done_at',
    'execution_result',
    'execution_cancel_reason',
    'return_reason',
    'reject_reason',
    'withdraw_reason',
    'attendance_correction_id',
    'fulfilled_equipment_id',
    'old_equipment_condition',
    'equipment_move_ids',
    'equipment_repair_id',
    'equipment_proposal_id',
    'financial_settlement_state',
    'voucher_ref',
    'settlement_confirmed_by_id',
    'settlement_confirmed_at',
    'settlement_note',
    'linked_task_id',
    'step_ids',
    'history_ids',
    'overdue_notified_at',
    'selected_admin_ids',
    'escalated_by_id',
    'route_needs_review',
    'routing_alert_at',
    'schema_snapshot_json',
    'route_snapshot_json',
    'completed_at',
    'client_submit_key',
    'content_version',
    'submission_cycle',
    'is_archived',
    'archived_at',
    'archived_by_id',
    'invalidated_at',
    'invalidated_by_id',
    'invalidated_reason',
    'approved_amount',
    'approved_amount_set',
    'approved_amount_by_id',
    'approved_amount_at',
    'approved_amount_note',
    'last_nudged_at',
    'leave_workdays_detail_json',
    'leave_duration_hours',
    'late_schedule_start',
    'late_minutes',
    'late_is_retroactive',
    'late_schedule_note',
    'early_schedule_end',
    'early_minutes',
    'early_is_retroactive',
    'early_schedule_note',
    'ot_planned_minutes',
    'ot_planned_hours',
    'direct_manager_employee_id',
    'direct_manager_user_id',
    'direct_manager_source',
    'direct_manager_warning',
    'pwd_reset_contact_info',
    'pwd_reset_note',
    'pwd_reset_target_login',
    'pwd_reset_reminder_count',
    'pwd_reset_last_requested_at',
    'pwd_reset_completed_by_id',
    'pwd_reset_completed_at',
})

APPROVAL_DISPLAY = {
    'draft': 'Nháp',
    'returned': 'Cần bổ sung',
    'approved': 'Đã duyệt',
    'rejected': 'Từ chối',
    'withdrawn': 'Đã thu hồi',
    'invalidated': 'Đã vô hiệu lực',
}
DECISION_HISTORY_ACTIONS = ('approve_step', 'approve_final', 'return', 'reject', 'escalate', 'admin_intervene', 'transfer_approver')

STATE_LABELS = dict(APPROVAL_STATES)
EXEC_LABELS = dict(EXECUTION_STATES)
PRIORITY_LABELS = dict(PRIORITIES)
HANDLER_LABELS = dict(HANDLER_KINDS)


def _clock_str(val):
    if val is None or val is False:
        return ''
    try:
        total_min = round(float(val) * 60)
        h, m = divmod(total_min, 60)
        if 0 <= h < 24:
            return f'{h:02d}:{m:02d}'
    except (TypeError, ValueError):
        pass
    return ''


def _parse_clock_to_float(val):
    if isinstance(val, (int, float)) and not isinstance(val, bool):
        return float(val)
    text = str(val or '').strip()
    if not text:
        return None
    if ':' in text:
        parts = text.split(':')
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            h, m = int(parts[0]), int(parts[1])
            if 0 <= h < 24 and 0 <= m < 60:
                return h + m / 60.0
        return None
    try:
        num = float(text)
        return num if 0 <= num < 24 else None
    except ValueError:
        return None


class TpRequest(models.Model):
    _name = 'tp.request'
    _table = 'tp_yeu_cau'
    _description = 'Hồ sơ Yêu cầu phê duyệt'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'submitted_at desc, id desc'
    _rec_name = 'code'
    _check_company_auto = True

    # ------------------------------------------------------------------ Identity
    code = fields.Char(string='Mã đề nghị', readonly=True, copy=False, index=True, default='Mới')
    title = fields.Char(string='Tiêu đề', required=True, index=True)
    type_id = fields.Many2one('tp.request.type', string='Loại đề nghị', required=True, ondelete='restrict', index=True)
    category = fields.Selection(related='type_id.category', store=True, index=True, string='Nhóm danh mục')
    handler_kind = fields.Selection(related='type_id.handler_kind', store=True, index=True, string='Nhóm nghiệp vụ')
    type_config_version = fields.Integer(string='Phiên bản cấu hình áp dụng', default=1, readonly=True, copy=False)
    custom_values_json = fields.Text(string='Giá trị trường mở rộng (JSON)', copy=True)
    schema_snapshot_json = fields.Text(string='Ảnh chụp cấu hình trường lúc gửi (JSON)', readonly=True, copy=False)
    route_snapshot_json = fields.Text(string='Ảnh chụp tuyến duyệt lúc gửi (JSON)', readonly=True, copy=False)
    client_submit_key = fields.Char(string='Khóa gửi idempotent', readonly=True, copy=False, index=True)
    company_id = fields.Many2one('res.company', string='Công ty', required=True, readonly=True, index=True,
                                 default=lambda self: self.env.company)

    # ------------------------------------------------------------------ Requester & snapshots
    requester_user_id = fields.Many2one('res.users', string='Người gửi', required=True, readonly=True, index=True,
                                        default=lambda self: self.env.user, ondelete='restrict')
    requester_employee_id = fields.Many2one('hr.employee', string='Hồ sơ nhân viên', readonly=True, index=True,
                                            ondelete='restrict')
    department_id = fields.Many2one('hr.department', string='Phòng ban', readonly=True, index=True,
                                    ondelete='set null')
    requester_name_snap = fields.Char(string='Người gửi (lúc gửi)', readonly=True, copy=False)
    requester_code_snap = fields.Char(string='Mã nhân viên (lúc gửi)', readonly=True, copy=False)
    department_name_snap = fields.Char(string='Phòng ban (lúc gửi)', readonly=True, copy=False)

    # ------------------------------------------------------------------ General content
    description = fields.Text(string='Nội dung / lý do')
    priority = fields.Selection(PRIORITIES, string='Độ ưu tiên', required=True, default='normal', index=True)
    needed_date = fields.Date(string='Ngày cần đáp ứng')
    project_id = fields.Many2one('project.project', string='Dự án liên quan', ondelete='set null', index=True)
    follower_user_ids = fields.Many2many(
        'res.users', 'tp_lk_yeu_cau_nguoi_theo_doi', 'request_id', 'user_id',
        string='Người theo dõi', domain=[('share', '=', False), ('active', '=', True)],
    )
    follower_meta_json = fields.Text(string='Nguồn người theo dõi (JSON)', readonly=True, copy=False)
    forward_depth = fields.Integer(string='Số lần chuyển tiếp phiên bản hiện tại', default=0, readonly=True, copy=False)
    attachment_ids = fields.Many2many(
        'ir.attachment', 'tp_lk_yeu_cau_tep', 'request_id', 'attachment_id',
        string='Tệp đính kèm', copy=False,
    )

    # ------------------------------------------------------------------ Lifecycle (2 separate layers)
    approval_state = fields.Selection(APPROVAL_STATES, string='Trạng thái phê duyệt', required=True,
                                      default='draft', readonly=True, index=True, copy=False)
    execution_state = fields.Selection(EXECUTION_STATES, string='Trạng thái thực hiện', required=True,
                                       default='not_applicable', readonly=True, index=True, copy=False)
    version = fields.Integer(string='Phiên bản hồ sơ', required=True, default=1, readonly=True, copy=False)
    submitted_at = fields.Datetime(string='Thời điểm gửi', readonly=True, index=True, copy=False)
    approved_at = fields.Datetime(string='Thời điểm hoàn tất duyệt', readonly=True, copy=False)
    completed_at = fields.Datetime(string='Thời điểm hoàn thành xử lý', readonly=True, index=True, copy=False)
    due_at = fields.Datetime(string='Hạn xử lý bước hiện tại', readonly=True, index=True, copy=False)
    is_overdue = fields.Boolean(string='Quá hạn', compute='_compute_is_overdue', search='_search_is_overdue')
    overdue_notified_at = fields.Datetime(string='Đã nhắc quá hạn lúc', readonly=True, copy=False)

    # ------------------------------------------------------------------ Approval route & execution
    step_ids = fields.One2many('tp.request.step', 'request_id', string='Tuyến duyệt hồ sơ', readonly=True, copy=False)
    current_step_id = fields.Many2one('tp.request.step', string='Bước duyệt hiện tại', readonly=True, copy=False,
                                      ondelete='set null')
    current_step_name = fields.Char(related='current_step_id.name', store=True, string='Tên bước hiện tại')
    current_approver_ids = fields.Many2many(
        'res.users', 'tp_lk_yeu_cau_nguoi_duyet_hien_tai', 'request_id', 'user_id',
        string='Người đang đến lượt duyệt', readonly=True, copy=False,
    )
    all_approver_ids = fields.Many2many(
        'res.users', 'tp_lk_yeu_cau_tat_ca_nguoi_duyet', 'request_id', 'user_id',
        string='Tất cả người trong tuyến duyệt', readonly=True, copy=False,
    )
    # REQ-ROUTE-001: admin level of the management route = only the admins chosen for this request.
    selected_admin_ids = fields.Many2many(
        'res.users', 'tp_lk_yeu_cau_quan_tri_duoc_chon', 'request_id', 'user_id',
        string='Admin được chọn xử lý', readonly=True, copy=False,
    )
    escalated_by_id = fields.Many2one('res.users', string='Người chuyển lên admin', readonly=True, copy=False,
                                      ondelete='restrict')
    route_needs_review = fields.Boolean(string='Cần Admin hệ thống xác nhận tuyến', readonly=True, copy=False,
                                        index=True)
    routing_alert_at = fields.Datetime(string='Đã cảnh báo mất người xử lý lúc', readonly=True, copy=False)
    executor_user_ids = fields.Many2many(
        'res.users', 'tp_lk_yeu_cau_nguoi_thuc_hien', 'request_id', 'user_id',
        string='Người được phép thực hiện', readonly=True, copy=False,
    )
    assigned_executor_id = fields.Many2one('res.users', string='Người nhận thực hiện', readonly=True, copy=False,
                                           ondelete='restrict')
    execution_due_at = fields.Datetime(string='Hạn thực hiện', readonly=True, copy=False)
    execution_started_at = fields.Datetime(string='Bắt đầu thực hiện lúc', readonly=True, copy=False)
    execution_done_at = fields.Datetime(string='Hoàn thành thực hiện lúc', readonly=True, copy=False)
    execution_result = fields.Text(string='Kết quả thực hiện', readonly=True, copy=False)
    execution_cancel_reason = fields.Text(string='Lý do không thể thực hiện', readonly=True, copy=False)

    return_reason = fields.Text(string='Lý do trả lại gần nhất', readonly=True, copy=False)
    reject_reason = fields.Text(string='Lý do từ chối', readonly=True, copy=False)
    withdraw_reason = fields.Text(string='Lý do rút / hủy', readonly=True, copy=False)
    source_request_id = fields.Many2one('tp.request', string='Tạo mới từ hồ sơ cũ', readonly=True, copy=False,
                                        ondelete='set null')

    # ------------------------------------------------------------------ Attendance integration (1-1)
    attendance_correction_id = fields.Many2one(
        'tp.hr.attendance.correction', string='Phiếu điều chỉnh công gốc', readonly=True, copy=False,
        ondelete='restrict', index='btree_not_null',
    )
    att_work_date = fields.Date(string='Ngày công cần điều chỉnh')
    att_requested_in = fields.Float(string='Giờ vào đề nghị')
    att_requested_out = fields.Float(string='Giờ ra đề nghị')
    att_current_in = fields.Char(string='Giờ vào đang ghi', readonly=True, copy=False)
    att_current_out = fields.Char(string='Giờ ra đang ghi', readonly=True, copy=False)
    att_supplement_kind = fields.Selection(ATT_SUPPLEMENT_KINDS, string='Loại bổ sung chấm công', default='missing_out')

    # ------------------------------------------------------------------ Equipment & IT fields
    equipment_id = fields.Many2one('maintenance.equipment', string='Thiết bị đang dùng liên quan', ondelete='restrict')
    equipment_name_snap = fields.Char(string='Thiết bị (lúc gửi)', readonly=True, copy=False)
    equipment_category_id = fields.Many2one('maintenance.equipment.category', string='Loại thiết bị', ondelete='set null')
    equipment_quantity = fields.Integer(string='Số lượng đề nghị', default=1)
    equipment_desired_spec = fields.Text(string='Cấu hình / yêu cầu mong muốn')
    equipment_issue_detail = fields.Text(string='Mô tả hiện tượng / lỗi')

    fulfilled_equipment_id = fields.Many2one('maintenance.equipment', string='Thiết bị đã cấp / đổi sang',
                                             readonly=True, copy=False, ondelete='restrict')
    old_equipment_condition = fields.Selection(OLD_EQUIP_CONDITIONS, string='Tình trạng máy cũ khi thu hồi',
                                               readonly=True, copy=False)
    equipment_move_ids = fields.Many2many('tp.equipment.move', 'tp_lk_yeu_cau_phieu_ban_giao_thiet_bi', 'request_id', 'move_id',
                                          string='Phiếu bàn giao / thu hồi liên kết', readonly=True, copy=False)
    equipment_repair_id = fields.Many2one('maintenance.request', string='Phiếu sửa chữa liên kết',
                                          readonly=True, copy=False, ondelete='set null')
    equipment_proposal_id = fields.Many2one('tp.equipment.proposal', string='Đề xuất mua sắm thiết bị liên kết',
                                            readonly=True, copy=False, ondelete='set null')

    it_category = fields.Selection(IT_CATEGORIES, string='Nhóm hỗ trợ IT')
    it_device_id = fields.Many2one('maintenance.equipment', string='Thiết bị gặp sự cố IT', ondelete='set null')
    it_urgency_impact = fields.Selection(IT_IMPACTS, string='Mức độ ảnh hưởng', default='self')

    # ------------------------------------------------------------------ Leave, Late Arrival, Business Trip & Expense/Advance fields
    leave_kind = fields.Selection(LEAVE_KINDS, string='Loại nghỉ phép', default='annual')
    leave_unit = fields.Selection(LEAVE_UNITS, string='Hình thức nghỉ', default='full_day')
    leave_date_from = fields.Date(string='Từ ngày', index=True)
    leave_date_to = fields.Date(string='Đến ngày', index=True)
    leave_days_count = fields.Float(string='Số ngày đăng ký', default=1.0, digits=(8, 1))
    leave_duration_hours = fields.Float(string='Thời lượng theo lịch (giờ)', default=0.0, digits=(8, 2), readonly=True)
    leave_workdays_detail_json = fields.Text(string='Chi tiết ngày làm việc tính nghỉ', readonly=True, copy=False)
    leave_handover_employee_id = fields.Many2one(
        'hr.employee',
        string='Người nhận bàn giao công việc',
        check_company=True,
        ondelete='set null',
    )
    leave_handover_note = fields.Char(string='Bàn giao công việc cho')
    late_date = fields.Date(string='Ngày xin đi muộn', index=True)
    late_schedule_start = fields.Char(string='Giờ bắt đầu ca theo lịch', readonly=True)
    late_expected_time = fields.Char(string='Giờ dự kiến có mặt')
    late_minutes = fields.Integer(string='Số phút xin đi muộn', default=0, readonly=True)
    late_is_retroactive = fields.Boolean(string='Đơn đi muộn hồi tố', default=False, readonly=True)
    late_schedule_note = fields.Char(string='Ghi chú lịch làm việc', readonly=True)
    early_date = fields.Date(string='Ngày xin về sớm', index=True)
    early_schedule_end = fields.Char(string='Giờ kết thúc ca theo lịch', readonly=True)
    early_expected_time = fields.Char(string='Giờ dự kiến về')
    early_minutes = fields.Integer(string='Số phút xin về sớm', default=0, readonly=True)
    early_is_retroactive = fields.Boolean(string='Đơn về sớm hồi tố', default=False, readonly=True)
    early_schedule_note = fields.Char(string='Ghi chú lịch về sớm', readonly=True)
    direct_manager_employee_id = fields.Many2one(
        'hr.employee', string='Quản lý trực tiếp (lúc gửi)', readonly=True, copy=False, ondelete='set null',
    )
    direct_manager_user_id = fields.Many2one(
        'res.users', string='Tài khoản quản lý trực tiếp', readonly=True, copy=False, ondelete='set null',
    )
    direct_manager_source = fields.Selection(
        DIRECT_MANAGER_SOURCES, string='Nguồn xác định quản lý', readonly=True, copy=False,
    )
    direct_manager_warning = fields.Char(string='Cảnh báo cấu hình quản lý', readonly=True, copy=False)
    trip_kind = fields.Selection(TRIP_KINDS, string='Hình thức công tác', default='business_trip')
    trip_destination = fields.Char(string='Địa điểm / Tuyến công tác')
    trip_transport = fields.Char(string='Phương tiện di chuyển')
    ot_date = fields.Date(string='Ngày đăng ký tăng ca', index=True)
    ot_time_from = fields.Char(string='Giờ bắt đầu tăng ca')
    ot_time_to = fields.Char(string='Giờ kết thúc tăng ca')
    ot_planned_minutes = fields.Integer(string='Số phút tăng ca được phép', default=0, readonly=True)
    ot_planned_hours = fields.Float(string='Số giờ tăng ca được phép', default=0.0, digits=(8, 2), readonly=True)
    ot_work_content = fields.Char(string='Nội dung công việc tăng ca')
    swap_kind = fields.Selection(SWAP_KINDS, string='Hình thức đổi ca / làm bù', default='shift_swap')
    swap_from_date = fields.Date(string='Ngày làm / ca hiện tại', index=True)
    swap_to_date = fields.Date(string='Ngày / ca thay thế', index=True)
    swap_from_shift = fields.Char(string='Ca làm hiện tại')
    swap_to_shift = fields.Char(string='Ca đề nghị thay thế')

    expense_kind = fields.Selection(EXPENSE_KINDS, string='Phân loại chi phí', default='advance')
    currency_id = fields.Many2one(
        'res.currency',
        string='Loại tiền',
        default=lambda self: self.env.company.currency_id,
        readonly=True,
    )
    requested_amount = fields.Monetary(
        string='Số tiền đề nghị',
        currency_field='currency_id',
        default=0.0,
    )
    beneficiary_note = fields.Char(string='Thông tin thụ hưởng / căn cứ')
    financial_settlement_state = fields.Selection(
        FINANCIAL_SETTLEMENT_STATES,
        string='Trạng thái thực chi / chứng từ',
        default='not_applicable',
        readonly=True,
        copy=False,
        index=True,
    )
    voucher_ref = fields.Char(string='Số chứng từ thực chi', readonly=True, copy=False)
    settlement_confirmed_by_id = fields.Many2one('res.users', string='Người đối chiếu thực chi', readonly=True, copy=False)
    settlement_confirmed_at = fields.Datetime(string='Thời điểm đối chiếu thực chi', readonly=True, copy=False)
    settlement_note = fields.Text(string='Ghi chú đối chiếu chứng từ', readonly=True, copy=False)
    linked_task_id = fields.Many2one('project.task', string='Công việc phát sinh liên kết', readonly=True, copy=False, ondelete='set null')

    # ------------------------------------------------------------------ Immutable audit history
    history_ids = fields.One2many('tp.request.history', 'request_id', string='Lịch sử hệ thống', readonly=True)

    _code_unique = models.UniqueIndex("(code) WHERE code IS NOT NULL AND code != 'Mới'", 'Mã đề nghị đã tồn tại.')
    _att_correction_unique = models.UniqueIndex(
        '(attendance_correction_id) WHERE attendance_correction_id IS NOT NULL',
        'Mỗi phiếu điều chỉnh công chỉ gắn với một hồ sơ đề nghị.',
    )
    _submit_key_unique = models.UniqueIndex(
        "(requester_user_id, client_submit_key) WHERE client_submit_key IS NOT NULL AND client_submit_key != ''",
        'Yêu cầu gửi trùng đã được ghi nhận trước đó.',
    )

    # ------------------------------------------------------------------ Mail override (internal only, no external email)
    def _notify_thread_by_email(self, message, recipients_data, msg_vals=False, **kwargs):
        """Never send unsolicited external email/Zalo; internal Odoo inbox + bus only (Section XIV)."""
        return True

    # ------------------------------------------------------------------ Constraints
    @api.constrains('leave_handover_employee_id', 'company_id')
    def _check_leave_handover_company(self):
        for rec in self:
            if rec.leave_handover_employee_id and rec.company_id:
                emp_comp = rec.leave_handover_employee_id.sudo().company_id
                if emp_comp and emp_comp != rec.company_id:
                    raise ValidationError(_('Người nhận bàn giao phải thuộc cùng công ty với hồ sơ đề nghị.'))

    # ------------------------------------------------------------------ Computes
    @api.depends('approval_state', 'due_at', 'execution_state', 'execution_due_at')
    def _compute_is_overdue(self):
        now = fields.Datetime.now()
        for rec in self:
            over_app = bool(rec.approval_state == 'pending' and rec.due_at and rec.due_at < now)
            over_exec = bool(
                rec.approval_state == 'approved'
                and rec.execution_state in ('pending', 'in_progress')
                and rec.execution_due_at
                and rec.execution_due_at < now,
            )
            rec.is_overdue = over_app or over_exec

    def _search_is_overdue(self, operator, value):
        now = fields.Datetime.now()
        over_dom = [
            '|',
            '&', ('approval_state', '=', 'pending'), ('due_at', '<', now),
            '&', ('approval_state', '=', 'approved'),
            '&', ('execution_state', 'in', ('pending', 'in_progress')), ('execution_due_at', '<', now),
        ]
        if operator in ('in', 'not in'):
            vals = {bool(v) for v in (value or [])}
            if vals == {True, False}:
                return Domain.TRUE if operator == 'in' else Domain.FALSE
            if not vals:
                return Domain.FALSE if operator == 'in' else Domain.TRUE
            want_true = (True in vals) if operator == 'in' else (True not in vals)
        else:
            want_true = (operator == '=' and bool(value)) or (operator == '!=' and not bool(value))
        return over_dom if want_true else ['!'] + over_dom

    # ------------------------------------------------------------------ Helpers
    @api.model
    def _tp_own_employee(self, user=None, company=None):
        user = user or self.env.user
        company = company or self.env.company
        return self.env['hr.employee'].sudo().search([
            ('user_id', '=', user.id),
            ('company_id', '=', company.id),
        ], limit=1)

    def _tp_record_history(self, action, state_before='', state_after='', step_name='', note='', result_ref='', actor=None):
        actor = actor or self.env.user
        rows = []
        for rec in self:
            rows.append({
                'request_id': rec.id,
                'actor_id': actor.id,
                'actor_name': actor.sudo().name or '',
                'action': action,
                'state_before': state_before or '',
                'state_after': state_after or '',
                'step_name': step_name or '',
                'note': (note or '').strip() or False,
                'request_version': rec.version,
                'result_ref': result_ref or False,
            })
        if rows:
            internal(self.env['tp.request.history']).create(rows)

    def _tp_push_request_bus(self, users, event_type='updated'):
        """Queue post-commit realtime bus invalidation to relevant active company users + live delegates."""
        if not self or 'bus.bus' not in self.env:
            return
        bus = self.env['bus.bus'].sudo()
        Del = self.env['tp.request.delegation'].sudo() if 'tp.request.delegation' in self.env else None
        now = fields.Datetime.now()
        for rec in self:
            raw_users = active_internal_users(users, company=rec.company_id) if users else self.env['res.users']
            target_ids = set(raw_users.ids)
            if Del and target_ids and rec.handler_kind != 'password_reset':
                active_dels = Del.search([
                    ('company_id', '=', rec.company_id.id),
                    ('state', '=', 'active'),
                    ('date_from', '<=', now),
                    ('date_to', '>=', now),
                    ('delegator_id', 'in', list(target_ids)),
                ])
                if active_dels:
                    target_ids.update(
                        active_internal_users(active_dels.mapped('delegate_id'), company=rec.company_id).ids,
                    )
            if not target_ids:
                continue
            payload = {
                'request_id': rec.id,
                'code': rec.code or '',
                'event': event_type,
                'approval_state': rec.approval_state,
                'execution_state': rec.execution_state,
                'company_id': rec.company_id.id,
            }
            for target_u in self.env['res.users'].sudo().browse(sorted(target_ids)):
                bus._sendone(target_u, 'tp_request/updated', payload)

    def _tp_notify_internal(self, recipients, subject, body_text, event_type='updated'):
        """Send internal Odoo inbox notification + realtime bus ping without external email."""
        self.ensure_one()
        users = active_internal_users(recipients, company=self.company_id)
        if not users:
            return
        url = (
            f'/app/cham-cong/yeu-cau?don={self.id}'
            if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS
            else f'/app/de-nghi/ho-so/{self.id}'
        )
        html_body = Markup(
            '<p><strong>%s</strong> — <a href="%s">%s: %s</a></p><p>%s</p>',
        ) % (escape(subject), escape(url), escape(self.code), escape(self.title), escape(body_text))
        msg = internal(self).with_context(
            mail_notify_noemail=True,
            mail_post_autofollow=False,
        ).message_post(
            body=html_body,
            subject=subject,
            partner_ids=users.mapped('partner_id').ids,
            message_type='notification',
            subtype_xmlid='mail.mt_note',
        )
        bell_targets = (users - self.env.user).sudo().filtered(lambda u: u.partner_id)
        if msg and bell_targets:
            Notif = self.env['mail.notification'].sudo()
            existing_pids = set(msg.sudo().notification_ids.mapped('res_partner_id').ids)
            notif_vals = [
                {
                    'mail_message_id': msg.id,
                    'res_partner_id': u.partner_id.id,
                    'notification_type': 'inbox',
                    'notification_status': 'sent',
                    'is_read': False,
                }
                for u in bell_targets
                if u.partner_id.id not in existing_pids
            ]
            if notif_vals:
                Notif.create(notif_vals)
        bus = self.env['bus.bus'].sudo()
        for user in users:
            bus._sendone(user, 'tp_request/updated', {
                'request_id': self.id,
                'code': self.code,
                'event': event_type,
                'approval_state': self.approval_state,
                'execution_state': self.execution_state,
            })

    def _tp_system_monitors(self, exclude=None):
        """Admin hệ thống (live Original Admin) of the request company: always receives, not removable."""
        self.ensure_one()
        users = original_admin_users(self.env, company=self.company_id)
        return users - exclude if exclude else users

    def _tp_notify_monitors(self, subject, body_text, event_type, exclude=None):
        """Monitoring copy for the Admin hệ thống, deduplicated against the assignees and the actor."""
        self.ensure_one()
        skip = (exclude or self.env['res.users']) | self.env.user
        monitors = self._tp_system_monitors(exclude=skip)
        if monitors:
            self._tp_notify_internal(monitors, subject, body_text, event_type=event_type)

    def _tp_close_stale_notifications(self, users):
        """Mark this request's system notifications read for users whose pending work just ended."""
        self.ensure_one()
        users = users.sudo().filtered(lambda u: u.partner_id)
        if not users:
            return
        notifs = self.env['mail.notification'].sudo().search([
            ('mail_message_id.model', '=', self._name),
            ('mail_message_id.res_id', '=', self.id),
            ('res_partner_id', 'in', users.partner_id.ids),
            ('is_read', '=', False),
        ])
        if not notifs:
            return
        notifs.write({'is_read': True})
        for user in users:
            mine = notifs.filtered(lambda n, partner=user.partner_id: n.res_partner_id == partner)
            if mine and hasattr(user, '_bus_send'):
                user._bus_send('mail.message/mark_as_read', {
                    'message_ids': mine.mail_message_id.ids,
                    'needaction_inbox_counter': user.partner_id._get_needaction_count(),
                })

    def _tp_validate_linked_objects(self, vals, rtype=None):
        """Ensure non-admin users cannot link projects/equipment outside their real scope."""
        if self.env.su or is_internal(self) or is_bridge(self):
            return
        if vals.get('project_id'):
            proj = self.env['project.project'].browse(vals['project_id']).exists()
            if not proj:
                raise ValidationError(_('Dự án được chọn không tồn tại.'))
            proj.check_access('read')
        own_emp = self._tp_own_employee(self.env.user, self.env.company)
        for eq_field in ('equipment_id', 'it_device_id'):
            eq_id = vals.get(eq_field)
            if eq_id:
                eq = self.env['maintenance.equipment'].sudo().browse(eq_id).exists()
                if not eq or eq.tp_lifecycle != 'active':
                    raise ValidationError(_('Thiết bị được chọn không hợp lệ hoặc đã ngừng quản lý.'))
                if not is_live_admin_user(self.env.user, company=self.env.company):
                    if not own_emp or eq.tp_employee_id != own_emp or eq.tp_custody not in ('employee', 'loan'):
                        raise AccessError(_('Bạn chỉ được chọn thiết bị hiện đang được bàn giao cho chính mình.'))

    # ------------------------------------------------------------------ CRUD Guards
    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self) and not is_bridge(self):
            for vals in vals_list:
                forbidden = SYSTEM_GUARDED_FIELDS & set(vals)
                if forbidden:
                    raise AccessError(_(
                        'Không được ghi trực tiếp thông tin hệ thống hoặc trạng thái phê duyệt (%s).',
                        ', '.join(sorted(forbidden)),
                    ))
                rtype = self.env['tp.request.type'].browse(vals.get('type_id')).exists()
                if not rtype or not rtype.active:
                    raise UserError(_('Loại đề nghị không tồn tại hoặc đã ngừng sử dụng.'))
                company = self.env.company
                emp = self._tp_own_employee(self.env.user, company)
                if not rtype._tp_user_can_submit(self.env.user, employee=emp):
                    raise AccessError(_('Tài khoản của bạn không thuộc phạm vi được gửi loại đề nghị “%s”.', rtype.name))
                self._tp_validate_linked_objects(vals, rtype=rtype)
                vals.update({
                    'company_id': company.id,
                    'requester_user_id': self.env.uid,
                    'requester_employee_id': emp.id if emp else False,
                    'department_id': emp.department_id.id if emp and emp.department_id else False,
                    'requester_name_snap': emp.name if emp else self.env.user.name,
                    'requester_code_snap': emp.tp_employee_code if emp else '',
                    'department_name_snap': emp.department_id.name if emp and emp.department_id else '',
                    'approval_state': 'draft',
                    'execution_state': 'waiting_approval' if rtype.requires_execution else 'not_applicable',
                    'version': 1,
                    'type_config_version': rtype.published_version or rtype.config_version or 1,
                })
                if not vals.get('priority'):
                    vals['priority'] = rtype.default_priority or 'normal'
                if vals.get('equipment_id'):
                    eq = self.env['maintenance.equipment'].sudo().browse(vals['equipment_id'])
                    vals['equipment_name_snap'] = eq.display_name
        for vals in vals_list:
            if not vals.get('code') or vals['code'] == 'Mới':
                vals['code'] = self.env['ir.sequence'].sudo().next_by_code('tp.request') or 'DN-0000'
        records = super().create(vals_list)
        if not is_bridge(self):
            records._tp_record_history(
                'create', state_before='', state_after='draft',
                note=records[0].title if len(records) == 1 else '',
            )
        return records

    def write(self, vals):
        if is_internal(self) or is_bridge(self):
            return super().write(vals)
        self.check_access('write')
        self._tp_lock_with_corrections()
        forbidden = set(vals) - OWNER_EDITABLE_FIELDS
        if forbidden:
            raise AccessError(_(
                'Không được sửa trực tiếp trường hệ thống / trạng thái (%s). Dùng các nút thao tác nghiệp vụ.',
                ', '.join(sorted(forbidden)),
            ))
        for rec in self:
            if rec.requester_user_id != self.env.user:
                raise AccessError(_('Chỉ người gửi mới được sửa nội dung đề nghị của mình.'))
            if rec.approval_state not in ('draft', 'returned'):
                raise UserError(_(
                    'Hồ sơ %(code)s đang ở trạng thái “%(state)s”, không thể sửa nội dung.',
                    code=rec.code, state=STATE_LABELS.get(rec.approval_state, rec.approval_state),
                ))
        self._tp_validate_linked_objects(vals)
        vals = dict(vals)
        if 'equipment_id' in vals:
            eq = self.env['maintenance.equipment'].sudo().browse(vals['equipment_id']) if vals['equipment_id'] else False
            vals['equipment_name_snap'] = eq.display_name if eq else False
        return super().write(vals)

    def unlink(self):
        if is_internal(self) or is_bridge(self):
            return super(TpRequest, self.with_context(_tp_request_cascade_draft=INTERNAL)).unlink()
        self.check_access('unlink')
        self._tp_lock_with_corrections()
        for rec in self:
            if rec.requester_user_id != self.env.user:
                raise AccessError(_('Chỉ người lập được xóa bản nháp của mình.'))
            if rec.approval_state != 'draft' or rec.version > 1:
                raise UserError(_('Không được xóa hồ sơ đã gửi để bảo toàn lịch sử; hãy dùng chức năng Rút đề nghị.'))
        return super(TpRequest, self.with_context(_tp_request_cascade_draft=INTERNAL)).unlink()

    def copy(self, default=None):
        raise UserError(_('Dùng chức năng "Tạo hồ sơ mới từ bản cũ" thay vì nhân bản trực tiếp.'))

    # ------------------------------------------------------------------ Custom dynamic fields & Validation helper
    @staticmethod
    def _tp_load_json_dict(raw):
        if isinstance(raw, dict):
            return dict(raw)
        if not raw:
            return {}
        try:
            loaded = json.loads(raw)
            return dict(loaded) if isinstance(loaded, dict) else {}
        except (json.JSONDecodeError, TypeError):
            return {}

    def _tp_parse_and_validate_custom_values(self, rtype, raw_values, schema=None, is_submit=True,
                                             existing_values=None, company=None):
        """Parse, sanitize, and validate dynamic fields; preserves archived/hidden answers safely."""
        schema_list = schema if schema is not None else rtype._tp_effective_schema()
        incoming = self._tp_load_json_dict(raw_values)
        merged = self._tp_load_json_dict(existing_values)
        company = company or self.env.company
        errors = []

        # Merge incoming scalar/list values by schema field type
        by_code = {f.get('code'): f for f in schema_list if isinstance(f, dict) and f.get('code')}
        for code, val in incoming.items():
            fdef = by_code.get(code)
            if not fdef:
                merged[code] = val
                continue
            ftype = fdef.get('field_type')
            if ftype == 'boolean':
                merged[code] = bool(val)
            elif ftype == 'integer':
                if val in (None, '', False):
                    merged[code] = ''
                else:
                    try:
                        merged[code] = int(val)
                    except (TypeError, ValueError):
                        merged[code] = str(val)
                        errors.append({
                            'id': f'cf_{code}', 'label': fdef.get('label', code),
                            'location': fdef.get('section_name') or 'Thông tin bổ sung',
                            'message': f'{fdef.get("label", code)} phải là số nguyên hợp lệ.',
                        })
            elif ftype == 'float':
                if val in (None, '', False):
                    merged[code] = ''
                else:
                    try:
                        merged[code] = float(val)
                    except (TypeError, ValueError):
                        merged[code] = str(val)
                        errors.append({
                            'id': f'cf_{code}', 'label': fdef.get('label', code),
                            'location': fdef.get('section_name') or 'Thông tin bổ sung',
                            'message': f'{fdef.get("label", code)} phải là giá trị số hợp lệ.',
                        })
            elif ftype == 'selection_many':
                if isinstance(val, (list, tuple)):
                    merged[code] = [str(x).strip() for x in val if str(x).strip()]
                elif val:
                    merged[code] = [str(val).strip()]
                else:
                    merged[code] = []
            elif ftype == 'relation':
                if val in (None, '', False, 0, '0'):
                    merged[code] = False
                else:
                    try:
                        merged[code] = int(val)
                    except (TypeError, ValueError):
                        merged[code] = False
                        errors.append({
                            'id': f'cf_{code}', 'label': fdef.get('label', code),
                            'location': fdef.get('section_name') or 'Thông tin bổ sung',
                            'message': f'Giá trị liên kết của {fdef.get("label", code)} không hợp lệ.',
                        })
            else:
                merged[code] = str(val).strip() if val not in (None, False) else ''

        # Validate visible fields
        err_ids = {e['id'] for e in errors}
        for fdef in schema_list:
            code = fdef.get('code')
            if not code or not fdef.get('active', True):
                continue
            if not evaluate_visible_condition(fdef.get('visible_condition'), merged):
                continue
            val = merged.get(code)
            ftype = fdef.get('field_type')
            loc = fdef.get('section_name') or 'Thông tin bổ sung'
            lbl = fdef.get('label') or code
            fid = f'cf_{code}'

            # Option / allowlisted relation verification
            if val not in (None, '', False, []):
                if ftype == 'selection_one':
                    valid_keys = {o.get('key') for o in (fdef.get('options') or [])}
                    if valid_keys and val not in valid_keys and fid not in err_ids:
                        errors.append({'id': fid, 'label': lbl, 'location': loc,
                                       'message': f'Lựa chọn không hợp lệ cho trường {lbl}.'})
                        err_ids.add(fid)
                elif ftype == 'selection_many':
                    valid_keys = {o.get('key') for o in (fdef.get('options') or [])}
                    if valid_keys and isinstance(val, list) and any(item not in valid_keys for item in val) and fid not in err_ids:
                        errors.append({'id': fid, 'label': lbl, 'location': loc,
                                       'message': f'Có lựa chọn không hợp lệ trong trường {lbl}.'})
                        err_ids.add(fid)
                elif ftype == 'relation' and isinstance(val, int) and fid not in err_ids:
                    rel_model = fdef.get('relation_model')
                    ok_rel = False
                    if rel_model == 'hr.department':
                        ok_rel = bool(self.env['hr.department'].sudo().search_count([
                            ('id', '=', val), ('company_id', '=', company.id), ('active', '=', True),
                        ]))
                    elif rel_model == 'tp_safe_colleagues':
                        ok_rel = bool(self.env['hr.employee'].sudo().search_count([
                            ('user_id', '=', val), ('company_id', '=', company.id), ('active', '=', True),
                            ('user_id.active', '=', True), ('user_id.share', '=', False),
                        ]))
                    elif rel_model == 'project.project':
                        proj = self.env['project.project'].browse(val).exists()
                        if proj:
                            try:
                                proj.check_access('read')
                                ok_rel = True
                            except AccessError:
                                ok_rel = False
                    elif rel_model == 'own_equipment':
                        own_ids = {eq['id'] for eq in self.tp_my_equipment_options()}
                        ok_rel = val in own_ids
                    if not ok_rel:
                        errors.append({'id': fid, 'label': lbl, 'location': loc,
                                       'message': f'Mục liên kết đã chọn ở trường {lbl} không hợp lệ hoặc không có quyền truy cập.'})
                        err_ids.add(fid)

            if is_submit and fdef.get('required') and fid not in err_ids:
                missing = False
                if ftype == 'boolean':
                    missing = not bool(val)
                elif ftype == 'selection_many':
                    missing = not isinstance(val, list) or len(val) == 0
                elif ftype in ('integer', 'float'):
                    missing = val in (None, '', False)
                else:
                    missing = val in (None, '', False)
                if missing:
                    errors.append({
                        'id': fid, 'label': lbl, 'location': loc,
                        'message': f'Vui lòng nhập / chọn {lbl}.',
                    })
                    err_ids.add(fid)

        return merged, errors

    def _tp_format_custom_fields_view(self, schema_list, values_dict, company=None):
        """Format dynamic custom fields with safe display labels for Detail rendering."""
        company = company or self.company_id or self.env.company
        out = []
        for fdef in (schema_list or []):
            code = fdef.get('code')
            if not code:
                continue
            val = (values_dict or {}).get(code)
            visible = evaluate_visible_condition(fdef.get('visible_condition'), values_dict)
            if not visible and val in (None, '', False, []):
                continue
            ftype = fdef.get('field_type')
            display = '—'
            if ftype == 'boolean':
                display = 'Có' if val else 'Không'
            elif ftype == 'selection_one':
                opt_map = {o['key']: o['label'] for o in (fdef.get('options') or []) if 'key' in o}
                display = opt_map.get(val, str(val or '—'))
            elif ftype == 'selection_many':
                opt_map = {o['key']: o['label'] for o in (fdef.get('options') or []) if 'key' in o}
                items = val if isinstance(val, list) else ([val] if val else [])
                display = ', '.join(opt_map.get(k, str(k)) for k in items) or '—'
            elif ftype == 'relation' and val:
                rel_model = fdef.get('relation_model')
                if rel_model == 'hr.department':
                    d = self.env['hr.department'].sudo().browse(int(val)).exists()
                    display = d.name if d else f'#{val}'
                elif rel_model == 'tp_safe_colleagues':
                    u = self.env['res.users'].sudo().browse(int(val)).exists()
                    display = u.name if u else f'#{val}'
                elif rel_model == 'project.project':
                    p = self.env['project.project'].sudo().browse(int(val)).exists()
                    if p:
                        try:
                            p.sudo(False).check_access('read')
                            display = f'{p.tp_code} · {p.name}' if p.tp_code else p.name
                        except AccessError:
                            display = 'Dự án nội bộ (giới hạn quyền xem)'
                    else:
                        display = '—'
                elif rel_model == 'own_equipment':
                    eq = self.env['maintenance.equipment'].sudo().browse(int(val)).exists()
                    display = eq.display_name if eq else f'#{val}'
            elif val not in (None, '', False):
                if ftype == 'date':
                    try:
                        display = format_date_vn(fields.Date.from_string(str(val)))
                    except ValueError:
                        display = str(val)
                else:
                    display = str(val)
            out.append({
                'code': code,
                'label': fdef.get('label') or code,
                'section_name': fdef.get('section_name') or 'Thông tin bổ sung',
                'field_type': ftype,
                'value': val if val is not None else '',
                'display': display,
                'required': bool(fdef.get('required')),
                'hidden_now': not visible,
            })
        return out

    def _tp_collect_validation_errors(self):
        """Return list of {id, label, location, message} for missing/invalid required fields."""
        self.ensure_one()
        errors = []
        rtype = self.type_id
        if not (self.title or '').strip():
            errors.append({'id': 'req_title', 'label': 'Tiêu đề đề nghị', 'location': 'Thông tin chung',
                           'message': 'Vui lòng nhập Tiêu đề đề nghị.'})
        if rtype.require_reason and not (self.description or '').strip():
            errors.append({'id': 'req_description', 'label': 'Nội dung / lý do', 'location': 'Thông tin chung',
                           'message': 'Vui lòng nhập Nội dung / lý do.'})
        if rtype.require_needed_date and not self.needed_date:
            errors.append({'id': 'req_needed_date', 'label': 'Ngày cần đáp ứng', 'location': 'Thông tin chung',
                           'message': 'Vui lòng chọn Ngày cần đáp ứng.'})
        if rtype.require_attachment and not self.attachment_ids:
            errors.append({'id': 'req_attachments', 'label': 'Tệp đính kèm', 'location': 'Tệp đính kèm',
                           'message': 'Loại đề nghị này yêu cầu đính kèm ít nhất một tệp minh chứng.'})

        kind = rtype.handler_kind
        if kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            loc_lbl = 'Bổ sung chấm công' if kind == 'attendance_supplement' else 'Điều chỉnh công'
            sup_kind = self.att_supplement_kind or 'missing_both'
            if not self.att_work_date:
                errors.append({'id': 'req_att_work_date', 'label': 'Ngày công', 'location': loc_lbl,
                               'message': 'Vui lòng chọn Ngày công liên quan.'})
            if kind == 'attendance_correction' or sup_kind in ('missing_in', 'missing_both'):
                if not self.att_requested_in and self.att_requested_in != 0:
                    errors.append({'id': 'req_att_in', 'label': 'Giờ vào đề nghị', 'location': loc_lbl,
                                   'message': 'Vui lòng nhập Giờ vào đề nghị.'})
            if kind == 'attendance_correction' or sup_kind in ('missing_out', 'missing_both'):
                if not self.att_requested_out:
                    errors.append({'id': 'req_att_out', 'label': 'Giờ ra đề nghị', 'location': loc_lbl,
                                   'message': 'Vui lòng nhập Giờ ra đề nghị.'})
            if self.att_requested_out and self.att_requested_out <= (self.att_requested_in or 0):
                errors.append({'id': 'req_att_out', 'label': 'Giờ ra đề nghị', 'location': loc_lbl,
                               'message': 'Giờ ra phải sau giờ vào trong cùng ngày công.'})
        elif kind == 'equipment_assign':
            if not self.equipment_category_id and not (self.equipment_desired_spec or '').strip():
                errors.append({'id': 'req_equip_category', 'label': 'Loại thiết bị cần cấp', 'location': 'Chi tiết thiết bị',
                               'message': 'Vui lòng chọn Loại thiết bị hoặc mô tả nhu cầu thiết bị cần cấp.'})
        elif kind == 'equipment_swap':
            if not self.equipment_id:
                errors.append({'id': 'req_equipment_id', 'label': 'Thiết bị đang dùng cần đổi', 'location': 'Chi tiết thiết bị',
                               'message': 'Vui lòng chọn Thiết bị đang sử dụng cần đổi.'})
        elif kind == 'equipment_repair':
            if not self.equipment_id:
                errors.append({'id': 'req_equipment_id', 'label': 'Thiết bị báo hỏng / sửa chữa', 'location': 'Chi tiết thiết bị',
                               'message': 'Vui lòng chọn Thiết bị đang sử dụng gặp sự cố.'})
            if not (self.equipment_issue_detail or '').strip() and not (self.description or '').strip():
                errors.append({'id': 'req_equip_issue', 'label': 'Mô tả hiện tượng / lỗi', 'location': 'Chi tiết thiết bị',
                               'message': 'Vui lòng mô tả hiện tượng hỏng hoặc yêu cầu sửa chữa.'})
        elif kind == 'equipment_purchase':
            if not self.equipment_category_id and not (self.equipment_desired_spec or '').strip():
                errors.append({'id': 'req_equip_category', 'label': 'Loại thiết bị đề xuất mua', 'location': 'Chi tiết mua sắm',
                               'message': 'Vui lòng chọn Loại thiết bị hoặc ghi cấu hình đề xuất mua.'})
            if not self.equipment_quantity or self.equipment_quantity < 1:
                errors.append({'id': 'req_equip_qty', 'label': 'Số lượng', 'location': 'Chi tiết mua sắm',
                               'message': 'Số lượng đề xuất mua phải lớn hơn hoặc bằng 1.'})
        elif kind == 'it_support':
            if not self.it_category:
                errors.append({'id': 'req_it_category', 'label': 'Nhóm hỗ trợ IT', 'location': 'Chi tiết hỗ trợ IT',
                               'message': 'Vui lòng chọn Nhóm hỗ trợ IT.'})
            errors.extend(self._tp_check_it_password_guard(
                rtype, self.title, self.description, self._tp_load_json_dict(self.custom_values_json),
            ))
        elif kind in ('leave_request', 'business_trip'):
            loc_lbl = 'Chi tiết nghỉ phép' if kind == 'leave_request' else 'Chi tiết công tác'
            if not self.leave_date_from:
                errors.append({'id': 'req_leave_from', 'label': 'Từ ngày', 'location': loc_lbl,
                               'message': 'Vui lòng chọn Từ ngày.'})
            if not self.leave_date_to:
                errors.append({'id': 'req_leave_to', 'label': 'Đến ngày', 'location': loc_lbl,
                               'message': 'Vui lòng chọn Đến ngày.'})
            elif self.leave_date_from and self.leave_date_to < self.leave_date_from:
                errors.append({'id': 'req_leave_to', 'label': 'Đến ngày', 'location': loc_lbl,
                               'message': 'Đến ngày không được trước Từ ngày.'})
            if kind == 'leave_request' and self.leave_date_from and self.leave_date_to and self.leave_date_to >= self.leave_date_from:
                emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
                calc = compute_leave_workdays(
                    self.env, self.company_id, emp.sudo().department_id if emp else False,
                    self.leave_date_from, self.leave_date_to, self.leave_unit or 'full_day',
                )
                if not calc['ok']:
                    err_id = 'req_leave_unit' if calc.get('missing_half_day_config') else 'req_leave_from'
                    errors.append({'id': err_id, 'label': 'Thời gian nghỉ phép', 'location': loc_lbl,
                                   'message': calc['error']})
                else:
                    overlap_err = self._tp_check_leave_overlap(
                        emp, self.leave_date_from, self.leave_date_to, self.leave_unit or 'full_day',
                        working_dates=calc.get('working_dates'),
                    )
                    if overlap_err:
                        errors.append({'id': 'req_leave_from', 'label': 'Trùng khoảng nghỉ', 'location': loc_lbl,
                                       'message': overlap_err})
            elif not self.leave_days_count or self.leave_days_count <= 0:
                errors.append({'id': 'req_leave_days', 'label': 'Số ngày', 'location': loc_lbl,
                               'message': 'Số ngày đăng ký phải lớn hơn 0.'})
            if kind == 'business_trip':
                if not (self.trip_destination or '').strip():
                    errors.append({'id': 'req_trip_dest', 'label': 'Địa điểm công tác', 'location': loc_lbl,
                                   'message': 'Vui lòng nhập Địa điểm / Tuyến công tác.'})
                if self.leave_date_from and self.leave_date_to and self.leave_date_to >= self.leave_date_from:
                    emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
                    ov_trip = self._tp_check_business_trip_overlap(emp, self.leave_date_from, self.leave_date_to)
                    if ov_trip:
                        errors.append({'id': 'req_leave_from', 'label': 'Trùng lịch công tác', 'location': loc_lbl,
                                       'message': ov_trip})
        elif kind == 'late_arrival':
            loc_lbl = 'Chi tiết xin đi muộn'
            emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
            late_calc = compute_late_arrival_details(
                self.env, emp, self.company_id, self.late_date, self.late_expected_time,
                exclude_request_id=self.id,
            )
            if not late_calc['ok']:
                errors.append({
                    'id': late_calc.get('field_id') or 'req_late_expected',
                    'label': 'Thông tin đi muộn',
                    'location': loc_lbl,
                    'message': late_calc['error'],
                })
            else:
                dup_err = self._tp_check_late_overlap(emp, self.late_date, expected_time=late_calc.get('expected_time') or self.late_expected_time)
                if dup_err:
                    errors.append({'id': 'req_late_date', 'label': 'Trùng đơn đi muộn', 'location': loc_lbl,
                                   'message': dup_err})
        elif kind == 'early_leave':
            loc_lbl = 'Chi tiết xin về sớm'
            emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
            early_calc = compute_early_leave_details(
                self.env, emp, self.company_id, self.early_date, self.early_expected_time,
                exclude_request_id=self.id,
            )
            if not early_calc['ok']:
                errors.append({
                    'id': early_calc.get('field_id') or 'req_early_expected',
                    'label': 'Thông tin về sớm',
                    'location': loc_lbl,
                    'message': early_calc['error'],
                })
            else:
                dup_err = self._tp_check_early_overlap(emp, self.early_date, expected_time=early_calc.get('expected_time') or self.early_expected_time)
                if dup_err:
                    errors.append({'id': 'req_early_date', 'label': 'Trùng đơn về sớm', 'location': loc_lbl,
                                   'message': dup_err})
        elif kind == 'overtime_request':
            loc_lbl = 'Chi tiết đăng ký tăng ca'
            emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
            ot_calc = compute_overtime_details(
                self.env, emp, self.company_id, self.ot_date, self.ot_time_from, self.ot_time_to,
                exclude_request_id=self.id,
            )
            if not ot_calc['ok']:
                errors.append({
                    'id': ot_calc.get('field_id') or 'req_ot_from',
                    'label': 'Thông tin tăng ca',
                    'location': loc_lbl,
                    'message': ot_calc['error'],
                })
            else:
                ov_ot = self._tp_check_overtime_overlap(emp, self.ot_date, ot_calc['time_from'], ot_calc['time_to'])
                if ov_ot:
                    errors.append({'id': 'req_ot_from', 'label': 'Trùng khung giờ tăng ca', 'location': loc_lbl,
                                   'message': ov_ot})
        elif kind == 'shift_swap':
            loc_lbl = 'Chi tiết đổi ca / làm bù'
            emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
            sw_calc = compute_shift_swap_details(
                self.env, emp, self.company_id, self.swap_kind or 'shift_swap',
                self.swap_from_date, self.swap_to_date, self.swap_from_shift, self.swap_to_shift,
                exclude_request_id=self.id,
            )
            if not sw_calc['ok']:
                errors.append({
                    'id': sw_calc.get('field_id') or 'req_swap_from_date',
                    'label': 'Thông tin đổi ca / làm bù',
                    'location': loc_lbl,
                    'message': sw_calc['error'],
                })
            else:
                ov_sw = self._tp_check_shift_swap_overlap(emp, self.swap_from_date, self.swap_to_date)
                if ov_sw:
                    errors.append({'id': 'req_swap_from_date', 'label': 'Trùng đơn đổi ca / làm bù', 'location': loc_lbl,
                                   'message': ov_sw})
        elif kind == 'expense_advance':
            if not self.requested_amount or self.requested_amount <= 0:
                errors.append({'id': 'req_expense_amount', 'label': 'Số tiền đề nghị', 'location': 'Chi tiết chi phí',
                               'message': 'Số tiền đề nghị phải lớn hơn 0.'})

        schema = rtype._tp_effective_schema()
        if schema:
            custom_vals = self._tp_load_json_dict(self.custom_values_json)
            _clean, custom_errs = self._tp_parse_and_validate_custom_values(
                rtype, custom_vals, schema=schema, is_submit=True, existing_values=custom_vals, company=self.company_id,
            )
            errors.extend(custom_errs)
        return errors

    @api.model
    def _tp_check_it_password_guard(self, rtype, title, description, custom_vals=None, schema=None):
        """Block inline passwords / PINs in IT Help Desk inputs without logging blocked values."""
        if not rtype or rtype.handler_kind != 'it_support':
            return []
        errs = []
        msg = _('Tuyệt đối không nhập mật khẩu hoặc mã PIN vào đề nghị Hỗ trợ IT (chỉ nhập ID điều khiển từ xa như UltraViewer / AnyDesk).')
        if has_sensitive_password_pattern(title):
            errs.append({'id': 'req_title', 'label': 'Tiêu đề đề nghị', 'location': 'Bảo mật IT Help Desk', 'message': msg})
        if has_sensitive_password_pattern(description):
            errs.append({'id': 'req_description', 'label': 'Nội dung / lý do', 'location': 'Bảo mật IT Help Desk', 'message': msg})
        if isinstance(custom_vals, dict):
            schema_map = {f.get('code'): f for f in (schema or rtype._tp_effective_schema() or []) if f.get('code')}
            for code, val in custom_vals.items():
                if isinstance(val, str) and has_sensitive_password_pattern(val):
                    flabel = (schema_map.get(code) or {}).get('label') or code
                    errs.append({'id': f'cf_{code}', 'label': flabel, 'location': 'Bảo mật IT Help Desk', 'message': msg})
        return errs

    def _tp_init_step_decisions(self, step, users):
        """Ensure a pending `tp.request.step.decision` row exists for every active assignee on step."""
        self.ensure_one()
        if not step:
            return
        Dec = internal(self.env['tp.request.step.decision'])
        by_uid = {d.user_id.id: d for d in step.decision_ids}
        for u in users:
            row = by_uid.get(u.id)
            if not row:
                Dec.create({
                    'step_id': step.id,
                    'user_id': u.id,
                    'decision': 'pending',
                    'request_version': step.request_version or self.version,
                })
            elif row.decision == 'skipped':
                internal(row).write({
                    'decision': 'pending',
                    'decided_at': False,
                    'note': False,
                    'decision_mode': False,
                })

    def _tp_record_actor_decision(self, step, actor, decision, note, decision_mode, now):
        """Write actor's own single decision record for ``step`` and return the record."""
        Dec = internal(self.env['tp.request.step.decision'])
        row = step.decision_ids.filtered(lambda d: d.user_id == actor)[:1]
        vals = {
            'decision': decision,
            'decision_mode': decision_mode,
            'decided_at': now,
            'note': (note or '').strip() or False,
            'request_version': step.request_version or self.version,
        }
        if row:
            internal(row).write(vals)
            return row
        return Dec.create(dict(vals, step_id=step.id, user_id=actor.id))

    def _tp_skip_pending_decisions(self, step, exclude_user=None):
        """Mark remaining undecided rows of ``step`` as skipped when step closes immediately."""
        if not step:
            return
        stale = step.decision_ids.filtered(
            lambda d: d.decision == 'pending' and (not exclude_user or d.user_id != exclude_user),
        )
        if stale:
            internal(stale).write({'decision': 'skipped'})

    def _tp_merge_rule_followers(self):
        """Apply type default & department-rule followers on submit while tagging manual sources."""
        self.ensure_one()
        manual_ids = set(self.follower_user_ids.ids)
        existing_meta = self._tp_load_json_dict(self.follower_meta_json)
        default_u, rule_u = self.type_id._tp_resolve_rule_followers(
            self.requester_user_id, employee=self.requester_employee_id, company=self.company_id,
        )
        meta = {}
        final_ids = set()
        for uid_val in manual_ids:
            final_ids.add(uid_val)
            meta[str(uid_val)] = existing_meta.get(str(uid_val)) or 'manual'
        for u in default_u:
            final_ids.add(u.id)
            if str(u.id) not in meta:
                meta[str(u.id)] = 'default'
        for u in rule_u:
            final_ids.add(u.id)
            if str(u.id) not in meta or meta[str(u.id)] == 'default':
                meta[str(u.id)] = 'rule'
        valid = active_internal_users(self.env['res.users'].browse(sorted(final_ids)), company=self.company_id)
        clean_meta = {str(u.id): meta.get(str(u.id), 'manual') for u in valid}
        return valid, clean_meta

    # ------------------------------------------------------------------ Workflow Actions
    def _tp_lock_with_corrections(self):
        # Native attendance actions lock the correction before updating this projection.
        lock_rows(self.mapped('attendance_correction_id'))
        lock_rows(self)

    def action_submit(self, expected_version=None, route_choice=None):
        """Submit draft or resubmit returned request. Blocks if required fields or approvers missing.

        ``route_choice`` = {'admin_user_ids': [...], 'system_admin': bool} is only a wish: the backend
        recomputes requester, department, head and admin validity itself (REQ-ROUTE-001).
        """
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if self.requester_user_id != self.env.user:
            raise AccessError(_('Chỉ người lập đề nghị mới được gửi phê duyệt.'))
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã được cập nhật ở phiên bản mới hơn. Vui lòng tải lại trước khi gửi.'))
        if self.approval_state not in ('draft', 'returned'):
            raise UserError(_('Chỉ gửi được hồ sơ đang ở trạng thái Nháp hoặc Trả lại bổ sung.'))
        if not self.type_id.active:
            raise UserError(_('Loại đề nghị “%s” đã ngừng sử dụng, không thể gửi mới.', self.type_id.name))

        # Attendance correction & supplement delegate authoritatively to tp.hr.attendance.correction inside one savepoint
        if self.handler_kind == 'password_reset':
            raise UserError(_(
                'Với phiếu Yêu cầu cấp lại mật khẩu, vui lòng dùng nút "Đặt lại mật khẩu & Hoàn tất" '
                'để xác minh và đặt mật khẩu mới cho tài khoản.',
            ))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            with self.env.cr.savepoint():
                self.attendance_correction_id.action_submit()
                self.invalidate_recordset()
            return True

        errors = self._tp_collect_validation_errors()
        if errors:
            raise ValidationError('\n'.join(f'• {e["label"]}: {e["message"]}' for e in errors))

        # Refresh the real employee/department of the requester (never trust stale or client data).
        live_emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
        if live_emp and (live_emp != self.requester_employee_id or live_emp.department_id != self.department_id):
            internal(self).write({
                'requester_employee_id': live_emp.id,
                'department_id': live_emp.department_id.id or False,
            })
        preview = self.type_id._tp_resolve_route_preview(
            requester_user=self.requester_user_id,
            company=self.company_id,
            employee=self.requester_employee_id,
            project=self.project_id,
            route_choice=route_choice,
            strict=True,
        )
        if not preview['can_submit']:
            raise UserError(_(
                'Chưa thể gửi đề nghị do tuyến duyệt chưa đủ thông tin:\n%s\n'
                'Hồ sơ vẫn được giữ nguyên. Vui lòng chọn người nhận hợp lệ hoặc liên hệ Admin hệ thống.',
                '\n'.join(f'• {m}' for m in preview['missing_reasons']),
            ))

        now = fields.Datetime.now()
        old_state = self.approval_state
        is_resubmit = old_state == 'returned'
        new_version = self.version + 1

        # Mark any open steps from previous version as skipped (never reuse old decisions for new content)
        prev_steps = self.step_ids.filtered(lambda s: s.state in ('waiting', 'pending'))
        if prev_steps:
            internal(prev_steps).write({'state': 'skipped'})

        Step = internal(self.env['tp.request.step'])
        created_steps = Step.browse()
        all_approver_ids = set(self.all_approver_ids.ids)
        for idx, sdata in enumerate(preview['steps']):
            step_state = 'pending' if idx == 0 else 'waiting'
            step_due = (
                add_company_working_hours(
                    self.env, now, sdata['sla_hours'], company=self.company_id, department=self.department_id,
                )
                if idx == 0 else False
            )
            step_rec = Step.create({
                'request_id': self.id,
                'sequence': sdata['sequence'],
                'name': sdata['name'],
                'approver_rule': sdata['approver_rule'],
                'approval_policy': sdata['approval_policy'],
                'eligible_user_ids': [Command.set(sdata['approver_ids'])],
                'state': step_state,
                'activated_at': now if idx == 0 else False,
                'sla_hours': sdata['sla_hours'],
                'due_at': step_due,
                'request_version': new_version,
                'can_return': sdata['can_return'],
                'can_reject': sdata['can_reject'],
            })
            created_steps |= step_rec
            all_approver_ids.update(sdata['approver_ids'])

        first_step = created_steps[:1]
        if first_step:
            self._tp_init_step_decisions(first_step, first_step.eligible_user_ids)
        merged_followers, follower_meta = self._tp_merge_rule_followers()
        emp = self.requester_employee_id.sudo()
        selected = first_step.eligible_user_ids if first_step.approver_rule == 'selected_admin' else self.env['res.users']
        route = preview.get('route') or {}
        extra_submit_vals = {}
        if self.handler_kind == 'leave_request' and self.leave_date_from and self.leave_date_to:
            calc = compute_leave_workdays(
                self.env, self.company_id, emp.department_id if emp else False,
                self.leave_date_from, self.leave_date_to, self.leave_unit or 'full_day',
            )
            if calc.get('ok'):
                extra_submit_vals.update({
                    'leave_days_count': calc['days_count'],
                    'leave_duration_hours': calc.get('duration_hours') or 0.0,
                    'leave_workdays_detail_json': json.dumps({
                        'working_dates': calc.get('working_dates') or [],
                        'excluded_dates': calc.get('excluded_dates') or [],
                        'session_window': calc.get('session_window') or '',
                        'schedule_source': calc.get('schedule_source') or '',
                        'schedule_label': calc.get('schedule_label') or '',
                    }, ensure_ascii=False),
                })
        elif self.handler_kind == 'late_arrival' and self.late_date:
            lcalc = compute_late_arrival_details(
                self.env, emp, self.company_id, self.late_date, self.late_expected_time,
                exclude_request_id=self.id,
            )
            if lcalc.get('ok'):
                extra_submit_vals.update({
                    'late_schedule_start': lcalc['schedule_start'],
                    'late_expected_time': lcalc['expected_time'],
                    'late_minutes': lcalc['late_minutes'],
                    'late_is_retroactive': bool(lcalc['is_retroactive']),
                    'late_schedule_note': lcalc.get('schedule_note') or False,
                })
        elif self.handler_kind == 'early_leave' and self.early_date:
            ecalc = compute_early_leave_details(
                self.env, emp, self.company_id, self.early_date, self.early_expected_time,
                exclude_request_id=self.id,
            )
            if ecalc.get('ok'):
                extra_submit_vals.update({
                    'early_schedule_end': ecalc['schedule_end'],
                    'early_expected_time': ecalc['expected_time'],
                    'early_minutes': ecalc['early_minutes'],
                    'early_is_retroactive': bool(ecalc['is_retroactive']),
                    'early_schedule_note': ecalc.get('schedule_note') or False,
                })
        elif self.handler_kind == 'business_trip' and self.leave_date_from and self.leave_date_to:
            tcalc = compute_business_trip_details(
                self.env, self.company_id, emp.department_id if emp else False,
                self.leave_date_from, self.leave_date_to,
            )
            if tcalc.get('ok'):
                extra_submit_vals['leave_days_count'] = tcalc['days_count']
        elif self.handler_kind == 'overtime_request' and self.ot_date:
            ocalc = compute_overtime_details(
                self.env, emp, self.company_id, self.ot_date, self.ot_time_from, self.ot_time_to,
                exclude_request_id=self.id,
            )
            if ocalc.get('ok'):
                extra_submit_vals.update({
                    'ot_time_from': ocalc['time_from'],
                    'ot_time_to': ocalc['time_to'],
                    'ot_planned_minutes': ocalc['planned_minutes'],
                    'ot_planned_hours': ocalc['planned_hours'],
                })
        elif self.handler_kind == 'shift_swap' and self.swap_from_date and self.swap_to_date:
            scalc = compute_shift_swap_details(
                self.env, emp, self.company_id, self.swap_kind or 'shift_swap',
                self.swap_from_date, self.swap_to_date, self.swap_from_shift, self.swap_to_shift,
                exclude_request_id=self.id,
            )
            if scalc.get('ok'):
                extra_submit_vals.update({
                    'swap_from_shift': scalc['from_shift'] or False,
                    'swap_to_shift': scalc['to_shift'] or False,
                })
        if route.get('mode') == 'direct_manager_and_system_admins':
            dm = route.get('direct_manager') or {}
            extra_submit_vals.update({
                'direct_manager_employee_id': dm.get('employee_id') or False,
                'direct_manager_user_id': dm.get('user_id') or False,
                'direct_manager_source': route.get('direct_manager_source') or 'missing',
                'direct_manager_warning': route.get('direct_manager_warning') or False,
            })

        schema_snap = json.dumps(preview.get('schema') or self.type_id._tp_effective_schema(), ensure_ascii=False)
        route_snap = json.dumps({
            'mode': route.get('mode') or 'management',
            'department_name': emp.department_id.name if emp and emp.department_id else '',
            'requester_is_head': bool(route.get('requester_is_head')),
            'skip_manager': bool(route.get('skip_manager')),
            'head_state': route.get('head_state') or '',
            'direct_manager_source': route.get('direct_manager_source') or '',
            'direct_manager_warning': route.get('direct_manager_warning') or '',
            'recipients': route.get('recipients') or [],
            'published_version': preview.get('published_version') or preview['config_version'],
            'steps': [
                {'order': s['order'], 'name': s['name'], 'approver_rule': s['approver_rule'], 'sla_hours': s['sla_hours']}
                for s in preview.get('steps') or []
            ],
        }, ensure_ascii=False)
        submit_write_vals = {
            'selected_admin_ids': [Command.set(selected.ids)],
            'escalated_by_id': False,
            'route_needs_review': bool(route.get('needs_manager_config')),
            'routing_alert_at': False,
            'forward_depth': 0,
            'follower_user_ids': [Command.set(merged_followers.ids)],
            'follower_meta_json': json.dumps(follower_meta, ensure_ascii=False),
            'approval_state': 'pending',
            'execution_state': 'waiting_approval' if self.type_id.requires_execution else 'not_applicable',
            'version': new_version,
            'type_config_version': preview.get('published_version') or preview['config_version'],
            'schema_snapshot_json': schema_snap,
            'route_snapshot_json': route_snap,
            'submitted_at': now,
            'completed_at': False,
            'due_at': first_step.due_at,
            'overdue_notified_at': False,
            'current_step_id': first_step.id,
            'current_approver_ids': [Command.set(first_step.eligible_user_ids.ids)],
            'all_approver_ids': [Command.set(sorted(all_approver_ids))],
            'executor_user_ids': [Command.set(preview['executor_ids'])] if preview['requires_execution'] else [Command.clear()],
            'requester_name_snap': emp.name if emp else self.requester_user_id.sudo().name,
            'requester_code_snap': emp.tp_employee_code if emp else '',
            'department_name_snap': emp.department_id.name if emp and emp.department_id else '',
            'equipment_name_snap': self.equipment_id.sudo().display_name if self.equipment_id else self.equipment_name_snap,
            'return_reason': False,
        }
        submit_write_vals.update(extra_submit_vals)
        internal(self).write(submit_write_vals)

        assignees = first_step.eligible_user_ids
        assignee_names = ', '.join(assignees.sudo().mapped('name')) or '—'
        route_note = _('Hệ thống giao: %(names)s (%(label)s).', names=assignee_names,
                       label=route.get('status_label') or first_step.name)
        if route.get('direct_manager_source_label'):
            route_note += ' ' + _('Nguồn quản lý: %s.', route['direct_manager_source_label'])
        if route.get('direct_manager_warning'):
            route_note += ' ' + _('Cảnh báo cấu hình: %s', route['direct_manager_warning'])
        if route.get('exception_used'):
            route_note += ' ' + _('Ngoại lệ do người gửi chủ động chọn: %s', route.get('head_message') or '')
        self._tp_record_history(
            'resubmit' if is_resubmit else 'submit',
            state_before=old_state,
            state_after='pending',
            step_name=first_step.name,
            note=(_('Gửi lại đề nghị phiên bản %s.', new_version) if is_resubmit else _('Gửi đề nghị chờ duyệt.')) + ' ' + route_note,
        )
        requester_name = self.requester_name_snap or self.requester_user_id.sudo().name
        if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
            concise_body = self._tp_concise_notification_summary('Chờ duyệt')
            self._tp_notify_internal(
                assignees,
                _('Đơn chấm công cần bạn duyệt'),
                concise_body + ' ' + _('Chỉ cần 1 người duyệt là đơn có hiệu lực.'),
                event_type='pending_approval',
            )
            self._tp_notify_internal(
                self.requester_user_id,
                _('Đã gửi yêu cầu chấm công thành công'),
                concise_body + ' ' + _('Đã chuyển tới: %s.', assignee_names),
                event_type='submitted',
            )
            self._tp_notify_monitors(
                _('Đơn chấm công mới'),
                concise_body,
                event_type='monitor_submitted',
                exclude=assignees | self.requester_user_id,
            )
        else:
            extra_policy = ''
            if first_step.approval_policy == 'all_required' and len(assignees) > 1:
                extra_policy = ' ' + ALL_REQUIRED_LABEL + '.'
            elif len(assignees) > 1:
                extra_policy = ' ' + ONE_OF_SELECTED_LABEL + '.'
            self._tp_notify_internal(
                assignees,
                _('Đề nghị cần bạn duyệt'),
                _('%(user)s vừa gửi đề nghị "%(title)s" — bước hiện tại: %(step)s.%(extra)s',
                  user=requester_name, title=self.title, step=first_step.name, extra=extra_policy),
                event_type='pending_approval',
            )
            self._tp_notify_monitors(
                _('Có đề nghị mới cần theo dõi'),
                _('%(user)s (%(dept)s) đã gửi đề nghị "%(title)s" — %(status)s: %(names)s.',
                  user=requester_name, dept=self.department_name_snap or '—', title=self.title,
                  status=route.get('status_label') or first_step.name, names=assignee_names),
                event_type='monitor_submitted',
                exclude=assignees | self.requester_user_id,
            )
        self._tp_push_request_bus(
            assignees | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'resubmit' if is_resubmit else 'submitted',
        )
        return True

    # ------------------------------------------------------------------ Live assignee checks (REQ-ROUTE-001)
    def _tp_user_valid_for_step(self, step, user, lock=False):
        """Re-check, right now, that ``user`` may still act as assignee of ``step``.

        Eligibility lists are snapshots; HR moves, head changes, lock or grant revocation take effect
        immediately because every action re-validates here.
        """
        self.ensure_one()
        user = user.sudo().with_context(active_test=False)
        if not user.active or user.share or user.id == 1 or self.company_id not in user.company_ids:
            return False
        if 'tp_hr_locked' in user._fields and user.tp_hr_locked:
            return False
        if user == self.requester_user_id:
            return False
        if self.handler_kind == 'password_reset':
            return self._tp_can_actor_reset_target_password(actor=user, lock=lock)
        rule = step.approver_rule
        if rule == 'direct_manager_and_system_admins':
            if step.transferred:
                return user in step.eligible_user_ids
            if is_original_admin_user(user, company=self.company_id, lock=lock):
                return True
            live_emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
            mgr = resolve_direct_manager(self.env, live_emp, company=self.company_id)
            return mgr['state'] == 'ok' and mgr['user'] == user
        if user not in step.eligible_user_ids:
            return False
        if step.approval_policy == 'all_required' and step.decision_ids:
            row = step.decision_ids.filtered(lambda d: d.user_id == user)[:1]
            if row and row.decision != 'pending':
                return False
        if rule == 'department_manager' and not step.transferred:
            head = resolve_department_head(self.env, self.department_id, self.company_id)
            return head['state'] == 'ok' and head['user'] == user
        if rule == 'system_admin':
            return is_original_admin_user(user, company=self.company_id, lock=lock)
        if rule in ('selected_admin', 'admin_group'):
            return is_live_admin_user(user, company=self.company_id, lock=lock)
        # 'forwarded_user', 'specific_users', 'direct_manager', 'project_lead' remain valid while active in company
        return True

    def _tp_valid_current_assignees(self):
        self.ensure_one()
        step = self.current_step_id
        if self.approval_state != 'pending' or not step or step.state != 'pending':
            return self.env['res.users']
        return step.eligible_user_ids.filtered(lambda u: self._tp_user_valid_for_step(step, u))

    def _tp_intervention_reasons(self):
        """Why the Admin hệ thống should step in (empty list = route healthy)."""
        self.ensure_one()
        if self.approval_state != 'pending' or self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            return []
        reasons = []
        step = self.current_step_id
        if not step or step.state != 'pending':
            reasons.append(_('Hồ sơ đang chờ nhưng không có bước xử lý hiện tại.'))
            return reasons
        if self.route_needs_review:
            reasons.append(_('Phiếu theo tuyến cũ (gửi toàn bộ Admin) — cần Admin hệ thống xác nhận người xử lý.'))
        if not self._tp_valid_current_assignees():
            if step.approver_rule == 'department_manager':
                head = resolve_department_head(self.env, self.department_id, self.company_id)
                reasons.append(head['message'] or _('Trưởng phòng được giao không còn phụ trách phòng ban của người gửi.'))
            else:
                reasons.append(_('Người được giao không còn quyền xử lý (tài khoản bị khóa hoặc quyền admin đã hết / thu hồi).'))
        if self.is_overdue:
            reasons.append(_('Đã quá hạn xử lý bước hiện tại.'))
        return reasons

    def _tp_admin_choice_receivers(self, admin_user_ids=None, system_admin=False, actor=None):
        """Validate the admin chosen for the next admin-level step (never from the client blindly)."""
        self.ensure_one()
        actor = actor or self.env.user
        wanted = []
        for raw in admin_user_ids or []:
            try:
                wanted.append(int(raw))
            except (TypeError, ValueError):
                continue
        if wanted and system_admin:
            raise UserError(_('Chọn Admin ủy quyền nhận xử lý hoặc “Gửi admin hệ thống xử lý”, không chọn cả hai.'))
        exclude = self.requester_user_id | actor
        if system_admin:
            receivers = self._tp_system_monitors(exclude=exclude)
            if not receivers:
                raise UserError(_('Không có Admin hệ thống hợp lệ khác người gửi và người thao tác để nhận yêu cầu.'))
            return receivers, 'system_admin'
        if not wanted:
            raise UserError(_('Chọn ít nhất một Admin nhận xử lý, hoặc chọn “Gửi admin hệ thống xử lý”.'))
        candidates = delegated_admin_users(self.env, self.company_id) - exclude
        chosen = candidates.filtered(lambda u: u.id in wanted)
        if set(wanted) - set(chosen.ids):
            raise UserError(_(
                'Admin được chọn không hợp lệ (tài khoản bị khóa, quyền admin đã hết hoặc bị thu hồi, '
                'hoặc là người gửi / người đang thao tác). Vui lòng tải lại và chọn lại.',
            ))
        return chosen, 'selected_admin'

    def _tp_admin_choice_options(self, actor=None):
        self.ensure_one()
        actor = actor or self.env.user
        exclude = self.requester_user_id | actor
        candidates = delegated_admin_users(self.env, self.company_id) - exclude
        receivers = self._tp_system_monitors(exclude=exclude)
        return {
            'admin_candidates': user_identity_rows(candidates, company=self.company_id),
            'system_receivers': [{'id': u.id, 'name': u.name} for u in receivers.sudo()],
            'no_candidates': not bool(candidates),
            'policy_label': ONE_OF_SELECTED_LABEL,
        }

    def _tp_check_current_approver(self, allow_intervention=False):
        """Re-check live approval right on current step (never sudo, never self-approve).

        Returns (step, intervention). ``intervention`` is True only for a live Original Admin acting
        outside the assignees when explicitly requested; a delegated admin who was not selected never
        gets a processing right from the general admin right (REQ-ROUTE-001).
        """
        self.ensure_one()
        if self.approval_state != 'pending' or not self.current_step_id or self.current_step_id.state != 'pending':
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Hồ sơ không còn ở bước chờ duyệt hoặc đã được xử lý trước đó.'))
        if self.requester_user_id == self.env.user:
            raise AccessError(_('Không được tự phê duyệt đề nghị của chính mình.'))
        step = self.current_step_id
        user = self.env.user
        if not user.active or user.share or self.company_id not in user.company_ids or ('tp_hr_locked' in user._fields and user.tp_hr_locked):
            raise AccessError(_('Tài khoản của bạn không còn đủ điều kiện phê duyệt trong công ty này.'))
        if self.handler_kind == 'password_reset':
            if self._tp_can_actor_reset_target_password(actor=user, lock=True):
                return step, False
            raise AccessError(_(
                'Chỉ Admin hệ thống có thẩm quyền mới được xử lý phiếu Yêu cầu cấp lại mật khẩu này.',
            ))
        if step.approver_rule == 'direct_manager_and_system_admins' and not step.transferred:
            if self._tp_user_valid_for_step(step, user, lock=True):
                return step, False
            raise AccessError(_(
                'Bạn không còn quyền xử lý đơn này (quyền Admin hệ thống đã bị thu hồi hoặc bạn không còn là Quản lý trực tiếp của người gửi).',
            ))
        if user in step.eligible_user_ids:
            if step.approval_policy == 'all_required':
                done = step.decision_ids.filtered(lambda d: d.user_id == user and d.decision in ('approved', 'returned', 'rejected'))
                if done:
                    raise UserError(_('Bạn đã quyết định bước duyệt này ở phiên bản hiện tại.'))
            if self._tp_user_valid_for_step(step, user, lock=True):
                return step, False
            if not allow_intervention:
                if step.approver_rule == 'department_manager':
                    raise AccessError(_('Bạn không còn là Trưởng phòng phụ trách bước duyệt này.'))
                raise AccessError(_('Quyền Quản trị của bạn không còn hiệu lực nên không thể phê duyệt bước này.'))
        if allow_intervention and is_original_admin_user(user, company=self.company_id, lock=True):
            return step, True
        raise AccessError(_('Chưa đến lượt bạn duyệt hoặc bạn không nằm trong danh sách người duyệt bước hiện tại.'))

    def _tp_require_intervention_reason(self, text, intervention):
        clean = (text or '').strip()
        if intervention and not clean:
            raise UserError(_('Admin hệ thống can thiệp ngoài tuyến phải nhập lý do rõ ràng.'))
        return clean

    def _tp_finish_step_for_others(self, step, actor):
        """Any-one policy: once a step is decided, nobody else keeps a fake pending item."""
        self._tp_close_stale_notifications(step.eligible_user_ids | actor)

    def action_approve_step(self, note='', expected_version=None, admin_user_ids=None, system_admin=False,
                            intervene=False):
        """Approve current pending step atomically; advances to next step or finalizes approval.

        When the next step is the admin level of the management route, the approver chooses who
        receives it (``admin_user_ids`` or ``system_admin``). ``intervene`` = Admin hệ thống deciding
        outside the assignees, with a mandatory reason and its own history line.
        """
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại để xem trạng thái mới nhất.'))

        if self.handler_kind == 'password_reset':
            raise UserError(_(
                'Với phiếu Yêu cầu cấp lại mật khẩu, vui lòng dùng nút "Đặt lại mật khẩu & Hoàn tất" '
                'để xác minh và đặt mật khẩu mới cho tài khoản.',
            ))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            with self.env.cr.savepoint():
                self.attendance_correction_id.action_approve(note=note)
                self.invalidate_recordset()
            return {'status': 'approved', 'next_label': _('Đã duyệt và cập nhật bảng công')}

        step, intervention = self._tp_check_current_approver(allow_intervention=bool(intervene))
        clean_note = self._tp_require_intervention_reason(note, intervention)
        if not intervention and self.type_id.require_note_on_approve and not clean_note:
            raise UserError(_('Loại đề nghị này bắt buộc nhập ý kiến phê duyệt khi chấp thuận.'))
        now = fields.Datetime.now()
        new_version = self.version + 1
        actor = self.env.user
        dmode = 'intervention' if intervention else 'assignee'

        if step.approval_policy == 'all_required' and not intervention:
            if not step.decision_ids:
                self._tp_init_step_decisions(step, step.eligible_user_ids)
            other_pending = step.decision_ids.filtered(
                lambda d: d.user_id != actor and d.decision == 'pending',
            )
            if other_pending:
                if admin_user_ids or system_admin:
                    raise UserError(_('Các thành viên khác trong bước này chưa duyệt xong nên chưa chọn bước kế tiếp.'))
                self._tp_record_actor_decision(step, actor, 'approved', clean_note, dmode, now)
                rem_users = other_pending.mapped('user_id')
                internal(self).write({
                    'version': new_version,
                    'current_approver_ids': [Command.set(rem_users.ids)],
                })
                self._tp_close_stale_notifications(actor)
                rem_names = ', '.join(rem_users.sudo().mapped('name'))
                note_txt = (clean_note + ' · ' if clean_note else '') + _(
                    '%(actor)s đã chấp thuận (còn %(n)s người: %(names)s).',
                    actor=actor.name, n=len(rem_users), names=rem_names,
                )
                self._tp_record_history(
                    'approve_step', state_before='pending', state_after='pending',
                    step_name=step.name, note=note_txt,
                )
                self._tp_push_request_bus(
                    rem_users | step.eligible_user_ids | self.requester_user_id | self.env.user,
                    'partial_approved',
                )
                return {
                    'status': 'partial_approved',
                    'remaining_count': len(rem_users),
                    'next_label': _(
                        'Đã ghi nhận chấp thuận của bạn (còn %(n)s người duyệt đồng thời: %(names)s).',
                        n=len(rem_users), names=rem_names,
                    ),
                }

        next_step = self.step_ids.filtered(
            lambda s: s.request_version == step.request_version and s.state == 'waiting',
        ).sorted(lambda s: (s.sequence, s.id))[:1]
        next_receivers = next_step.eligible_user_ids if next_step else self.env['res.users']
        next_rule = next_step.approver_rule if next_step else ''
        if next_step and next_rule in ADMIN_LEVEL_RULES and not next_step.eligible_user_ids:
            next_receivers, next_rule = self._tp_admin_choice_receivers(admin_user_ids, system_admin, actor=actor)
        elif admin_user_ids or system_admin:
            raise UserError(_('Bước tiếp theo không cần chọn Admin nhận xử lý; vui lòng tải lại hồ sơ.'))

        self._tp_record_actor_decision(step, actor, 'approved', clean_note, dmode, now)
        self._tp_skip_pending_decisions(step, exclude_user=actor)
        internal(step).write({
            'state': 'approved',
            'decided_by_id': self.env.uid,
            'decided_at': now,
            'decision_note': clean_note or False,
            'decision_mode': dmode,
        })
        self._tp_finish_step_for_others(step, actor)
        history_action = 'admin_intervene' if intervention else None

        if next_step:
            next_due = add_company_working_hours(
                self.env, now, next_step.sla_hours or self.type_id.sla_hours or 24.0,
                company=self.company_id, department=self.department_id,
            )
            step_vals = {'state': 'pending', 'activated_at': now, 'due_at': next_due}
            if next_rule != next_step.approver_rule or next_receivers != next_step.eligible_user_ids:
                step_vals.update({
                    'approver_rule': next_rule,
                    'eligible_user_ids': [Command.set(next_receivers.ids)],
                })
                if next_rule == 'system_admin':
                    step_vals['name'] = _('Admin hệ thống xử lý')
            internal(next_step).write(step_vals)
            self._tp_init_step_decisions(next_step, next_receivers)
            req_vals = {
                'version': new_version,
                'current_step_id': next_step.id,
                'current_approver_ids': [Command.set(next_receivers.ids)],
                'all_approver_ids': [Command.set(sorted(set(self.all_approver_ids.ids) | set(next_receivers.ids)))],
                'due_at': next_due,
                'overdue_notified_at': False,
                'routing_alert_at': False,
            }
            if next_rule == 'selected_admin':
                req_vals['selected_admin_ids'] = [Command.set(next_receivers.ids)]
            internal(self).write(req_vals)
            names = ', '.join(next_receivers.sudo().mapped('name'))
            self._tp_record_history(
                history_action or 'approve_step',
                state_before='pending',
                state_after='pending',
                step_name=step.name,
                note=((_('Phê duyệt can thiệp. Lý do: %s', clean_note) + ' ') if intervention else (clean_note + ' ' if clean_note else ''))
                + _('Chuyển sang bước: %(nxt)s — %(names)s.', nxt=next_step.name, names=names or '—'),
            )
            next_extra = ''
            if next_step.approval_policy == 'all_required' and len(next_receivers) > 1:
                next_extra = ' ' + ALL_REQUIRED_LABEL + '.'
            elif len(next_receivers) > 1:
                next_extra = ' ' + ONE_OF_SELECTED_LABEL + '.'
            self._tp_notify_internal(
                next_receivers,
                _('Đề nghị đến lượt bạn duyệt'),
                _('Bước "%(prev)s" đã được duyệt. Đề nghị "%(title)s" của %(req)s chuyển sang bước "%(nxt)s".%(extra)s',
                  prev=step.name, title=self.title, nxt=next_step.name,
                  req=self.requester_name_snap or self.requester_user_id.sudo().name,
                  extra=next_extra),
                event_type='pending_approval',
            )
            if next_rule in ADMIN_LEVEL_RULES:
                self._tp_notify_monitors(
                    _('Đề nghị chuyển lên cấp admin'),
                    _('%(actor)s đã duyệt bước "%(prev)s" của đề nghị "%(title)s"; người nhận xử lý: %(names)s.',
                      actor=actor.name, prev=step.name, title=self.title, names=names or '—'),
                    event_type='monitor_escalated',
                    exclude=next_receivers,
                )
            self._tp_push_request_bus(
                step.eligible_user_ids | next_receivers | self.requester_user_id | self.env.user | self._tp_system_monitors(),
                'next_step',
            )
            return {
                'status': 'next_step',
                'next_label': _('Đã chấp thuận. Hồ sơ đã chuyển sang bước: %(nxt)s (%(names)s).',
                                nxt=next_step.name, names=names or '—'),
            }

        # Final approval reached!
        # CRITICAL (Mandatory Case #11): Approving an expense/advance/purchase request NEVER
        # marks cash disbursed (`settled_confirmed`); it sets `pending_disbursement` awaiting voucher!
        exec_required = self.type_id.requires_execution
        executors = self.executor_user_ids or self.type_id._tp_resolve_executors(company=self.company_id)
        exec_due = (
            add_company_working_hours(
                self.env, now, self.type_id.sla_hours or 24.0,
                company=self.company_id, department=self.department_id,
            )
            if exec_required else False
        )
        fin_state = (
            'pending_disbursement'
            if self.handler_kind in ('expense_advance', 'equipment_purchase')
            else 'not_applicable'
        )
        internal(self).write({
            'approval_state': 'approved',
            'execution_state': 'pending' if exec_required else 'not_applicable',
            'financial_settlement_state': fin_state,
            'version': new_version,
            'approved_at': now,
            'completed_at': now if not exec_required else False,
            'due_at': False,
            'overdue_notified_at': False,
            'current_step_id': False,
            'current_approver_ids': [Command.clear()],
            'executor_user_ids': [Command.set(executors.ids)] if exec_required else [Command.clear()],
            'execution_due_at': exec_due,
            'route_needs_review': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            history_action or 'approve_final',
            state_before='pending',
            state_after='approved',
            step_name=step.name,
            note=(_('Phê duyệt can thiệp (hoàn tất). Lý do: %s', clean_note) if intervention
                  else clean_note or _('Hoàn tất phê duyệt đề nghị')),
        )
        requester_side = self.requester_user_id | self.follower_user_ids
        if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
            concise_ok = self._tp_concise_notification_summary('Đã duyệt', actor_name=self.env.user.name)
            self._tp_notify_internal(
                requester_side,
                _('Đơn chấm công đã được phê duyệt'),
                concise_ok,
                event_type='approved',
            )
            self._tp_push_decision_bus_to_peers(step.eligible_user_ids - self.env.user - requester_side, 'approved')
            self._tp_notify_monitors(
                _('Kết quả đơn chấm công: Đã duyệt'),
                concise_ok,
                event_type='monitor_result',
                exclude=requester_side | step.eligible_user_ids | self.env.user,
            )
            self._tp_notify_attendance_bus()
        else:
            self._tp_notify_internal(
                requester_side,
                _('Đề nghị đã được phê duyệt'),
                _('Đề nghị "%(title)s" đã được %(actor)s chấp thuận%(extra)s.',
                  title=self.title, actor=self.env.user.name,
                  extra=' và chuyển sang bộ phận thực hiện' if exec_required else ''),
                event_type='approved',
            )
            self._tp_notify_monitors(
                _('Kết quả đề nghị: Đã duyệt'),
                _('%(actor)s đã phê duyệt%(how)s đề nghị "%(title)s" của %(req)s.',
                  actor=self.env.user.name, how=' (can thiệp)' if intervention else '', title=self.title,
                  req=self.requester_name_snap or self.requester_user_id.sudo().name),
                event_type='monitor_result',
                exclude=requester_side,
            )
        if exec_required and executors:
            self._tp_notify_internal(
                executors,
                _('Có đề nghị đã duyệt cần thực hiện'),
                _('Đề nghị "%(title)s" của %(req)s đã được phê duyệt và chờ thực hiện.',
                  title=self.title, req=self.requester_name_snap or self.requester_user_id.sudo().name),
                event_type='pending_execution',
            )
        self._tp_push_request_bus(
            step.eligible_user_ids | self.requester_user_id | self.follower_user_ids | executors | self.env.user | self._tp_system_monitors(),
            'approved',
        )
        return {
            'status': 'approved',
            'next_label': (
                _('Đã phê duyệt hoàn tất. Hồ sơ đã chuyển sang hàng đợi "Cần thực hiện".')
                if exec_required
                else _('Đã phê duyệt hoàn tất đề nghị.')
            ),
        }

    def action_return(self, reason, expected_version=None, intervene=False):
        """Return request to requester for revision; mandatory reason."""
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do trả lại để người gửi bổ sung thông tin.'))

        if self.handler_kind == 'password_reset':
            raise UserError(_(
                'Với phiếu Yêu cầu cấp lại mật khẩu, vui lòng dùng nút "Đặt lại mật khẩu & Hoàn tất" '
                'để xác minh và đặt mật khẩu mới cho tài khoản.',
            ))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            with self.env.cr.savepoint():
                self.attendance_correction_id.action_return(note=clean_reason)
                self.invalidate_recordset()
            return True

        step, intervention = self._tp_check_current_approver(allow_intervention=bool(intervene))
        if not step.can_return:
            raise UserError(_('Bước duyệt này không hỗ trợ thao tác trả lại bổ sung.'))
        now = fields.Datetime.now()
        dmode = 'intervention' if intervention else 'assignee'
        self._tp_record_actor_decision(step, self.env.user, 'returned', clean_reason, dmode, now)
        self._tp_skip_pending_decisions(step, exclude_user=self.env.user)
        internal(step).write({
            'state': 'returned',
            'decided_by_id': self.env.uid,
            'decided_at': now,
            'decision_note': clean_reason,
            'decision_mode': dmode,
        })
        self._tp_finish_step_for_others(step, self.env.user)
        waiting = self.step_ids.filtered(lambda s: s.state == 'waiting')
        if waiting:
            internal(waiting).write({'state': 'skipped'})
        internal(self).write({
            'approval_state': 'returned',
            'version': self.version + 1,
            'due_at': False,
            'overdue_notified_at': False,
            'current_step_id': False,
            'current_approver_ids': [Command.clear()],
            'return_reason': clean_reason,
            'route_needs_review': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            'admin_intervene' if intervention else 'return', state_before='pending', state_after='returned',
            step_name=step.name,
            note=_('Trả lại bổ sung (can thiệp). Lý do: %s', clean_reason) if intervention else clean_reason,
        )
        if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
            concise_ret = self._tp_concise_notification_summary('Cần bổ sung', actor_name=self.env.user.name)
            self._tp_notify_internal(
                self.requester_user_id,
                _('Đơn chấm công cần bổ sung thông tin'),
                concise_ret,
                event_type='returned',
            )
            self._tp_push_decision_bus_to_peers(step.eligible_user_ids - self.env.user - self.requester_user_id, 'returned')
            self._tp_notify_monitors(
                _('Kết quả đơn chấm công: Cần bổ sung'),
                concise_ret,
                event_type='monitor_result',
                exclude=self.requester_user_id | step.eligible_user_ids | self.env.user,
            )
        else:
            self._tp_notify_internal(
                self.requester_user_id,
                _('Đề nghị bị trả lại cần bổ sung'),
                _('%(actor)s đã trả lại đề nghị "%(title)s". Lý do: %(reason)s',
                  actor=self.env.user.name, title=self.title, reason=clean_reason),
                event_type='returned',
            )
            self._tp_notify_monitors(
                _('Kết quả đề nghị: Trả lại bổ sung'),
                _('%(actor)s đã trả lại%(how)s đề nghị "%(title)s". Lý do: %(reason)s',
                  actor=self.env.user.name, how=' (can thiệp)' if intervention else '', title=self.title, reason=clean_reason),
                event_type='monitor_result',
                exclude=self.requester_user_id,
            )
        self._tp_push_request_bus(
            step.eligible_user_ids | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'returned',
        )
        return True

    def action_reject(self, reason, expected_version=None, intervene=False):
        """Reject request definitively; mandatory reason."""
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do từ chối đề nghị.'))
        if self.handler_kind == 'password_reset':
            raise UserError(_(
                'Với phiếu Yêu cầu cấp lại mật khẩu, vui lòng dùng nút "Đặt lại mật khẩu & Hoàn tất" '
                'để xác minh và đặt mật khẩu mới cho tài khoản.',
            ))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            with self.env.cr.savepoint():
                self.attendance_correction_id.action_reject(note=clean_reason)
                self.invalidate_recordset()
            return True

        step, intervention = self._tp_check_current_approver(allow_intervention=bool(intervene))
        if not step.can_reject or not self.type_id.allow_reject:
            raise UserError(_('Loại đề nghị này không hỗ trợ thao tác từ chối ở bước hiện tại.'))
        now = fields.Datetime.now()
        dmode = 'intervention' if intervention else 'assignee'
        self._tp_record_actor_decision(step, self.env.user, 'rejected', clean_reason, dmode, now)
        self._tp_skip_pending_decisions(step, exclude_user=self.env.user)
        internal(step).write({
            'state': 'rejected',
            'decided_by_id': self.env.uid,
            'decided_at': now,
            'decision_note': clean_reason,
            'decision_mode': dmode,
        })
        self._tp_finish_step_for_others(step, self.env.user)
        waiting = self.step_ids.filtered(lambda s: s.state == 'waiting')
        if waiting:
            internal(waiting).write({'state': 'skipped'})
        internal(self).write({
            'approval_state': 'rejected',
            'execution_state': 'not_applicable',
            'version': self.version + 1,
            'due_at': False,
            'overdue_notified_at': False,
            'current_step_id': False,
            'current_approver_ids': [Command.clear()],
            'reject_reason': clean_reason,
            'route_needs_review': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            'admin_intervene' if intervention else 'reject', state_before='pending', state_after='rejected',
            step_name=step.name,
            note=_('Từ chối (can thiệp). Lý do: %s', clean_reason) if intervention else clean_reason,
        )
        requester_side = self.requester_user_id | self.follower_user_ids
        if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
            concise_rej = self._tp_concise_notification_summary('Từ chối', actor_name=self.env.user.name)
            self._tp_notify_internal(
                requester_side,
                _('Đơn chấm công bị từ chối'),
                f'{concise_rej} Lý do: {clean_reason}',
                event_type='rejected',
            )
            self._tp_push_decision_bus_to_peers(step.eligible_user_ids - self.env.user - requester_side, 'rejected')
            self._tp_notify_monitors(
                _('Kết quả đơn chấm công: Từ chối'),
                concise_rej,
                event_type='monitor_result',
                exclude=requester_side | step.eligible_user_ids | self.env.user,
            )
        else:
            self._tp_notify_internal(
                requester_side,
                _('Đề nghị đã bị từ chối'),
                _('%(actor)s đã từ chối đề nghị "%(title)s". Lý do: %(reason)s',
                  actor=self.env.user.name, title=self.title, reason=clean_reason),
                event_type='rejected',
            )
            self._tp_notify_monitors(
                _('Kết quả đề nghị: Từ chối'),
                _('%(actor)s đã từ chối%(how)s đề nghị "%(title)s". Lý do: %(reason)s',
                  actor=self.env.user.name, how=' (can thiệp)' if intervention else '', title=self.title, reason=clean_reason),
                event_type='monitor_result',
                exclude=requester_side,
            )
        self._tp_push_request_bus(
            step.eligible_user_ids | requester_side | self.env.user | self._tp_system_monitors(),
            'rejected',
        )
        return True

    def action_escalate_to_admin(self, admin_user_ids=None, system_admin=False, note='', expected_version=None):
        """Head forwards the pending request to the chosen admin(s) (REQ-ROUTE-001).

        The head's step ends as "Đã chuyển lên admin" (never "approved"), the requester stays the
        original requester, the head is recorded as the forwarder and only the chosen admins (plus
        the Admin hệ thống monitoring copy) are notified.
        """
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại để xem trạng thái mới nhất.'))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            raise UserError(_('Đơn bổ sung / điều chỉnh công áp dụng tuyến quản lý trực tiếp + Admin hệ thống, không chuyển tuyến thủ công.'))
        step, _intervention = self._tp_check_current_approver()
        if step.approver_rule != 'department_manager':
            raise UserError(_('Chỉ bước Trưởng phòng duyệt mới có thao tác “Chuyển lên admin”.'))
        actor = self.env.user
        receivers, rule = self._tp_admin_choice_receivers(admin_user_ids, system_admin, actor=actor)
        clean_note = (note or '').strip()
        now = fields.Datetime.now()
        names = ', '.join(receivers.sudo().mapped('name'))

        self._tp_record_actor_decision(step, actor, 'skipped', (clean_note + ' — ' if clean_note else '') + _('Chuyển tới: %s', names), 'forward', now)
        self._tp_skip_pending_decisions(step)
        internal(step).write({
            'state': 'forwarded',
            'decided_by_id': actor.id,
            'decided_at': now,
            'decision_note': (clean_note + ' — ' if clean_note else '') + _('Chuyển tới: %s', names),
            'decision_mode': 'forward',
        })
        self._tp_finish_step_for_others(step, actor)
        target = self.step_ids.filtered(
            lambda s: s.request_version == step.request_version and s.state == 'waiting',
        ).sorted(lambda s: (s.sequence, s.id))[:1]
        due = add_company_working_hours(
            self.env,
            now,
            (target.sla_hours if target else step.sla_hours) or self.type_id.sla_hours or 24.0,
            company=self.company_id,
            department=self.department_id,
        )
        step_vals = {
            'approver_rule': rule,
            'eligible_user_ids': [Command.set(receivers.ids)],
            'state': 'pending',
            'activated_at': now,
            'due_at': due,
        }
        if target and target.approver_rule in ADMIN_LEVEL_RULES and not target.eligible_user_ids:
            internal(target).write(step_vals)
            new_step = target
        else:
            new_step = internal(self.env['tp.request.step']).create(dict(
                step_vals,
                request_id=self.id,
                sequence=step.sequence + 1,
                name=_('Admin hệ thống xử lý') if rule == 'system_admin' else _('Admin được chọn xử lý'),
                approval_policy='any_one',
                sla_hours=step.sla_hours or self.type_id.sla_hours or 24.0,
                request_version=step.request_version,
                can_return=step.can_return,
                can_reject=step.can_reject,
            ))
        self._tp_init_step_decisions(new_step, receivers)
        internal(self).write({
            'version': self.version + 1,
            'current_step_id': new_step.id,
            'current_approver_ids': [Command.set(receivers.ids)],
            'all_approver_ids': [Command.set(sorted(set(self.all_approver_ids.ids) | set(receivers.ids)))],
            'selected_admin_ids': [Command.set(receivers.ids if rule == 'selected_admin' else [])],
            'escalated_by_id': actor.id,
            'due_at': due,
            'overdue_notified_at': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            'escalate', state_before='pending', state_after='pending',
            step_name=step.name,
            note=_('%(actor)s chuyển tới %(names)s.%(note)s', actor=actor.name, names=names,
                   note=(' ' + _('Ghi chú: %s', clean_note)) if clean_note else ''),
        )
        requester_name = self.requester_name_snap or self.requester_user_id.sudo().name
        self._tp_notify_internal(
            receivers,
            _('Bạn được giao xử lý yêu cầu'),
            _('%(actor)s chuyển yêu cầu "%(title)s" của %(req)s lên bạn xử lý.%(extra)s%(note)s',
              actor=actor.name, title=self.title, req=requester_name,
              extra=(' ' + ONE_OF_SELECTED_LABEL + '.') if len(receivers) > 1 else '',
              note=(' ' + _('Ghi chú: %s', clean_note)) if clean_note else ''),
            event_type='pending_approval',
        )
        self._tp_notify_monitors(
            _('Đề nghị được chuyển lên admin'),
            _('%(actor)s chuyển yêu cầu "%(title)s" của %(req)s tới: %(names)s.',
              actor=actor.name, title=self.title, req=requester_name, names=names),
            event_type='monitor_escalated',
            exclude=receivers | self.requester_user_id,
        )
        self._tp_push_request_bus(
            step.eligible_user_ids | receivers | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'escalated',
        )
        return {
            'status': 'escalated',
            'next_label': _('Đã chuyển yêu cầu tới: %s. Bạn vẫn theo dõi được kết quả.', names),
        }

    def _tp_forward_candidate_users(self, exclude_extra=None):
        """Eligible recipients for peer forward: active internal company users minus requester/self/pending."""
        self.ensure_one()
        users = self.env['res.users'].sudo().search([
            ('active', '=', True), ('share', '=', False), ('company_ids', 'in', self.company_id.id),
        ], order='name')
        valid = active_internal_users(users, company=self.company_id)
        excluded = self.requester_user_id | self.env.user | self.current_approver_ids
        if exclude_extra:
            excluded |= exclude_extra
        return valid - excluded

    def action_forward(self, user_ids, note='', approve=False, expected_version=None, intervene=False):
        """Forward pending request to colleague(s), optionally approving actor's own turn first.

        * On ``any_one`` + ``approve=False``: inserts forwarded step ahead AND returns transferrer step right after it.
        * On ``any_one`` + ``approve=True``: marks current step approved, inserts forwarded step ahead, then resumes old waiting steps.
        * On ``all_required``: appends recipients into the SAME step as mandatory reviewers; actor stays pending or marked approved.
        """
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS or not self.type_id.allow_forward:
            raise UserError(_('Loại đề nghị này không cho phép chuyển tiếp xử lý.'))

        step, intervention = self._tp_check_current_approver(allow_intervention=bool(intervene))
        clean_note = self._tp_require_intervention_reason(note, intervention)
        if not intervention and self.type_id.require_note_on_forward and not clean_note:
            raise UserError(_('Loại đề nghị này bắt buộc nhập ý kiến khi chuyển tiếp.'))
        if approve and not intervention and self.type_id.require_note_on_approve and not clean_note:
            raise UserError(_('Loại đề nghị này bắt buộc nhập ý kiến khi chấp thuận và chuyển tiếp.'))
        if (self.forward_depth or 0) >= 3:
            raise UserError(_('Hồ sơ đã đạt giới hạn tối đa 3 lần chuyển tiếp trong cùng một phiên bản.'))

        wanted = []
        for raw in user_ids or []:
            try:
                val = int(raw)
                if val not in wanted:
                    wanted.append(val)
            except (TypeError, ValueError):
                continue
        if not wanted:
            raise UserError(_('Vui lòng chọn ít nhất một người nhận chuyển tiếp hợp lệ.'))

        company_users = self.env['res.users'].sudo().browse(wanted).exists()
        valid_active = active_internal_users(company_users, company=self.company_id)
        actor = self.env.user
        if set(wanted) - set(valid_active.ids):
            raise UserError(_('Có người nhận chuyển tiếp không hợp lệ (tài khoản bị khóa, tài khoản ngoài hoặc khác công ty).'))
        if self.requester_user_id.id in wanted:
            raise UserError(_('Không thể chuyển tiếp hồ sơ cho chính người gửi đề nghị.'))
        if actor.id in wanted:
            raise UserError(_('Không thể chuyển tiếp đề nghị cho chính bản thân mình.'))

        receivers = valid_active.filtered(lambda u: u.id in wanted)
        if step.approval_policy == 'all_required':
            if not step.decision_ids:
                self._tp_init_step_decisions(step, step.eligible_user_ids)
            active_or_done = step.decision_ids.filtered(
                lambda d: d.decision in ('pending', 'approved'),
            ).mapped('user_id')
            dup = receivers & active_or_done
        else:
            dup = receivers & self.current_approver_ids
        if dup:
            raise UserError(_('Người được chọn (%s) hiện đã nằm trong danh sách xử lý bước này.', ', '.join(dup.sudo().mapped('name'))))

        now = fields.Datetime.now()
        names = ', '.join(receivers.sudo().mapped('name'))
        new_depth = (self.forward_depth or 0) + 1
        dmode = 'intervention' if intervention else 'forward_peer'
        hist_action = 'approve_forward' if approve else 'forward'

        if step.approval_policy == 'all_required':
            if approve and not intervention:
                self._tp_record_actor_decision(step, actor, 'approved', clean_note, dmode, now)
            internal(step).write({'eligible_user_ids': [Command.link(u.id) for u in receivers]})
            self._tp_init_step_decisions(step, receivers)
            pending_users = step.decision_ids.filtered(lambda d: d.decision == 'pending').mapped('user_id')
            internal(self).write({
                'version': self.version + 1,
                'forward_depth': new_depth,
                'current_approver_ids': [Command.set(pending_users.ids)],
                'all_approver_ids': [Command.set(sorted(set(self.all_approver_ids.ids) | set(receivers.ids)))],
                'overdue_notified_at': False,
                'routing_alert_at': False,
            })
        else:
            waiting_after = self.step_ids.filtered(
                lambda s: s.request_version == step.request_version and s.state == 'waiting' and s.sequence > step.sequence,
            ).sorted(lambda s: (s.sequence, s.id))
            for ws in waiting_after:
                internal(ws).write({'sequence': ws.sequence + 20})

            if approve:
                self._tp_record_actor_decision(step, actor, 'approved', clean_note, dmode, now)
                self._tp_skip_pending_decisions(step, exclude_user=actor)
                internal(step).write({
                    'state': 'approved',
                    'decided_by_id': actor.id,
                    'decided_at': now,
                    'decision_note': clean_note or False,
                    'decision_mode': dmode,
                })
            else:
                self._tp_record_actor_decision(
                    step, actor, 'skipped',
                    (clean_note + ' — ' if clean_note else '') + _('Chuyển tiếp tới: %s', names),
                    dmode, now,
                )
                self._tp_skip_pending_decisions(step)
                internal(step).write({
                    'state': 'forwarded_next',
                    'decided_by_id': actor.id,
                    'decided_at': now,
                    'decision_note': (clean_note + ' — ' if clean_note else '') + _('Chuyển tiếp tới: %s', names),
                    'decision_mode': dmode,
                })
            self._tp_finish_step_for_others(step, actor)

            Step = internal(self.env['tp.request.step'])
            sla_hrs = step.sla_hours or self.type_id.sla_hours or 24.0
            fwd_due = add_company_working_hours(
                self.env, now, sla_hrs, company=self.company_id, department=self.department_id,
            )
            fwd_step = Step.create({
                'request_id': self.id,
                'sequence': step.sequence + 1,
                'name': _('Chuyển tiếp xử lý: %s', names),
                'approver_rule': 'forwarded_user',
                'approval_policy': 'all_required' if len(receivers) > 1 else 'any_one',
                'eligible_user_ids': [Command.set(receivers.ids)],
                'state': 'pending',
                'activated_at': now,
                'sla_hours': sla_hrs,
                'due_at': fwd_due,
                'request_version': step.request_version,
                'can_return': step.can_return,
                'can_reject': step.can_reject,
            })
            self._tp_init_step_decisions(fwd_step, receivers)
            if not approve:
                Step.create({
                    'request_id': self.id,
                    'sequence': step.sequence + 2,
                    'name': step.name,
                    'approver_rule': step.approver_rule,
                    'approval_policy': 'any_one',
                    'eligible_user_ids': [Command.set([actor.id] if not intervention else step.eligible_user_ids.ids)],
                    'state': 'waiting',
                    'sla_hours': sla_hrs,
                    'request_version': step.request_version,
                    'can_return': step.can_return,
                    'can_reject': step.can_reject,
                })
            internal(self).write({
                'version': self.version + 1,
                'forward_depth': new_depth,
                'current_step_id': fwd_step.id,
                'current_approver_ids': [Command.set(receivers.ids)],
                'all_approver_ids': [Command.set(sorted(set(self.all_approver_ids.ids) | set(receivers.ids)))],
                'due_at': fwd_due,
                'overdue_notified_at': False,
                'routing_alert_at': False,
            })

        self._tp_record_history(
            hist_action, state_before='pending', state_after='pending',
            step_name=step.name,
            note=(_('%(actor)s đã chấp thuận và chuyển tiếp tới [%(names)s].', actor=actor.name, names=names)
                  if approve else _('%(actor)s đã chuyển tiếp tới [%(names)s] để xử lý trước.', actor=actor.name, names=names))
            + ((' ' + _('Ý kiến: %s', clean_note)) if clean_note else ''),
        )
        req_name = self.requester_name_snap or self.requester_user_id.sudo().name
        self._tp_notify_internal(
            receivers,
            _('Bạn được chuyển tiếp phê duyệt đề nghị'),
            _('%(actor)s %(verb)s đề nghị "%(title)s" của %(req)s tới bạn.%(note)s',
              actor=actor.name,
              verb='đã chấp thuận và chuyển tiếp' if approve else 'đã chuyển tiếp',
              title=self.title, req=req_name,
              note=(' ' + _('Ý kiến: %s', clean_note)) if clean_note else ''),
            event_type='pending_approval',
        )
        self._tp_notify_monitors(
            _('Đề nghị có chuyển tiếp xử lý'),
            _('%(actor)s %(verb)s đề nghị "%(title)s" tới: %(names)s.',
              actor=actor.name, verb='chấp thuận & chuyển tiếp' if approve else 'chuyển tiếp',
              title=self.title, names=names),
            event_type='monitor_escalated',
            exclude=receivers | self.requester_user_id,
        )
        self._tp_push_request_bus(
            step.eligible_user_ids | receivers | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'forwarded',
        )
        return {
            'status': 'forwarded',
            'next_label': (
                _('Đã chấp thuận và chuyển tiếp tới %s.', names)
                if approve
                else _('Đã chuyển tiếp tới %s; sau khi người nhận duyệt sẽ quay lại bạn xác nhận.', names)
            ),
        }

    def _tp_can_edit_followers(self, user=None):
        self.ensure_one()
        user = user or self.env.user
        if self.approval_state in ('rejected', 'withdrawn'):
            return False
        if self.approval_state in ('draft', 'returned') and self.requester_user_id == user:
            return True
        policy = self.type_id.follower_edit_policy or 'requester_and_approvers'
        if policy == 'locked':
            return False
        is_approver = user in (self.current_approver_ids | self.all_approver_ids)
        if policy == 'approvers_only':
            return bool(is_approver)
        return bool(self.requester_user_id == user or is_approver)

    def action_update_followers(self, follower_user_ids):
        """Update followers enforcing the request type's `follower_edit_policy` at backend."""
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if not self._tp_can_edit_followers(self.env.user):
            raise AccessError(_('Bạn không có quyền chỉnh sửa người theo dõi theo chính sách của loại đề nghị này.'))
        wanted = []
        for raw in follower_user_ids or []:
            try:
                val = int(raw)
                if val not in wanted:
                    wanted.append(val)
            except (TypeError, ValueError):
                continue
        raw_users = self.env['res.users'].sudo().browse(wanted).exists()
        valid = active_internal_users(raw_users, company=self.company_id) - self.requester_user_id
        if set(wanted) - set((valid | self.requester_user_id).ids):
            raise UserError(_('Có người theo dõi được chọn không còn hoạt động hoặc khác công ty.'))

        old_meta = self._tp_load_json_dict(self.follower_meta_json)
        new_meta = {str(u.id): old_meta.get(str(u.id)) or 'manual' for u in valid}
        old_ids = set(self.follower_user_ids.ids)
        new_ids = set(valid.ids)
        internal(self).write({
            'follower_user_ids': [Command.set(valid.ids)],
            'follower_meta_json': json.dumps(new_meta, ensure_ascii=False),
        })
        if self.approval_state != 'draft' and old_ids != new_ids and self.env.context.get('_tp_audit_handles_followers') is not INTERNAL:
            names = ', '.join(valid.sudo().mapped('name')) or 'Không có'
            self._tp_record_history(
                'follower_update', state_before=self.approval_state, state_after=self.approval_state,
                note=_('Cập nhật danh sách người theo dõi: %s.', names),
            )
        return {
            'ok': True,
            'followers': [{
                'id': u.id, 'name': u.name,
                'source': new_meta.get(str(u.id), 'manual'),
                'source_label': FOLLOWER_SOURCE_LABELS.get(new_meta.get(str(u.id), 'manual'), 'Chọn thêm'),
            } for u in valid.sudo()],
        }

    def action_withdraw(self, reason='', expected_version=None):
        """Withdraw request when permitted; never revokes already-executed business results."""
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        if self.requester_user_id != self.env.user:
            raise AccessError(_('Chỉ người gửi đề nghị mới được rút / hủy hồ sơ của mình.'))
        if not self.type_id.allow_withdraw:
            raise UserError(_('Loại đề nghị này không cho phép rút hồ sơ.'))
        if self.approval_state not in ('draft', 'pending', 'returned'):
            raise UserError(_('Hồ sơ đã có quyết định cuối cùng hoặc đã chuyển thực hiện nên không thể rút.'))
        clean_reason = (reason or '').strip()
        if self.approval_state != 'draft' and not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do rút / hủy đề nghị khi hồ sơ đã được gửi đi.'))

        if self.handler_kind == 'password_reset':
            raise UserError(_(
                'Với phiếu Yêu cầu cấp lại mật khẩu, vui lòng dùng nút "Đặt lại mật khẩu & Hoàn tất" '
                'để xác minh và đặt mật khẩu mới cho tài khoản.',
            ))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            with self.env.cr.savepoint():
                if self.attendance_correction_id.state == 'submitted':
                    self.attendance_correction_id.action_withdraw(reason=clean_reason)
                else:
                    self.attendance_correction_id.action_cancel()
                self.invalidate_recordset()
            return True

        old_state = self.approval_state
        prev_approvers = self.current_approver_ids
        open_steps = self.step_ids.filtered(lambda s: s.state in ('waiting', 'pending'))
        if open_steps:
            internal(open_steps).write({'state': 'skipped'})
        internal(self).write({
            'approval_state': 'withdrawn',
            'execution_state': 'not_applicable',
            'version': self.version + 1,
            'due_at': False,
            'overdue_notified_at': False,
            'current_step_id': False,
            'current_approver_ids': [Command.clear()],
            'withdraw_reason': clean_reason or False,
            'route_needs_review': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            'withdraw', state_before=old_state, state_after='withdrawn',
            note=clean_reason or _('Người gửi tự rút đề nghị'),
        )
        if prev_approvers:
            self._tp_close_stale_notifications(prev_approvers)
            if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
                self._tp_notify_internal(
                    prev_approvers,
                    _('Đơn chấm công đã được người gửi thu hồi'),
                    self._tp_concise_notification_summary('Đã thu hồi'),
                    event_type='withdrawn',
                )
            else:
                self._tp_notify_internal(
                    prev_approvers,
                    _('Đề nghị đã được người gửi rút lại'),
                    _('%(req)s đã rút đề nghị "%(title)s".',
                      req=self.requester_name_snap or self.requester_user_id.sudo().name, title=self.title),
                    event_type='withdrawn',
                )
        self._tp_push_request_bus(
            prev_approvers | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'withdrawn',
        )
        return True

    def _tp_transfer_candidate_users(self):
        """Valid new assignees for the current step (admin level: live admins only)."""
        self.ensure_one()
        step = self.current_step_id
        exclude = self.requester_user_id
        if step and step.approver_rule in ADMIN_LEVEL_RULES:
            users = delegated_admin_users(self.env, self.company_id) | original_admin_users(self.env, company=self.company_id)
            return users - exclude
        users = self.env['res.users'].sudo().search([
            ('active', '=', True), ('share', '=', False), ('company_ids', 'in', self.company_id.id),
        ], order='name')
        return active_internal_users(users, company=self.company_id) - exclude

    def action_transfer_approver(self, new_user_ids, reason, expected_version=None):
        """Admin hệ thống re-assigns the current pending step to valid users with full audit log.

        REQ-ROUTE-001: a delegated admin or request-config manager cannot redistribute requests from
        the general admin right; dispatching belongs to the Original Admin.
        """
        self.ensure_one()
        self.check_access('read')
        if not is_original_admin_user(self.env.user, company=self.company_id, lock=True):
            raise AccessError(_('Chỉ Admin hệ thống mới được chuyển giao người xử lý của hồ sơ đang chờ.'))
        if self.requester_user_id == self.env.user:
            raise AccessError(_('Không tự chuyển giao người duyệt cho đề nghị của chính mình.'))
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        if self.approval_state != 'pending' or not self.current_step_id:
            raise UserError(_('Chỉ chuyển giao người duyệt khi hồ sơ đang ở trạng thái Chờ duyệt.'))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            raise UserError(_('Đơn bổ sung / điều chỉnh công tuân theo tuyến quản lý trực tiếp + Admin hệ thống, không chuyển giao thủ công.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Nhập lý do chuyển giao người duyệt.'))
        wanted = []
        for raw in new_user_ids or []:
            try:
                wanted.append(int(raw))
            except (TypeError, ValueError):
                continue
        allowed = self._tp_transfer_candidate_users()
        candidates = allowed.filtered(lambda u: u.id in wanted)
        if not candidates:
            raise UserError(_('Chọn ít nhất một người duyệt hợp lệ khác người gửi.'))
        if set(wanted) - set(candidates.ids):
            raise UserError(_('Có người nhận không hợp lệ cho bước hiện tại (bước cấp admin chỉ nhận Admin còn hiệu lực).'))

        step = self.current_step_id
        old_users = step.eligible_user_ids
        old_names = ', '.join(old_users.sudo().mapped('name'))
        new_names = ', '.join(candidates.sudo().mapped('name'))
        step_vals = {
            'eligible_user_ids': [Command.set(candidates.ids)],
            'transferred': True,
        }
        req_extra = {}
        if step.approver_rule in ADMIN_LEVEL_RULES:
            step_vals['approver_rule'] = 'selected_admin'
            req_extra['selected_admin_ids'] = [Command.set(candidates.ids)]
        internal(step).write(step_vals)
        self._tp_skip_pending_decisions(step, exclude_user=None)
        self._tp_init_step_decisions(step, candidates)
        all_ids = set(self.all_approver_ids.ids) | set(candidates.ids)
        internal(self).write(dict(
            req_extra,
            version=self.version + 1,
            current_approver_ids=[Command.set(candidates.ids)],
            all_approver_ids=[Command.set(sorted(all_ids))],
            route_needs_review=False,
            routing_alert_at=False,
        ))
        self._tp_close_stale_notifications(old_users - candidates)
        self._tp_record_history(
            'transfer_approver', state_before='pending', state_after='pending',
            step_name=step.name,
            note=_('Chuyển từ [%(old)s] sang [%(new)s]. Lý do: %(reason)s',
                   old=old_names or '—', new=new_names, reason=clean_reason),
        )
        self._tp_notify_internal(
            candidates,
            _('Bạn được chuyển giao duyệt đề nghị'),
            _('%(actor)s đã chuyển giao bước "%(step)s" của đề nghị "%(title)s" cho bạn. Lý do: %(reason)s',
              actor=self.env.user.name, step=step.name, title=self.title, reason=clean_reason),
            event_type='transferred',
        )
        self._tp_push_request_bus(
            old_users | candidates | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'transferred',
        )
        return True

    def action_clone_from_rejected(self):
        """Create a fresh draft from a rejected or withdrawn request (preserves original history)."""
        self.ensure_one()
        self.check_access('read')
        if self.requester_user_id != self.env.user:
            raise AccessError(_('Chỉ người gửi mới có thể tạo bản đề nghị mới từ hồ sơ này.'))
        if self.approval_state not in ('rejected', 'withdrawn'):
            raise UserError(_('Chỉ tạo bản mới từ hồ sơ đã bị từ chối hoặc đã rút.'))
        if not self.type_id.active:
            raise UserError(_('Loại đề nghị này đã ngừng sử dụng.'))
        vals = {
            'title': self.title,
            'type_id': self.type_id.id,
            'description': self.description,
            'priority': self.priority,
            'needed_date': self.needed_date,
            'project_id': self.project_id.id or False,
            'equipment_id': self.equipment_id.id or False,
            'equipment_category_id': self.equipment_category_id.id or False,
            'equipment_quantity': self.equipment_quantity,
            'equipment_desired_spec': self.equipment_desired_spec,
            'equipment_issue_detail': self.equipment_issue_detail,
            'it_category': self.it_category,
            'it_device_id': self.it_device_id.id or False,
            'it_urgency_impact': self.it_urgency_impact,
            'leave_kind': self.leave_kind,
            'leave_unit': self.leave_unit,
            'leave_date_from': self.leave_date_from,
            'leave_date_to': self.leave_date_to,
            'leave_days_count': self.leave_days_count,
            'leave_handover_note': self.leave_handover_note,
            'late_date': self.late_date,
            'late_expected_time': self.late_expected_time,
            'early_date': self.early_date,
            'early_expected_time': self.early_expected_time,
            'trip_kind': self.trip_kind,
            'trip_destination': self.trip_destination,
            'trip_transport': self.trip_transport,
            'ot_date': self.ot_date,
            'ot_time_from': self.ot_time_from,
            'ot_time_to': self.ot_time_to,
            'ot_work_content': self.ot_work_content,
            'swap_kind': self.swap_kind,
            'swap_from_date': self.swap_from_date,
            'swap_to_date': self.swap_to_date,
            'swap_from_shift': self.swap_from_shift,
            'swap_to_shift': self.swap_to_shift,
            'expense_kind': self.expense_kind,
            'requested_amount': self.requested_amount,
            'beneficiary_note': self.beneficiary_note,
            'custom_values_json': self.custom_values_json,
        }
        new_req = self.create(vals)
        internal(new_req).write({'source_request_id': self.id})
        new_req._tp_record_history(
            'create', state_before='', state_after='draft',
            note=_('Tạo mới từ hồ sơ cũ %s', self.code),
        )
        return new_req.id

    # ------------------------------------------------------------------ Post-Approval Execution
    def _tp_check_executor(self):
        self.ensure_one()
        if self.approval_state != 'approved':
            raise UserError(_('Hồ sơ chưa được phê duyệt hoàn tất nên chưa thể thực hiện.'))
        if self.execution_state not in ('pending', 'in_progress'):
            raise UserError(_('Hồ sơ không còn ở trạng thái chờ hoặc đang thực hiện.'))
        user = self.env.user
        allowed = (
            user in self.executor_user_ids
            or self.assigned_executor_id == user
            or (self.type_id.executor_mode == 'admin_group' and is_live_admin_user(user, company=self.company_id, lock=True))
        )
        if not allowed:
            raise AccessError(_('Bạn không thuộc danh sách người thực hiện được phân công cho hồ sơ này.'))
        return user

    def action_start_execution(self, note='', expected_version=None):
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        user = self._tp_check_executor()
        if self.execution_state == 'in_progress' and self.assigned_executor_id == user:
            return True
        old_exec = self.execution_state
        internal(self).write({
            'execution_state': 'in_progress',
            'assigned_executor_id': user.id,
            'execution_started_at': self.execution_started_at or fields.Datetime.now(),
            'version': self.version + 1,
        })
        self._tp_record_history(
            'start_execution',
            state_before=old_exec,
            state_after='in_progress',
            step_name=_('Thực hiện sau duyệt'),
            note=(note or '').strip() or _('Nhận việc và bắt đầu thực hiện'),
        )
        self._tp_notify_internal(
            self.requester_user_id,
            _('Đề nghị đang được thực hiện'),
            _('%(actor)s đã tiếp nhận và đang thực hiện đề nghị "%(title)s".',
              actor=user.name, title=self.title),
            event_type='execution_started',
        )
        return True

    def action_update_execution_progress(self, note, expected_version=None):
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        user = self._tp_check_executor()
        clean_note = (note or '').strip()
        if not clean_note:
            raise UserError(_('Nhập nội dung cập nhật tiến độ thực hiện.'))
        old_exec = self.execution_state
        vals = {'version': self.version + 1}
        if self.execution_state == 'pending':
            vals.update({
                'execution_state': 'in_progress',
                'assigned_executor_id': user.id,
                'execution_started_at': fields.Datetime.now(),
            })
        internal(self).write(vals)
        self._tp_record_history(
            'update_progress',
            state_before=old_exec,
            state_after=self.execution_state,
            step_name=_('Cập nhật thực hiện'),
            note=clean_note,
        )
        return True

    def action_complete_execution(self, result_note, expected_version=None, extra_payload=None):
        """Mark execution done (with real equipment workflow execution if equipment type!)."""
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        user = self._tp_check_executor()
        clean_result = (result_note or '').strip()
        if not clean_result:
            raise UserError(_('Nhập kết quả thực hiện trước khi xác nhận hoàn thành.'))

        extra = extra_payload or {}
        result_ref = ''
        # Dispatch real equipment execution inside the same atomic transaction
        if self.handler_kind in ('equipment_assign', 'equipment_swap', 'equipment_repair', 'equipment_purchase'):
            result_ref = self._tp_execute_equipment_completion(clean_result, extra)

        old_exec = self.execution_state
        now_exec = fields.Datetime.now()
        internal(self).write({
            'execution_state': 'done',
            'assigned_executor_id': self.assigned_executor_id.id or user.id,
            'execution_started_at': self.execution_started_at or now_exec,
            'execution_done_at': now_exec,
            'completed_at': now_exec,
            'execution_result': clean_result,
            'overdue_notified_at': False,
            'version': self.version + 1,
        })
        self._tp_record_history(
            'complete_execution',
            state_before=old_exec,
            state_after='done',
            step_name=_('Hoàn thành thực hiện'),
            note=clean_result,
            result_ref=result_ref,
        )
        self._tp_notify_internal(
            self.requester_user_id | self.follower_user_ids,
            _('Đề nghị đã hoàn thành thực hiện'),
            _('%(actor)s đã hoàn thành thực hiện đề nghị "%(title)s". Kết quả: %(res)s',
              actor=user.name, title=self.title, res=clean_result),
            event_type='execution_done',
        )
        return {'status': 'done', 'result_ref': result_ref}

    def action_cancel_execution(self, reason, expected_version=None):
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        user = self._tp_check_executor()
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do không thể thực hiện / hủy thực hiện.'))
        old_exec = self.execution_state
        internal(self).write({
            'execution_state': 'cancelled',
            'assigned_executor_id': self.assigned_executor_id.id or user.id,
            'execution_done_at': fields.Datetime.now(),
            'execution_cancel_reason': clean_reason,
            'overdue_notified_at': False,
            'version': self.version + 1,
        })
        self._tp_record_history(
            'cancel_execution',
            state_before=old_exec,
            state_after='cancelled',
            step_name=_('Hủy thực hiện'),
            note=clean_reason,
        )
        self._tp_notify_internal(
            self.requester_user_id | self.follower_user_ids,
            _('Đề nghị không thể thực hiện'),
            _('%(actor)s đã ghi nhận không thể thực hiện đề nghị "%(title)s". Lý do: %(reason)s',
              actor=user.name, title=self.title, reason=clean_reason),
            event_type='execution_cancelled',
        )
        return True

    def action_confirm_financial_settlement(self, voucher_ref, note='', expected_version=None):
        """Confirm actual disbursement/settlement voucher separately from proposal approval."""
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        if self.approval_state != 'approved':
            raise UserError(_('Chỉ đối chiếu chứng từ thực chi cho đề nghị đã được phê duyệt.'))
        if self.handler_kind not in ('expense_advance', 'equipment_purchase'):
            raise UserError(_('Loại đề nghị này không áp dụng đối chiếu chứng từ thực chi.'))
        user = self.env.user
        is_admin = is_live_admin_user(user, company=self.company_id)
        is_exec = (
            user.id in self.executor_user_ids.ids
            or self.assigned_executor_id.id == user.id
            or (self.type_id.executor_mode == 'admin_group' and is_admin)
        )
        if not (is_exec or is_admin):
            raise AccessError(_('Bạn không thuộc bộ phận thực hiện/tài chính để đối chiếu chứng từ thực chi.'))
        if self.requester_user_id.id == user.id and not is_admin:
            raise AccessError(_('Người gửi đề nghị không tự xác nhận đối chiếu chứng từ thực chi của chính mình.'))
        clean_voucher = (voucher_ref or '').strip()
        if not clean_voucher:
            raise UserError(_('Bắt buộc nhập Số phiếu chi / Mã chứng từ thực tế khi đối chiếu thực chi.'))
        clean_note = (note or '').strip()
        old_fin = self.financial_settlement_state or 'pending_disbursement'
        internal(self).write({
            'financial_settlement_state': 'settled_confirmed',
            'voucher_ref': clean_voucher,
            'settlement_confirmed_by_id': user.id,
            'settlement_confirmed_at': fields.Datetime.now(),
            'settlement_note': clean_note or False,
            'version': self.version + 1,
        })
        self._tp_record_history(
            'confirm_settlement',
            state_before=old_fin,
            state_after='settled_confirmed',
            step_name=_('Đối chiếu chứng từ thực chi'),
            note=clean_note or _('Đã đối chiếu chứng từ thực chi.'),
            result_ref=clean_voucher,
        )
        self._tp_notify_internal(
            self.requester_user_id | self.follower_user_ids,
            _('Đã đối chiếu chứng từ thực chi'),
            _('%(actor)s đã đối chiếu chứng từ thực chi (%(ref)s) cho đề nghị "%(title)s".',
              actor=user.name, ref=clean_voucher, title=self.title),
            event_type='settlement_confirmed',
        )
        return {'status': 'settled_confirmed', 'voucher_ref': clean_voucher}

    def action_create_linked_task(self, assignee_id=None):
        """Idempotently create or return a single follow-up project.task from an approved request."""
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        self.invalidate_recordset(['linked_task_id'])
        if self.approval_state != 'approved':
            raise UserError(_('Chỉ tạo công việc triển khai từ đề nghị đã được phê duyệt.'))
        if self.linked_task_id:
            return {
                'id': self.linked_task_id.id,
                'name': self.linked_task_id.sudo().name,
                'already_existed': True,
            }
        uid = self.env.uid
        user = self.env.user
        is_allowed = (
            self.requester_user_id.id == uid
            or uid in self.executor_user_ids.ids
            or self.assigned_executor_id.id == uid
            or is_request_manager(self.env, company=self.company_id)
            or is_live_admin_user(user, company=self.company_id)
        )
        if not is_allowed:
            raise AccessError(_('Bạn không có quyền tạo công việc triển khai từ đề nghị này.'))
        if self.project_id:
            self.project_id.sudo(False).check_access('read')
        raw_target_uid = int(assignee_id) if assignee_id else (
            self.assigned_executor_id.id
            or (self.executor_user_ids[:1].id if self.executor_user_ids else uid)
        )
        valid_target = active_internal_users(
            self.env['res.users'].browse(raw_target_uid), company=self.company_id,
        )
        if not valid_target:
            raise UserError(_('Người được giao công việc không hợp lệ hoặc không hoạt động trong công ty.'))
        target_uid = valid_target[:1].id
        Task = self.env['project.task'].sudo()
        task_vals = {
            'name': f'[{self.code}] {self.title}',
            'description': Markup('<p>Triển khai từ đề nghị phê duyệt <strong>%s</strong>: %s</p>') % (
                escape(self.code), escape(self.description or self.title),
            ),
            'user_ids': [Command.set([target_uid])],
            'project_id': self.project_id.id or False,
            'date_deadline': self.needed_date or False,
        }
        if 'tp_source_kind' in Task._fields:
            task_vals['tp_source_kind'] = 'request'
        task = Task.create(task_vals)
        internal(self).write({
            'linked_task_id': task.id,
            'version': self.version + 1,
        })
        self._tp_record_history(
            'update_progress',
            state_before=self.execution_state,
            state_after=self.execution_state,
            step_name=_('Liên thông công việc'),
            note=_('Đã tạo công việc triển khai #%(tid)s: %(tname)s', tid=task.id, tname=task.name),
            result_ref=f'TASK-{task.id}',
        )
        return {'id': task.id, 'name': task.name, 'already_existed': False}

    # ------------------------------------------------------------------ Overdue Cron (flag + notify only, NEVER auto-approve)
    @api.model
    def _cron_notify_overdue(self):
        now = fields.Datetime.now()
        cutoff = now - timedelta(hours=12)
        overdue_approvals = self.sudo().search([
            ('approval_state', '=', 'pending'),
            ('due_at', '<', now),
            '|', ('overdue_notified_at', '=', False), ('overdue_notified_at', '<', cutoff),
        ], limit=100)
        for req in overdue_approvals:
            recipients = req.current_approver_ids
            if recipients:
                req._tp_notify_internal(
                    recipients,
                    _('Đề nghị quá hạn phê duyệt'),
                    _('Đề nghị "%(title)s" tại bước "%(step)s" đã quá hạn xử lý (%(due)s).',
                      title=req.title, step=req.current_step_name or '', due=format_dt_local(req.due_at)),
                    event_type='overdue',
                )
            internal(req).write({'overdue_notified_at': now})

        overdue_exec = self.sudo().search([
            ('approval_state', '=', 'approved'),
            ('execution_state', 'in', ('pending', 'in_progress')),
            ('execution_due_at', '<', now),
            '|', ('overdue_notified_at', '=', False), ('overdue_notified_at', '<', cutoff),
        ], limit=100)
        for req in overdue_exec:
            recipients = req.assigned_executor_id or req.executor_user_ids
            if recipients:
                req._tp_notify_internal(
                    recipients,
                    _('Đề nghị quá hạn thực hiện'),
                    _('Đề nghị "%(title)s" đã quá hạn thực hiện (%(due)s).',
                      title=req.title, due=format_dt_local(req.execution_due_at)),
                    event_type='overdue',
                )
            internal(req).write({'overdue_notified_at': now})
        self._tp_alert_lost_assignees(now=now, cutoff=cutoff)
        return True

    @api.model
    def _tp_alert_lost_assignees(self, now=None, cutoff=None):
        """Warn the Admin hệ thống (once per 12h) about pending requests nobody can process any more.

        Never auto-approves and never spreads the request to every admin: it only flags the request
        in "Cần can thiệp" so the Admin hệ thống can transfer it with history.
        """
        now = now or fields.Datetime.now()
        cutoff = cutoff or (now - timedelta(hours=12))
        pending = self.sudo().search([
            ('approval_state', '=', 'pending'),
            ('handler_kind', 'not in', list(ATTENDANCE_BRIDGE_HANDLER_KINDS)),
            '|', ('routing_alert_at', '=', False), ('routing_alert_at', '<', cutoff),
        ], limit=200)
        for req in pending:
            if req._tp_valid_current_assignees() and not req.route_needs_review:
                continue
            reasons = req._tp_intervention_reasons()
            monitors = req._tp_system_monitors(exclude=req.requester_user_id)
            if monitors:
                req._tp_notify_internal(
                    monitors,
                    _('Đề nghị cần chuyển giao người xử lý'),
                    _('Đề nghị "%(title)s" đang chờ nhưng chưa có người xử lý hợp lệ: %(why)s',
                      title=req.title, why='; '.join(reasons) or '—'),
                    event_type='needs_intervention',
                )
            internal(req).write({'routing_alert_at': now})
        return True

    @api.model
    def _tp_intervention_ids(self):
        """Pending requests of the accessible scope that need the Admin hệ thống."""
        pending = self.search([
            ('approval_state', '=', 'pending'),
            ('handler_kind', 'not in', list(ATTENDANCE_BRIDGE_HANDLER_KINDS)),
        ])
        return [r.id for r in pending if r._tp_intervention_reasons()]

    @api.model
    def _tp_live_to_approve_ids(self, user=None, company=None, handler_kinds=None):
        """Canonical source of truth for IDs of requests awaiting caller's LIVE decision in company."""
        user = user or self.env.user
        company = company or self.env.company
        if not user or not company or not user.active or user.share or company not in user.company_ids:
            return []
        if 'tp_hr_locked' in user._fields and user.tp_hr_locked:
            return []

        Req = self.sudo(False).with_user(user.id)
        if not Req.has_access('read'):
            return []

        is_sys = is_original_admin_user(user, company=company)
        delegated_ids = (
            Req._tp_find_delegated_requests_for_user(user.id)
            if hasattr(Req, '_tp_find_delegated_requests_for_user')
            else []
        )
        delegated_set = set(delegated_ids)

        dom = [
            ('company_id', '=', company.id),
            ('approval_state', '=', 'pending'),
            ('requester_user_id', '!=', user.id),
        ]
        if handler_kinds:
            dom.append(('handler_kind', 'in', list(handler_kinds)))
        if not is_sys:
            if delegated_set:
                dom.extend(['|', ('current_approver_ids', 'in', [user.id]), ('id', 'in', list(delegated_set))])
            else:
                dom.append(('current_approver_ids', 'in', [user.id]))

        candidates = Req.search(dom, order='submitted_at desc, id desc')
        valid_ids = []
        seen_corr_ids = set()
        for rec in candidates:
            corr = rec.attendance_correction_id if 'attendance_correction_id' in rec._fields else False
            corr_id = corr.id if corr else 0
            if corr_id and corr_id in seen_corr_ids:
                continue

            if rec.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and corr:
                step = rec.current_step_id
                is_live = corr._tp_is_live_reviewer(user=user)
                if not is_live and rec.id in delegated_set and step and step.state == 'pending':
                    is_live = True
                if is_live:
                    valid_ids.append(rec.id)
                    seen_corr_ids.add(corr_id)
                continue

            step = rec.current_step_id
            if not step or step.state != 'pending':
                continue
            if rec._tp_user_valid_for_step(step, user, lock=False) or rec.id in delegated_set:
                valid_ids.append(rec.id)
                if corr_id:
                    seen_corr_ids.add(corr_id)
        return valid_ids

    # ------------------------------------------------------------------ Scope & Filtering helpers
    @api.model
    def _tp_mode_domain(self, mode):
        uid = self.env.uid
        if mode == 'mine':
            return [('requester_user_id', '=', uid)]
        if mode == 'to_approve':
            return [('id', 'in', self._tp_live_to_approve_ids() or [0])]
        if mode == 'to_execute':
            return [
                ('approval_state', '=', 'approved'),
                ('execution_state', 'in', ('pending', 'in_progress')),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ]
        if mode == 'watching':
            return [
                ('approval_state', '!=', 'draft'),
                '|', ('follower_user_ids', 'in', [uid]),
                '|', ('all_approver_ids', 'in', [uid]),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ]
        if mode == 'handled':
            dec_req_ids = self.env['tp.request.step.decision'].search([
                ('user_id', '=', uid),
                ('decision', 'in', ('approved', 'returned', 'rejected')),
            ]).mapped('request_id').ids
            return [
                ('approval_state', '!=', 'draft'),
                '|', ('step_ids.decided_by_id', '=', uid), ('id', 'in', dec_req_ids),
            ]
        if mode in ('monitor', 'intervene'):
            if not is_original_admin_user(self.env.user, company=self.env.company):
                raise AccessError(_('Chỉ Admin hệ thống mới xem được Giám sát toàn hệ thống / Cần can thiệp.'))
            if mode == 'monitor':
                return [('approval_state', '!=', 'draft')]
            return [('id', 'in', self._tp_intervention_ids())]
        if mode == 'admin_all':
            require_request_manager(self.env)
            return ['|', ('requester_user_id', '=', uid), ('approval_state', '!=', 'draft')]
        if mode == 'submitted_scope':
            return [('approval_state', '!=', 'draft')]
        if mode == 'my_overdue':
            return [
                ('is_overdue', '=', True),
                '|', ('requester_user_id', '=', uid),
                '|', ('current_approver_ids', 'in', [uid]),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ]
        if mode == 'my_work':
            return [
                '|', '&', ('approval_state', '=', 'pending'), '&', ('current_approver_ids', 'in', [uid]), ('requester_user_id', '!=', uid),
                '|', '&', ('approval_state', '=', 'approved'), '&', ('execution_state', 'in', ('pending', 'in_progress')),
                     '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
                '&', ('requester_user_id', '=', uid), ('approval_state', '=', 'returned'),
            ]
        # overview / all accessible
        return []

    @api.model
    def _tp_tz_name(self):
        company = self.env.company
        partner = company.sudo().partner_id if company else None
        tz_name = (partner.tz if partner and partner.tz else None) or self.env.user.tz or DEFAULT_TZ
        try:
            ZoneInfo(tz_name)
            return tz_name
        except KeyError:
            return DEFAULT_TZ

    @staticmethod
    def _tp_append_dt_range(dom, field_name, d_from, d_to, tz_name, fallback_field=None):
        """Append TZ-aware half-open [utc_from, utc_to_excl) bounds to an Odoo domain."""
        utc_from, utc_to_excl = local_date_range_to_utc_bounds(d_from, d_to, tz_name=tz_name)
        if not utc_from and not utc_to_excl:
            return
        if not fallback_field:
            if utc_from:
                dom.append((field_name, '>=', fields.Datetime.to_string(utc_from)))
            if utc_to_excl:
                dom.append((field_name, '<', fields.Datetime.to_string(utc_to_excl)))
            return
        # Generic date range falls back to create_date only when primary datetime field is empty (drafts)
        main_terms = []
        fb_terms = [(field_name, '=', False)]
        if utc_from:
            u_from_s = fields.Datetime.to_string(utc_from)
            main_terms.append((field_name, '>=', u_from_s))
            fb_terms.append((fallback_field, '>=', u_from_s))
        if utc_to_excl:
            u_to_s = fields.Datetime.to_string(utc_to_excl)
            main_terms.append((field_name, '<', u_to_s))
            fb_terms.append((fallback_field, '<', u_to_s))
        dom.extend(list(Domain(main_terms) | Domain(fb_terms)))

    @api.model
    def _tp_build_filter_domain(self, mode, params=None):
        params = params or {}
        dom = list(self._tp_mode_domain(mode))
        uid = self.env.uid

        # Tab / state filter
        tab = (params.get('tab') or '').strip()
        if tab and tab != 'all':
            if tab in dict(APPROVAL_STATES):
                dom.append(('approval_state', '=', tab))
            elif tab == 'bookmarked':
                bm_ids = self.env['tp.request.bookmark'].search([('user_id', '=', uid)]).mapped('request_id').ids
                dom.append(('id', 'in', bm_ids))
            elif tab == 'exec_pending':
                dom.extend([('approval_state', '=', 'approved'), ('execution_state', '=', 'pending')])
            elif tab == 'exec_in_progress':
                dom.extend([('approval_state', '=', 'approved'), ('execution_state', '=', 'in_progress')])
            elif tab == 'exec_done':
                dom.extend([('approval_state', '=', 'approved'), ('execution_state', '=', 'done')])
            elif tab == 'overdue':
                dom.append(('is_overdue', '=', True))
            elif tab == 'wait_manager':
                dom.extend([('approval_state', '=', 'pending'), ('current_step_id.approver_rule', '=', 'department_manager')])
            elif tab == 'wait_admin':
                dom.extend([('approval_state', '=', 'pending'), ('current_step_id.approver_rule', 'in', list(ADMIN_LEVEL_RULES))])

        if params.get('bookmarked_only'):
            bm_ids = self.env['tp.request.bookmark'].search([('user_id', '=', uid)]).mapped('request_id').ids
            dom.append(('id', 'in', bm_ids))

        # Category filter (scalar or OR-list or exclusion for "Khác" bucket)
        cat = (params.get('category') or '').strip()
        cats = [c for c in (params.get('categories') or []) if c in CATEGORY_LABELS]
        excl_cats = [c for c in (params.get('exclude_categories') or []) if c in CATEGORY_LABELS]
        if cats:
            dom.append(('category', 'in', cats))
        elif cat in CATEGORY_LABELS:
            dom.append(('category', '=', cat))
        if excl_cats:
            dom.append(('category', 'not in', excl_cats))

        # Current processor ("Người xử lý") filter
        approver_uid = params.get('approver_user_id')
        if approver_uid:
            try:
                dom.append(('current_approver_ids', 'in', [int(approver_uid)]))
            except (TypeError, ValueError):
                pass

        # Route stage filter (Chờ trưởng phòng / Chờ admin)
        stage = (params.get('route_stage') or '').strip()
        if stage == 'manager':
            dom.extend([('approval_state', '=', 'pending'), ('current_step_id.approver_rule', '=', 'department_manager')])
        elif stage == 'admin':
            dom.extend([('approval_state', '=', 'pending'), ('current_step_id.approver_rule', 'in', list(ADMIN_LEVEL_RULES))])

        # Type filter (scalar or OR-list or exclusion for "Khác" bucket)
        type_ids = [int(x) for x in (params.get('type_ids') or []) if str(x).isdigit()]
        excl_type_ids = [int(x) for x in (params.get('exclude_type_ids') or []) if str(x).isdigit()]
        if type_ids:
            dom.append(('type_id', 'in', type_ids))
        elif params.get('type_id'):
            try:
                dom.append(('type_id', '=', int(params['type_id'])))
            except (TypeError, ValueError):
                pass
        if excl_type_ids:
            dom.append(('type_id', 'not in', excl_type_ids))

        # Approval state dropdown (scalar or OR-list)
        approval_states = [s for s in (params.get('approval_states') or []) if s in STATE_LABELS]
        approval_state = (params.get('approval_state') or '').strip()
        if approval_states:
            dom.append(('approval_state', 'in', approval_states))
        elif approval_state in STATE_LABELS:
            dom.append(('approval_state', '=', approval_state))

        # Execution state dropdown
        exec_state = (params.get('execution_state') or '').strip()
        if exec_state in EXEC_LABELS:
            dom.append(('execution_state', '=', exec_state))

        # Priority
        priority = (params.get('priority') or '').strip()
        if priority in PRIORITY_LABELS:
            dom.append(('priority', '=', priority))

        # Department (scalar, OR-list, unassigned, or exclusion for "Khác" bucket)
        dept_ids = [int(x) for x in (params.get('department_ids') or []) if str(x).isdigit()]
        excl_dept_ids = [int(x) for x in (params.get('exclude_department_ids') or []) if str(x).isdigit()]
        if params.get('unassigned_department'):
            dom.append(('department_id', '=', False))
        elif dept_ids:
            dom.append(('department_id', 'in', dept_ids))
        elif params.get('department_id') == 'none':
            dom.append(('department_id', '=', False))
        elif params.get('department_id'):
            try:
                dom.append(('department_id', '=', int(params['department_id'])))
            except (TypeError, ValueError):
                pass
        if excl_dept_ids:
            if params.get('include_unassigned_department'):
                dom.extend(['|', ('department_id', '=', False), ('department_id', 'not in', excl_dept_ids)])
            else:
                dom.append(('department_id', 'not in', excl_dept_ids))

        # Requester
        req_uid = params.get('requester_user_id')
        if req_uid:
            try:
                dom.append(('requester_user_id', '=', int(req_uid)))
            except (TypeError, ValueError):
                pass

        # Overdue flag
        if params.get('overdue_only'):
            dom.append(('is_overdue', '=', True))

        # BASE-style role perspective filter (receiving / sending / following)
        role_scope = (params.get('role') or '').strip()
        if role_scope == 'sending':
            dom.append(('requester_user_id', '=', uid))
        elif role_scope == 'following':
            dom.extend([('approval_state', '!=', 'draft'), ('follower_user_ids', 'in', [uid])])
        elif role_scope == 'receiving':
            dom.append(('requester_user_id', '!=', uid))
            dom.extend(list(Domain.OR([
                [('current_approver_ids', 'in', [uid])],
                [('all_approver_ids', 'in', [uid])],
                [('executor_user_ids', 'in', [uid])],
                [('assigned_executor_id', '=', uid)],
            ])))

        # 3 separate TZ-aware date filters (submitted/legacy, due deadline, completed)
        tz_name = self._tp_tz_name()
        sub_from = (params.get('submitted_from') or '').strip()
        sub_to = (params.get('submitted_to') or '').strip()
        gen_from = (params.get('date_from') or '').strip()
        gen_to = (params.get('date_to') or '').strip()
        if sub_from or sub_to:
            fb = 'create_date' if mode == 'submitted_scope' else None
            self._tp_append_dt_range(dom, 'submitted_at', sub_from, sub_to, tz_name, fallback_field=fb)
        elif gen_from or gen_to:
            self._tp_append_dt_range(dom, 'submitted_at', gen_from, gen_to, tz_name, fallback_field='create_date')

        due_from = (params.get('due_from') or '').strip()
        due_to = (params.get('due_to') or '').strip()
        if due_from or due_to:
            u_from, u_to = local_date_range_to_utc_bounds(due_from, due_to, tz_name=tz_name)
            app_due = [('approval_state', '=', 'pending')]
            exec_due = [('approval_state', '=', 'approved'), ('execution_state', 'in', ('pending', 'in_progress'))]
            if u_from:
                s_from = fields.Datetime.to_string(u_from)
                app_due.append(('due_at', '>=', s_from))
                exec_due.append(('execution_due_at', '>=', s_from))
            if u_to:
                s_to = fields.Datetime.to_string(u_to)
                app_due.append(('due_at', '<', s_to))
                exec_due.append(('execution_due_at', '<', s_to))
            dom.extend(list(Domain(app_due) | Domain(exec_due)))

        comp_from = (params.get('completed_from') or '').strip()
        comp_to = (params.get('completed_to') or '').strip()
        if comp_from or comp_to:
            self._tp_append_dt_range(dom, 'completed_at', comp_from, comp_to, tz_name)

        # Search text (code, title, requester name/code — Vietnamese tone-insensitive via folded match)
        search_text = (params.get('search') or '').strip()
        if search_text:
            needle = fold_text(search_text)
            candidates = self.search_fetch(dom, ['code', 'title', 'requester_name_snap', 'requester_code_snap'])
            matched_ids = [
                r.id for r in candidates
                if any(needle in fold_text(v) for v in (r.code, r.title, r.requester_name_snap, r.requester_code_snap))
            ]
            dom.append(('id', 'in', matched_ids))

        return dom

    def _tp_route_stage(self):
        """manager | admin | configured | '' — which level currently holds a pending request."""
        self.ensure_one()
        if self.approval_state != 'pending' or not self.current_step_id:
            return ''
        rule = self.current_step_id.approver_rule
        if rule == 'department_manager':
            return 'manager'
        if rule in ADMIN_LEVEL_RULES:
            return 'admin'
        return 'configured'

    def _tp_status_label(self):
        """Status wording of REQ-ROUTE-001 (Chờ trưởng phòng duyệt / Chờ admin được chọn duyệt ...)."""
        self.ensure_one()
        if self.approval_state == 'pending':
            step = self.current_step_id
            if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
                return route_status_label('direct_manager_and_system_admins', step.name if step else '')
            return route_status_label(step.approver_rule if step else '', step.name if step else '')
        return APPROVAL_DISPLAY.get(self.approval_state, STATE_LABELS.get(self.approval_state, self.approval_state))

    def _tp_can_view_money(self):
        """Only requester, participants, or live admins may see expense figures in list/export."""
        self.ensure_one()
        uid = self.env.uid
        return bool(
            self.requester_user_id.id == uid
            or uid in self.all_approver_ids.ids
            or uid in self.executor_user_ids.ids
            or self.assigned_executor_id.id == uid
            or is_live_admin_user(self.env.user, company=self.company_id),
        )

    def _tp_summary_preview(self):
        self.ensure_one()
        parts = []
        vals = self._tp_load_json_dict(self.custom_values_json)
        if vals:
            schema = []
            if self.schema_snapshot_json:
                try:
                    loaded = json.loads(self.schema_snapshot_json)
                    if isinstance(loaded, list):
                        schema = loaded
                except json.JSONDecodeError:
                    schema = []
            if not schema:
                schema = self.type_id._tp_effective_schema()
            for item in self._tp_format_custom_fields_view(schema, vals, company=self.company_id):
                if item.get('display') and item['display'] != '—' and not item.get('hidden_now'):
                    parts.append(f"{item['label']}: {item['display']}")
                    if len(parts) >= 2:
                        break
        if not parts and self.description:
            parts.append((self.description or '').strip().replace('\n', ' '))
        preview = ' · '.join(parts)
        return preview[:140] + '…' if len(preview) > 140 else preview

    def _tp_active_cycle_version(self):
        """Return active workflow cycle version (distinct from optimistic lock ``self.version``)."""
        self.ensure_one()
        if self.current_step_id:
            return self.current_step_id.request_version
        non_skipped = self.step_ids.filtered(lambda s: s.state != 'skipped')
        if non_skipped:
            return max(non_skipped.mapped('request_version'))
        if self.step_ids:
            return max(self.step_ids.mapped('request_version'))
        return self.version if self.approval_state != 'draft' else 1

    def _tp_avatar_for_record(self, user_rec=None, emp_rec=None, uid_val=0, info_map=None):
        """Return server-versioned avatar URL for a user or employee record."""
        if info_map and uid_val and uid_val in info_map and info_map[uid_val].get('avatar_url'):
            return info_map[uid_val]['avatar_url']
        if emp_rec and hasattr(emp_rec, '_tp_avatar_url'):
            return emp_rec.sudo()._tp_avatar_url()
        if user_rec and hasattr(user_rec, '_tp_avatar_url'):
            return user_rec.sudo()._tp_avatar_url()
        if emp_rec:
            return f'/web/image/hr.employee/{emp_rec.id}/avatar_128'
        uid_int = int(uid_val or (user_rec.id if user_rec else 0) or 0)
        return f'/web/image/res.users/{uid_int}/avatar_128' if uid_int else ''

    def _tp_prefetch_user_info(self):
        """Batch-load display names, active status, and avatar URLs for list rows."""
        if not self:
            return {}
        steps = self.mapped('step_ids')
        decs = steps.mapped('decision_ids')
        user_ids = set()
        user_ids.update(self.mapped('requester_user_id').ids)
        user_ids.update(self.mapped('current_approver_ids').ids)
        user_ids.update(self.mapped('executor_user_ids').ids)
        user_ids.update(self.mapped('assigned_executor_id').ids)
        user_ids.update(steps.mapped('decided_by_id').ids)
        user_ids.update(steps.mapped('eligible_user_ids').ids)
        user_ids.update(decs.mapped('user_id').ids)
        user_ids.update(decs.mapped('acting_for_user_id').ids)
        user_ids.discard(False)
        if not user_ids:
            return {}
        users = self.env['res.users'].sudo().with_context(active_test=False).browse(sorted(user_ids))
        out = {}
        for u in users:
            out[u.id] = {
                'name': u.name or '',
                'active': bool(u.active),
                'share': bool(u.share),
                'avatar_url': self._tp_avatar_for_record(user_rec=u, uid_val=u.id),
            }
        return out

    def _tp_row_approver_chain(self, user_info_map=None):
        self.ensure_one()
        cur_ver = self._tp_active_cycle_version()
        steps = self.step_ids.filtered(lambda s: s.request_version == cur_ver and s.state != 'skipped')
        if not steps:
            steps = self.step_ids.filtered(lambda s: s.state != 'skipped')
        info_map = user_info_map if user_info_map is not None else {}
        chain = []
        seen = set()

        def _uname(user):
            entry = info_map.get(user.id)
            return entry['name'] if entry else user.sudo().name

        for step in steps.sorted(lambda s: (s.sequence, s.id)):
            if step.decision_ids:
                for dec in step.decision_ids.sorted('id'):
                    if dec.decision == 'skipped':
                        continue
                    key = (step.id, dec.user_id.id)
                    if not dec.user_id.id or key in seen:
                        continue
                    seen.add(key)
                    chain.append({
                        'user_id': dec.user_id.id,
                        'name': _uname(dec.user_id),
                        'avatar_url': self._tp_avatar_for_record(user_rec=dec.user_id, uid_val=dec.user_id.id, info_map=info_map),
                        'status': dec.decision if dec.decision in ('approved', 'rejected', 'returned', 'pending') else step.state,
                    })
            elif step.decided_by_id:
                key = (step.id, step.decided_by_id.id)
                if key not in seen:
                    seen.add(key)
                    chain.append({
                        'user_id': step.decided_by_id.id,
                        'name': _uname(step.decided_by_id),
                        'avatar_url': self._tp_avatar_for_record(user_rec=step.decided_by_id, uid_val=step.decided_by_id.id, info_map=info_map),
                        'status': step.state,
                    })
            else:
                for u in step.eligible_user_ids.sudo()[:4]:
                    key = (step.id, u.id)
                    if not u.id or key in seen:
                        continue
                    seen.add(key)
                    chain.append({
                        'user_id': u.id,
                        'name': _uname(u),
                        'avatar_url': self._tp_avatar_for_record(user_rec=u, uid_val=u.id, info_map=info_map),
                        'status': step.state,
                    })
        return chain[:6]

    def _tp_processor_summary(self, user_info_map=None):
        """Compact, current-phase assignee metadata for list table & approver popover."""
        self.ensure_one()
        info_map = user_info_map if user_info_map is not None else self._tp_prefetch_user_info()

        def _user_entry(uid_val, fallback_rec=None):
            if uid_val and uid_val in info_map:
                return info_map[uid_val]
            if fallback_rec:
                return {'name': fallback_rec.sudo().name or '', 'active': bool(fallback_rec.sudo().active)}
            return {'name': '', 'active': False}

        def _make_person(uid_val, role, status, status_label, decided_at='', acting_for='', fallback_rec=None):
            u_info = _user_entry(uid_val, fallback_rec)
            is_active = bool(u_info['active'])
            eff_label = 'Tài khoản đã khóa' if (status == 'pending' and not is_active) else status_label
            return {
                'user_id': uid_val,
                'name': u_info['name'],
                'avatar_url': self._tp_avatar_for_record(user_rec=fallback_rec, uid_val=uid_val, info_map=info_map),
                'role': role,
                'status': status,
                'status_label': eff_label,
                'decided_at': decided_at,
                'acting_for': acting_for,
                'is_active': is_active,
            }

        dec_status_labels = {
            'pending': 'Chờ duyệt',
            'approved': 'Đã chấp thuận',
            'returned': 'Đã trả lại',
            'rejected': 'Đã từ chối',
        }

        if self.approval_state == 'pending':
            cur_ver = self._tp_active_cycle_version()
            step = self.current_step_id
            if not step:
                step = self.step_ids.filtered(
                    lambda s: s.request_version == cur_ver and s.state == 'pending',
                ).sorted(lambda s: (s.sequence, s.id))[:1]

            if self.handler_kind == 'attendance_correction':
                step_label = 'Chờ admin duyệt'
            elif self.current_step_name:
                step_label = self.current_step_name
            elif step and step.name:
                step_label = step.name
            else:
                step_label = self._tp_status_label() or 'Đang chờ duyệt'

            policy = (step.approval_policy if step else 'any_one') or 'any_one'
            role_label = (step.name if step and step.name else '') or step_label
            seen_uids = set()
            raw_people = []

            decs = (
                step.decision_ids.filtered(
                    lambda d: d.decision != 'skipped' and (not d.request_version or d.request_version == cur_ver),
                ).sorted('id')
                if step else self.env['tp.request.step.decision']
            )
            for dec in decs:
                uid_val = dec.user_id.id
                if not uid_val or uid_val in seen_uids:
                    continue
                seen_uids.add(uid_val)
                af_id = dec.acting_for_user_id.id
                af_name = _user_entry(af_id, dec.acting_for_user_id)['name'] if af_id else ''
                st = dec.decision if dec.decision in dec_status_labels else 'pending'
                raw_people.append(_make_person(
                    uid_val, role_label, st, dec_status_labels.get(st, 'Chờ duyệt'),
                    decided_at=format_dt_local(dec.decided_at) if dec.decided_at else '',
                    acting_for=af_name, fallback_rec=dec.user_id,
                ))

            fallback_users = list(self.current_approver_ids)
            if not raw_people and step and not step.decision_ids:
                fallback_users.extend(list(step.eligible_user_ids))
            for u in fallback_users:
                uid_val = u.id
                if not uid_val or uid_val in seen_uids:
                    continue
                seen_uids.add(uid_val)
                raw_people.append(_make_person(uid_val, role_label, 'pending', 'Chờ duyệt', fallback_rec=u))

            order_rank = {'pending': 0, 'approved': 1, 'returned': 2, 'rejected': 3}
            people = sorted(raw_people, key=lambda p: order_rank.get(p['status'], 9))
            total_count = len(people)
            pending_count = sum(1 for p in people if p['status'] == 'pending')
            approved_count = sum(1 for p in people if p['status'] == 'approved')
            active_pending = sum(1 for p in people if p['status'] == 'pending' and p['is_active'])
            missing_assignee = (pending_count == 0 or active_pending == 0)

            progress_text = ''
            if missing_assignee:
                progress_text = 'Chưa có người duyệt hợp lệ'
            elif policy == 'all_required':
                progress_text = f'Đã duyệt {approved_count}/{total_count}'
            elif pending_count > 1:
                progress_text = f'Chờ 1 trong {pending_count} người'

            return {
                'kind': 'approval',
                'step_label': step_label,
                'policy': policy,
                'total_count': total_count,
                'pending_count': pending_count,
                'approved_count': approved_count,
                'progress_text': progress_text,
                'missing_assignee': missing_assignee,
                'people': people,
            }

        if self.approval_state == 'approved':
            if self.execution_state in ('pending', 'in_progress'):
                seen_uids = set()
                people = []
                in_prog = self.execution_state == 'in_progress'
                if self.assigned_executor_id:
                    uid_val = self.assigned_executor_id.id
                    u_info = _user_entry(uid_val, self.assigned_executor_id)
                    seen_uids.add(uid_val)
                    people.append({
                        'user_id': uid_val,
                        'name': u_info['name'],
                        'avatar_url': self._tp_avatar_for_record(user_rec=self.assigned_executor_id, uid_val=uid_val, info_map=info_map),
                        'role': 'Phụ trách thực hiện',
                        'status': 'in_progress' if in_prog else 'pending',
                        'status_label': 'Đang thực hiện' if in_prog else 'Chờ thực hiện',
                        'decided_at': '',
                        'acting_for': '',
                        'is_active': bool(u_info['active']),
                    })
                for u in self.executor_user_ids.sorted('id'):
                    uid_val = u.id
                    if not uid_val or uid_val in seen_uids:
                        continue
                    seen_uids.add(uid_val)
                    u_info = _user_entry(uid_val, u)
                    people.append({
                        'user_id': uid_val,
                        'name': u_info['name'],
                        'avatar_url': self._tp_avatar_for_record(user_rec=u, uid_val=uid_val, info_map=info_map),
                        'role': 'Nhóm thực hiện',
                        'status': 'pending',
                        'status_label': 'Chờ thực hiện',
                        'decided_at': '',
                        'acting_for': '',
                        'is_active': bool(u_info['active']),
                    })
                total_count = len(people)
                missing_assignee = total_count == 0
                step_label = (
                    'Chờ phân công thực hiện' if missing_assignee
                    else ('Đang thực hiện' if in_prog else 'Chờ thực hiện')
                )
                progress_text = (
                    'Chưa có người thực hiện' if missing_assignee
                    else (f'Chờ 1 trong {total_count} người' if (total_count > 1 and not self.assigned_executor_id) else '')
                )
                return {
                    'kind': 'execution',
                    'step_label': step_label,
                    'policy': 'any_one',
                    'total_count': total_count,
                    'pending_count': total_count,
                    'approved_count': 0,
                    'progress_text': progress_text,
                    'missing_assignee': missing_assignee,
                    'people': people,
                }
            if self.execution_state == 'done':
                return {
                    'kind': 'done',
                    'step_label': 'Hoàn tất thực hiện',
                    'policy': 'any_one',
                    'total_count': 0,
                    'pending_count': 0,
                    'approved_count': 0,
                    'progress_text': '',
                    'missing_assignee': False,
                    'people': [],
                }
            if self.execution_state == 'cancelled':
                return {
                    'kind': 'closed',
                    'step_label': 'Không thể thực hiện',
                    'policy': 'any_one',
                    'total_count': 0,
                    'pending_count': 0,
                    'approved_count': 0,
                    'progress_text': '',
                    'missing_assignee': False,
                    'people': [],
                }
            return {
                'kind': 'done',
                'step_label': 'Đã phê duyệt xong',
                'policy': 'any_one',
                'total_count': 0,
                'pending_count': 0,
                'approved_count': 0,
                'progress_text': '',
                'missing_assignee': False,
                'people': [],
            }

        if self.approval_state == 'returned':
            req_uid = self.requester_user_id.id
            req_name = self.requester_name_snap or _user_entry(req_uid, self.requester_user_id)['name']
            people = [{
                'user_id': req_uid,
                'name': req_name,
                'avatar_url': self._tp_avatar_for_record(user_rec=self.requester_user_id, uid_val=req_uid, info_map=info_map),
                'role': 'Người gửi đề nghị',
                'status': 'returned',
                'status_label': 'Cần chỉnh sửa & gửi lại',
                'decided_at': '',
                'acting_for': '',
                'is_active': True,
            }] if req_uid else []
            return {
                'kind': 'returned',
                'step_label': 'Chờ người gửi bổ sung',
                'policy': 'any_one',
                'total_count': len(people),
                'pending_count': len(people),
                'approved_count': 0,
                'progress_text': '',
                'missing_assignee': not bool(people),
                'people': people,
            }

        closed_labels = {
            'draft': 'Bản nháp · chưa gửi',
            'rejected': 'Đã từ chối',
            'withdrawn': 'Đã rút / hủy',
        }
        return {
            'kind': 'draft' if self.approval_state == 'draft' else 'closed',
            'step_label': closed_labels.get(self.approval_state, 'Đã kết thúc'),
            'policy': 'any_one',
            'total_count': 0,
            'pending_count': 0,
            'approved_count': 0,
            'progress_text': '',
            'missing_assignee': False,
            'people': [],
        }

    def _tp_prefetch_serialize_rows(self, bookmarked_ids=None):
        """Serialize a recordset of requests with batched user/step prefetch (no N+1 user reads)."""
        if not self:
            return []
        user_info_map = self._tp_prefetch_user_info()
        return [r._tp_serialize_row(bookmarked_ids=bookmarked_ids, user_info_map=user_info_map) for r in self]

    def _tp_serialize_row(self, bookmarked_ids=None, user_info_map=None):
        self.ensure_one()
        info_map = user_info_map if user_info_map is not None else self._tp_prefetch_user_info()
        now = fields.Datetime.now()
        due = self.execution_due_at if (self.approval_state == 'approved' and self.execution_state in ('pending', 'in_progress')) else self.due_at
        overdue = bool(
            (self.approval_state == 'pending' and self.due_at and self.due_at < now)
            or (self.approval_state == 'approved' and self.execution_state in ('pending', 'in_progress')
                and self.execution_due_at and self.execution_due_at < now),
        )
        cat = self.category or DEFAULT_CATEGORY_BY_HANDLER.get(self.handler_kind, 'admin')
        show_money = self.handler_kind in ('expense_advance', 'equipment_purchase') and self._tp_can_view_money()
        cur_policy = self.current_step_id.approval_policy if self.current_step_id else 'any_one'
        cur_approver_names = [
            (info_map[u.id]['name'] if u.id in info_map else u.sudo().name)
            for u in self.current_approver_ids
        ]
        req_name = self.requester_name_snap or (
            info_map[self.requester_user_id.id]['name']
            if self.requester_user_id.id in info_map
            else self.requester_user_id.sudo().name
        )
        return {
            'id': self.id,
            'code': self.code,
            'title': self.title,
            'type_id': self.type_id.id,
            'type_code': self.type_id.code,
            'type_name': self.type_id.name,
            'type_icon': self.type_id.icon,
            'type_color': self.type_id.color,
            'category': cat,
            'category_label': CATEGORY_LABELS.get(cat, cat),
            'handler_kind': self.handler_kind,
            'requester_user_id': self.requester_user_id.id,
            'requester_name': req_name,
            'requester_code': self.requester_code_snap or '',
            'department_id': self.department_id.id or False,
            'department_name': self.department_name_snap or (self.department_id.sudo().name if self.department_id else ''),
            'priority': self.priority,
            'priority_label': PRIORITY_LABELS.get(self.priority, self.priority),
            'approval_state': self.approval_state,
            'approval_state_label': STATE_LABELS.get(self.approval_state, self.approval_state),
            'execution_state': self.execution_state,
            'execution_state_label': EXEC_LABELS.get(self.execution_state, self.execution_state),
            'requires_execution': bool(self.type_id.requires_execution),
            'financial_settlement_state': self.financial_settlement_state or 'not_applicable',
            'financial_settlement_label': dict(FINANCIAL_SETTLEMENT_STATES).get(self.financial_settlement_state, ''),
            'requested_amount': (self.requested_amount or 0.0) if (show_money and self.handler_kind == 'expense_advance') else None,
            'currency_symbol': (self.currency_id.symbol or '₫') if show_money else '',
            'status_label': self._tp_status_label(),
            'route_stage': self._tp_route_stage(),
            'current_step_name': self.current_step_name or '',
            'current_approvers': cur_approver_names,
            'current_approval_policy': cur_policy,
            'approver_chain': self._tp_row_approver_chain(user_info_map=info_map),
            'processor_summary': self._tp_processor_summary(user_info_map=info_map),
            'summary_preview': self._tp_summary_preview(),
            'submitted_at': format_dt_local(self.submitted_at),
            'completed_at': format_dt_local(self.completed_at),
            'created_at': format_dt_local(self.create_date),
            'due_at': format_dt_local(due),
            'needed_date': format_date_vn(self.needed_date),
            'is_overdue': overdue,
            'is_bookmarked': self.id in (bookmarked_ids or set()),
            'version': self.version,
            'url': f'/app/de-nghi/ho-so/{self.id}',
            'att_url': f'/app/cham-cong/yeu-cau?don={self.id}' if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS else f'/app/de-nghi/ho-so/{self.id}',
            'time_summary': self._tp_attendance_time_summary(),
            'decided_summary': self._tp_decided_summary(),
            'decided_by_name': self._tp_decided_by_name(),
            'direct_manager_name': self.direct_manager_employee_id.sudo().name if self.direct_manager_employee_id else '',
            'leave_unit': self.leave_unit or 'full_day',
            'leave_days_count': self.leave_days_count or 0.0,
            'late_minutes': self.late_minutes or 0,
            'late_expected_time': self.late_expected_time or '',
            'early_minutes': self.early_minutes or 0,
            'early_expected_time': self.early_expected_time or '',
            'ot_planned_hours': self.ot_planned_hours or 0.0,
            'ot_planned_minutes': self.ot_planned_minutes or 0,
            'att_supplement_kind': self.att_supplement_kind or '',
            'trip_kind': self.trip_kind or 'business_trip',
            'swap_kind': self.swap_kind or 'shift_swap',
        }

    # ------------------------------------------------------------------ Public RPCs for OWL UI
    @api.model
    def tp_sidebar_counts(self):
        """Role-scoped live counts for sidebar badges and dashboard (single source of truth)."""
        uid = self.env.uid
        company = self.env.company
        is_system_admin = is_original_admin_user(self.env.user, company=company)
        to_approve_ids = self._tp_live_to_approve_ids(user=self.env.user, company=company)
        return {
            'to_approve': len(to_approve_ids),
            'to_execute': self.search_count(self._tp_mode_domain('to_execute')),
            'mine_pending': self.search_count([('company_id', '=', company.id), ('requester_user_id', '=', uid), ('approval_state', '=', 'pending')]),
            'mine_returned': self.search_count([('company_id', '=', company.id), ('requester_user_id', '=', uid), ('approval_state', '=', 'returned')]),
            'overdue': self.search_count([
                ('company_id', '=', company.id),
                ('is_overdue', '=', True),
                '|', ('requester_user_id', '=', uid),
                '|', ('id', 'in', to_approve_ids or [0]),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ]),
            'bookmarked': self.env['tp.request.bookmark'].search_count([('user_id', '=', uid)]),
            'is_manager': is_request_manager(self.env),
            'is_system_admin': is_system_admin,
            'intervene': len(self._tp_intervention_ids()) if is_system_admin else 0,
        }

    @api.model
    def _tp_resolve_dashboard_period(self, params, tz):
        """Resolve dashboard period preset or custom date bounds cleanly in company timezone."""
        today_local = fields.Datetime.now().replace(tzinfo=UTC).astimezone(tz).date()
        period_key = (params.get('period') or '').strip()
        raw_from = (params.get('date_from') or '').strip()
        raw_to = (params.get('date_to') or '').strip()
        if not period_key:
            period_key = 'custom' if (raw_from or raw_to) else '30d'
        if period_key not in ('7d', '30d', 'month', 'custom'):
            period_key = '30d'

        def _parse_date(val):
            try:
                return fields.Date.from_string(val) if val else None
            except (ValueError, TypeError) as exc:
                raise UserError(_('Ngày lọc không hợp lệ (định dạng YYYY-MM-DD).')) from exc

        if period_key == '7d':
            eff_from, eff_to = today_local - timedelta(days=6), today_local
            label = '7 ngày gần nhất'
        elif period_key == 'month':
            eff_from, eff_to = today_local.replace(day=1), today_local
            label = f"Tháng {today_local.strftime('%m/%Y')}"
        elif period_key == 'custom':
            d_from = _parse_date(raw_from)
            d_to = _parse_date(raw_to)
            if d_from and d_to and d_from > d_to:
                raise UserError(_('Ngày bắt đầu không được lớn hơn ngày kết thúc.'))
            if not d_from and not d_to:
                eff_from, eff_to = today_local - timedelta(days=29), today_local
            elif d_from and d_to:
                eff_from, eff_to = d_from, d_to
            elif d_from:
                eff_from = d_from
                eff_to = max(today_local, d_from)
            else:
                eff_to = d_to
                eff_from = d_to - timedelta(days=29)
            label = 'Tùy chọn'
        else:
            period_key = '30d'
            eff_from, eff_to = today_local - timedelta(days=29), today_local
            label = '30 ngày gần nhất'

        return {
            'period': period_key,
            'label': label,
            'date_from': eff_from.isoformat(),
            'date_to': eff_to.isoformat(),
            'eff_from': eff_from,
            'eff_to': eff_to,
            'span_days': (eff_to - eff_from).days + 1,
            'display_range': f"{eff_from.strftime('%d/%m/%Y')} – {eff_to.strftime('%d/%m/%Y')}",
            'is_default_period': period_key == '30d',
        }

    @api.model
    def _tp_group_timeline_sql(self, dom, date_field, granularity, tz_name):
        """Aggregate request counts per local day/week and approval_state in PostgreSQL, honoring all ACL/ir.rules."""
        self.flush_model(['submitted_at', 'create_date', 'completed_at', 'approval_state'])
        query = self._search(dom)
        dt_col = (
            SQL("COALESCE(%s, %s)", query.table['submitted_at'], query.table['create_date'])
            if date_field == 'submitted_at'
            else query.table['completed_at']
        )
        trunc_unit = 'week' if granularity == 'week' else 'day'
        bucket_expr = SQL("DATE_TRUNC(%s, timezone(%s, (%s AT TIME ZONE 'UTC')))::date", trunc_unit, tz_name, dt_col)
        state_expr = query.table['approval_state']
        sql_q = SQL(
            "SELECT %s AS b_day, %s AS st, COUNT(*) AS cnt FROM %s WHERE %s GROUP BY 1, 2",
            bucket_expr,
            state_expr,
            query.from_clause,
            query.where_clause or SQL("TRUE"),
        )
        self.env.cr.execute(sql_q)
        return self.env.cr.fetchall()

    @api.model
    def _tp_build_continuous_timeline(self, chart_dom, period_info, params, tz_name):
        """Build continuous zero-filled day/week timeline buckets matching exact SQL grouped counts."""
        eff_from = period_info['eff_from']
        eff_to = period_info['eff_to']
        span_days = period_info['span_days']
        req_gran = (params.get('granularity') or '').strip()
        metric_mode = 'processed' if params.get('timeline_mode') == 'processed' else 'submitted'

        if req_gran == 'week':
            granularity = 'week'
        elif req_gran == 'day' and span_days <= 62:
            granularity = 'day'
        else:
            granularity = 'day' if span_days <= 31 else 'week'
        auto_weekly = bool(req_gran == 'day' and granularity == 'week')

        if metric_mode == 'processed':
            tl_dom = self._tp_build_filter_domain('submitted_scope', {
                'category': params.get('category') or '',
                'type_id': params.get('type_id') or False,
                'approval_states': ['approved', 'rejected'],
                'completed_from': period_info['date_from'],
                'completed_to': period_info['date_to'],
            }) + [('completed_at', '!=', False)]
            date_field = 'completed_at'
        else:
            tl_dom = chart_dom
            date_field = 'submitted_at'

        grouped_rows = self._tp_group_timeline_sql(tl_dom, date_field, granularity, tz_name)
        counts_by_day = {}
        for b_day, st, cnt in grouped_rows:
            if not b_day:
                continue
            b_key = b_day.isoformat()
            slot = counts_by_day.setdefault(b_key, {
                'pending': 0, 'approved': 0, 'returned': 0, 'rejected': 0, 'withdrawn': 0, 'total': 0,
            })
            c_int = int(cnt or 0)
            if st in slot and st != 'total':
                slot[st] += c_int
                slot['total'] += c_int

        buckets = []
        if granularity == 'day':
            cur = eff_from
            while cur <= eff_to:
                b_key = cur.isoformat()
                slot = counts_by_day.get(b_key, {
                    'pending': 0, 'approved': 0, 'returned': 0, 'rejected': 0, 'withdrawn': 0, 'total': 0,
                })
                buckets.append({
                    'key': b_key,
                    'label': cur.strftime('%d/%m'),
                    'full_label': cur.strftime('%d/%m/%Y'),
                    'date_from': b_key,
                    'date_to': b_key,
                    **slot,
                })
                cur += timedelta(days=1)
        else:
            w_start = eff_from - timedelta(days=eff_from.weekday())
            while w_start <= eff_to:
                b_key = w_start.isoformat()
                w_end = w_start + timedelta(days=6)
                c_from = max(w_start, eff_from)
                c_to = min(w_end, eff_to)
                slot = counts_by_day.get(b_key, {
                    'pending': 0, 'approved': 0, 'returned': 0, 'rejected': 0, 'withdrawn': 0, 'total': 0,
                })
                lbl = c_from.strftime('%d/%m') if c_from == c_to else f"{c_from.strftime('%d/%m')}–{c_to.strftime('%d/%m')}"
                full_lbl = (
                    c_from.strftime('%d/%m/%Y')
                    if c_from == c_to
                    else f"Tuần {c_from.strftime('%d/%m')} – {c_to.strftime('%d/%m/%Y')}"
                )
                buckets.append({
                    'key': b_key,
                    'label': lbl,
                    'full_label': full_lbl,
                    'date_from': c_from.isoformat(),
                    'date_to': c_to.isoformat(),
                    **slot,
                })
                w_start += timedelta(days=7)

        return {
            'granularity': granularity,
            'auto_weekly': auto_weekly,
            'metric_mode': metric_mode,
            'total': sum(b['total'] for b in buckets),
            'buckets': buckets,
        }

    @staticmethod
    def _tp_format_distribution(items, total, kind, max_items=7):
        """Sort descending, compute percentage of full dataset, and fold long tails into 'Khác'."""
        palette = ['#2563EB', '#0D9488', '#6366F1', '#0284C7', '#7C3AED', '#0891B2', '#475569', '#0F766E']
        ordered = sorted(items, key=lambda x: (-x['count'], x['label']))
        id_key = {'type': 'type_id', 'category': 'key', 'department': 'department_id'}.get(kind, 'id')
        unit_label = {'type': 'loại', 'category': 'nhóm', 'department': 'phòng'}.get(kind, 'mục')

        # Fold only when > max_items + 1 (8+ items) so an 8th bar is never replaced by "Khác (1 mục)"
        if len(ordered) > max_items + 1:
            head = ordered[:max_items]
            tail = ordered[max_items:]
            other_cnt = sum(x['count'] for x in tail)
            excl_ids = [x[id_key] for x in head if x.get(id_key) not in (None, False, 'none')]
            incl_unassigned = any(x.get('unassigned') for x in tail)
            head.append({
                id_key: 'other',
                'key': 'other',
                'label': f'Khác ({len(tail)} {unit_label})',
                'count': other_cnt,
                'is_other': True,
                'exclude_ids': excl_ids,
                'include_unassigned': incl_unassigned,
                'color': '#94A3B8',
            })
            display_items = head
        else:
            display_items = ordered

        out = []
        used_colors = set()
        for idx, item in enumerate(display_items):
            entry = dict(item)
            cnt = int(entry.get('count') or 0)
            entry['percent'] = round(cnt * 100.0 / total, 1) if total else 0.0
            if not entry.get('is_other'):
                raw_id = entry.get(id_key)
                seed = sum(ord(ch) for ch in str(raw_id or idx)) if not isinstance(raw_id, int) else raw_id
                c_idx = seed % len(palette)
                while palette[c_idx] in used_colors and len(used_colors) < len(palette):
                    c_idx = (c_idx + 1) % len(palette)
                color = palette[c_idx]
                used_colors.add(color)
                entry['color'] = color
            out.append(entry)
        return out

    @api.model
    def tp_dashboard_data(self, params=None):
        """Overview KPI cards, period-scoped SQL/ORM charts, and top-priority action queue."""
        params = params or {}
        uid = self.env.uid
        tz_name = self._tp_tz_name()
        tz = ZoneInfo(tz_name)
        counts = self.tp_sidebar_counts()
        period_info = self._tp_resolve_dashboard_period(params, tz)

        filter_params = {
            'category': (params.get('category') or '').strip(),
            'type_id': params.get('type_id') or False,
            'submitted_from': period_info['date_from'],
            'submitted_to': period_info['date_to'],
        }
        chart_dom = self._tp_build_filter_domain('submitted_scope', filter_params)
        total = self.search_count(chart_dom)

        # Aggregated status breakdown via _read_group (non-draft submitted requests only)
        state_order = ['pending', 'returned', 'approved', 'rejected', 'withdrawn']
        state_colors = {
            'pending': '#2563EB',
            'returned': '#D97706',
            'approved': '#059669',
            'rejected': '#DC2626',
            'withdrawn': '#94A3B8',
        }
        state_rows = self._read_group(chart_dom, ['approval_state'], ['__count'])
        state_map = dict(state_rows)
        status_chart = []
        for st in state_order:
            cnt = state_map.get(st, 0)
            if cnt > 0:
                status_chart.append({
                    'key': st,
                    'label': STATE_LABELS[st],
                    'count': cnt,
                    'percent': round(cnt * 100.0 / total, 1) if total else 0.0,
                    'color': state_colors[st],
                })

        # Aggregated distributions via _read_group over full permitted period scope
        type_rows = self._read_group(chart_dom, ['type_id'], ['__count'])
        raw_types = [
            {
                'type_id': rtype.id,
                'code': rtype.code,
                'label': rtype.name,
                'category': rtype.category or DEFAULT_CATEGORY_BY_HANDLER.get(rtype.handler_kind, 'admin'),
                'count': cnt,
            }
            for rtype, cnt in type_rows if rtype and cnt > 0
        ]
        type_chart = self._tp_format_distribution(raw_types, total, 'type')

        cat_rows = self._read_group(chart_dom, ['category'], ['__count'])
        raw_cats = [
            {'key': cat, 'label': CATEGORY_LABELS.get(cat, cat), 'count': cnt}
            for cat, cnt in cat_rows if cat and cnt > 0
        ]
        category_chart = self._tp_format_distribution(raw_cats, total, 'category')

        dept_rows = self._read_group(chart_dom, ['department_id'], ['__count'])
        raw_depts = []
        real_dept_count = 0
        for d, cnt in dept_rows:
            if cnt <= 0:
                continue
            if d:
                real_dept_count += 1
                raw_depts.append({'department_id': d.id, 'label': d.name, 'count': cnt, 'unassigned': False})
            else:
                raw_depts.append({'department_id': 'none', 'label': 'Chưa gắn phòng ban', 'count': cnt, 'unassigned': True})
        dept_chart = self._tp_format_distribution(raw_depts, total, 'department') if real_dept_count >= 2 else []

        # Continuous zero-filled stacked timeline (SQL grouped on chart_dom or completed_at)
        timeline_chart = self._tp_build_continuous_timeline(chart_dom, period_info, params, tz_name)

        # Immediate action queue: strictly overdue/priority-sorted top 5 + full count
        queue_dom = self._tp_mode_domain('my_work')
        queue_total = self.search_count(queue_dom)
        prio_rank = {'urgent': 0, 'high': 1, 'normal': 2}
        over_recs = self.search(queue_dom + [('is_overdue', '=', True)], order='due_at asc, id desc', limit=15)
        normal_limit = max(15 - len(over_recs), 5)
        rest_recs = self.search(queue_dom + [('is_overdue', '=', False)], order='due_at asc, id desc', limit=normal_limit)
        combined = (over_recs | rest_recs).sorted(
            key=lambda r: (
                not r.is_overdue,
                prio_rank.get(r.priority or 'normal', 2),
                (r.execution_due_at if (r.approval_state == 'approved' and r.execution_state in ('pending', 'in_progress')) else r.due_at) or datetime.max,
                -r.id,
            ),
        )[:5]
        bm_ids = set(self.env['tp.request.bookmark'].search([
            ('user_id', '=', uid), ('request_id', 'in', combined.ids),
        ]).mapped('request_id').ids) if combined else set()

        queue_rows = []
        serialized_queue = combined._tp_prefetch_serialize_rows(bookmarked_ids=bm_ids)
        for rec, row in zip(combined, serialized_queue):
            if rec.approval_state == 'pending' and uid in rec.current_approver_ids.ids and rec.requester_user_id.id != uid:
                row['queue_role'] = 'approve'
                row['queue_role_label'] = 'Cần tôi duyệt'
            elif rec.approval_state == 'approved' and rec.execution_state in ('pending', 'in_progress'):
                row['queue_role'] = 'execute'
                row['queue_role_label'] = 'Cần thực hiện'
            else:
                row['queue_role'] = 'revise'
                row['queue_role_label'] = 'Cần bổ sung'
            queue_rows.append(row)

        types = self.env['tp.request.type'].search([('active', '=', True)], order='sequence, id')
        return {
            'counts': counts,
            'total_accessible': total,
            'period': {
                'key': period_info['period'],
                'label': period_info['label'],
                'date_from': period_info['date_from'],
                'date_to': period_info['date_to'],
                'display_range': period_info['display_range'],
                'is_default': period_info['is_default_period'] and not filter_params['category'] and not filter_params['type_id'],
            },
            'status_chart': status_chart,
            'type_chart': type_chart,
            'category_chart': category_chart,
            'dept_chart': dept_chart,
            'timeline_chart': timeline_chart,
            'queue': queue_rows,
            'queue_total': queue_total,
            'type_options': [{'id': t.id, 'name': t.name, 'code': t.code, 'category': t.category} for t in types],
            'category_options': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
            'approved_count': state_map.get('approved', 0),
            'completed_count': self.search_count(chart_dom + [('completed_at', '!=', False)]),
        }

    @api.model
    def tp_list_data(self, mode='mine', params=None):
        """Server-side filtered, paginated list with consistent total & scope-safe filter options."""
        params = params or {}
        uid = self.env.uid
        dom = self._tp_build_filter_domain(mode, params)
        total = self.search_count(dom)

        page_size = int(params.get('page_size') or 100)
        if page_size not in (10, 20, 50, 100):
            page_size = 100
        page = max(int(params.get('page') or 1), 1)
        max_page = max((total + page_size - 1) // page_size, 1)
        if page > max_page:
            page = max_page
        offset = (page - 1) * page_size

        allow_sort = {'submitted_at', 'due_at', 'completed_at', 'priority', 'code'}
        sort_by = params.get('sort_by') if params.get('sort_by') in allow_sort else ''
        sort_dir = 'asc' if params.get('sort_dir') == 'asc' else 'desc'
        if sort_by:
            order = f'{sort_by} {sort_dir}, id desc'
        else:
            order = 'due_at asc, submitted_at desc, id desc' if mode in ('to_approve', 'to_execute', 'my_overdue', 'my_work') else 'submitted_at desc, id desc'

        page_recs = self.search(dom, order=order, offset=offset, limit=page_size)
        bm_ids = set(self.env['tp.request.bookmark'].search([
            ('user_id', '=', uid), ('request_id', 'in', page_recs.ids),
        ]).mapped('request_id').ids) if page_recs else set()
        rows = page_recs._tp_prefetch_serialize_rows(bookmarked_ids=bm_ids)

        # Tab counters within mode's mandatory scope (ignoring current tab filter)
        base_dom = self._tp_mode_domain(mode)
        tab_counts = {'all': self.search_count(base_dom)}
        all_bm_ids = self.env['tp.request.bookmark'].search([('user_id', '=', uid)]).mapped('request_id').ids
        tab_counts['bookmarked'] = self.search_count(base_dom + [('id', 'in', all_bm_ids)]) if all_bm_ids else 0
        if mode == 'mine':
            for st in ('draft', 'pending', 'returned', 'approved', 'rejected', 'withdrawn'):
                tab_counts[st] = self.search_count(base_dom + [('approval_state', '=', st)])
        elif mode == 'to_approve':
            tab_counts['overdue'] = self.search_count(base_dom + [('is_overdue', '=', True)])
        elif mode == 'to_execute':
            tab_counts['exec_pending'] = self.search_count(base_dom + [('execution_state', '=', 'pending')])
            tab_counts['exec_in_progress'] = self.search_count(base_dom + [('execution_state', '=', 'in_progress')])
            tab_counts['overdue'] = self.search_count(base_dom + [('is_overdue', '=', True)])
        else:
            for st in ('pending', 'returned', 'approved', 'rejected'):
                tab_counts[st] = self.search_count(base_dom + [('approval_state', '=', st)])
            if mode == 'submitted_scope':
                tab_counts['withdrawn'] = self.search_count(base_dom + [('approval_state', '=', 'withdrawn')])
            tab_counts['overdue'] = self.search_count(base_dom + [('is_overdue', '=', True)])
            if mode in ('monitor', 'intervene', 'handled', 'watching'):
                tab_counts['wait_manager'] = self.search_count(base_dom + [
                    ('approval_state', '=', 'pending'), ('current_step_id.approver_rule', '=', 'department_manager')])
                tab_counts['wait_admin'] = self.search_count(base_dom + [
                    ('approval_state', '=', 'pending'), ('current_step_id.approver_rule', 'in', list(ADMIN_LEVEL_RULES))])

        # Scope-safe filter options derived ONLY from accessible rows in this mode (no sudo data leak!)
        scope_recs = self.search_fetch(base_dom, ['type_id', 'department_id', 'requester_user_id', 'current_approver_ids'])
        type_ids = sorted(set(scope_recs.mapped('type_id').ids))
        dept_ids = sorted(set(scope_recs.mapped('department_id').ids))
        req_uids = sorted(set(scope_recs.mapped('requester_user_id').ids))
        appr_uids = sorted(set(scope_recs.mapped('current_approver_ids').ids))

        all_types = self.env['tp.request.type'].search([], order='sequence, id')
        type_opts = [{'id': t.id, 'name': t.name, 'category': t.category} for t in all_types if (t.active or t.id in type_ids)]
        dept_opts = [{'id': d.id, 'name': d.name} for d in self.env['hr.department'].sudo().browse(dept_ids).sorted('name')]
        req_opts = [{'id': u.id, 'name': u.name} for u in self.env['res.users'].sudo().browse(req_uids).sorted('name')]
        appr_opts = [{'id': u.id, 'name': u.name} for u in self.env['res.users'].sudo().browse(appr_uids).sorted('name')]
        is_system_admin = is_original_admin_user(self.env.user, company=self.env.company)
        if mode in ('monitor', 'intervene') and rows:
            by_id = {r['id']: r for r in rows}
            for rec in self.browse(list(by_id)):
                reasons = rec._tp_intervention_reasons()
                by_id[rec.id]['intervention_reasons'] = reasons

        return {
            'mode': mode,
            'rows': rows,
            'total': total,
            'page': page,
            'page_size': page_size,
            'max_page': max_page,
            'tab_counts': tab_counts,
            'options': {
                'categories': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
                'types': type_opts,
                'departments': dept_opts,
                'requesters': req_opts,
                'approvers': appr_opts,
                'route_stages': [
                    {'key': 'manager', 'label': 'Chờ trưởng phòng duyệt'},
                    {'key': 'admin', 'label': 'Chờ admin duyệt'},
                ],
                'priorities': [{'key': k, 'label': v} for k, v in PRIORITIES],
                'approval_states': [{'key': k, 'label': v} for k, v in APPROVAL_STATES],
                'execution_states': [{'key': k, 'label': v} for k, v in EXECUTION_STATES],
            },
            'is_manager': is_request_manager(self.env),
            'is_system_admin': is_system_admin,
        }

    @api.model
    def tp_toggle_favorite_type(self, type_id):
        return self.env['tp.request.type.favorite'].tp_toggle_favorite(type_id)

    @api.model
    def tp_toggle_bookmark(self, request_id):
        return self.env['tp.request.bookmark'].tp_toggle_bookmark(request_id)

    @api.model
    def tp_create_bootstrap(self):
        """Bootstrap data for the 'Tạo đề nghị' flow (categories, favorites, types, custom schemas, relations)."""
        user = self.env.user
        company = self.env.company
        emp = self._tp_own_employee(user, company)

        fav_type_ids = set(self.env['tp.request.type.favorite'].search([
            ('user_id', '=', user.id),
        ]).mapped('type_id').ids)

        types = self.env['tp.request.type'].search([('active', '=', True)], order='sequence, id')
        type_cards = []
        for t in types:
            if not t._tp_user_can_submit(user, employee=emp):
                continue
            readiness = t._tp_readiness_info(company=company)
            if not readiness.get('ready'):
                continue
            preview = t._tp_resolve_route_preview(requester_user=user, company=company, employee=emp)
            def_f, rule_f = t._tp_resolve_rule_followers(user, employee=emp, company=company)
            auto_f = def_f | rule_f
            cat = t.category or DEFAULT_CATEGORY_BY_HANDLER.get(t.handler_kind, 'admin')
            type_cards.append({
                'id': t.id,
                'code': t.code,
                'name': t.name,
                'category': cat,
                'category_label': CATEGORY_LABELS.get(cat, cat),
                'description': t.description or '',
                'guidance': t.guidance or '',
                'icon': t.icon or 'assignment',
                'color': t.color or '#2563EB',
                'handler_kind': t.handler_kind,
                'require_reason': t.require_reason,
                'require_attachment': t.require_attachment,
                'allow_attachment': t.allow_attachment,
                'max_attachments': t.max_attachments,
                'require_needed_date': t.require_needed_date,
                'show_project_field': t.show_project_field,
                'default_priority': t.default_priority,
                'requires_execution': t.requires_execution,
                'allow_forward': bool(t.allow_forward and t.handler_kind != 'attendance_correction'),
                'follower_edit_policy': t.follower_edit_policy,
                'default_followers': [{'id': u.id, 'name': u.name, 'source': 'rule' if u in rule_f else 'default'} for u in auto_f.sudo()],
                'published_version': t.published_version or t.config_version or 1,
                'schema': preview.get('schema') or t._tp_effective_schema(),
                'is_favorite': t.id in fav_type_ids,
                'can_submit_now': preview.get('can_submit_now', preview['can_submit']),
                'missing_reasons': [] if preview.get('can_submit_now') else preview['missing_reasons'],
            })

        # Accessible projects ONLY (respecting tp_project / kd record rules, NO sudo!)
        projects = self.env['project.project'].search([('tp_managed', '=', True)], order='name', limit=200)
        project_opts = [{'id': p.id, 'name': f'{p.tp_code} · {p.name}' if p.tp_code else p.name} for p in projects]

        # Active internal colleagues in same company for followers & safe colleague relation pickers
        company_emps = self.env['hr.employee'].sudo().search([
            ('company_id', '=', company.id),
            ('active', '=', True),
            ('user_id', '!=', False),
            ('user_id.active', '=', True),
            ('user_id.share', '=', False),
        ], order='name')
        follower_opts = []
        colleague_opts = []
        seen_uids = set()
        for ce in company_emps:
            if ce.user_id.id not in seen_uids:
                seen_uids.add(ce.user_id.id)
                row = {
                    'id': ce.user_id.id,
                    'name': ce.name,
                    'department': ce.department_id.name if ce.department_id else '',
                }
                colleague_opts.append(row)
                if ce.user_id.id != user.id:
                    follower_opts.append(row)

        handover_emps = [
            {
                'id': ce.id,
                'name': ce.name,
                'code': ce.tp_employee_code or '',
                'department': ce.department_id.name if ce.department_id else '',
            }
            for ce in company_emps
            if not emp or ce.id != emp.id
        ]

        depts = self.env['hr.department'].sudo().search([('company_id', '=', company.id), ('active', '=', True)], order='name')
        dept_opts = [{'id': d.id, 'name': d.name} for d in depts]
        sched = resolve_company_working_schedule(self.env, company=company, department=emp.department_id if emp else None)

        return {
            'requester': {
                'user_id': user.id,
                'name': emp.name if emp else user.name,
                'employee_id': emp.id if emp else False,
                'employee_code': emp.tp_employee_code if emp else '',
                'department_name': emp.department_id.name if emp and emp.department_id else 'Chưa gắn phòng ban',
                'avatar_url': self._tp_avatar_for_record(user_rec=user, emp_rec=emp, uid_val=user.id),
                'has_employee': bool(emp),
                'missing_hr_guidance': (
                    'Tài khoản chưa liên kết hồ sơ nhân sự hoặc phòng ban. '
                    'Vui lòng liên hệ HR/Admin nếu cần thiết lập Trưởng phòng duyệt.'
                ) if not (emp and emp.department_id) else '',
            },
            'categories': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
            'types': type_cards,
            'my_equipment': self.tp_my_equipment_options(),
            'equipment_categories': self.tp_equipment_categories(),
            'projects': project_opts,
            'departments': dept_opts,
            'colleagues': colleague_opts,
            'handover_employees': handover_emps,
            'followers': follower_opts,
            'schedule_source': sched.get('source', ''),
            'tz_name': sched.get('tz_name', DEFAULT_TZ),
            'priorities': [{'key': k, 'label': v} for k, v in PRIORITIES],
            'it_categories': [{'key': k, 'label': v} for k, v in IT_CATEGORIES],
            'it_impacts': [{'key': k, 'label': v} for k, v in IT_IMPACTS],
            'leave_kinds': [{'key': k, 'label': v} for k, v in LEAVE_KINDS],
            'leave_units': [{'key': k, 'label': v} for k, v in LEAVE_UNITS],
            'att_supplement_kinds': [{'key': k, 'label': v} for k, v in ATT_SUPPLEMENT_KINDS],
            'trip_kinds': [{'key': k, 'label': v} for k, v in TRIP_KINDS],
            'swap_kinds': [{'key': k, 'label': v} for k, v in SWAP_KINDS],
            'expense_kinds': [{'key': k, 'label': v} for k, v in EXPENSE_KINDS],
        }

    @api.model
    def tp_preview_route(self, type_id, project_id=False, route_choice=None):
        rtype = self.env['tp.request.type'].browse(int(type_id or 0)).exists()
        if not rtype:
            raise UserError(_('Loại đề nghị không tồn tại.'))
        proj = False
        if project_id:
            proj = self.env['project.project'].browse(int(project_id)).exists()
            if proj:
                proj.check_access('read')
        return rtype._tp_resolve_route_preview(
            requester_user=self.env.user,
            company=self.env.company,
            employee=self._tp_own_employee(self.env.user, self.env.company),
            project=proj,
            route_choice=route_choice,
        )

    @api.model
    def tp_save_request(self, payload, submit=False):
        """Create or update a draft/returned request from OWL UI, returning structured field errors if any."""
        payload = payload or {}
        req_id = payload.get('id')
        submit_key = str(payload.get('client_submit_key') or '').strip()[:64]
        rtype = self.env['tp.request.type'].browse(int(payload.get('type_id') or 0)).exists()
        if req_id:
            rec = self.browse(int(req_id)).exists()
            if not rec:
                raise UserError(_('Không tìm thấy hồ sơ đề nghị.'))
            rec.check_access('write')
            rtype = rec.type_id
        else:
            rec = self.browse()
            if submit_key:
                # Serialize concurrent double-click / network retry with same idempotency token
                self.env.cr.execute(
                    'SELECT pg_advisory_xact_lock(hashtext(%s))',
                    [f'tp_req_submit_{self.env.uid}_{submit_key}'],
                )
                existing = self.search([
                    ('requester_user_id', '=', self.env.uid),
                    ('client_submit_key', '=', submit_key),
                ], limit=1)
                if existing:
                    return {
                        'ok': True,
                        'id': existing.id,
                        'code': existing.code,
                        'approval_state': existing.approval_state,
                        'idempotent_hit': True,
                    }
            if not rtype or not rtype.active:
                return {'ok': False, 'field_errors': [
                    {'id': 'req_type', 'label': 'Loại đề nghị', 'location': 'Chọn loại đề nghị',
                     'message': 'Vui lòng chọn loại đề nghị hợp lệ.'},
                ]}
            if rtype.handler_kind == 'password_reset':
                raise AccessError(_(
                    'Loại đề nghị "Yêu cầu cấp lại mật khẩu" chỉ được tạo tự động từ trang Quên mật khẩu (/quen-mat-khau).',
                ))

        # Parse attendance clocks cleanly
        att_in = _parse_clock_to_float(payload.get('att_requested_in'))
        att_out = _parse_clock_to_float(payload.get('att_requested_out'))

        # Pre-validate required fields for nice inline UX (always re-checked on submit too)
        field_errors = []
        title = (payload.get('title') or '').strip()
        description = (payload.get('description') or '').strip()
        if not title and rtype and rtype.handler_kind == 'leave_request':
            lf_s = (payload.get('leave_date_from') or '').strip()
            lt_s = (payload.get('leave_date_to') or '').strip() or lf_s
            lk_lbl = dict(LEAVE_KINDS).get(payload.get('leave_kind') or 'annual', 'Nghỉ phép')
            if lf_s:
                d1 = format_date_vn(fields.Date.from_string(lf_s))
                d2 = format_date_vn(fields.Date.from_string(lt_s))
                title = f'{lk_lbl} ({d1})' if d1 == d2 else f'{lk_lbl} ({d1}–{d2})'
        elif not title and rtype and rtype.handler_kind == 'late_arrival':
            ld_s = (payload.get('late_date') or '').strip()
            exp_s = (payload.get('late_expected_time') or '').strip()
            if ld_s:
                d_lbl = format_date_vn(fields.Date.from_string(ld_s))
                title = f'Xin đi muộn ngày {d_lbl}' + (f' (dự kiến {exp_s})' if exp_s else '')
        elif not title and rtype and rtype.handler_kind == 'early_leave':
            ed_s = (payload.get('early_date') or '').strip()
            exp_s = (payload.get('early_expected_time') or '').strip()
            if ed_s:
                d_lbl = format_date_vn(fields.Date.from_string(ed_s))
                title = f'Xin về sớm ngày {d_lbl}' + (f' (dự kiến {exp_s})' if exp_s else '')
        elif not title and rtype and rtype.handler_kind == 'attendance_supplement':
            wd_s = (payload.get('att_work_date') or '').strip()
            sk_lbl = dict(ATT_SUPPLEMENT_KINDS).get(payload.get('att_supplement_kind') or 'missing_out', 'Bổ sung chấm công')
            if wd_s:
                title = f'Bổ sung chấm công ({sk_lbl}) ngày {format_date_vn(fields.Date.from_string(wd_s))}'
        elif not title and rtype and rtype.handler_kind == 'attendance_correction':
            wd_s = (payload.get('att_work_date') or '').strip()
            if wd_s:
                title = f'Điều chỉnh công ngày {format_date_vn(fields.Date.from_string(wd_s))}'
        elif not title and rtype and rtype.handler_kind == 'business_trip':
            lf_s = (payload.get('leave_date_from') or '').strip()
            lt_s = (payload.get('leave_date_to') or '').strip() or lf_s
            tk_lbl = dict(TRIP_KINDS).get(payload.get('trip_kind') or 'business_trip', 'Công tác')
            if lf_s:
                d1 = format_date_vn(fields.Date.from_string(lf_s))
                d2 = format_date_vn(fields.Date.from_string(lt_s))
                title = f'{tk_lbl} ({d1})' if d1 == d2 else f'{tk_lbl} ({d1}–{d2})'
        elif not title and rtype and rtype.handler_kind == 'overtime_request':
            od_s = (payload.get('ot_date') or '').strip()
            of_s = (payload.get('ot_time_from') or '').strip()
            ot_s = (payload.get('ot_time_to') or '').strip()
            if od_s:
                rng = f' ({of_s}–{ot_s})' if (of_s and ot_s) else ''
                title = f'Đăng ký tăng ca ngày {format_date_vn(fields.Date.from_string(od_s))}{rng}'
        elif not title and rtype and rtype.handler_kind == 'shift_swap':
            sf_s = (payload.get('swap_from_date') or '').strip()
            st_s = (payload.get('swap_to_date') or '').strip() or sf_s
            sw_lbl = dict(SWAP_KINDS).get(payload.get('swap_kind') or 'shift_swap', 'Đổi ca')
            if sf_s:
                d1 = format_date_vn(fields.Date.from_string(sf_s))
                d2 = format_date_vn(fields.Date.from_string(st_s))
                title = f'{sw_lbl} ngày {d1}' if d1 == d2 else f'{sw_lbl} ({d1} → {d2})'
        if not title:
            field_errors.append({'id': 'req_title', 'label': 'Tiêu đề đề nghị', 'location': 'Thông tin chung',
                                 'message': 'Vui lòng nhập Tiêu đề đề nghị.'})
        if submit:
            if rtype.require_reason and not description:
                field_errors.append({'id': 'req_description', 'label': 'Nội dung / lý do', 'location': 'Thông tin chung',
                                     'message': 'Vui lòng nhập Nội dung / lý do.'})
            if rtype.require_needed_date and not payload.get('needed_date'):
                field_errors.append({'id': 'req_needed_date', 'label': 'Ngày cần đáp ứng', 'location': 'Thông tin chung',
                                     'message': 'Vui lòng chọn Ngày cần đáp ứng.'})
            if rtype.handler_kind == 'attendance_correction':
                if not payload.get('att_work_date'):
                    field_errors.append({'id': 'req_att_work_date', 'label': 'Ngày công', 'location': 'Điều chỉnh công',
                                         'message': 'Vui lòng chọn Ngày công cần điều chỉnh.'})
                if att_in is None:
                    field_errors.append({'id': 'req_att_in', 'label': 'Giờ vào đúng', 'location': 'Điều chỉnh công',
                                         'message': 'Vui lòng nhập Giờ vào đúng theo định dạng HH:MM.'})
                if att_out is None:
                    field_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đúng', 'location': 'Điều chỉnh công',
                                         'message': 'Vui lòng nhập Giờ ra đúng theo định dạng HH:MM.'})
                elif att_in is not None and att_out <= att_in:
                    field_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đúng', 'location': 'Điều chỉnh công',
                                         'message': 'Giờ ra phải sau giờ vào trong cùng ngày công.'})
            elif rtype.handler_kind == 'equipment_assign':
                if not payload.get('equipment_category_id') and not (payload.get('equipment_desired_spec') or '').strip():
                    field_errors.append({'id': 'req_equip_category', 'label': 'Loại thiết bị cần cấp', 'location': 'Chi tiết thiết bị',
                                         'message': 'Vui lòng chọn Loại thiết bị hoặc nhập cấu hình mong muốn.'})
            elif rtype.handler_kind == 'equipment_swap':
                if not payload.get('equipment_id'):
                    field_errors.append({'id': 'req_equipment_id', 'label': 'Thiết bị đang dùng cần đổi', 'location': 'Chi tiết thiết bị',
                                         'message': 'Vui lòng chọn Thiết bị đang sử dụng cần đổi.'})
            elif rtype.handler_kind == 'equipment_repair':
                if not payload.get('equipment_id'):
                    field_errors.append({'id': 'req_equipment_id', 'label': 'Thiết bị báo hỏng / sửa chữa', 'location': 'Chi tiết thiết bị',
                                         'message': 'Vui lòng chọn Thiết bị gặp sự cố.'})
                if not (payload.get('equipment_issue_detail') or '').strip() and not description:
                    field_errors.append({'id': 'req_equip_issue', 'label': 'Mô tả hiện tượng / lỗi', 'location': 'Chi tiết thiết bị',
                                         'message': 'Vui lòng mô tả hiện tượng hỏng hoặc yêu cầu sửa chữa.'})
            elif rtype.handler_kind == 'equipment_purchase':
                if not payload.get('equipment_category_id') and not (payload.get('equipment_desired_spec') or '').strip():
                    field_errors.append({'id': 'req_equip_category', 'label': 'Loại thiết bị đề xuất mua', 'location': 'Chi tiết mua sắm',
                                         'message': 'Vui lòng chọn Loại thiết bị hoặc ghi cấu hình đề xuất mua.'})
                try:
                    qty = int(payload.get('equipment_quantity') or 0)
                except (TypeError, ValueError):
                    qty = 0
                if qty < 1:
                    field_errors.append({'id': 'req_equip_qty', 'label': 'Số lượng', 'location': 'Chi tiết mua sắm',
                                         'message': 'Vui lòng nhập Số lượng lớn hơn hoặc bằng 1.'})
            elif rtype.handler_kind == 'it_support':
                if not payload.get('it_category'):
                    field_errors.append({'id': 'req_it_category', 'label': 'Nhóm hỗ trợ IT', 'location': 'Chi tiết hỗ trợ IT',
                                         'message': 'Vui lòng chọn Nhóm hỗ trợ IT.'})
            elif rtype.handler_kind in ('leave_request', 'business_trip'):
                loc_lbl = 'Chi tiết nghỉ phép' if rtype.handler_kind == 'leave_request' else 'Chi tiết công tác'
                lf = (payload.get('leave_date_from') or '').strip()
                lt = (payload.get('leave_date_to') or '').strip()
                lunit = (payload.get('leave_unit') or 'full_day').strip()
                if not lf:
                    field_errors.append({'id': 'req_leave_from', 'label': 'Từ ngày', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Từ ngày.'})
                if not lt:
                    field_errors.append({'id': 'req_leave_to', 'label': 'Đến ngày', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Đến ngày.'})
                elif lf and lt < lf:
                    field_errors.append({'id': 'req_leave_to', 'label': 'Đến ngày', 'location': loc_lbl,
                                         'message': 'Đến ngày không được trước Từ ngày.'})
                if rtype.handler_kind == 'leave_request' and lf and lt and lt >= lf:
                    d_from = fields.Date.from_string(lf)
                    d_to = fields.Date.from_string(lt)
                    emp_now = self._tp_own_employee(self.env.user, rec.company_id if rec else self.env.company)
                    calc = compute_leave_workdays(
                        self.env, rec.company_id if rec else self.env.company,
                        emp_now.sudo().department_id if emp_now else False,
                        d_from, d_to, lunit,
                    )
                    if not calc['ok']:
                        err_id = 'req_leave_unit' if calc.get('missing_half_day_config') else 'req_leave_from'
                        field_errors.append({'id': err_id, 'label': 'Thời gian nghỉ phép', 'location': loc_lbl,
                                             'message': calc['error']})
                    else:
                        checker = rec if rec else self.new({'company_id': self.env.company.id, 'requester_user_id': self.env.uid})
                        ov_err = checker._tp_check_leave_overlap(
                            emp_now, d_from, d_to, lunit, working_dates=calc.get('working_dates'),
                            exclude_id=rec.id if rec else 0,
                        )
                        if ov_err:
                            field_errors.append({'id': 'req_leave_from', 'label': 'Trùng khoảng nghỉ', 'location': loc_lbl,
                                                 'message': ov_err})
                elif rtype.handler_kind == 'business_trip':
                    if lf and lt and lt >= lf:
                        d_from = fields.Date.from_string(lf)
                        d_to = fields.Date.from_string(lt)
                        comp = rec.company_id if rec else self.env.company
                        emp_now = self._tp_own_employee(self.env.user, comp)
                        tcalc = compute_business_trip_details(
                            self.env, comp, emp_now.sudo().department_id if emp_now else False, d_from, d_to,
                        )
                        if not tcalc['ok']:
                            field_errors.append({'id': 'req_leave_from', 'label': 'Thời gian công tác', 'location': loc_lbl,
                                                 'message': tcalc['error']})
                        else:
                            checker = rec if rec else self.new({'company_id': comp.id, 'requester_user_id': self.env.uid})
                            ov_trip = checker._tp_check_business_trip_overlap(
                                emp_now, d_from, d_to, exclude_id=rec.id if rec else 0,
                            )
                            if ov_trip:
                                field_errors.append({'id': 'req_leave_from', 'label': 'Trùng lịch công tác', 'location': loc_lbl,
                                                     'message': ov_trip})
                    if not (payload.get('trip_destination') or '').strip():
                        field_errors.append({'id': 'req_trip_dest', 'label': 'Địa điểm công tác', 'location': loc_lbl,
                                             'message': 'Vui lòng nhập Địa điểm / Tuyến công tác.'})
            elif rtype.handler_kind == 'late_arrival':
                loc_lbl = 'Chi tiết xin đi muộn'
                ld_raw = (payload.get('late_date') or '').strip()
                exp_raw = (payload.get('late_expected_time') or '').strip()
                if not ld_raw:
                    field_errors.append({'id': 'req_late_date', 'label': 'Ngày xin đi muộn', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Ngày xin đi muộn.'})
                else:
                    d_late = fields.Date.from_string(ld_raw)
                    comp = rec.company_id if rec else self.env.company
                    emp_now = self._tp_own_employee(self.env.user, comp)
                    lcalc = compute_late_arrival_details(
                        self.env, emp_now, comp, d_late, exp_raw,
                        exclude_request_id=rec.id if rec else None,
                    )
                    if not lcalc['ok']:
                        field_errors.append({
                            'id': lcalc.get('field_id') or 'req_late_expected',
                            'label': 'Thông tin đi muộn',
                            'location': loc_lbl,
                            'message': lcalc['error'],
                        })
                    else:
                        checker = rec if rec else self.new({'company_id': comp.id, 'requester_user_id': self.env.uid})
                        dup_err = checker._tp_check_late_overlap(
                            emp_now, d_late, expected_time=lcalc.get('expected_time') or exp_raw, exclude_id=rec.id if rec else 0,
                        )
                        if dup_err:
                            field_errors.append({'id': 'req_late_date', 'label': 'Trùng đơn đi muộn', 'location': loc_lbl,
                                                 'message': dup_err})
            elif rtype.handler_kind == 'early_leave':
                loc_lbl = 'Chi tiết xin về sớm'
                ed_raw = (payload.get('early_date') or '').strip()
                exp_raw = (payload.get('early_expected_time') or '').strip()
                if not ed_raw:
                    field_errors.append({'id': 'req_early_date', 'label': 'Ngày xin về sớm', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Ngày xin về sớm.'})
                else:
                    d_early = fields.Date.from_string(ed_raw)
                    comp = rec.company_id if rec else self.env.company
                    emp_now = self._tp_own_employee(self.env.user, comp)
                    ecalc = compute_early_leave_details(
                        self.env, emp_now, comp, d_early, exp_raw,
                        exclude_request_id=rec.id if rec else None,
                    )
                    if not ecalc['ok']:
                        field_errors.append({
                            'id': ecalc.get('field_id') or 'req_early_expected',
                            'label': 'Thông tin về sớm',
                            'location': loc_lbl,
                            'message': ecalc['error'],
                        })
                    else:
                        checker = rec if rec else self.new({'company_id': comp.id, 'requester_user_id': self.env.uid})
                        dup_err = checker._tp_check_early_overlap(
                            emp_now, d_early, expected_time=ecalc.get('expected_time') or exp_raw, exclude_id=rec.id if rec else 0,
                        )
                        if dup_err:
                            field_errors.append({'id': 'req_early_date', 'label': 'Trùng đơn về sớm', 'location': loc_lbl,
                                                 'message': dup_err})
            elif rtype.handler_kind == 'overtime_request':
                loc_lbl = 'Chi tiết đăng ký tăng ca'
                od_raw = (payload.get('ot_date') or '').strip()
                of_raw = (payload.get('ot_time_from') or '').strip()
                ot_raw = (payload.get('ot_time_to') or '').strip()
                if not od_raw:
                    field_errors.append({'id': 'req_ot_date', 'label': 'Ngày tăng ca', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Ngày đăng ký tăng ca.'})
                else:
                    d_ot = fields.Date.from_string(od_raw)
                    comp = rec.company_id if rec else self.env.company
                    emp_now = self._tp_own_employee(self.env.user, comp)
                    ocalc = compute_overtime_details(
                        self.env, emp_now, comp, d_ot, of_raw, ot_raw,
                        exclude_request_id=rec.id if rec else None,
                    )
                    if not ocalc['ok']:
                        field_errors.append({
                            'id': ocalc.get('field_id') or 'req_ot_from',
                            'label': 'Thông tin tăng ca',
                            'location': loc_lbl,
                            'message': ocalc['error'],
                        })
                    else:
                        checker = rec if rec else self.new({'company_id': comp.id, 'requester_user_id': self.env.uid})
                        ov_ot = checker._tp_check_overtime_overlap(
                            emp_now, d_ot, ocalc['time_from'], ocalc['time_to'], exclude_id=rec.id if rec else 0,
                        )
                        if ov_ot:
                            field_errors.append({'id': 'req_ot_from', 'label': 'Trùng khung giờ tăng ca', 'location': loc_lbl,
                                                 'message': ov_ot})
            elif rtype.handler_kind == 'shift_swap':
                loc_lbl = 'Chi tiết đổi ca / làm bù'
                sf_raw = (payload.get('swap_from_date') or '').strip()
                st_raw = (payload.get('swap_to_date') or '').strip()
                sk_raw = (payload.get('swap_kind') or 'shift_swap').strip()
                if not sf_raw:
                    field_errors.append({'id': 'req_swap_from_date', 'label': 'Ngày hiện tại', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Ngày làm việc hiện tại.'})
                elif not st_raw:
                    field_errors.append({'id': 'req_swap_to_date', 'label': 'Ngày thay thế', 'location': loc_lbl,
                                         'message': 'Vui lòng chọn Ngày thay thế / làm bù.'})
                else:
                    d_sf = fields.Date.from_string(sf_raw)
                    d_st = fields.Date.from_string(st_raw)
                    comp = rec.company_id if rec else self.env.company
                    emp_now = self._tp_own_employee(self.env.user, comp)
                    scalc = compute_shift_swap_details(
                        self.env, emp_now, comp, sk_raw, d_sf, d_st,
                        payload.get('swap_from_shift') or '', payload.get('swap_to_shift') or '',
                        exclude_request_id=rec.id if rec else None,
                    )
                    if not scalc['ok']:
                        field_errors.append({
                            'id': scalc.get('field_id') or 'req_swap_from_date',
                            'label': 'Thông tin đổi ca / làm bù',
                            'location': loc_lbl,
                            'message': scalc['error'],
                        })
                    else:
                        checker = rec if rec else self.new({'company_id': comp.id, 'requester_user_id': self.env.uid})
                        ov_sw = checker._tp_check_shift_swap_overlap(
                            emp_now, d_sf, d_st, exclude_id=rec.id if rec else 0,
                        )
                        if ov_sw:
                            field_errors.append({'id': 'req_swap_from_date', 'label': 'Trùng đơn đổi ca / làm bù', 'location': loc_lbl,
                                                 'message': ov_sw})
            elif rtype.handler_kind == 'expense_advance':
                try:
                    amt = float(payload.get('requested_amount') or 0)
                except (TypeError, ValueError):
                    amt = 0
                if amt <= 0:
                    field_errors.append({'id': 'req_expense_amount', 'label': 'Số tiền đề nghị', 'location': 'Chi tiết chi phí',
                                         'message': 'Số tiền đề nghị phải lớn hơn 0.'})

        schema = rtype._tp_effective_schema()
        existing_custom = rec.custom_values_json if rec else None
        merged_custom, custom_errors = self._tp_parse_and_validate_custom_values(
            rtype,
            payload.get('custom_values'),
            schema=schema,
            is_submit=bool(submit),
            existing_values=existing_custom,
            company=rec.company_id if rec else self.env.company,
        )
        field_errors.extend(custom_errors)
        field_errors.extend(self._tp_check_it_password_guard(
            rtype, title, description, merged_custom, schema=schema,
        ))

        if field_errors:
            return {'ok': False, 'field_errors': field_errors}

        # Special 1-1 bridge for Attendance Correction & Supplement (single authoritative tp.hr.attendance.correction!)
        if rtype.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            is_sup = rtype.handler_kind == 'attendance_supplement'
            sup_kind = (payload.get('att_supplement_kind') or 'missing_out').strip() if is_sup else 'adjust'
            if is_sup and sup_kind not in ('missing_in', 'missing_out', 'missing_both'):
                sup_kind = 'missing_both'
            loc_lbl = 'Bổ sung chấm công' if is_sup else 'Điều chỉnh công'
            att_errors = []
            wd_raw = (payload.get('att_work_date') or '').strip()
            if not wd_raw:
                att_errors.append({'id': 'req_att_work_date', 'label': 'Ngày công', 'location': loc_lbl,
                                   'message': 'Vui lòng chọn Ngày công liên quan.'})
            eff_in = att_in
            eff_out = att_out
            if is_sup and wd_raw:
                comp = rec.company_id if rec else self.env.company
                emp_now = self._tp_own_employee(self.env.user, comp)
                cur_in_s, cur_out_s = self._tp_recorded_day_clocks(comp, emp_now, fields.Date.from_string(wd_raw))
                if sup_kind == 'missing_in':
                    if eff_in is None:
                        att_errors.append({'id': 'req_att_in', 'label': 'Giờ vào đề nghị', 'location': loc_lbl,
                                           'message': 'Vui lòng nhập Giờ vào đề nghị theo định dạng HH:MM.'})
                    if eff_out is None:
                        eff_out = _parse_clock_to_float(cur_out_s) if cur_out_s else 0.0
                    if eff_in is not None and eff_out and eff_out <= eff_in:
                        att_errors.append({'id': 'req_att_in', 'label': 'Giờ vào đề nghị', 'location': loc_lbl,
                                           'message': f'Giờ vào đề nghị phải trước giờ ra đang ghi ({cur_out_s or _clock_str(eff_out)}).'})
                elif sup_kind == 'missing_out':
                    if eff_out is None:
                        att_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đề nghị', 'location': loc_lbl,
                                           'message': 'Vui lòng nhập Giờ ra đề nghị theo định dạng HH:MM.'})
                    if eff_in is None:
                        eff_in = _parse_clock_to_float(cur_in_s) if cur_in_s else None
                    if eff_in is None:
                        att_errors.append({'id': 'req_att_in', 'label': 'Giờ vào hiện có', 'location': loc_lbl,
                                           'message': 'Ngày này chưa có giờ vào được ghi nhận; vui lòng chọn “Thiếu cả vào và ra” để nhập đủ cả hai giờ.'})
                    elif eff_out is not None and eff_out <= eff_in:
                        att_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đề nghị', 'location': loc_lbl,
                                           'message': f'Giờ ra đề nghị phải sau giờ vào đang ghi ({cur_in_s or _clock_str(eff_in)}).'})
                else:
                    if eff_in is None:
                        att_errors.append({'id': 'req_att_in', 'label': 'Giờ vào đề nghị', 'location': loc_lbl,
                                           'message': 'Vui lòng nhập Giờ vào đề nghị theo định dạng HH:MM.'})
                    if eff_out is None:
                        att_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đề nghị', 'location': loc_lbl,
                                           'message': 'Vui lòng nhập Giờ ra đề nghị theo định dạng HH:MM.'})
                    elif eff_in is not None and eff_out <= eff_in:
                        att_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đề nghị', 'location': loc_lbl,
                                           'message': 'Giờ ra phải sau giờ vào trong cùng ngày công.'})
            else:
                if eff_in is None:
                    att_errors.append({'id': 'req_att_in', 'label': 'Giờ vào đúng', 'location': loc_lbl,
                                       'message': 'Vui lòng nhập Giờ vào đúng theo định dạng HH:MM.'})
                if eff_out is None:
                    att_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đúng', 'location': loc_lbl,
                                       'message': 'Vui lòng nhập Giờ ra đúng theo định dạng HH:MM.'})
                elif eff_in is not None and eff_out <= eff_in:
                    att_errors.append({'id': 'req_att_out', 'label': 'Giờ ra đúng', 'location': loc_lbl,
                                       'message': 'Giờ ra phải sau giờ vào trong cùng ngày công.'})
            if not att_errors and wd_raw:
                comp = rec.company_id if rec else self.env.company
                emp_now = self._tp_own_employee(self.env.user, comp)
                checker = rec if rec else self.new({'company_id': comp.id, 'requester_user_id': self.env.uid})
                cross_err = checker._tp_check_cross_attendance_conflict(
                    emp_now,
                    {fields.Date.from_string(wd_raw)},
                    rtype.handler_kind,
                    exclude_id=rec.id if rec else 0,
                )
                if cross_err:
                    att_errors.append({
                        'id': 'req_att_work_date',
                        'label': 'Xung đột đơn chấm công',
                        'location': loc_lbl,
                        'message': cross_err,
                    })
            if att_errors:
                return {'ok': False, 'field_errors': att_errors}
            # Atomic savepoint so failed submit NEVER creates an orphan draft record!
            with self.env.cr.savepoint():
                rec = self._tp_save_attendance_request(
                    rec, rtype, dict(payload, title=title, att_supplement_kind=sup_kind),
                    eff_in, eff_out or 0.0, submit=submit,
                )
                if submit_key and not rec.client_submit_key:
                    internal(rec).write({'client_submit_key': submit_key})
            return {'ok': True, 'id': rec.id, 'code': rec.code, 'approval_state': rec.approval_state}

        handover_emp_id = False
        if payload.get('leave_handover_employee_id'):
            try:
                he_id = int(payload['leave_handover_employee_id'])
            except (TypeError, ValueError):
                he_id = 0
            target_comp = rec.company_id if rec else self.env.company
            he = self.env['hr.employee'].sudo().browse(he_id).exists()
            if not he or not he.active or he.company_id != target_comp:
                raise AccessError(_('Người nhận bàn giao không thuộc cùng công ty hoặc không còn hoạt động.'))
            handover_emp_id = he.id

        vals = {
            'title': title,
            'description': description or False,
            'priority': payload.get('priority') or rtype.default_priority or 'normal',
            'needed_date': payload.get('needed_date') or False,
            'project_id': int(payload['project_id']) if payload.get('project_id') else False,
            'equipment_id': int(payload['equipment_id']) if payload.get('equipment_id') else False,
            'equipment_category_id': int(payload['equipment_category_id']) if payload.get('equipment_category_id') else False,
            'equipment_quantity': int(payload.get('equipment_quantity') or 1),
            'equipment_desired_spec': (payload.get('equipment_desired_spec') or '').strip() or False,
            'equipment_issue_detail': (payload.get('equipment_issue_detail') or '').strip() or False,
            'it_category': payload.get('it_category') or False,
            'it_device_id': int(payload['it_device_id']) if payload.get('it_device_id') else False,
            'it_urgency_impact': payload.get('it_urgency_impact') or 'self',
            'leave_kind': payload.get('leave_kind') or 'annual',
            'leave_unit': payload.get('leave_unit') or 'full_day',
            'leave_date_from': payload.get('leave_date_from') or False,
            'leave_date_to': payload.get('leave_date_to') or False,
            'leave_days_count': float(payload.get('leave_days_count') or 1.0),
            'leave_handover_employee_id': handover_emp_id,
            'leave_handover_note': (payload.get('leave_handover_note') or '').strip() or False,
            'late_date': payload.get('late_date') or False,
            'late_expected_time': parse_hhmm_strict(payload.get('late_expected_time'))[1] or (payload.get('late_expected_time') or '').strip() or False,
            'early_date': payload.get('early_date') or False,
            'early_expected_time': parse_hhmm_strict(payload.get('early_expected_time'))[1] or (payload.get('early_expected_time') or '').strip() or False,
            'trip_kind': payload.get('trip_kind') if payload.get('trip_kind') in ('business_trip', 'onsite_work') else 'business_trip',
            'trip_destination': (payload.get('trip_destination') or '').strip() or False,
            'trip_transport': (payload.get('trip_transport') or '').strip() or False,
            'ot_date': payload.get('ot_date') or False,
            'ot_time_from': parse_hhmm_strict(payload.get('ot_time_from'))[1] or (payload.get('ot_time_from') or '').strip() or False,
            'ot_time_to': parse_hhmm_strict(payload.get('ot_time_to'))[1] or (payload.get('ot_time_to') or '').strip() or False,
            'ot_work_content': (payload.get('ot_work_content') or '').strip() or False,
            'swap_kind': payload.get('swap_kind') if payload.get('swap_kind') in ('shift_swap', 'comp_work') else 'shift_swap',
            'swap_from_date': payload.get('swap_from_date') or False,
            'swap_to_date': payload.get('swap_to_date') or False,
            'swap_from_shift': (payload.get('swap_from_shift') or '').strip() or False,
            'swap_to_shift': (payload.get('swap_to_shift') or '').strip() or False,
            'expense_kind': payload.get('expense_kind') or 'advance',
            'requested_amount': float(payload.get('requested_amount') or 0.0),
            'beneficiary_note': (payload.get('beneficiary_note') or '').strip() or False,
            'custom_values_json': json.dumps(merged_custom, ensure_ascii=False) if merged_custom else False,
        }
        if 'follower_user_ids' in payload:
            fids = [int(x) for x in (payload.get('follower_user_ids') or []) if str(x).isdigit()]
            valid_followers = active_internal_users(self.env['res.users'].browse(fids), company=self.env.company)
            vals['follower_user_ids'] = [Command.set(valid_followers.ids)]

        # Atomic savepoint when submit=True so a routing/validation block NEVER leaves behind an orphan draft (§5)
        with self.env.cr.savepoint():
            if rec:
                rec.write(vals)
                if (rec.type_config_version or 1) < (rtype.published_version or rtype.config_version or 1):
                    internal(rec).write({'type_config_version': rtype.published_version or rtype.config_version or 1})
            else:
                vals['type_id'] = rtype.id
                rec = self.create(vals)
                if submit_key:
                    internal(rec).write({'client_submit_key': submit_key})

            # Keep backend-derived attendance fields synchronized even on draft saves
            rec._tp_sync_attendance_derived_fields()

            # Attach any uploaded draft attachment IDs owned by caller
            att_ids = [int(x) for x in (payload.get('attachment_ids') or []) if str(x).isdigit()]
            if att_ids:
                atts = self.env['ir.attachment'].browse(att_ids).exists()
                for att in atts:
                    if att.create_uid == self.env.user and (
                        (att.res_model == 'tp.request' and att.res_id == rec.id) or not att.res_model
                    ):
                        att.sudo().write({'res_model': 'tp.request', 'res_id': rec.id, 'public': False, 'access_token': False})
                internal(rec).write({'attachment_ids': [Command.link(a.id) for a in atts if a.res_model == 'tp.request' and a.res_id == rec.id]})

            if submit:
                rec.action_submit(expected_version=rec.version, route_choice=payload.get('route_choice'))
        return {'ok': True, 'id': rec.id, 'code': rec.code, 'approval_state': rec.approval_state}

    @api.model
    def tp_detail_data(self, request_id):
        """Full authorized detail payload for /app/de-nghi/ho-so/<id>."""
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy hồ sơ đề nghị hoặc bạn không có quyền xem.'))
        try:
            rec.check_access('read')
        except AccessError as exc:
            raise AccessError(_('Bạn không có quyền truy cập hồ sơ đề nghị này.')) from exc
        rec._tp_close_stale_notifications(self.env.user)
        rec._tp_push_request_bus(self.env.user, 'bell_read')

        uid = self.env.uid
        user = self.env.user
        is_owner = rec.requester_user_id.id == uid
        is_mgr = is_request_manager(self.env, company=rec.company_id)

        # Live approver check (for UI action buttons; backend still re-checks under lock!)
        can_approve = False
        can_return = False
        can_reject = False
        can_escalate = False
        can_forward = False
        can_intervene = False
        approve_needs_admin_choice = False
        is_system_admin = is_original_admin_user(user, company=rec.company_id)
        cur_step = rec.current_step_id
        if rec.approval_state == 'pending' and not is_owner and cur_step and cur_step.state == 'pending' \
                and rec.handler_kind not in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            if rec._tp_user_valid_for_step(cur_step, user):
                can_approve = True
                can_return = bool(cur_step.can_return)
                can_reject = bool(cur_step.can_reject and rec.type_id.allow_reject)
                can_escalate = cur_step.approver_rule == 'department_manager' and cur_step.approval_policy != 'all_required'
                can_forward = bool(rec.type_id.allow_forward and (rec.forward_depth or 0) < 3)
            elif is_system_admin:
                can_intervene = True
            if can_approve or can_intervene:
                nxt = rec.step_ids.filtered(
                    lambda s: s.request_version == cur_step.request_version and s.state == 'waiting',
                ).sorted(lambda s: (s.sequence, s.id))[:1]
                is_last_vote = True
                if cur_step.approval_policy == 'all_required' and not can_intervene:
                    other_pending = cur_step.decision_ids.filtered(
                        lambda d: d.user_id != user and d.decision == 'pending',
                    )
                    is_last_vote = not bool(other_pending)
                approve_needs_admin_choice = bool(is_last_vote and nxt and nxt.approver_rule in ADMIN_LEVEL_RULES and not nxt.eligible_user_ids)

        # Attendance correction & supplement: live Direct Manager OR System Admin / Supreme Admin (DEC-081)
        if rec.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and rec.attendance_correction_id:
            corr = rec.attendance_correction_id
            is_live_rev = bool(
                rec.approval_state == 'pending' and not is_owner
                and corr._tp_is_live_reviewer(user=user),
            )
            can_approve = bool(corr.tp_can_review)
            can_return = is_live_rev
            can_reject = is_live_rev

        can_edit = bool(is_owner and rec.approval_state in ('draft', 'returned'))
        can_submit = can_edit
        can_withdraw = bool(is_owner and rec.type_id.allow_withdraw and rec.approval_state in ('draft', 'pending', 'returned'))
        can_clone = bool(is_owner and rec.approval_state in ('rejected', 'withdrawn') and rec.type_id.active)
        can_transfer = bool(is_system_admin and not is_owner and rec.approval_state == 'pending'
                            and rec.handler_kind not in ATTENDANCE_BRIDGE_HANDLER_KINDS)
        can_invalidate = bool(
            is_system_admin and not is_owner and rec.approval_state == 'approved'
            and not rec._tp_invalidation_block_reason(),
        )
        can_edit_followers = rec._tp_can_edit_followers(user)

        can_execute = False
        if rec.approval_state == 'approved' and rec.execution_state in ('pending', 'in_progress'):
            if (uid in rec.executor_user_ids.ids or rec.assigned_executor_id.id == uid
                    or (rec.type_id.executor_mode == 'admin_group' and is_live_admin_user(user, company=rec.company_id))):
                can_execute = True

        # Route preview when draft/returned so requester sees exact route & any missing approvers
        route_preview = None
        if can_edit:
            route_preview = rec.type_id._tp_resolve_route_preview(
                requester_user=rec.requester_user_id,
                company=rec.company_id,
                employee=rec.requester_employee_id,
                project=rec.project_id,
            )

        # Sequential & concurrent steps + per-person decision & working-hour SLA breakdown
        now_dt = fields.Datetime.now()
        dec_labels = {
            'pending': 'Chờ xử lý',
            'approved': 'Đã chấp thuận',
            'returned': 'Đã trả lại',
            'rejected': 'Đã từ chối',
            'skipped': 'Đã bỏ qua',
        }
        steps = []
        approver_progress_steps = []
        approver_comments = []
        total_progress_approvers = 0
        decided_progress_approvers = 0

        active_cycle_ver = rec._tp_active_cycle_version()
        for s in rec.step_ids.sorted(lambda x: (x.request_version, x.sequence, x.id)):
            start_ref = s.activated_at or (rec.submitted_at if s.sequence == 10 else False) or s.create_date
            step_policy_lbl = (
                ALL_REQUIRED_LABEL
                if s.approval_policy == 'all_required'
                else (ONE_OF_SELECTED_LABEL if len(s.eligible_user_ids) > 1
                      else dict(APPROVAL_POLICIES).get(s.approval_policy, ''))
            )
            step_decs = []
            if s.decision_ids:
                for dec in s.decision_ids.sorted('id'):
                    end_ref = dec.decided_at or (now_dt if dec.decision == 'pending' and s.state == 'pending' else False)
                    actual_h = (
                        elapsed_company_working_hours(
                            self.env, start_ref, end_ref, company=rec.company_id, department=rec.department_id,
                        )
                        if (start_ref and end_ref) else 0.0
                    )
                    if dec.decision in ('approved', 'rejected', 'returned'):
                        time_status = 'Quá hạn' if (s.due_at and dec.decided_at and dec.decided_at > s.due_at) else 'Trong thời hạn'
                        t_overdue = bool(s.due_at and dec.decided_at and dec.decided_at > s.due_at)
                    elif s.state == 'pending' and dec.decision == 'pending':
                        t_overdue = bool(s.due_at and now_dt > s.due_at)
                        time_status = 'Quá hạn' if t_overdue else 'Trong thời hạn'
                    else:
                        t_overdue = False
                        time_status = 'Chưa đến lượt' if s.state == 'waiting' else '—'
                    d_entry = {
                        'user_id': dec.user_id.id,
                        'user_name': dec.user_id.sudo().name,
                        'avatar_url': self._tp_avatar_for_record(user_rec=dec.user_id, uid_val=dec.user_id.id),
                        'acting_for': dec.acting_for_user_id.sudo().name if dec.acting_for_user_id else '',
                        'decision': dec.decision,
                        'decision_label': dec_labels.get(dec.decision, dec.decision),
                        'decided_at': format_dt_local(dec.decided_at),
                        'note': dec.note or '',
                        'actual_hours': actual_h,
                        'sla_hours': s.sla_hours or rec.type_id.sla_hours or 0.0,
                        'time_status': time_status,
                        'is_overdue': t_overdue,
                    }
                    step_decs.append(d_entry)
                    if dec.note and dec.decision in ('approved', 'rejected', 'returned'):
                        approver_comments.append({
                            'id': f'd_{dec.id}',
                            'step_name': s.name,
                            'author': dec.user_id.sudo().name,
                            'decision': dec.decision,
                            'decision_label': dec_labels.get(dec.decision, dec.decision),
                            'date': format_dt_local(dec.decided_at),
                            'note': dec.note,
                        })
            else:
                step_end = s.decided_at or (now_dt if s.state == 'pending' else False)
                step_actual = (
                    elapsed_company_working_hours(
                        self.env, start_ref, step_end, company=rec.company_id, department=rec.department_id,
                    )
                    if (start_ref and step_end) else 0.0
                )
                for u in s.eligible_user_ids.sudo():
                    st_val = s.state if (not s.decided_by_id or s.decided_by_id == u) else 'skipped'
                    t_over = bool(s.due_at and ((s.decided_at > s.due_at) if s.decided_at else (s.state == 'pending' and now_dt > s.due_at)))
                    step_decs.append({
                        'user_id': u.id,
                        'user_name': u.name,
                        'avatar_url': self._tp_avatar_for_record(user_rec=u, uid_val=u.id),
                        'acting_for': '',
                        'decision': st_val if st_val in dec_labels else 'pending',
                        'decision_label': dec_labels.get(st_val, dict(STEP_STATES).get(s.state, s.state)),
                        'decided_at': format_dt_local(s.decided_at) if s.decided_by_id == u else '',
                        'note': s.decision_note if s.decided_by_id == u else '',
                        'actual_hours': step_actual,
                        'sla_hours': s.sla_hours or rec.type_id.sla_hours or 0.0,
                        'time_status': 'Chưa đến lượt' if s.state == 'waiting' else ('Quá hạn' if t_over else 'Trong thời hạn'),
                        'is_overdue': t_over,
                    })
                if s.decision_note and s.decided_by_id and s.state in ('approved', 'rejected', 'returned', 'forwarded', 'forwarded_next'):
                    approver_comments.append({
                        'id': f's_{s.id}',
                        'step_name': s.name,
                        'author': s.decided_by_id.sudo().name,
                        'decision': s.state,
                        'decision_label': dict(STEP_STATES).get(s.state, s.state),
                        'date': format_dt_local(s.decided_at),
                        'note': s.decision_note,
                    })

            if s.request_version == active_cycle_ver and s.state != 'skipped':
                active_members = [d for d in step_decs if d['decision'] != 'skipped']
                total_progress_approvers += len(active_members)
                decided_progress_approvers += sum(1 for d in active_members if d['decision'] in ('approved', 'rejected', 'returned'))
                approver_progress_steps.append({
                    'id': s.id,
                    'sequence': s.sequence,
                    'name': s.name,
                    'state': s.state,
                    'state_label': dict(STEP_STATES).get(s.state, s.state),
                    'approval_policy': s.approval_policy,
                    'approval_policy_label': step_policy_lbl,
                    'sla_hours': s.sla_hours or rec.type_id.sla_hours or 0.0,
                    'due_at': format_dt_local(s.due_at),
                    'activated_at': format_dt_local(start_ref),
                    'members': step_decs,
                })

            steps.append({
                'id': s.id,
                'sequence': s.sequence,
                'name': s.name,
                'state': s.state,
                'state_label': dict(STEP_STATES).get(s.state, s.state),
                'approver_rule': s.approver_rule,
                'approver_rule_label': instance_rule_label(s.approver_rule),
                'approval_policy': s.approval_policy,
                'approval_policy_label': step_policy_lbl,
                'selection_pending': bool(s.state == 'waiting' and s.approver_rule in ADMIN_LEVEL_RULES
                                          and not s.eligible_user_ids),
                'decision_mode': s.decision_mode or '',
                'decision_mode_label': dict(STEP_DECISION_MODES).get(s.decision_mode, '') if s.decision_mode else '',
                'eligible_users': [{'id': u.id, 'name': u.name} for u in s.eligible_user_ids.sudo()],
                'decided_by': s.decided_by_id.sudo().name if s.decided_by_id else '',
                'decided_at': format_dt_local(s.decided_at),
                'decision_note': s.decision_note or '',
                'due_at': format_dt_local(s.due_at),
                'request_version': s.request_version,
                'transferred': s.transferred,
                'decisions': step_decs,
            })

        # Attachments (private, verified against res_model/res_id)
        attachments = []
        for att in rec.attachment_ids.sudo():
            if att.res_model == 'tp.request' and att.res_id == rec.id:
                mime = (att.mimetype or 'application/octet-stream').lower()
                attachments.append({
                    'id': att.id,
                    'name': att.name,
                    'mimetype': mime,
                    'is_image': mime.startswith('image/'),
                    'is_pdf': mime == 'application/pdf',
                    'file_size': att.file_size or 0,
                    'created_at': format_dt_local(att.create_date),
                    'uploader': att.create_uid.name if att.create_uid else '',
                    'download_url': f'/tp_request/attachment/{att.id}',
                    'can_delete': bool(can_edit and att.create_uid.id == uid),
                })

        # Separate Discussion comments (plain comments, never system state changes)
        comment_subtype = self.env.ref('mail.mt_comment', raise_if_not_found=False)
        comments = []
        if comment_subtype:
            msgs = self.env['mail.message'].sudo().search([
                ('model', '=', 'tp.request'),
                ('res_id', '=', rec.id),
                ('message_type', '=', 'comment'),
                ('subtype_id', '=', comment_subtype.id),
            ], order='date asc, id asc', limit=200)
            for m in msgs:
                comments.append({
                    'id': m.id,
                    'author': m.author_id.name if m.author_id else 'Hệ thống',
                    'author_user_id': m.create_uid.id if m.create_uid else False,
                    'date': format_dt_local(m.date),
                    'body': m.body or '',
                })

        # Immutable system audit history
        exec_actions = {
            'start_execution', 'update_execution', 'complete_execution',
            'cancel_execution', 'assign_executor', 'link_result',
        }

        def _fmt_hist_state(action_key, raw_state):
            if not raw_state:
                return ''
            if action_key in exec_actions:
                return EXEC_LABELS.get(raw_state, STATE_LABELS.get(raw_state, raw_state))
            return STATE_LABELS.get(raw_state, EXEC_LABELS.get(raw_state, raw_state))

        history = [{
            'id': h.id,
            'created_at': format_dt_local(h.created_at),
            'actor_name': h.actor_name,
            'action': h.action,
            'action_label': dict(h._fields['action'].selection).get(h.action, h.action),
            'state_before': _fmt_hist_state(h.action, h.state_before),
            'state_after': _fmt_hist_state(h.action, h.state_after),
            'step_name': h.step_name or '',
            'note': h.note or '',
            'request_version': h.request_version,
            'result_ref': h.result_ref or '',
        } for h in rec.history_ids]

        # Linked business records (only show clickable internal URL if caller has real module access!)
        is_eq_admin = is_live_admin_user(user, company=rec.company_id)
        linked_records = []
        if rec.attendance_correction_id:
            corr = rec.attendance_correction_id.sudo()
            linked_records.append({
                'kind': 'attendance',
                'label': f'Phiếu điều chỉnh công {corr.name}',
                'status': dict(corr._fields['state'].selection).get(corr.state, corr.state),
                'url': f'/app/cham-cong/dieu-chinh/{corr.id}' if (is_owner or is_eq_admin or user.has_group('hr.group_hr_manager')) else '',
            })
        for mv in rec.equipment_move_ids.sudo():
            linked_records.append({
                'kind': 'equipment_move',
                'label': f'Phiếu thiết bị {mv.name} ({dict(mv._fields["move_type"].selection).get(mv.move_type, mv.move_type)})',
                'status': dict(mv._fields['state'].selection).get(mv.state, mv.state),
                'url': f'/app/thiet-bi/phieu-ban-giao/{mv.id}' if is_eq_admin else '',
            })
        if rec.equipment_repair_id:
            rep = rec.equipment_repair_id.sudo()
            linked_records.append({
                'kind': 'equipment_repair',
                'label': f'Phiếu sửa chữa {rep.tp_code or rep.name}',
                'status': dict(rep._fields['tp_state'].selection).get(rep.tp_state, rep.tp_state),
                'url': f'/app/thiet-bi/sua-chua/{rep.id}' if is_eq_admin else '',
            })
        if rec.equipment_proposal_id:
            prop = rec.equipment_proposal_id.sudo()
            linked_records.append({
                'kind': 'equipment_proposal',
                'label': f'Đề xuất mua sắm {prop.name}',
                'status': dict(prop._fields['review_state'].selection).get(prop.review_state, prop.review_state),
                'url': f'/app/thiet-bi/de-xuat/{prop.id}' if is_eq_admin else '',
            })
        if rec.linked_task_id:
            ltask = rec.linked_task_id.sudo()
            linked_records.append({
                'kind': 'task',
                'label': f'Công việc #{ltask.id}: {ltask.name}',
                'status': 'Hoàn thành' if ltask.state == '1_done' else 'Đang thực hiện',
                'url': f'/app/ca-nhan/cong-viec/{ltask.id}',
            })

        # Eligible stock equipment ONLY for authorized equipment executor
        eligible_stock = []
        if can_execute and is_eq_admin and rec.handler_kind in ('equipment_assign', 'equipment_swap'):
            eligible_stock = rec.tp_eligible_stock_equipment()

        # Transfer candidates for the Admin hệ thống (admin level: live admins only)
        transfer_candidates = []
        if can_transfer:
            transfer_candidates = user_identity_rows(rec._tp_transfer_candidate_users(), company=rec.company_id)

        forward_candidates = []
        if can_forward:
            forward_candidates = user_identity_rows(rec._tp_forward_candidate_users(), company=rec.company_id)

        follower_candidates = []
        if can_edit_followers:
            fusers = self.env['res.users'].sudo().search([
                ('active', '=', True), ('share', '=', False), ('company_ids', 'in', rec.company_id.id),
            ], order='name')
            fusers = active_internal_users(fusers, company=rec.company_id) - rec.requester_user_id
            follower_candidates = user_identity_rows(fusers, company=rec.company_id)

        # Management-route summary (REQ-ROUTE-001): original requester, handler, chosen admins, monitors
        valid_now = rec._tp_valid_current_assignees()
        cur_policy_lbl = ''
        if cur_step and cur_step.approval_policy == 'all_required':
            cur_policy_lbl = ALL_REQUIRED_LABEL
        elif len(rec.current_approver_ids) > 1:
            cur_policy_lbl = ONE_OF_SELECTED_LABEL
        route_info = {
            'status_label': rec._tp_status_label(),
            'stage': rec._tp_route_stage(),
            'is_special': rec.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS,
            'current_handlers': [
                {'id': u.id, 'name': u.name, 'valid': u in valid_now}
                for u in rec.current_approver_ids.sudo()
            ],
            'selected_admins': [{'id': u.id, 'name': u.name} for u in rec.selected_admin_ids.sudo()],
            'system_admins': [{'id': u.id, 'name': u.name}
                              for u in rec._tp_system_monitors(exclude=rec.requester_user_id).sudo()],
            'escalated_by': rec.escalated_by_id.sudo().name if rec.escalated_by_id else '',
            'policy_label': cur_policy_lbl,
            'approval_policy': cur_step.approval_policy if cur_step else 'any_one',
            'notice': SYSTEM_ADMIN_NOTICE,
            'needs_review': bool(rec.route_needs_review),
            'intervention_reasons': rec._tp_intervention_reasons() if (is_system_admin or is_mgr) else [],
        }
        choice_options = None
        if can_escalate or approve_needs_admin_choice:
            choice_options = rec._tp_admin_choice_options(actor=user)

        emp_sudo = rec.requester_employee_id.sudo()
        # Project name only if caller has project read access (no leakage to unauthorized followers!)
        project_display = ''
        if rec.project_id:
            try:
                rec.project_id.check_access('read')
                p = rec.project_id
                project_display = f'{p.tp_code} · {p.name}' if p.tp_code else p.name
            except AccessError:
                project_display = 'Dự án nội bộ (giới hạn quyền xem)'

        can_confirm_settlement = bool(
            rec.approval_state == 'approved'
            and rec.handler_kind in ('expense_advance', 'equipment_purchase')
            and rec.financial_settlement_state != 'settled_confirmed'
            and (can_execute or is_eq_admin)
            and (not is_owner or is_eq_admin),
        )
        can_create_task = bool(
            rec.approval_state == 'approved'
            and not rec.linked_task_id
            and (is_owner or can_execute or is_mgr or is_eq_admin),
        )

        # Custom schema & version mismatch checks
        custom_values = rec._tp_load_json_dict(rec.custom_values_json)
        current_schema = rec.type_id._tp_effective_schema()
        snap_schema = None
        if rec.schema_snapshot_json:
            try:
                loaded_snap = json.loads(rec.schema_snapshot_json)
                if isinstance(loaded_snap, list):
                    snap_schema = loaded_snap
            except json.JSONDecodeError:
                snap_schema = None
        effective_schema = current_schema if can_edit else (snap_schema if snap_schema is not None else current_schema)
        schema_mismatch = {'has_diff': False}
        cur_pub_ver = rec.type_id.published_version or rec.type_id.config_version or 1
        if can_edit and (rec.type_config_version or 1) < cur_pub_ver:
            diff_info = rec.type_id._tp_compute_schema_diff(snap_schema or [], current_schema)
            schema_mismatch = {
                'has_diff': True,
                'draft_version': rec.type_config_version or 1,
                'current_version': cur_pub_ver,
                'added_labels': diff_info.get('added_labels') or [],
                'removed_labels': diff_info.get('removed_labels') or [],
                'newly_required_labels': diff_info.get('newly_required_labels') or [],
            }
        custom_fields_view = rec._tp_format_custom_fields_view(effective_schema, custom_values, company=rec.company_id)

        relation_options = {}
        if can_edit and effective_schema:
            rel_models = {f.get('relation_model') for f in effective_schema if f.get('field_type') == 'relation'}
            if 'hr.department' in rel_models:
                depts = self.env['hr.department'].sudo().search([
                    ('company_id', '=', rec.company_id.id), ('active', '=', True),
                ], order='name')
                relation_options['hr.department'] = [{'id': d.id, 'name': d.name} for d in depts]
            if 'tp_safe_colleagues' in rel_models:
                emps = self.env['hr.employee'].sudo().search([
                    ('company_id', '=', rec.company_id.id), ('active', '=', True),
                    ('user_id', '!=', False), ('user_id.active', '=', True), ('user_id.share', '=', False),
                ], order='name')
                seen_u = set()
                cols = []
                for ce in emps:
                    if ce.user_id.id not in seen_u:
                        seen_u.add(ce.user_id.id)
                        cols.append({'id': ce.user_id.id, 'name': ce.name, 'department': ce.department_id.name if ce.department_id else ''})
                relation_options['tp_safe_colleagues'] = cols
            if 'project.project' in rel_models:
                projs = self.env['project.project'].search([('tp_managed', '=', True)], order='name', limit=200)
                relation_options['project.project'] = [
                    {'id': p.id, 'name': f'{p.tp_code} · {p.name}' if p.tp_code else p.name} for p in projs
                ]
            if 'own_equipment' in rel_models:
                relation_options['own_equipment'] = self.tp_my_equipment_options()

        # Top 4-question summary for immediate executive clarity
        active_due = rec.execution_due_at if (rec.approval_state == 'approved' and rec.execution_state in ('pending', 'in_progress')) else rec.due_at
        if rec.approval_state == 'pending':
            waiting_names = ', '.join(rec.current_approver_ids.sudo().mapped('name')) or 'Chờ phân công / Trưởng phòng'
            waiting_for = f'{rec.current_step_name}: {waiting_names}' if rec.current_step_name else waiting_names
            if approve_needs_admin_choice:
                next_step_text = 'Sau bước này cần chọn Admin xử lý bước tiếp theo'
            else:
                nxt_steps = rec.step_ids.filtered(
                    lambda s: s.request_version == active_cycle_ver and s.state == 'waiting',
                ).sorted(lambda s: (s.sequence, s.id))
                if nxt_steps:
                    ns = nxt_steps[0]
                    if ns.approver_rule in ADMIN_LEVEL_RULES and not ns.eligible_user_ids:
                        next_step_text = 'Trưởng phòng chọn admin khi chuyển/duyệt'
                    else:
                        next_step_text = ns.name
                elif rec.type_id.requires_execution:
                    next_step_text = 'Chuyển thực hiện sau phê duyệt'
                else:
                    next_step_text = 'Hoàn tất phê duyệt'
        elif rec.approval_state == 'approved' and rec.execution_state in ('pending', 'in_progress'):
            exec_names = rec.assigned_executor_id.sudo().name if rec.assigned_executor_id else (', '.join(rec.executor_user_ids.sudo().mapped('name')) or 'Bộ phận thực hiện')
            waiting_for = f'Thực hiện: {exec_names}'
            next_step_text = 'Hoàn thành thực hiện'
        elif rec.approval_state == 'approved' and rec.financial_settlement_state == 'pending_disbursement':
            waiting_for = 'Bộ phận tài chính đối chiếu chứng từ thực chi'
            next_step_text = 'Xác nhận chứng từ thực chi'
        elif rec.approval_state in ('draft', 'returned'):
            waiting_for = f'Người gửi ({rec.requester_name_snap or rec.requester_user_id.sudo().name})'
            next_step_text = 'Gửi phê duyệt'
        else:
            waiting_for = 'Đã kết thúc quy trình duyệt'
            next_step_text = rec._tp_status_label()

        is_bookmarked = bool(self.env['tp.request.bookmark'].search_count([
            ('user_id', '=', uid), ('request_id', '=', rec.id),
        ]))
        cat = rec.category or DEFAULT_CATEGORY_BY_HANDLER.get(rec.handler_kind, 'admin')

        return {
            'id': rec.id,
            'code': rec.code,
            'title': rec.title,
            'type_id': rec.type_id.id,
            'type_code': rec.type_id.code,
            'type_name': rec.type_id.name,
            'type_icon': rec.type_id.icon,
            'type_color': rec.type_id.color,
            'type_guidance': rec.type_id.guidance or '',
            'category': cat,
            'category_label': CATEGORY_LABELS.get(cat, cat),
            'handler_kind': rec.handler_kind,
            'type_config_version': rec.type_config_version,
            'published_version': cur_pub_ver,
            'version': rec.version,
            'is_bookmarked': is_bookmarked,
            'summary_4q': {
                'who_sent': rec.requester_name_snap or rec.requester_user_id.sudo().name,
                'who_meta': ' · '.join(x for x in (
                    rec.requester_code_snap,
                    rec.department_name_snap or (rec.department_id.sudo().name if rec.department_id else ''),
                    format_dt_local(rec.submitted_at or rec.create_date),
                ) if x),
                'waiting_for': waiting_for,
                'deadline': format_dt_local(active_due) if active_due else 'Không giới hạn SLA',
                'is_overdue': bool(rec.is_overdue),
                'next_step': next_step_text,
            },
            'custom_fields_schema': effective_schema,
            'custom_values': custom_values,
            'custom_fields_view': custom_fields_view,
            'schema_mismatch': schema_mismatch,
            'relation_options': relation_options,
            'completed_at': format_dt_local(rec.completed_at),
            'description': rec.description or '',
            'priority': rec.priority,
            'priority_label': PRIORITY_LABELS.get(rec.priority, rec.priority),
            'needed_date': rec.needed_date.isoformat() if rec.needed_date else '',
            'needed_date_display': format_date_vn(rec.needed_date),
            'project_id': rec.project_id.id or False,
            'project_display': project_display,
            'requester': {
                'user_id': rec.requester_user_id.id,
                'name': rec.requester_name_snap or rec.requester_user_id.sudo().name,
                'employee_code': rec.requester_code_snap or '',
                'department_name': rec.department_name_snap or (rec.department_id.sudo().name if rec.department_id else ''),
                'avatar_url': rec._tp_avatar_for_record(user_rec=rec.requester_user_id, emp_rec=emp_sudo, uid_val=rec.requester_user_id.id),
            },
            'approval_state': rec.approval_state,
            'approval_state_label': STATE_LABELS.get(rec.approval_state, rec.approval_state),
            'execution_state': rec.execution_state,
            'execution_state_label': EXEC_LABELS.get(rec.execution_state, rec.execution_state),
            'requires_execution': bool(rec.type_id.requires_execution),
            'submitted_at': format_dt_local(rec.submitted_at),
            'approved_at': format_dt_local(rec.approved_at),
            'created_at': format_dt_local(rec.create_date),
            'due_at': format_dt_local(rec.due_at),
            'execution_due_at': format_dt_local(rec.execution_due_at),
            'execution_started_at': format_dt_local(rec.execution_started_at),
            'execution_done_at': format_dt_local(rec.execution_done_at),
            'is_overdue': rec.is_overdue,
            'current_step_name': rec.current_step_name or '',
            'current_approvers': [{'id': u.id, 'name': u.name} for u in rec.current_approver_ids.sudo()],
            'executors': [{'id': u.id, 'name': u.name} for u in rec.executor_user_ids.sudo()],
            'assigned_executor': rec.assigned_executor_id.sudo().name if rec.assigned_executor_id else '',
            'followers': [{
                'id': u.id,
                'name': u.name,
                'avatar_url': rec._tp_avatar_for_record(user_rec=u, uid_val=u.id),
                'source': rec._tp_load_json_dict(rec.follower_meta_json).get(str(u.id), 'manual'),
                'source_label': FOLLOWER_SOURCE_LABELS.get(
                    rec._tp_load_json_dict(rec.follower_meta_json).get(str(u.id), 'manual'),
                    'Chọn thêm',
                ),
            } for u in rec.follower_user_ids.sudo()],
            'return_reason': rec.return_reason or '',
            'reject_reason': rec.reject_reason or '',
            'withdraw_reason': rec.withdraw_reason or '',
            'execution_result': rec.execution_result or '',
            'execution_cancel_reason': rec.execution_cancel_reason or '',
            'source_request_code': rec.source_request_id.code if rec.source_request_id else '',
            'source_request_id': rec.source_request_id.id or False,
            # Domain fields
            'attendance': {
                'work_date': rec.att_work_date.isoformat() if rec.att_work_date else '',
                'work_date_display': format_date_vn(rec.att_work_date),
                'requested_in': _clock_str(rec.att_requested_in),
                'requested_out': _clock_str(rec.att_requested_out) if rec.att_requested_out else '',
                'current_in': rec.att_current_in or '—',
                'current_out': rec.att_current_out or '—',
                'supplement_kind': rec.att_supplement_kind or 'missing_out',
                'supplement_kind_label': dict(ATT_SUPPLEMENT_KINDS).get(rec.att_supplement_kind, ''),
                'correction_code': rec.attendance_correction_id.sudo().name if rec.attendance_correction_id else '',
            },
            'equipment': {
                'equipment_id': rec.equipment_id.id or False,
                'equipment_name': rec.equipment_name_snap or (rec.equipment_id.sudo().display_name if rec.equipment_id else ''),
                'category_id': rec.equipment_category_id.id or False,
                'category_name': rec.equipment_category_id.sudo().name if rec.equipment_category_id else '',
                'quantity': rec.equipment_quantity,
                'desired_spec': rec.equipment_desired_spec or '',
                'issue_detail': rec.equipment_issue_detail or '',
                'fulfilled_equipment_name': rec.fulfilled_equipment_id.sudo().display_name if rec.fulfilled_equipment_id else '',
                'old_equipment_condition_label': dict(OLD_EQUIP_CONDITIONS).get(rec.old_equipment_condition, ''),
                'eligible_stock': eligible_stock,
                'old_conditions': [{'key': k, 'label': v} for k, v in OLD_EQUIP_CONDITIONS],
                'has_repair': bool(rec.equipment_repair_id),
                'has_proposal': bool(rec.equipment_proposal_id),
            },
            'it_support': {
                'category': rec.it_category or '',
                'category_label': dict(IT_CATEGORIES).get(rec.it_category, ''),
                'device_id': rec.it_device_id.id or False,
                'device_name': rec.it_device_id.sudo().display_name if rec.it_device_id else '',
                'impact': rec.it_urgency_impact or 'self',
                'impact_label': dict(IT_IMPACTS).get(rec.it_urgency_impact, ''),
            },
            'leave_trip': {
                'leave_kind': rec.leave_kind or 'annual',
                'leave_kind_label': dict(LEAVE_KINDS).get(rec.leave_kind, ''),
                'leave_unit': rec.leave_unit or 'full_day',
                'leave_unit_label': dict(LEAVE_UNITS).get(rec.leave_unit or 'full_day', 'Cả ngày'),
                'date_from': rec.leave_date_from.isoformat() if rec.leave_date_from else '',
                'date_from_display': format_date_vn(rec.leave_date_from),
                'date_to': rec.leave_date_to.isoformat() if rec.leave_date_to else '',
                'date_to_display': format_date_vn(rec.leave_date_to),
                'days_count': rec.leave_days_count or 0.0,
                'duration_hours': rec.leave_duration_hours or 0.0,
                'workdays_detail': rec._tp_load_json_dict(rec.leave_workdays_detail_json),
                'handover_employee_id': rec.leave_handover_employee_id.id or False,
                'handover_employee_name': rec.leave_handover_employee_id.sudo().name if rec.leave_handover_employee_id else '',
                'handover_note': rec.leave_handover_note or '',
                'trip_kind': rec.trip_kind or 'business_trip',
                'trip_kind_label': dict(TRIP_KINDS).get(rec.trip_kind or 'business_trip', 'Công tác'),
                'trip_destination': rec.trip_destination or '',
                'trip_transport': rec.trip_transport or '',
            },
            'late_arrival': {
                'date': rec.late_date.isoformat() if rec.late_date else '',
                'date_display': format_date_vn(rec.late_date),
                'schedule_start': rec.late_schedule_start or '',
                'expected_time': rec.late_expected_time or '',
                'minutes': rec.late_minutes or 0,
                'is_retroactive': bool(rec.late_is_retroactive),
                'schedule_note': rec.late_schedule_note or '',
            },
            'early_leave': {
                'date': rec.early_date.isoformat() if rec.early_date else '',
                'date_display': format_date_vn(rec.early_date),
                'schedule_end': rec.early_schedule_end or '',
                'expected_time': rec.early_expected_time or '',
                'minutes': rec.early_minutes or 0,
                'is_retroactive': bool(rec.early_is_retroactive),
                'schedule_note': rec.early_schedule_note or '',
            },
            'overtime': {
                'date': rec.ot_date.isoformat() if rec.ot_date else '',
                'date_display': format_date_vn(rec.ot_date),
                'time_from': rec.ot_time_from or '',
                'time_to': rec.ot_time_to or '',
                'planned_minutes': rec.ot_planned_minutes or 0,
                'planned_hours': rec.ot_planned_hours or 0.0,
                'work_content': rec.ot_work_content or '',
            },
            'shift_swap': {
                'swap_kind': rec.swap_kind or 'shift_swap',
                'swap_kind_label': dict(SWAP_KINDS).get(rec.swap_kind or 'shift_swap', 'Đổi ca'),
                'from_date': rec.swap_from_date.isoformat() if rec.swap_from_date else '',
                'from_date_display': format_date_vn(rec.swap_from_date),
                'to_date': rec.swap_to_date.isoformat() if rec.swap_to_date else '',
                'to_date_display': format_date_vn(rec.swap_to_date),
                'from_shift': rec.swap_from_shift or '',
                'to_shift': rec.swap_to_shift or '',
            },
            'attendance_routing': {
                'direct_manager_name': rec.direct_manager_employee_id.sudo().name if rec.direct_manager_employee_id else '',
                'direct_manager_source': rec.direct_manager_source or '',
                'direct_manager_source_label': dict(DIRECT_MANAGER_SOURCES).get(rec.direct_manager_source, ''),
                'direct_manager_warning': rec.direct_manager_warning or '',
                'decided_summary': rec._tp_decided_summary(),
                'is_any_one_attendance': rec.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS,
                'time_summary': rec._tp_attendance_time_summary(),
                'related_date': rec._tp_affected_attendance_range()[0].isoformat() if rec._tp_affected_attendance_range()[0] else '',
                'attendance_link_url': '/app/cham-cong/cua-toi' if is_owner else '/app/cham-cong/bang-cong',
                'attendance_link_label': 'Xem ngày công của tôi' if is_owner else 'Xem bảng chấm công',
                'request_module_url': f'/app/de-nghi/ho-so/{rec.id}',
                'effect_summary': rec._tp_attendance_effect_summary(),
            },
            'expense': {
                'expense_kind': rec.expense_kind or 'advance',
                'expense_kind_label': dict(EXPENSE_KINDS).get(rec.expense_kind, ''),
                'requested_amount': (rec.requested_amount or 0.0) if rec._tp_can_view_money() else 0.0,
                'currency_symbol': rec.currency_id.symbol or '₫',
                'beneficiary_note': (rec.beneficiary_note or '') if rec._tp_can_view_money() else '',
                'settlement_state': rec.financial_settlement_state or 'not_applicable',
                'settlement_state_label': dict(FINANCIAL_SETTLEMENT_STATES).get(rec.financial_settlement_state, ''),
                'voucher_ref': (rec.voucher_ref or '') if rec._tp_can_view_money() else '',
                'settlement_confirmed_by': rec.settlement_confirmed_by_id.sudo().name if rec.settlement_confirmed_by_id else '',
                'settlement_confirmed_at': format_dt_local(rec.settlement_confirmed_at),
                'settlement_note': (rec.settlement_note or '') if rec._tp_can_view_money() else '',
                'redacted': not rec._tp_can_view_money(),
            },
            'steps': steps,
            'approver_progress': {
                'total': total_progress_approvers,
                'decided': decided_progress_approvers,
                'steps': approver_progress_steps,
            },
            'approver_comments': approver_comments,
            'route_preview': route_preview,
            'attachments': attachments,
            'comments': comments,
            'history': history,
            'linked_records': linked_records,
            'transfer_candidates': transfer_candidates,
            'forward_candidates': forward_candidates,
            'follower_candidates': follower_candidates,
            'route': route_info,
            'choice_options': choice_options,
            'permissions': {
                'is_owner': is_owner,
                'is_manager': is_mgr,
                'is_system_admin': is_system_admin,
                'can_edit': can_edit,
                'can_submit': can_submit,
                'can_withdraw': can_withdraw,
                'can_approve': can_approve,
                'can_return': can_return,
                'can_reject': can_reject,
                'can_escalate': can_escalate,
                'can_forward': can_forward,
                'can_edit_followers': can_edit_followers,
                'follower_edit_policy': rec.type_id.follower_edit_policy or 'requester_and_approvers',
                'require_note_on_approve': bool(rec.type_id.require_note_on_approve),
                'require_note_on_forward': bool(rec.type_id.require_note_on_forward),
                'forward_depth': rec.forward_depth or 0,
                'can_intervene': can_intervene,
                'can_intervene_reject': bool(can_intervene and cur_step and cur_step.can_reject and rec.type_id.allow_reject),
                'can_intervene_return': bool(can_intervene and cur_step and cur_step.can_return),
                'approve_needs_admin_choice': approve_needs_admin_choice,
                'can_execute': can_execute,
                'can_clone': can_clone,
                'can_transfer': can_transfer,
                'can_invalidate': can_invalidate,
                'can_confirm_settlement': can_confirm_settlement,
                'can_create_task': can_create_task,
                'can_upload_attachment': bool(can_edit or can_execute or can_confirm_settlement),
                'is_equipment_admin': is_eq_admin,
            },
        }

    @api.model
    def tp_post_comment(self, request_id, body):
        """Post a plain discussion comment. Comments NEVER change approval or execution state."""
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy hồ sơ đề nghị.'))
        try:
            rec.check_access('read')
        except AccessError as exc:
            raise AccessError(_('Bạn không có quyền truy cập hồ sơ đề nghị này.')) from exc
        text = (body or '').strip()
        if not text:
            raise UserError(_('Nhập nội dung trao đổi trước khi gửi.'))
        recipients = (rec.requester_user_id | rec.current_approver_ids | rec.assigned_executor_id | rec.follower_user_ids) - self.env.user
        recipients = active_internal_users(recipients, company=rec.company_id)
        msg = internal(rec).with_context(mail_notify_noemail=True, mail_post_autofollow=False).message_post(
            body=Markup('<p>%s</p>') % escape(text),
            author_id=self.env.user.partner_id.id,
            message_type='comment',
            subtype_xmlid='mail.mt_comment',
            partner_ids=recipients.mapped('partner_id').ids,
        )
        if msg and recipients:
            Notif = self.env['mail.notification'].sudo()
            existing_pids = set(msg.sudo().notification_ids.mapped('res_partner_id').ids)
            notif_vals = [
                {
                    'mail_message_id': msg.id,
                    'res_partner_id': u.partner_id.id,
                    'notification_type': 'inbox',
                    'notification_status': 'sent',
                    'is_read': False,
                }
                for u in recipients.sudo()
                if u.partner_id and u.partner_id.id not in existing_pids
            ]
            if notif_vals:
                Notif.create(notif_vals)
            rec._tp_push_request_bus(recipients, 'commented')
        return True

    @api.model
    def tp_request_bell_data(self, limit=8):
        """Lightweight summary of unread & recent tp.request inbox notifications for the Navbar Bell."""
        user = self.env.user
        partner = user.partner_id
        company = self.env.company
        if not partner or user.share:
            return {'unread_count': 0, 'items': []}

        Notif = self.env['mail.notification'].sudo()
        notifs = Notif.search([
            ('res_partner_id', '=', partner.id),
            ('mail_message_id.model', '=', 'tp.request'),
            ('mail_message_id.res_id', '>', 0),
        ], order='is_read asc, id desc', limit=60)
        if not notifs:
            return {'unread_count': 0, 'items': []}

        req_ids = list({n.mail_message_id.res_id for n in notifs if n.mail_message_id.res_id})
        accessible_reqs = self.search([
            ('id', 'in', req_ids),
            ('company_id', '=', company.id),
        ])
        req_by_id = {r.id: r for r in accessible_reqs}

        seen_req_ids = set()
        unread_req_ids = set()
        items = []
        max_items = max(1, min(15, int(limit or 8)))
        for n in notifs:
            msg = n.mail_message_id
            rec = req_by_id.get(msg.res_id)
            if not rec:
                continue
            if not n.is_read:
                unread_req_ids.add(rec.id)
            if rec.id in seen_req_ids or len(items) >= max_items:
                continue
            seen_req_ids.add(rec.id)
            is_att = rec.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS
            items.append({
                'id': n.id,
                'request_id': rec.id,
                'code': rec.code or '',
                'title': rec.title or '',
                'subject': msg.subject or ('Bình luận mới' if msg.message_type == 'comment' else rec.type_id.sudo().name),
                'date_display': format_dt_local(msg.date),
                'is_unread': not n.is_read,
                'is_attendance': is_att,
                'url': f'/app/cham-cong/yeu-cau?don={rec.id}' if is_att else f'/app/de-nghi/ho-so/{rec.id}',
            })
        return {
            'unread_count': len(unread_req_ids),
            'items': items,
        }

    @api.model
    def tp_mark_request_bell_read(self, request_id=0):
        """Mark unread tp.request Bell notifications read for the current user."""
        partner = self.env.user.partner_id
        if not partner:
            return {'ok': True}
        dom = [
            ('res_partner_id', '=', partner.id),
            ('mail_message_id.model', '=', 'tp.request'),
            ('is_read', '=', False),
        ]
        if int(request_id or 0) > 0:
            dom.append(('mail_message_id.res_id', '=', int(request_id)))
        notifs = self.env['mail.notification'].sudo().search(dom)
        if notifs:
            notifs.write({'is_read': True})
        return {'ok': True}

    @api.model
    def _tp_handle_locked_approver(self, locked_user, reason=''):
        """Safeguard pending requests when an approver's account is locked."""
        if not locked_user:
            return 0
        pending_reqs = self.sudo().search([
            ('approval_state', '=', 'pending'),
            ('current_approver_ids', 'in', [locked_user.id]),
        ])
        if not pending_reqs:
            return 0
        handled = 0
        for rec in pending_reqs:
            remaining = rec.current_approver_ids - locked_user
            sys_admins = original_admin_users(self.env, company=rec.company_id) - locked_user - rec.requester_user_id
            if remaining:
                internal(rec).write({'current_approver_ids': [Command.set(remaining.ids)]})
                rec._tp_record_history(
                    'reroute',
                    state_before='pending',
                    state_after='pending',
                    note=_('Gỡ người duyệt %s khỏi danh sách chờ do tài khoản bị khóa.', locked_user.name),
                )
            else:
                fallback = sys_admins
                vals = {
                    'route_needs_review': True,
                    'routing_alert_at': fields.Datetime.now(),
                }
                if fallback:
                    vals['current_approver_ids'] = [Command.set(fallback.ids)]
                internal(rec).write(vals)
                rec._tp_record_history(
                    'reroute',
                    state_before='pending',
                    state_after='pending',
                    note=_('Người duyệt %s bị khóa tài khoản; hồ sơ được chuyển cảnh báo tới Admin hệ thống để xử lý.', locked_user.name),
                )
                if fallback:
                    rec._tp_notify_internal(
                        fallback,
                        _('Đề nghị cần xử lý do người duyệt bị khóa tài khoản'),
                        _('Hồ sơ %(code)s ("%(title)s") đang chờ %(locked)s duyệt; tài khoản người duyệt vừa bị khóa.',
                          code=rec.code, title=rec.title, locked=locked_user.name),
                        event_type='pending_approval',
                    )
            handled += 1
        return handled

    # ------------------------------------------------------------------ Admin Console RPCs
    @api.model
    def tp_admin_data(self):
        require_request_manager(self.env)
        company = self.env.company
        types = self.env['tp.request.type'].with_context(active_test=False).search([], order='sequence, id')
        rows = []
        for t in types:
            readiness = t._tp_readiness_info(company=company)
            warnings = readiness['warnings']
            cat = t.category or DEFAULT_CATEGORY_BY_HANDLER.get(t.handler_kind, 'admin')
            rows.append({
                'id': t.id,
                'code': t.code,
                'name': t.name,
                'category': cat,
                'category_label': CATEGORY_LABELS.get(cat, cat),
                'description': t.description or '',
                'guidance': t.guidance or '',
                'icon': t.icon or 'assignment',
                'color': t.color or '#2563EB',
                'sequence': t.sequence,
                'active': t.active,
                'config_version': t.config_version,
                'published_version': t.published_version or t.config_version or 1,
                'has_draft_changes': bool(t.has_draft_changes),
                'readiness': readiness,
                'handler_kind': t.handler_kind,
                'handler_label': HANDLER_LABELS.get(t.handler_kind, t.handler_kind),
                'submitter_scope': t.submitter_scope,
                'allowed_department_ids': t.allowed_department_ids.ids,
                'allowed_user_ids': t.allowed_user_ids.ids,
                'require_reason': t.require_reason,
                'require_attachment': t.require_attachment,
                'allow_attachment': t.allow_attachment,
                'max_attachments': t.max_attachments,
                'require_needed_date': t.require_needed_date,
                'show_project_field': t.show_project_field,
                'allow_reject': t.allow_reject,
                'allow_return': t.allow_return,
                'allow_withdraw': t.allow_withdraw,
                'allow_forward': bool(t.allow_forward and t.handler_kind != 'attendance_correction'),
                'allow_recall_to_draft': bool(t.allow_recall_to_draft),
                'allow_duplicate': bool(t.allow_duplicate),
                'allow_approved_amount': bool(t.allow_approved_amount),
                'require_note_on_approve': t.require_note_on_approve,
                'require_note_on_forward': t.require_note_on_forward,
                'default_follower_user_ids': t.default_follower_user_ids.ids,
                'follower_edit_policy': t.follower_edit_policy or 'requester_and_approvers',
                'follower_rules': [{
                    'id': fr.id,
                    'department_id': fr.department_id.id,
                    'user_ids': fr.user_ids.ids,
                } for fr in t.follower_rule_ids.sorted(lambda r: (r.sequence, r.id))],
                'sla_hours': t.sla_hours,
                'default_priority': t.default_priority,
                'requires_execution': t.requires_execution,
                'executor_mode': t.executor_mode,
                'executor_user_ids': t.executor_user_ids.ids,
                'executor_department_id': t.executor_department_id.id or False,
                'request_count': t.request_count,
                'is_config_ready': readiness['ready'],
                'warnings': warnings,
                'fields': t._tp_serialize_fields(t.field_ids.with_context(active_test=False)),
                'steps': [{
                    'id': s.id,
                    'sequence': s.sequence,
                    'name': s.name,
                    'approver_rule': s.approver_rule,
                    'approver_user_ids': s.approver_user_ids.ids,
                    'approval_policy': s.approval_policy,
                    'sla_hours': s.sla_hours,
                    'can_return': s.can_return,
                    'can_reject': s.can_reject,
                } for s in t.step_ids.sorted(lambda x: (x.sequence, x.id))],
            })

        users = self.env['res.users'].sudo().search([
            ('active', '=', True), ('share', '=', False), ('company_ids', 'in', company.id),
        ], order='name')
        user_opts = [{'id': u.id, 'name': u.name} for u in users if u.has_group('base.group_user')]
        depts = self.env['hr.department'].sudo().search([('company_id', '=', company.id), ('active', '=', True)], order='name')
        dept_opts = [{'id': d.id, 'name': d.name, 'manager_name': d.manager_id.name if d.manager_id else ''} for d in depts]

        return {
            'types': rows,
            'users': user_opts,
            'departments': dept_opts,
            'categories': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
            'custom_field_types': [{'key': k, 'label': v} for k, v in CUSTOM_FIELD_TYPES],
            'safe_relation_models': [{'key': k, 'label': v} for k, v in SAFE_RELATION_MODELS],
            'handler_kinds': [{'key': k, 'label': v} for k, v in HANDLER_KINDS],
            'submitter_scopes': [{'key': k, 'label': v} for k, v in SUBMITTER_SCOPES],
            'approver_rules': [{'key': k, 'label': v} for k, v in APPROVER_RULES if k in TYPE_APPROVER_RULE_KEYS],
            'approval_policies': [{'key': k, 'label': v} for k, v in APPROVAL_POLICIES],
            'follower_edit_policies': [{'key': k, 'label': v} for k, v in FOLLOWER_EDIT_POLICIES],
            'executor_modes': [{'key': k, 'label': v} for k, v in EXECUTOR_MODES],
            'priorities': [{'key': k, 'label': v} for k, v in PRIORITIES],
        }

    @api.model
    def tp_admin_save_type(self, payload):
        require_request_manager(self.env)
        payload = payload or {}
        type_id = payload.get('id')
        code = (payload.get('code') or '').strip().upper()
        name = (payload.get('name') or '').strip()
        if not code or not name:
            raise ValidationError(_('Vui lòng nhập đầy đủ Mã loại và Tên loại đề nghị.'))

        steps_payload = payload.get('steps') or []
        step_cmds = [Command.clear()]
        for idx, s in enumerate(steps_payload, start=1):
            sname = (s.get('name') or '').strip()
            if not sname:
                raise ValidationError(_('Bước duyệt %s chưa có tên.', idx))
            uids = [int(x) for x in (s.get('approver_user_ids') or []) if str(x).isdigit()]
            step_cmds.append(Command.create({
                'sequence': int(s.get('sequence') or idx * 10),
                'name': sname,
                'approver_rule': s.get('approver_rule') or 'specific_users',
                'approver_user_ids': [Command.set(uids)],
                'approval_policy': s.get('approval_policy') if s.get('approval_policy') in ('any_one', 'all_required') else 'any_one',
                'sla_hours': float(s.get('sla_hours') or 24.0),
                'can_return': bool(s.get('can_return', True)),
                'can_reject': bool(s.get('can_reject', True)),
            }))

        h_kind = payload.get('handler_kind') or 'general'
        cat = payload.get('category') if payload.get('category') in CATEGORY_LABELS else DEFAULT_CATEGORY_BY_HANDLER.get(h_kind, 'admin')
        def_fids = [int(x) for x in (payload.get('default_follower_user_ids') or []) if str(x).isdigit()]
        f_policy = (
            payload.get('follower_edit_policy')
            if payload.get('follower_edit_policy') in dict(FOLLOWER_EDIT_POLICIES)
            else 'requester_and_approvers'
        )
        vals = {
            'code': code,
            'name': name,
            'category': cat,
            'description': (payload.get('description') or '').strip() or False,
            'guidance': (payload.get('guidance') or '').strip() or False,
            'icon': (payload.get('icon') or 'assignment').strip(),
            'color': (payload.get('color') or '#2563EB').strip(),
            'sequence': int(payload.get('sequence') or 50),
            'handler_kind': h_kind,
            'submitter_scope': payload.get('submitter_scope') or 'all_internal',
            'allowed_department_ids': [Command.set([int(x) for x in (payload.get('allowed_department_ids') or []) if str(x).isdigit()])],
            'allowed_user_ids': [Command.set([int(x) for x in (payload.get('allowed_user_ids') or []) if str(x).isdigit()])],
            'require_reason': bool(payload.get('require_reason', True)),
            'require_attachment': bool(payload.get('require_attachment', False)),
            'allow_attachment': bool(payload.get('allow_attachment', True)),
            'max_attachments': int(payload.get('max_attachments') or 10),
            'require_needed_date': bool(payload.get('require_needed_date', False)),
            'show_project_field': bool(payload.get('show_project_field', False)),
            'allow_reject': bool(payload.get('allow_reject', True)),
            'allow_return': bool(payload.get('allow_return', True)),
            'allow_withdraw': bool(payload.get('allow_withdraw', True)),
            'allow_forward': bool(payload.get('allow_forward', True)) and h_kind != 'attendance_correction',
            'allow_recall_to_draft': bool(payload.get('allow_recall_to_draft', True)),
            'allow_duplicate': bool(payload.get('allow_duplicate', True)),
            'allow_approved_amount': bool(payload.get('allow_approved_amount', False)),
            'require_note_on_approve': bool(payload.get('require_note_on_approve', False)),
            'require_note_on_forward': bool(payload.get('require_note_on_forward', False)),
            'default_follower_user_ids': [Command.set(def_fids)],
            'follower_edit_policy': f_policy,
            'sla_hours': float(payload.get('sla_hours') or 24.0),
            'default_priority': payload.get('default_priority') or 'normal',
            'requires_execution': bool(payload.get('requires_execution', False)),
            'executor_mode': payload.get('executor_mode') or ('admin_group' if payload.get('requires_execution') else 'none'),
            'executor_user_ids': [Command.set([int(x) for x in (payload.get('executor_user_ids') or []) if str(x).isdigit()])],
            'executor_department_id': int(payload['executor_department_id']) if payload.get('executor_department_id') else False,
            'step_ids': step_cmds,
        }
        if 'follower_rules' in payload:
            frule_cmds = [Command.clear()]
            seen_depts = set()
            for ridx, fr in enumerate(payload.get('follower_rules') or [], start=1):
                if not isinstance(fr, dict) or not fr.get('department_id'):
                    continue
                try:
                    did = int(fr['department_id'])
                except (TypeError, ValueError):
                    continue
                if did in seen_depts:
                    continue
                seen_depts.add(did)
                ruids = [int(x) for x in (fr.get('user_ids') or []) if str(x).isdigit()]
                if ruids:
                    frule_cmds.append(Command.create({
                        'sequence': ridx * 10,
                        'department_id': did,
                        'user_ids': [Command.set(ruids)],
                    }))
            vals['follower_rule_ids'] = frule_cmds
        TypeModel = self.env['tp.request.type'].with_context(active_test=False)
        if type_id:
            rec = TypeModel.browse(int(type_id)).exists()
            if not rec:
                raise UserError(_('Không tìm thấy loại đề nghị.'))
            rec.write(vals)
        else:
            rec = TypeModel.create(vals)

        if 'fields' in payload:
            self._tp_sync_type_fields(rec, payload.get('fields') or [])
        if payload.get('publish', True):
            rec.action_publish_config()
        elif 'fields' in payload:
            rec._tp_mark_draft_changed()
        return {
            'ok': True,
            'id': rec.id,
            'config_version': rec.config_version,
            'published_version': rec.published_version,
            'has_draft_changes': rec.has_draft_changes,
        }

    def _tp_sync_type_fields(self, rtype, fields_payload):
        """Sync ordered custom fields safely (archiving rather than deleting fields of used types)."""
        FieldModel = self.env['tp.request.type.field'].with_context(active_test=False)
        existing_map = {f.id: f for f in rtype.field_ids.with_context(active_test=False)}
        kept_ids = set()
        for idx, fdata in enumerate(fields_payload, start=1):
            fid = fdata.get('id')
            fcode = (fdata.get('code') or '').strip().lower()
            flabel = (fdata.get('label') or '').strip()
            if not fcode or not flabel:
                raise ValidationError(_('Trường dữ liệu thứ %s phải có Mã trường và Nhãn hiển thị.', idx))
            opts = fdata.get('options')
            opts_json = json.dumps(opts, ensure_ascii=False) if isinstance(opts, list) else (fdata.get('selection_options_json') or '[]')
            cond = fdata.get('visible_condition')
            cond_json = json.dumps(cond, ensure_ascii=False) if isinstance(cond, dict) and cond else (fdata.get('visible_condition_json') or False)
            fvals = {
                'type_id': rtype.id,
                'section_name': (fdata.get('section_name') or 'Thông tin bổ sung').strip(),
                'sequence': int(fdata.get('sequence') or idx * 10),
                'code': fcode,
                'label': flabel,
                'help_text': (fdata.get('help_text') or '').strip() or False,
                'placeholder': (fdata.get('placeholder') or '').strip() or False,
                'field_type': fdata.get('field_type') or 'char',
                'relation_model': fdata.get('relation_model') or False,
                'selection_options_json': opts_json,
                'default_value': (fdata.get('default_value') or '').strip() or False,
                'required': bool(fdata.get('required', False)),
                'filled_by': fdata.get('filled_by') if fdata.get('filled_by') in ('requester', 'approver_step', 'executor') else 'requester',
                'step_sequence': max(0, int(fdata.get('step_sequence') or 0)),
                'visible_condition_json': cond_json,
                'active': bool(fdata.get('active', True)),
            }
            if fid and int(fid) in existing_map:
                existing_map[int(fid)].write(fvals)
                kept_ids.add(int(fid))
            else:
                created = FieldModel.create(fvals)
                kept_ids.add(created.id)
        for fid, fobj in existing_map.items():
            if fid not in kept_ids:
                if rtype.request_count > 0:
                    fobj.write({'active': False})
                else:
                    fobj.unlink()

    @api.model
    def tp_admin_publish_type(self, type_id):
        require_request_manager(self.env)
        rec = self.env['tp.request.type'].with_context(active_test=False).browse(int(type_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy loại đề nghị.'))
        rec.action_publish_config()
        return {
            'ok': True,
            'id': rec.id,
            'published_version': rec.published_version,
            'has_draft_changes': False,
        }

    @api.model
    def tp_admin_toggle_type(self, type_id, active):
        require_request_manager(self.env)
        rec = self.env['tp.request.type'].with_context(active_test=False).browse(int(type_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy loại đề nghị.'))
        rec.write({'active': bool(active)})
        return {'ok': True, 'active': rec.active}


class TpRequestStep(models.Model):
    _name = 'tp.request.step'
    _table = 'tp_buoc_duyet_yeu_cau'
    _description = 'Bước duyệt thực tế của hồ sơ đề nghị'
    _order = 'request_id, request_version, sequence, id'

    request_id = fields.Many2one('tp.request', string='Hồ sơ đề nghị', required=True, ondelete='cascade', index=True, readonly=True)
    company_id = fields.Many2one(related='request_id.company_id', store=True, index=True, readonly=True)
    sequence = fields.Integer(string='Thứ tự', required=True, readonly=True)
    name = fields.Char(string='Tên bước duyệt', required=True, readonly=True)
    approver_rule = fields.Selection(APPROVER_RULES, string='Quy tắc', readonly=True)
    approval_policy = fields.Selection(APPROVAL_POLICIES, string='Cơ chế duyệt', default='any_one', readonly=True)
    eligible_user_ids = fields.Many2many(
        'res.users', 'tp_lk_buoc_duyet_yeu_cau_nguoi_duyet', 'step_id', 'user_id',
        string='Người được phép duyệt', readonly=True,
    )
    state = fields.Selection(STEP_STATES, string='Trạng thái bước', default='waiting', required=True, readonly=True, index=True)
    activated_at = fields.Datetime(string='Thời điểm bắt đầu chờ', readonly=True, copy=False)
    sla_hours = fields.Float(string='Hạn (giờ)', readonly=True)
    due_at = fields.Datetime(string='Hạn xử lý', readonly=True)
    decided_by_id = fields.Many2one('res.users', string='Người đã quyết định', readonly=True, ondelete='restrict')
    decided_at = fields.Datetime(string='Thời điểm quyết định', readonly=True)
    decision_note = fields.Text(string='Nhận xét / lý do', readonly=True)
    request_version = fields.Integer(string='Phiên bản hồ sơ', default=1, readonly=True)
    can_return = fields.Boolean(default=True, readonly=True)
    can_reject = fields.Boolean(default=True, readonly=True)
    transferred = fields.Boolean(string='Đã chuyển giao', default=False, readonly=True)
    decision_mode = fields.Selection(STEP_DECISION_MODES, string='Cách quyết định', readonly=True)
    decision_ids = fields.One2many('tp.request.step.decision', 'step_id', string='Quyết định từng người', copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self) and not is_bridge(self):
            raise AccessError(_('Bước duyệt chỉ được tạo tự động khi gửi hồ sơ đề nghị.'))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal(self) and not is_bridge(self):
            raise AccessError(_('Bước duyệt chỉ thay đổi qua thao tác phê duyệt / chuyển giao hợp lệ.'))
        return super().write(vals)

    def unlink(self):
        if self.env.su and self.env.context.get('_tp_request_cascade_draft') is INTERNAL:
            return super().unlink()
        raise AccessError(_('Không được xóa bước duyệt của hồ sơ.'))


class TpRequestStepDecision(models.Model):
    _name = 'tp.request.step.decision'
    _table = 'tp_quyet_dinh_buoc_duyet'
    _description = 'Quyết định từng người trên bước duyệt'
    _order = 'step_id, id'

    step_id = fields.Many2one('tp.request.step', string='Bước duyệt', required=True, ondelete='cascade', index=True, readonly=True)
    request_id = fields.Many2one(related='step_id.request_id', store=True, index=True, readonly=True)
    company_id = fields.Many2one(related='step_id.company_id', store=True, index=True, readonly=True)
    user_id = fields.Many2one('res.users', string='Người duyệt', required=True, ondelete='restrict', index=True, readonly=True)
    acting_for_user_id = fields.Many2one('res.users', string='Thay mặt cho', ondelete='restrict', readonly=True)
    decision = fields.Selection([
        ('pending', 'Chờ xử lý'),
        ('approved', 'Đã chấp thuận'),
        ('returned', 'Đã trả lại'),
        ('rejected', 'Đã từ chối'),
        ('skipped', 'Đã bỏ qua'),
    ], string='Quyết định', required=True, default='pending', readonly=True, index=True)
    decision_mode = fields.Selection(STEP_DECISION_MODES, string='Cách quyết định', readonly=True)
    decided_at = fields.Datetime(string='Thời điểm quyết định', readonly=True)
    note = fields.Text(string='Ý kiến / lý do', readonly=True)
    request_version = fields.Integer(string='Phiên bản hồ sơ', default=1, readonly=True)

    _step_user_unique = models.UniqueIndex('(step_id, user_id)', 'Mỗi người duyệt chỉ có một quyết định trên mỗi bước.')

    @api.model_create_multi
    def create(self, vals_list):
        if not is_internal(self) and not is_bridge(self):
            raise AccessError(_('Quyết định bước duyệt chỉ được ghi qua luồng phê duyệt hợp lệ.'))
        return super().create(vals_list)

    def write(self, vals):
        if not is_internal(self) and not is_bridge(self):
            raise AccessError(_('Không được sửa trực tiếp bản ghi quyết định phê duyệt.'))
        return super().write(vals)

    def unlink(self):
        if self.env.su and self.env.context.get('_tp_request_cascade_draft') is INTERNAL:
            return super().unlink()
        raise AccessError(_('Không được xóa lịch sử quyết định phê duyệt.'))


class TpRequestAttachmentGuard(models.Model):
    _inherit = 'ir.attachment'

    def _tp_check_request_attachment_write(self, request_ids):
        reqs = self.env['tp.request'].browse(request_ids)
        reqs.check_access('read')
        uid = self.env.uid
        for rec in reqs:
            is_owner_edit = rec.requester_user_id.id == uid and rec.approval_state in ('draft', 'returned')
            is_exec_edit = (
                rec.approval_state == 'approved'
                and (
                    rec.execution_state in ('pending', 'in_progress')
                    or (
                        rec.handler_kind in ('expense_advance', 'equipment_purchase')
                        and rec.financial_settlement_state == 'pending_disbursement'
                    )
                )
                and (uid in rec.executor_user_ids.ids or rec.assigned_executor_id.id == uid
                     or (rec.type_id.executor_mode == 'admin_group' and is_live_admin_user(self.env.user, company=rec.company_id)))
            )
            if not (is_owner_edit or is_exec_edit):
                raise AccessError(_('Chỉ người gửi (khi Nháp/Trả lại) hoặc người thực hiện (khi đang xử lý) mới được cập nhật tệp đính kèm.'))

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            if vals.get('res_model') == 'tp.request':
                if vals.get('public') or vals.get('access_token'):
                    raise AccessError(_('Tệp đính kèm đề nghị không được chia sẻ công khai hoặc tạo token.'))
                if vals.get('res_id') and not self.env.su:
                    self._tp_check_request_attachment_write([vals['res_id']])
        return super().create(vals_list)

    def write(self, vals):
        protected = self.sudo().filtered(lambda a: a.res_model == 'tp.request')
        if protected and (vals.get('public') or vals.get('access_token') or (set(vals) & {'res_model', 'res_id', 'res_field'} and not self.env.su)):
            raise AccessError(_('Không được công khai hoặc chuyển tệp đính kèm của hồ sơ đề nghị sang nguồn khác.'))
        if protected and not self.env.su:
            self._tp_check_request_attachment_write([a.res_id for a in protected if a.res_id])
        return super().write(vals)

    def unlink(self):
        protected = self.sudo().filtered(lambda a: a.res_model == 'tp.request')
        if protected and not self.env.su:
            self._tp_check_request_attachment_write([a.res_id for a in protected if a.res_id])
        return super().unlink()

    def generate_access_token(self):
        if any(a.res_model == 'tp.request' for a in self.sudo()):
            raise AccessError(_('Tệp đính kèm đề nghị không được tạo token chia sẻ công khai.'))
        return super().generate_access_token()


class TpRequestBookmark(models.Model):
    _name = 'tp.request.bookmark'
    _table = 'tp_danh_dau_yeu_cau'
    _description = 'Đánh dấu hồ sơ cá nhân'
    _order = 'id desc'

    user_id = fields.Many2one('res.users', string='Người dùng', required=True, default=lambda self: self.env.user,
                              ondelete='cascade', index=True)
    request_id = fields.Many2one('tp.request', string='Hồ sơ', required=True, ondelete='cascade', index=True)

    _user_req_unique = models.UniqueIndex('(user_id, request_id)', 'Hồ sơ đã được đánh dấu trước đó.')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                if vals.get('user_id') and int(vals['user_id']) != self.env.uid:
                    raise AccessError(_('Không thể đánh dấu thay người dùng khác.'))
                vals['user_id'] = self.env.uid
                req = self.env['tp.request'].browse(int(vals.get('request_id') or 0)).exists()
                if not req:
                    raise UserError(_('Hồ sơ không tồn tại.'))
                req.check_access('read')
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su:
            raise AccessError(_('Không thể sửa trực tiếp bản ghi đánh dấu cá nhân.'))
        return super().write(vals)

    def unlink(self):
        if not self.env.su and any(rec.user_id.id != self.env.uid for rec in self):
            raise AccessError(_('Không thể bỏ đánh dấu hồ sơ của người dùng khác.'))
        return super().unlink()

    @api.model
    def tp_toggle_bookmark(self, request_id):
        req = self.env['tp.request'].browse(int(request_id or 0)).exists()
        if not req:
            raise UserError(_('Hồ sơ không tồn tại.'))
        req.check_access('read')
        existing = self.search([('user_id', '=', self.env.uid), ('request_id', '=', req.id)], limit=1)
        if existing:
            existing.unlink()
            return {'bookmarked': False, 'request_id': req.id}
        self.create({'user_id': self.env.uid, 'request_id': req.id})
        return {'bookmarked': True, 'request_id': req.id}
