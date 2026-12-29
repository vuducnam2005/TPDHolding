# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Shared constants, concurrency locks, live-admin checks and helpers for tp_request."""
import json
import re
import unicodedata
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from psycopg2 import errors as pg_errors

from odoo import _, fields
from odoo.exceptions import AccessError, UserError
from odoo.tools import SQL

DEFAULT_TZ = 'Asia/Ho_Chi_Minh'
INTERNAL = object()
BRIDGE_INTERNAL = object()
SKIP_EVIDENCE_MIRROR = object()
CONTEXT_KEY = '_tp_request_internal'
BRIDGE_KEY = '_tp_request_bridge'

REQUEST_CATEGORIES = [
    ('hr_attendance', 'Nhân sự & Chấm công'),
    ('equipment_it', 'Thiết bị & IT'),
    ('finance', 'Tài chính'),
    ('admin', 'Hành chính'),
    ('project_work', 'Dự án & Công việc'),
]

DEFAULT_CATEGORY_BY_HANDLER = {
    'attendance_correction': 'hr_attendance',
    'attendance_supplement': 'hr_attendance',
    'leave_request': 'hr_attendance',
    'late_arrival': 'hr_attendance',
    'early_leave': 'hr_attendance',
    'business_trip': 'hr_attendance',
    'overtime_request': 'hr_attendance',
    'shift_swap': 'hr_attendance',
    'expense_advance': 'finance',
    'equipment_assign': 'equipment_it',
    'equipment_swap': 'equipment_it',
    'equipment_purchase': 'equipment_it',
    'equipment_repair': 'equipment_it',
    'it_support': 'equipment_it',
    'password_reset': 'equipment_it',
    'general': 'admin',
}

ALL_ATTENDANCE_HANDLER_KINDS = (
    'leave_request',
    'late_arrival',
    'early_leave',
    'attendance_supplement',
    'attendance_correction',
    'business_trip',
    'overtime_request',
    'shift_swap',
)

ATTENDANCE_BRIDGE_HANDLER_KINDS = ('attendance_correction', 'attendance_supplement')

ATTENDANCE_TYPE_GROUPS = [
    {
        'key': 'leave_time',
        'label': 'Nghỉ và thời gian làm việc',
        'handlers': ('leave_request', 'late_arrival', 'early_leave'),
    },
    {
        'key': 'supplement_adjust',
        'label': 'Bổ sung và điều chỉnh',
        'handlers': ('attendance_supplement', 'attendance_correction'),
    },
    {
        'key': 'trip_schedule',
        'label': 'Công tác và lịch làm',
        'handlers': ('business_trip', 'overtime_request', 'shift_swap'),
    },
]

CUSTOM_FIELD_TYPES = [
    ('char', 'Văn bản ngắn'),
    ('text', 'Văn bản dài'),
    ('integer', 'Số nguyên'),
    ('float', 'Số thập phân / Tiền tệ'),
    ('date', 'Ngày'),
    ('datetime', 'Ngày giờ'),
    ('selection_one', 'Chọn một giá trị'),
    ('selection_many', 'Chọn nhiều giá trị'),
    ('boolean', 'Có / Không'),
    ('relation', 'Liên kết dữ liệu an toàn'),
]

SAFE_RELATION_MODELS = [
    ('hr.department', 'Phòng ban'),
    ('tp_safe_colleagues', 'Nhân sự công ty (Tên & Phòng ban)'),
    ('project.project', 'Dự án'),
    ('own_equipment', 'Thiết bị đang sử dụng'),
]

HANDLER_KINDS = [
    ('leave_request', 'Xin nghỉ phép'),
    ('late_arrival', 'Xin đi muộn'),
    ('early_leave', 'Xin về sớm'),
    ('attendance_supplement', 'Bổ sung chấm công'),
    ('attendance_correction', 'Điều chỉnh công'),
    ('business_trip', 'Công tác / Làm việc ngoài văn phòng'),
    ('overtime_request', 'Đăng ký tăng ca'),
    ('shift_swap', 'Đổi ca / Làm bù'),
    ('expense_advance', 'Tạm ứng / Thanh toán chi phí'),
    ('equipment_assign', 'Cấp thiết bị'),
    ('equipment_swap', 'Đổi thiết bị'),
    ('equipment_purchase', 'Mua bổ sung thiết bị'),
    ('equipment_repair', 'Sửa chữa / báo hỏng thiết bị'),
    ('it_support', 'Hỗ trợ IT'),
    ('password_reset', 'Yêu cầu cấp lại mật khẩu'),
    ('general', 'Đề nghị nội bộ chung'),
]

ATT_SUPPLEMENT_KINDS = [
    ('missing_in', 'Quên chấm vào'),
    ('missing_out', 'Quên chấm ra'),
    ('missing_both', 'Thiếu cả vào và ra'),
]

TRIP_KINDS = [
    ('business_trip', 'Công tác'),
    ('onsite_work', 'Làm việc ngoài văn phòng'),
]

SWAP_KINDS = [
    ('shift_swap', 'Đổi ca'),
    ('comp_work', 'Làm bù'),
]

LEAVE_KINDS = [
    ('annual', 'Nghỉ phép năm'),
    ('unpaid', 'Nghỉ không hưởng lương'),
    ('sick', 'Nghỉ ốm / Chế độ BHXH'),
    ('personal_paid', 'Nghỉ việc riêng theo chế độ'),
    ('compensatory', 'Nghỉ bù công'),
]

LEAVE_UNITS = [
    ('full_day', 'Cả ngày'),
    ('half_morning', 'Nửa ngày (Buổi sáng)'),
    ('half_afternoon', 'Nửa ngày (Buổi chiều)'),
]

DIRECT_MANAGER_SOURCES = [
    ('direct_manager', 'Quản lý trực tiếp trên hồ sơ'),
    ('department_manager', 'Trưởng phòng (dự phòng)'),
    ('missing', 'Chưa cấu hình quản lý'),
    ('invalid', 'Cấu hình quản lý không hợp lệ'),
]

EXPENSE_KINDS = [
    ('advance', 'Đề nghị tạm ứng công việc / dự án'),
    ('reimbursement', 'Đề nghị thanh toán / hoàn ứng chi phí'),
]

FINANCIAL_SETTLEMENT_STATES = [
    ('not_applicable', 'Không phát sinh thu chi'),
    ('pending_disbursement', 'Đã duyệt đề xuất — Chờ chứng từ thực chi'),
    ('settled_confirmed', 'Đã đối chiếu chứng từ thực chi'),
]

APPROVAL_STATES = [
    ('draft', 'Nháp'),
    ('pending', 'Chờ duyệt'),
    ('returned', 'Trả lại bổ sung'),
    ('approved', 'Đã duyệt'),
    ('rejected', 'Từ chối'),
    ('withdrawn', 'Đã rút / hủy'),
    ('invalidated', 'Đã vô hiệu lực'),
]

EXECUTION_STATES = [
    ('not_applicable', 'Không yêu cầu thực hiện'),
    ('waiting_approval', 'Chờ duyệt xong'),
    ('pending', 'Chờ thực hiện'),
    ('in_progress', 'Đang thực hiện'),
    ('done', 'Hoàn thành'),
    ('cancelled', 'Không thể thực hiện'),
]

PRIORITIES = [
    ('normal', 'Bình thường'),
    ('high', 'Cao'),
    ('urgent', 'Khẩn cấp'),
]

SUBMITTER_SCOPES = [
    ('all_internal', 'Toàn bộ nhân viên nội bộ'),
    ('departments', 'Theo phòng ban được chọn'),
    ('users', 'Theo người dùng cụ thể'),
]

APPROVER_RULES = [
    ('specific_users', 'Người dùng cụ thể'),
    ('direct_manager', 'Quản lý trực tiếp (hồ sơ nhân sự)'),
    ('direct_manager_and_system_admins', 'Quản lý trực tiếp + Admin hệ thống & Admin tối cao (1 người duyệt là đủ)'),
    ('department_manager', 'Trưởng phòng — tuyến quản lý (trưởng phòng tự gửi → Admin được chọn)'),
    ('project_lead', 'Chủ trì dự án (phân công dự án)'),
    ('admin_group', 'Cấp Admin — Admin ủy quyền được chọn (mặc định Admin hệ thống)'),
    # Instance-only rules (never offered in the type configuration console).
    ('selected_admin', 'Admin ủy quyền được chọn xử lý'),
    ('system_admin', 'Admin hệ thống xử lý'),
    ('forwarded_user', 'Người được chuyển tiếp xử lý'),
]
# Rules an Admin may configure on a request type; instance-only keys are created by the route engine.
TYPE_APPROVER_RULE_KEYS = (
    'specific_users', 'direct_manager', 'direct_manager_and_system_admins',
    'department_manager', 'project_lead', 'admin_group',
)
# Instance steps that belong to the admin level of the management route.
ADMIN_LEVEL_RULES = ('selected_admin', 'system_admin', 'admin_group')
# Legacy instance steps created before REQ-ROUTE-001 used 'admin_group' = every live admin.
LEGACY_ADMIN_RULE_LABEL = 'Tuyến cũ: toàn bộ Admin gốc & Admin ủy quyền'
ONE_OF_SELECTED_LABEL = 'Một trong những người được chọn có thể xử lý'
ALL_REQUIRED_LABEL = 'Tất cả người duyệt trong bước đều phải chấp thuận'

APPROVAL_POLICIES = [
    ('any_one', 'Một người duyệt là đủ'),
    ('all_required', 'Tất cả người duyệt phải chấp thuận'),
]

FOLLOWER_EDIT_POLICIES = [
    ('requester_and_approvers', 'Người gửi và người duyệt'),
    ('approvers_only', 'Chỉ người duyệt'),
    ('locked', 'Khóa chỉnh sửa sau khi gửi'),
]

FOLLOWER_SOURCE_LABELS = {
    'manual': 'Chọn thêm',
    'default': 'Mặc định theo loại',
    'rule': 'Theo phòng ban',
}

EXECUTOR_MODES = [
    ('none', 'Không có bước thực hiện sau duyệt'),
    ('admin_group', 'Quản trị hệ thống / phụ trách Kho & IT'),
    ('specific_users', 'Người thực hiện cụ thể'),
    ('department_members', 'Thành viên phòng ban thực hiện'),
]

IT_CATEGORIES = [
    ('account', 'Tài khoản / phân quyền'),
    ('software', 'Phần mềm / cài đặt'),
    ('network', 'Mạng / VPN / máy in'),
    ('hardware', 'Phần cứng / thiết bị'),
    ('other', 'Hỗ trợ IT khác'),
]

IT_IMPACTS = [
    ('self', 'Ảnh hưởng cá nhân'),
    ('team', 'Ảnh hưởng nhóm / phòng ban'),
    ('company', 'Ảnh hưởng toàn công ty'),
]

OLD_EQUIP_CONDITIONS = [
    ('good', 'Tốt — tái sử dụng được'),
    ('limited', 'Hạn chế — cần kiểm tra'),
    ('broken', 'Hỏng — cần sửa chữa / xử lý'),
]

STEP_STATES = [
    ('waiting', 'Chờ lượt'),
    ('pending', 'Đang chờ duyệt'),
    ('approved', 'Đã chấp thuận'),
    ('returned', 'Đã trả lại'),
    ('rejected', 'Đã từ chối'),
    ('skipped', 'Đã dừng / hủy'),
    ('forwarded', 'Đã chuyển lên admin'),
    ('forwarded_next', 'Đã chuyển tiếp'),
]

STEP_DECISION_MODES = [
    ('assignee', 'Người được giao xử lý'),
    ('delegated', 'Ủy quyền duyệt thay mặt'),
    ('intervention', 'Admin hệ thống can thiệp'),
    ('forward', 'Chuyển lên admin'),
    ('forward_peer', 'Chuyển tiếp xử lý'),
]

HISTORY_ACTIONS = [
    ('create', 'Tạo đề nghị'),
    ('update', 'Cập nhật nội dung'),
    ('attachment_add', 'Thêm tệp đính kèm'),
    ('attachment_remove', 'Gỡ tệp đính kèm'),
    ('follower_update', 'Cập nhật người theo dõi'),
    ('reopen_draft', 'Mở lại bản nháp'),
    ('submit', 'Gửi phê duyệt'),
    ('resubmit', 'Gửi lại sau bổ sung'),
    ('approve_step', 'Chấp thuận bước duyệt'),
    ('approve_final', 'Hoàn tất phê duyệt'),
    ('return', 'Trả lại bổ sung'),
    ('reject', 'Từ chối'),
    ('withdraw', 'Rút / hủy đề nghị'),
    ('transfer_approver', 'Chuyển giao người duyệt'),
    ('escalate', 'Chuyển lên admin'),
    ('forward', 'Chuyển tiếp xử lý'),
    ('approve_forward', 'Chấp thuận và chuyển tiếp'),
    ('duplicate', 'Nhân bản đề nghị'),
    ('recall_to_draft', 'Rút về sửa'),
    ('invalidate', 'Vô hiệu lực sau duyệt'),
    ('archive', 'Lưu trữ hồ sơ'),
    ('unarchive', 'Khôi phục lưu trữ'),
    ('nudge', 'Nhắc xử lý'),
    ('admin_intervene', 'Admin hệ thống can thiệp'),
    ('reroute', 'Điều chỉnh tuyến xử lý'),
    ('assign_executor', 'Nhận / phân công thực hiện'),
    ('start_execution', 'Bắt đầu thực hiện'),
    ('update_progress', 'Cập nhật tiến độ thực hiện'),
    ('complete_execution', 'Hoàn thành thực hiện'),
    ('cancel_execution', 'Hủy / không thể thực hiện'),
    ('confirm_settlement', 'Xác nhận chứng từ thực chi'),
    ('link_result', 'Liên kết hồ sơ nghiệp vụ'),
    ('password_reset_done', 'Đặt lại mật khẩu & Hoàn tất'),
    ('password_reset_reminder', 'Nhắc lại yêu cầu cấp mật khẩu'),
]


def internal(records):
    return records.sudo().with_context(**{CONTEXT_KEY: INTERNAL})


def is_internal(records):
    return records.env.context.get(CONTEXT_KEY) is INTERNAL


def is_bridge(records):
    return records.env.context.get(BRIDGE_KEY) is BRIDGE_INTERNAL


def fold_text(value):
    text = unicodedata.normalize('NFD', str(value or '')).replace('đ', 'd').replace('Đ', 'D')
    text = ''.join(ch for ch in text if unicodedata.category(ch) != 'Mn')
    return re.sub(r'\s+', ' ', text).strip().lower()


def lock_rows(records, nowait=True):
    """Acquire PostgreSQL row lock in deterministic ID order and refresh ORM cache."""
    if not records or not records.ids:
        return
    if records.env.cr.readonly:
        return
    clause = 'FOR UPDATE NOWAIT' if nowait else 'FOR UPDATE'
    try:
        with records.env.cr.savepoint(flush=False):
            records.env.cr.execute(
                SQL(f'SELECT id FROM %s WHERE id IN %s ORDER BY id {clause}',
                    SQL.identifier(records._table), tuple(sorted(records.ids))),
            )
    except pg_errors.LockNotAvailable:
        raise UserError(_('Hồ sơ đang được xử lý bởi thao tác khác. Vui lòng thử lại sau ít giây.')) from None
    records.invalidate_recordset()


def _delegation_ready(env):
    Users = env['res.users']
    return bool(
        env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
        and all(hasattr(Users, fn) for fn in ('_tp_is_original_admin', '_tp_has_live_admin_grant', '_tp_admin_lock')),
    )


def is_live_admin_user(user, company=None, lock=False):
    """True only for Original Admin or a Delegated Full Admin with a live grant in company (DEC-054/061/062)."""
    if not user:
        return False
    user = user.sudo().with_context(active_test=False)
    if not user.active or user.share or not user.has_group('base.group_system'):
        return False
    if company and company not in user.company_ids:
        return False
    if not _delegation_ready(user.env):
        return False
    if lock and not user.env.cr.readonly:
        user._tp_admin_lock()
        user.invalidate_recordset(['active', 'share', 'company_ids', 'group_ids', 'all_group_ids'])
        if not user.active or user.share or not user.has_group('base.group_system'):
            return False
    if user._tp_is_original_admin(company=company):
        return True
    if company:
        return bool(user._tp_has_live_admin_grant(company=company))
    return bool(user._tp_has_live_admin_grant())


def live_admin_users(env, company=None):
    """Return active internal Original Admins + live Delegated Full Admins for company."""
    if not _delegation_ready(env):
        return env['res.users']
    sys_group = env.ref('base.group_system', raise_if_not_found=False)
    if not sys_group:
        return env['res.users']
    domain = [
        ('active', '=', True),
        ('share', '=', False),
        ('all_group_ids', 'in', sys_group.id),
    ]
    if company:
        domain.append(('company_ids', 'in', company.id))
    candidates = env['res.users'].sudo().with_context(active_test=False).search(domain, order='id')
    valid_ids = [u.id for u in candidates if is_live_admin_user(u, company=company)]
    return env['res.users'].browse(valid_ids)


def original_admin_users(env, company=None):
    """Live Original Admin(s) = "Admin hệ thống" (DEC-054 mechanism, never base.group_system alone).

    They always receive and monitor every submitted request of their company (REQ-ROUTE-001).
    """
    if not _delegation_ready(env):
        return env['res.users']
    group = env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
    if not group:
        return env['res.users']
    domain = [('active', '=', True), ('share', '=', False), ('all_group_ids', 'in', group.id)]
    if 'tp_hr_locked' in env['res.users']._fields:
        domain.append(('tp_hr_locked', '=', False))
    if company:
        domain.append(('company_ids', 'in', company.id))
    candidates = env['res.users'].sudo().with_context(active_test=False).search(domain, order='id')
    return env['res.users'].browse([u.id for u in candidates if u.id != 1 and u._tp_is_original_admin(company=company)])


def is_original_admin_user(user, company=None, lock=False):
    """True for any active co-equal System Admin with access to company."""
    if not user:
        return False
    user = user.sudo().with_context(active_test=False)
    if not user.active or user.share or user.id == 1:
        return False
    if 'tp_hr_locked' in user._fields and user.tp_hr_locked:
        return False
    if company and company not in user.company_ids:
        return False
    if not _delegation_ready(user.env):
        return False
    if lock and not user.env.cr.readonly:
        user._tp_admin_lock()
        user.invalidate_recordset(['active', 'share', 'company_ids', 'group_ids', 'all_group_ids'] + (['tp_hr_locked'] if 'tp_hr_locked' in user._fields else []))
        if not user.active or user.share or ('tp_hr_locked' in user._fields and user.tp_hr_locked):
            return False
    return bool(user._tp_is_original_admin(company=company, lock=lock))


def delegated_admin_users(env, company):
    """Live Delegated Full Admins (`Admin` tier, active grant in company): selectable `Admin` approvers."""
    Users = env['res.users']
    if not company or not _delegation_ready(env):
        return Users
    sys_group = env.ref('base.group_system', raise_if_not_found=False)
    if not sys_group:
        return Users
    candidates = Users.sudo().with_context(active_test=False).search([
        ('active', '=', True),
        ('share', '=', False),
        ('all_group_ids', 'in', sys_group.id),
        ('company_ids', 'in', company.id),
    ], order='name, id')
    valid_ids = [
        u.id for u in candidates
        if not u._tp_is_original_admin(company=company) and u._tp_is_granted_admin(company=company)
    ]
    return Users.browse(valid_ids)


def resolve_department_head(env, department, company=None):
    """Resolve the live head of a department from existing HR data only (REQ-ROUTE-001).

    Sources: ``hr.department.manager_id`` (danh mục phòng ban) and the live HEAD responsibility
    ``tp.kd.department.role`` (bổ nhiệm Trưởng phòng ở Nhân sự). Never job titles, never a guess:
    conflicting sources are reported as a configuration problem and nobody is picked.

    Returns dict(user, state in ok|missing|no_account|conflict, message, department_name).
    """
    Users = env['res.users']
    result = {'user': Users, 'state': 'missing', 'message': '', 'department_name': ''}
    if not department:
        result['message'] = 'Hồ sơ nhân sự chưa gắn phòng ban nên chưa xác định được Trưởng phòng.'
        return result
    dept = department.sudo()
    company = company or dept.company_id
    dept_name = dept.name or ''
    result['department_name'] = dept_name
    manager_emp = dept.manager_id
    catalog_user = manager_emp.user_id if manager_emp else Users
    role_users = Users
    if 'tp.kd.department.role' in env:
        Role = env['tp.kd.department.role'].sudo().with_context(active_test=False)
        today = fields.Date.context_today(Role)
        roles = Role.search([
            ('company_id', '=', company.id),
            ('department_id', '=', dept.id),
            ('active', '=', True),
        ])
        live = roles.filtered(lambda r: r.date_start and r.date_start <= today and (not r.date_end or r.date_end >= today))
        role_users = live.mapped('user_id')

    candidate = Users
    if manager_emp and role_users:
        if catalog_user and len(role_users) == 1 and catalog_user == role_users:
            candidate = catalog_user
        else:
            result['state'] = 'conflict'
            result['message'] = (
                f'Phòng ban “{dept_name}” có dữ liệu Trưởng phòng không thống nhất: danh mục phòng ban ghi '
                f'“{manager_emp.name}”, bổ nhiệm Trưởng phòng ghi “{", ".join(role_users.sudo().mapped("name"))}”. '
                'Cần Admin hệ thống kiểm tra cấu hình; hệ thống không tự chọn người duyệt.'
            )
            return result
    elif manager_emp:
        if not catalog_user:
            result['state'] = 'no_account'
            result['message'] = (
                f'Trưởng phòng “{dept_name}” ({manager_emp.name}) chưa có tài khoản đăng nhập nên chưa nhận được yêu cầu.'
            )
            return result
        candidate = catalog_user
    elif role_users:
        if len(role_users) > 1:
            result['state'] = 'conflict'
            result['message'] = (
                f'Phòng ban “{dept_name}” đang có nhiều bổ nhiệm Trưởng phòng hiệu lực '
                f'({", ".join(role_users.sudo().mapped("name"))}). Cần Admin hệ thống kiểm tra cấu hình.'
            )
            return result
        candidate = role_users
    else:
        result['message'] = (
            f'Phòng ban “{dept_name}” chưa cấu hình Trưởng phòng (danh mục phòng ban hoặc bổ nhiệm Trưởng phòng ở Nhân sự).'
        )
        return result

    valid = active_internal_users(candidate, company=company)
    if not valid:
        result['state'] = 'no_account'
        result['message'] = (
            f'Trưởng phòng “{dept_name}” ({candidate.sudo().name}) chưa có tài khoản đăng nhập đang hoạt động.'
        )
        return result
    result.update(user=valid, state='ok', message='')
    return result


def user_identity_rows(users, company=None):
    """Name + login + department/job so two admins with similar names stay distinguishable."""
    rows = []
    if not users:
        return rows
    Emp = users.env['hr.employee'].sudo()
    for user in users.sudo():
        domain = [('user_id', '=', user.id)]
        if company:
            domain.append(('company_id', '=', company.id))
        emp = Emp.search(domain, limit=1)
        rows.append({
            'id': user.id,
            'name': (emp.name if emp else '') or user.name,
            'login': user.login or '',
            'department': emp.department_id.name if emp and emp.department_id else '',
            'job': (emp.job_title or (emp.job_id.name if emp.job_id else '')) if emp else '',
        })
    return rows


def is_request_manager(env, company=None, user=None, lock=False):
    """True for live admins or active internal users explicitly holding group_request_manager."""
    if env.su and not user:
        return True
    target = (user or env.user).sudo().with_context(active_test=False)
    if not target.active or target.share:
        return False
    if company and company not in target.company_ids:
        return False
    if is_live_admin_user(target, company=company, lock=lock):
        return True
    return bool(target.has_group('tp_request.group_request_manager'))


def require_request_manager(env, company=None):
    if not is_request_manager(env, company=company, lock=True):
        raise AccessError(_('Chỉ Quản trị Yêu cầu phê duyệt mới có quyền thực hiện thao tác cấu hình này.'))


def active_internal_users(users, company=None):
    """Filter a res.users recordset to active, non-share, non-locked users with access to company."""
    if not users:
        return users
    checked = users.sudo().with_context(active_test=False)
    has_lock_field = 'tp_hr_locked' in users._fields
    valid_ids = []
    for u in checked:
        if not u.active or u.share or u.id == 1 or not u.has_group('base.group_user'):
            continue
        if has_lock_field and u.tp_hr_locked:
            continue
        if company and company not in u.company_ids:
            continue
        valid_ids.append(u.id)
    return users.env['res.users'].browse(valid_ids)


def resolve_direct_manager(env, employee, company=None):
    """Resolve the direct manager of an employee strictly from HR relations (never guessing from job title).

    Priority:
      1. Official ``employee.parent_id`` on the HR employee profile (even if different from department head).
      2. Verified department head fallback (``resolve_department_head``) ONLY when ``parent_id`` is empty.

    Detects invalid relationships (self-managed, archived manager, locked/missing account) explicitly.
    Returns dict(user, employee, state in ok|missing|invalid, source in DIRECT_MANAGER_SOURCES, source_label, message).
    """
    Users = env['res.users']
    Emps = env['hr.employee']
    source_labels = dict(DIRECT_MANAGER_SOURCES)
    base = {
        'user': Users,
        'employee': Emps,
        'state': 'missing',
        'source': 'missing',
        'source_label': source_labels['missing'],
        'message': '',
    }
    if not employee:
        base['message'] = 'Tài khoản chưa liên kết hồ sơ nhân sự nên chưa xác định được quản lý trực tiếp.'
        return base
    emp = employee.sudo().with_context(active_test=False)
    company = company or emp.company_id or env.company
    requester_uid = emp.user_id.id if emp.user_id else False

    # 1) Official direct manager on employee profile (parent_id)
    if emp.parent_id:
        mgr_emp = emp.parent_id.sudo().with_context(active_test=False)
        if mgr_emp.id == emp.id or (requester_uid and mgr_emp.user_id and mgr_emp.user_id.id == requester_uid):
            return {
                'user': Users,
                'employee': mgr_emp,
                'state': 'invalid',
                'source': 'invalid',
                'source_label': source_labels['invalid'],
                'message': f'Hồ sơ nhân sự đang cấu hình tự quản lý trực tiếp ({mgr_emp.name}); cần nhân sự/quản trị điều chỉnh.',
            }
        if not mgr_emp.active:
            return {
                'user': Users,
                'employee': mgr_emp,
                'state': 'invalid',
                'source': 'invalid',
                'source_label': source_labels['invalid'],
                'message': f'Quản lý trực tiếp ({mgr_emp.name}) đã ngừng hoạt động hoặc lưu trữ.',
            }
        mgr_user = active_internal_users(mgr_emp.user_id, company=company)
        if not mgr_user:
            return {
                'user': Users,
                'employee': mgr_emp,
                'state': 'invalid',
                'source': 'invalid',
                'source_label': source_labels['invalid'],
                'message': f'Tài khoản của quản lý trực tiếp ({mgr_emp.name}) chưa kích hoạt, bị khóa hoặc ngoài phạm vi công ty.',
            }
        return {
            'user': mgr_user[:1],
            'employee': mgr_emp,
            'state': 'ok',
            'source': 'direct_manager',
            'source_label': source_labels['direct_manager'],
            'message': '',
        }

    # 2) Fallback: verified department manager (only when parent_id is empty)
    dept = emp.department_id
    if dept:
        head = resolve_department_head(env, dept, company=company)
        if head['state'] == 'ok':
            head_user = active_internal_users(head['user'], company=company)
            if head_user and requester_uid and head_user.id == requester_uid:
                return {
                    'user': Users,
                    'employee': Emps,
                    'state': 'missing',
                    'source': 'missing',
                    'source_label': source_labels['missing'],
                    'message': (
                        'Người gửi đang là Trưởng phòng nhưng hồ sơ nhân sự chưa khai báo Quản lý trực tiếp cấp trên. '
                        'Vui lòng lưu nháp và liên hệ bộ phận Nhân sự hoặc Admin hệ thống để cập nhật Quản lý trực tiếp.'
                    ),
                }
            if head_user:
                head_emp = dept.sudo().manager_id
                if not head_emp or head_emp.user_id != head_user[:1]:
                    head_emp = env['hr.employee'].sudo().search([
                        ('user_id', '=', head_user[:1].id),
                        ('company_id', '=', company.id),
                    ], limit=1)
                return {
                    'user': head_user[:1],
                    'employee': head_emp,
                    'state': 'ok',
                    'source': 'department_manager',
                    'source_label': source_labels['department_manager'],
                    'message': '',
                }
        elif head['state'] in ('conflict', 'no_account'):
            return {
                'user': Users,
                'employee': Emps,
                'state': 'invalid',
                'source': 'invalid',
                'source_label': source_labels['invalid'],
                'message': head['message'],
            }

    return {
        'user': Users,
        'employee': Emps,
        'state': 'missing',
        'source': 'missing',
        'source_label': source_labels['missing'],
        'message': (
            'Hồ sơ nhân sự chưa cấu hình Quản lý trực tiếp (và phòng ban chưa có Trưởng phòng hợp lệ khác người gửi). '
            'Vui lòng lưu nháp và liên hệ bộ phận Nhân sự hoặc Admin hệ thống để cấu hình quản lý trực tiếp.'
        ),
    }


def parse_hhmm_strict(raw_str):
    """Parse strict 24h 'HH:MM' -> (hour_float, 'HH:MM'), or (None, '') if invalid."""
    text = str(raw_str or '').strip()
    m = re.match(r'^(\d{1,2}):(\d{2})$', text)
    if not m:
        return None, ''
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return None, ''
    return hh + mm / 60.0, f'{hh:02d}:{mm:02d}'


def float_hour_to_hhmm(hour_val):
    if hour_val is None or hour_val is False:
        return ''
    total_min = round(float(hour_val) * 60)
    hh, mm = divmod(total_min, 60)
    return f'{hh:02d}:{mm:02d}' if 0 <= hh < 24 else ''


def resolve_attendance_day_schedule(env, company, department=None, target_date=None):
    """Resolve strict working schedule for a single date without guessing unconfigured lunch/half-day breaks.

    Priority:
      1. Confirmed ``tp.hr.attendance.rule`` covering (company, target_date, department).
         Half-day is configured ONLY when ``start_hour < break_start < break_end < end_hour``.
      2. Non-zero ``resource.calendar.attendance`` lines on ``company.resource_calendar_id`` for that weekday.
         Half-day is configured ONLY when explicit morning & afternoon (or 2 distinct non-overlapping) windows exist.
      3. ``tp_hr_attendance.reference_hours`` (e.g. ``08:30-17:00``), Mon-Sat working / Sunday off (matching ``_Plan``),
         with ``half_day_configured = False`` (never invents lunch break hours!).

    Also checks global company holidays in ``resource.calendar.leaves`` (``resource_id = False``).
    """
    company = company or env.company
    day = target_date or fields.Date.context_today(env.user)
    partner = company.sudo().partner_id if company else None
    tz_name = (partner.tz if partner and partner.tz else None) or env.user.tz or DEFAULT_TZ
    try:
        tz = ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz_name = DEFAULT_TZ
        tz = ZoneInfo(DEFAULT_TZ)

    cal = company.sudo().resource_calendar_id if company else None
    holiday_name = ''
    if 'resource.calendar.leaves' in env:
        day_start_utc = datetime.combine(day, time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        day_end_utc = datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        h_dom = [
            ('resource_id', '=', False),
            ('date_from', '<', day_end_utc),
            ('date_to', '>', day_start_utc),
        ]
        if company:
            h_dom += ['|', ('company_id', '=', False), ('company_id', '=', company.id)]
        if cal:
            h_dom += ['|', ('calendar_id', '=', False), ('calendar_id', '=', cal.id)]
        hol = env['resource.calendar.leaves'].sudo().search(h_dom, order='date_from asc', limit=1)
        if hol:
            holiday_name = hol.name or 'Ngày lễ theo lịch công ty'

    missing_half_msg = (
        'Chưa cấu hình khung giờ nghỉ trưa / ca sáng–chiều trong Quy tắc công (tp.hr.attendance.rule) '
        'hoặc Lịch làm việc công ty. Hệ thống không tự đoán mốc giờ nửa ngày; vui lòng nhờ Admin hệ thống '
        'xác nhận Quy tắc công có giờ bắt đầu, giờ nghỉ trưa và giờ kết thúc.'
    )

    # 1) Confirmed tp.hr.attendance.rule
    if 'tp.hr.attendance.rule' in env and company:
        rules = env['tp.hr.attendance.rule'].sudo().search([
            ('company_id', '=', company.id),
            ('state', '=', 'confirmed'),
            ('date_from', '<=', day),
            '|', ('date_to', '=', False), ('date_to', '>=', day),
        ], order='date_from desc, id desc')
        dept_rule = rules.filtered(lambda r: department and r.department_ids and department in r.department_ids)[:1]
        comp_rule = rules.filtered(lambda r: not r.department_ids)[:1]
        chosen = dept_rule or comp_rule
        if chosen:
            day_flags = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
            is_workday = bool(chosen[day_flags[day.weekday()]]) and not bool(holiday_name)
            sh = float(chosen.start_hour or 0.0)
            eh = float(chosen.end_hour or 0.0)
            bs = float(chosen.break_start or 0.0)
            be = float(chosen.break_end or 0.0)
            half_ok = bool(sh < bs < be < eh)
            morning_win = (sh, bs) if half_ok else None
            afternoon_win = (be, eh) if half_ok else None
            full_hours = round((bs - sh) + (eh - be), 2) if half_ok else round(max(0.0, eh - sh), 2)
            return {
                'source': 'tp.hr.attendance.rule',
                'source_label': f'Quy tắc công: {chosen.name}',
                'tz_name': tz_name,
                'is_workday': is_workday,
                'is_holiday': bool(holiday_name),
                'holiday_name': holiday_name,
                'is_rest_day': not bool(chosen[day_flags[day.weekday()]]),
                'start_hour': sh,
                'end_hour': eh,
                'start_str': float_hour_to_hhmm(sh),
                'end_str': float_hour_to_hhmm(eh),
                'half_day_configured': half_ok,
                'morning_window': morning_win,
                'afternoon_window': afternoon_win,
                'full_day_hours': full_hours,
                'missing_half_day_reason': '' if half_ok else missing_half_msg,
            }

    # 2) Company resource.calendar explicit non-zero attendance windows
    if cal and cal.attendance_ids:
        valid_lines = cal.attendance_ids.filtered(lambda a: (a.hour_to or 0.0) > (a.hour_from or 0.0))
        if valid_lines:
            wd_lines = valid_lines.filtered(lambda a: int(a.dayofweek) == day.weekday()).sorted(lambda a: a.hour_from)
            is_rest = not bool(wd_lines)
            is_workday = (not is_rest) and (not bool(holiday_name))
            sh = float(wd_lines[0].hour_from) if wd_lines else 0.0
            eh = float(wd_lines[-1].hour_to) if wd_lines else 0.0
            m_lines = wd_lines.filtered(lambda a: a.day_period == 'morning')
            a_lines = wd_lines.filtered(lambda a: a.day_period == 'afternoon')
            morning_win = None
            afternoon_win = None
            if m_lines and a_lines:
                morning_win = (float(m_lines[0].hour_from), float(m_lines[-1].hour_to))
                afternoon_win = (float(a_lines[0].hour_from), float(a_lines[-1].hour_to))
            elif len(wd_lines) >= 2 and wd_lines[0].hour_to < wd_lines[-1].hour_from:
                morning_win = (float(wd_lines[0].hour_from), float(wd_lines[0].hour_to))
                afternoon_win = (float(wd_lines[-1].hour_from), float(wd_lines[-1].hour_to))
            half_ok = bool(morning_win and afternoon_win)
            full_hours = round(sum(max(0.0, float(line.hour_to) - float(line.hour_from)) for line in wd_lines), 2)
            return {
                'source': 'resource.calendar',
                'source_label': f'Lịch làm việc: {cal.name}',
                'tz_name': tz_name,
                'is_workday': is_workday,
                'is_holiday': bool(holiday_name),
                'holiday_name': holiday_name,
                'is_rest_day': is_rest,
                'start_hour': sh,
                'end_hour': eh,
                'start_str': float_hour_to_hhmm(sh) if wd_lines else '',
                'end_str': float_hour_to_hhmm(eh) if wd_lines else '',
                'half_day_configured': half_ok,
                'morning_window': morning_win,
                'afternoon_window': afternoon_win,
                'full_day_hours': full_hours,
                'missing_half_day_reason': '' if half_ok else missing_half_msg,
            }

    # 3) Verified reference_hours parameter (Mon-Sat working, Sunday rest matching _Plan; NO guessed lunch break!)
    Param = env['ir.config_parameter'].sudo()
    get_param = getattr(Param, 'get_str', None) or getattr(Param, 'get_param', None)
    ref_raw = (get_param('tp_hr_attendance.reference_hours') if get_param else None) or '08:30-17:00'
    sh, eh = _parse_reference_hours(ref_raw)
    is_rest = day.weekday() == 6  # Sunday rest, Mon-Sat working (matches tp_hr_attendance._Plan)
    is_workday = (not is_rest) and (not bool(holiday_name))
    return {
        'source': 'tp_hr_attendance.reference_hours',
        'source_label': f'Giờ tham chiếu hệ thống ({float_hour_to_hhmm(sh)}–{float_hour_to_hhmm(eh)}, Thứ 2–Thứ 7)',
        'tz_name': tz_name,
        'is_workday': is_workday,
        'is_holiday': bool(holiday_name),
        'holiday_name': holiday_name,
        'is_rest_day': is_rest,
        'start_hour': sh,
        'end_hour': eh,
        'start_str': float_hour_to_hhmm(sh),
        'end_str': float_hour_to_hhmm(eh),
        'half_day_configured': False,
        'morning_window': None,
        'afternoon_window': None,
        'full_day_hours': round(max(0.0, eh - sh), 2),
        'missing_half_day_reason': missing_half_msg,
    }


def compute_leave_workdays(env, company, department, date_from, date_to, leave_unit='full_day'):
    """Calculate working leave days/hours strictly from configured schedule, excluding Sundays/off-days/holidays."""
    if not date_from or not date_to:
        return {'ok': False, 'error': 'Vui lòng chọn đầy đủ ngày bắt đầu và ngày kết thúc.', 'days_count': 0.0}
    if date_to < date_from:
        return {'ok': False, 'error': 'Ngày kết thúc không được trước ngày bắt đầu.', 'days_count': 0.0}
    if (date_to - date_from).days > 180:
        return {'ok': False, 'error': 'Khoảng thời gian nghỉ vượt quá 180 ngày trong một đơn.', 'days_count': 0.0}
    unit = leave_unit or 'full_day'
    if unit not in ('full_day', 'half_morning', 'half_afternoon'):
        return {'ok': False, 'error': 'Hình thức nghỉ không hợp lệ.', 'days_count': 0.0}
    if unit != 'full_day' and date_from != date_to:
        return {
            'ok': False,
            'error': 'Nghỉ nửa ngày (sáng/chiều) chỉ áp dụng trong cùng một ngày làm việc (Từ ngày phải bằng Đến ngày).',
            'days_count': 0.0,
        }

    working_dates = []
    excluded_dates = []
    total_hours = 0.0
    first_sched = None
    cur = date_from
    while cur <= date_to:
        sched = resolve_attendance_day_schedule(env, company, department=department, target_date=cur)
        if first_sched is None:
            first_sched = sched
        if sched['is_holiday']:
            excluded_dates.append({'date': cur.isoformat(), 'reason': f"Ngày lễ ({sched['holiday_name']})"})
        elif sched['is_rest_day']:
            excluded_dates.append({'date': cur.isoformat(), 'reason': 'Ngày nghỉ theo lịch làm việc'})
        else:
            working_dates.append(cur.isoformat())
            if unit == 'full_day':
                total_hours += float(sched.get('full_day_hours') or 0.0)
        cur += timedelta(days=1)

    if unit != 'full_day':
        if not first_sched or not first_sched['is_workday']:
            reason_txt = (
                f"Ngày {format_date_vn(date_from)} là ngày lễ ({first_sched['holiday_name']})."
                if first_sched and first_sched['is_holiday']
                else f"Ngày {format_date_vn(date_from)} là ngày nghỉ theo lịch làm việc."
            )
            return {
                'ok': False,
                'error': f'{reason_txt} Không thể đăng ký nghỉ nửa ngày vào ngày không làm việc.',
                'days_count': 0.0,
                'schedule': first_sched,
                'working_dates': [],
                'excluded_dates': excluded_dates,
            }
        if not first_sched['half_day_configured']:
            return {
                'ok': False,
                'error': first_sched['missing_half_day_reason'],
                'missing_half_day_config': True,
                'days_count': 0.0,
                'schedule': first_sched,
                'working_dates': working_dates,
                'excluded_dates': excluded_dates,
            }
        win = first_sched['morning_window'] if unit == 'half_morning' else first_sched['afternoon_window']
        win_hours = round(max(0.0, win[1] - win[0]), 2) if win else 0.0
        return {
            'ok': True,
            'error': '',
            'days_count': 0.5,
            'duration_hours': win_hours,
            'session_window': f'{float_hour_to_hhmm(win[0])}–{float_hour_to_hhmm(win[1])}' if win else '',
            'working_dates': working_dates,
            'excluded_dates': excluded_dates,
            'schedule_source': first_sched['source'],
            'schedule_label': first_sched['source_label'],
            'schedule': first_sched,
        }

    if not working_dates:
        return {
            'ok': False,
            'error': 'Khoảng thời gian đã chọn chỉ gồm ngày nghỉ theo lịch hoặc ngày lễ, không có ngày làm việc để tính phép.',
            'days_count': 0.0,
            'working_dates': [],
            'excluded_dates': excluded_dates,
            'schedule': first_sched,
        }
    return {
        'ok': True,
        'error': '',
        'days_count': float(len(working_dates)),
        'duration_hours': round(total_hours, 2),
        'session_window': '',
        'working_dates': working_dates,
        'excluded_dates': excluded_dates,
        'schedule_source': first_sched['source'] if first_sched else '',
        'schedule_label': first_sched['source_label'] if first_sched else '',
        'schedule': first_sched,
    }


def parse_shift_window_strict(raw_str):
    """Parse 'HH:MM-HH:MM' (accepts hyphen or en-dash) -> (start_float, end_float, 'HH:MM-HH:MM') or (None, None, '')."""
    text = str(raw_str or '').strip()
    if not text:
        return None, None, ''
    m = re.match(r'^(\d{1,2}:\d{2})\s*[-–]\s*(\d{1,2}:\d{2})$', text)
    if not m:
        return None, None, ''
    sh, s_str = parse_hhmm_strict(m.group(1))
    eh, e_str = parse_hhmm_strict(m.group(2))
    if sh is None or eh is None or eh <= sh:
        return None, None, ''
    return sh, eh, f'{s_str}-{e_str}'


def resolve_employee_effective_day_schedule(env, employee, company, target_date, exclude_request_id=None):
    """Per-employee effective day schedule respecting approved shift_swap/comp_work without mutating company calendar."""
    dept = employee.sudo().department_id if employee else False
    sched = dict(resolve_attendance_day_schedule(env, company, department=dept, target_date=target_date))
    sched['swap_override'] = None
    if not employee or not target_date or 'tp.request' not in env:
        return sched
    Req = env['tp.request'].sudo()
    if 'swap_from_date' not in Req._fields:
        return sched
    dom = [
        ('company_id', '=', (company or env.company).id),
        ('requester_employee_id', '=', employee.id),
        ('handler_kind', '=', 'shift_swap'),
        ('approval_state', '=', 'approved'),
        '|', ('swap_from_date', '=', target_date), ('swap_to_date', '=', target_date),
    ]
    if exclude_request_id:
        dom.append(('id', '!=', int(exclude_request_id)))
    swaps = Req.search(dom, order='approved_at desc, id desc')
    if not swaps:
        return sched
    sw = swaps[0]
    if sw.swap_from_date == target_date and sw.swap_to_date != target_date:
        sched['is_workday'] = False
        sched['is_rest_day'] = True
        sched['swap_override'] = {
            'role': 'swapped_off',
            'request_id': sw.id,
            'code': sw.code,
            'swap_kind': sw.swap_kind or 'shift_swap',
            'other_date': sw.swap_to_date.isoformat() if sw.swap_to_date else '',
        }
    elif sw.swap_to_date == target_date:
        sh, eh, win_str = parse_shift_window_strict(sw.swap_to_shift)
        if sh is not None and eh is not None:
            sched['start_hour'] = sh
            sched['end_hour'] = eh
            sched['start_str'] = float_hour_to_hhmm(sh)
            sched['end_str'] = float_hour_to_hhmm(eh)
            sched['full_day_hours'] = round(max(0.0, eh - sh), 2)
        if sw.swap_from_date != target_date:
            sched['is_workday'] = not bool(sched.get('is_holiday'))
            sched['is_rest_day'] = False
        sched['swap_override'] = {
            'role': 'same_day_shift' if sw.swap_from_date == target_date else 'swapped_in',
            'request_id': sw.id,
            'code': sw.code,
            'swap_kind': sw.swap_kind or 'shift_swap',
            'other_date': sw.swap_from_date.isoformat() if sw.swap_from_date else '',
            'shift': win_str or f"{sched['start_str']}-{sched['end_str']}",
        }
    return sched


def compute_late_arrival_details(env, employee, company, late_date, expected_time_str, exclude_request_id=None):
    """Validate and compute backend late-arrival minutes strictly against configured schedule & approved leave."""
    if not late_date:
        return {'ok': False, 'error': 'Vui lòng chọn ngày xin đi muộn.', 'field_id': 'req_late_date'}
    sched = resolve_employee_effective_day_schedule(env, employee, company, late_date, exclude_request_id=exclude_request_id)
    if sched['is_holiday']:
        return {
            'ok': False,
            'error': f"Ngày {format_date_vn(late_date)} là ngày lễ ({sched['holiday_name']}), không thuộc ngày làm việc.",
            'field_id': 'req_late_date',
            'schedule': sched,
        }
    if sched['is_rest_day']:
        return {
            'ok': False,
            'error': f"Ngày {format_date_vn(late_date)} là ngày nghỉ theo lịch làm việc ({sched['source_label']}), không cần gửi đơn xin đi muộn.",
            'field_id': 'req_late_date',
            'schedule': sched,
        }

    baseline_start = sched['start_hour']
    baseline_end = sched['end_hour']
    schedule_note = ''

    # Inspect approved leaves on late_date so morning leave shifts baseline to afternoon start
    if employee and 'tp.request' in env:
        dom = [
            ('company_id', '=', company.id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'leave_request'),
            ('approval_state', '=', 'approved'),
            ('leave_date_from', '<=', late_date),
            ('leave_date_to', '>=', late_date),
        ]
        if exclude_request_id:
            dom.append(('id', '!=', int(exclude_request_id)))
        leaves = env['tp.request'].sudo().search(dom)
        units = set(leaves.mapped('leave_unit'))
        if 'full_day' in units or ({'half_morning', 'half_afternoon'} <= units):
            return {
                'ok': False,
                'error': f"Ngày {format_date_vn(late_date)} đã có đơn nghỉ phép cả ngày được phê duyệt, không thể gửi thêm đơn xin đi muộn.",
                'field_id': 'req_late_date',
                'schedule': sched,
            }
        if 'half_morning' in units:
            if sched['afternoon_window']:
                baseline_start = sched['afternoon_window'][0]
                baseline_end = sched['afternoon_window'][1]
                schedule_note = (
                    f"Đã có đơn nghỉ phép buổi sáng được duyệt; giờ bắt đầu ca tính đi muộn chuyển sang đầu ca chiều "
                    f"({float_hour_to_hhmm(baseline_start)})."
                )
            else:
                return {
                    'ok': False,
                    'error': (
                        f"Ngày {format_date_vn(late_date)} đã có đơn nghỉ phép buổi sáng nhưng chưa có cấu hình "
                        f"giờ bắt đầu ca chiều nên chưa xác định được mốc tính đi muộn."
                    ),
                    'field_id': 'req_late_date',
                    'schedule': sched,
                }
        elif 'half_afternoon' in units and sched['morning_window']:
            baseline_end = sched['morning_window'][1]
            schedule_note = (
                f"Đã có đơn nghỉ phép buổi chiều được duyệt; khung giờ làm việc còn lại là ca sáng "
                f"({float_hour_to_hhmm(baseline_start)}–{float_hour_to_hhmm(baseline_end)})."
            )

    baseline_start_str = float_hour_to_hhmm(baseline_start)
    baseline_end_str = float_hour_to_hhmm(baseline_end)
    if not expected_time_str:
        return {
            'ok': False,
            'error': 'Vui lòng nhập Giờ dự kiến có mặt theo định dạng HH:MM.',
            'field_id': 'req_late_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }
    exp_hour, exp_str = parse_hhmm_strict(expected_time_str)
    if exp_hour is None:
        return {
            'ok': False,
            'error': 'Giờ dự kiến có mặt chưa đúng định dạng 24 giờ (HH:MM, ví dụ 09:00).',
            'field_id': 'req_late_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }
    late_minutes = round((exp_hour - baseline_start) * 60)
    if late_minutes <= 0:
        return {
            'ok': False,
            'error': f'Giờ dự kiến có mặt ({exp_str}) phải sau giờ bắt đầu ca ({baseline_start_str}); không chấp nhận số phút đi muộn bằng 0 hoặc âm.',
            'field_id': 'req_late_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }
    if exp_hour > baseline_end:
        return {
            'ok': False,
            'error': (
                f'Giờ dự kiến có mặt ({exp_str}) vượt quá giờ kết thúc ca ({baseline_end_str}). '
                'Nếu nghỉ buổi hoặc cả ngày, vui lòng gửi Đơn xin nghỉ phép.'
            ),
            'field_id': 'req_late_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }

    tz = ZoneInfo(sched['tz_name'] or DEFAULT_TZ)
    now_local = fields.Datetime.now().replace(tzinfo=UTC).astimezone(tz)
    now_hour = now_local.hour + now_local.minute / 60.0
    is_retro = late_date < now_local.date() or (late_date == now_local.date() and now_hour > exp_hour)

    return {
        'ok': True,
        'error': '',
        'late_date': late_date,
        'schedule_start': baseline_start_str,
        'schedule_end': baseline_end_str,
        'expected_time': exp_str,
        'late_minutes': int(late_minutes),
        'is_retroactive': bool(is_retro),
        'schedule_note': schedule_note,
        'schedule_source': sched['source'],
        'schedule_label': sched['source_label'],
        'schedule': sched,
    }


def compute_early_leave_details(env, employee, company, early_date, expected_time_str, exclude_request_id=None):
    """Validate and compute backend early-leave minutes strictly against configured schedule & approved leave."""
    if not early_date:
        return {'ok': False, 'error': 'Vui lòng chọn ngày xin về sớm.', 'field_id': 'req_early_date'}
    sched = resolve_employee_effective_day_schedule(env, employee, company, early_date, exclude_request_id=exclude_request_id)
    if sched['is_holiday']:
        return {
            'ok': False,
            'error': f"Ngày {format_date_vn(early_date)} là ngày lễ ({sched['holiday_name']}), không thuộc ngày làm việc.",
            'field_id': 'req_early_date',
            'schedule': sched,
        }
    if sched['is_rest_day']:
        return {
            'ok': False,
            'error': f"Ngày {format_date_vn(early_date)} là ngày nghỉ theo lịch làm việc ({sched['source_label']}), không cần gửi đơn xin về sớm.",
            'field_id': 'req_early_date',
            'schedule': sched,
        }

    baseline_start = sched['start_hour']
    baseline_end = sched['end_hour']
    schedule_note = ''

    if employee and 'tp.request' in env:
        dom = [
            ('company_id', '=', company.id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'leave_request'),
            ('approval_state', '=', 'approved'),
            ('leave_date_from', '<=', early_date),
            ('leave_date_to', '>=', early_date),
        ]
        if exclude_request_id:
            dom.append(('id', '!=', int(exclude_request_id)))
        leaves = env['tp.request'].sudo().search(dom)
        units = set(leaves.mapped('leave_unit'))
        if 'full_day' in units or ({'half_morning', 'half_afternoon'} <= units):
            return {
                'ok': False,
                'error': f"Ngày {format_date_vn(early_date)} đã có đơn nghỉ phép cả ngày được phê duyệt, không thể gửi thêm đơn xin về sớm.",
                'field_id': 'req_early_date',
                'schedule': sched,
            }
        if 'half_afternoon' in units:
            if sched['morning_window']:
                baseline_start = sched['morning_window'][0]
                baseline_end = sched['morning_window'][1]
                schedule_note = (
                    f"Đã có đơn nghỉ phép buổi chiều được duyệt; giờ kết thúc ca tính về sớm chuyển về cuối ca sáng "
                    f"({float_hour_to_hhmm(baseline_end)})."
                )
            else:
                return {
                    'ok': False,
                    'error': (
                        f"Ngày {format_date_vn(early_date)} đã có đơn nghỉ phép buổi chiều nhưng chưa có cấu hình "
                        f"giờ kết thúc ca sáng nên chưa xác định được mốc tính về sớm."
                    ),
                    'field_id': 'req_early_date',
                    'schedule': sched,
                }
        elif 'half_morning' in units and sched['afternoon_window']:
            baseline_start = sched['afternoon_window'][0]
            baseline_end = sched['afternoon_window'][1]
            schedule_note = (
                f"Đã có đơn nghỉ phép buổi sáng được duyệt; khung giờ làm việc còn lại là ca chiều "
                f"({float_hour_to_hhmm(baseline_start)}–{float_hour_to_hhmm(baseline_end)})."
            )

    baseline_start_str = float_hour_to_hhmm(baseline_start)
    baseline_end_str = float_hour_to_hhmm(baseline_end)
    if not expected_time_str:
        return {
            'ok': False,
            'error': 'Vui lòng nhập Giờ dự kiến về theo định dạng HH:MM.',
            'field_id': 'req_early_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }
    exp_hour, exp_str = parse_hhmm_strict(expected_time_str)
    if exp_hour is None:
        return {
            'ok': False,
            'error': 'Giờ dự kiến về chưa đúng định dạng 24 giờ (HH:MM, ví dụ 16:00).',
            'field_id': 'req_early_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }
    early_minutes = round((baseline_end - exp_hour) * 60)
    if early_minutes <= 0:
        return {
            'ok': False,
            'error': f'Giờ dự kiến về ({exp_str}) phải trước giờ kết thúc ca ({baseline_end_str}); không chấp nhận số phút về sớm bằng 0 hoặc âm.',
            'field_id': 'req_early_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }
    if exp_hour < baseline_start:
        return {
            'ok': False,
            'error': (
                f'Giờ dự kiến về ({exp_str}) trước giờ bắt đầu ca ({baseline_start_str}). '
                'Nếu nghỉ buổi hoặc cả ngày, vui lòng gửi Đơn xin nghỉ phép.'
            ),
            'field_id': 'req_early_expected',
            'schedule': sched,
            'schedule_start': baseline_start_str,
            'schedule_end': baseline_end_str,
            'schedule_note': schedule_note,
        }

    tz = ZoneInfo(sched['tz_name'] or DEFAULT_TZ)
    now_local = fields.Datetime.now().replace(tzinfo=UTC).astimezone(tz)
    now_hour = now_local.hour + now_local.minute / 60.0
    is_retro = early_date < now_local.date() or (early_date == now_local.date() and now_hour > baseline_end)

    return {
        'ok': True,
        'error': '',
        'early_date': early_date,
        'schedule_start': baseline_start_str,
        'schedule_end': baseline_end_str,
        'expected_time': exp_str,
        'early_minutes': int(early_minutes),
        'is_retroactive': bool(is_retro),
        'schedule_note': schedule_note,
        'schedule_source': sched['source'],
        'schedule_label': sched['source_label'],
        'schedule': sched,
    }


def compute_overtime_details(env, employee, company, ot_date, time_from_str, time_to_str, exclude_request_id=None):
    """Validate and compute planned OT minutes/hours cleanly without inventing OT payroll multipliers."""
    if not ot_date:
        return {'ok': False, 'error': 'Vui lòng chọn ngày đăng ký tăng ca.', 'field_id': 'req_ot_date'}
    sched = resolve_employee_effective_day_schedule(env, employee, company, ot_date, exclude_request_id=exclude_request_id)
    f_hour, f_str = parse_hhmm_strict(time_from_str)
    t_hour, t_str = parse_hhmm_strict(time_to_str)
    if f_hour is None:
        return {
            'ok': False,
            'error': 'Vui lòng nhập Giờ bắt đầu tăng ca theo định dạng HH:MM (ví dụ 17:30).',
            'field_id': 'req_ot_from',
            'schedule': sched,
        }
    if t_hour is None:
        return {
            'ok': False,
            'error': 'Vui lòng nhập Giờ kết thúc tăng ca theo định dạng HH:MM (ví dụ 19:30).',
            'field_id': 'req_ot_to',
            'schedule': sched,
        }
    if t_hour <= f_hour:
        return {
            'ok': False,
            'error': 'Giờ kết thúc tăng ca phải sau giờ bắt đầu trong cùng ngày.',
            'field_id': 'req_ot_to',
            'schedule': sched,
        }
    planned_min = round((t_hour - f_hour) * 60)
    if planned_min < 15:
        return {
            'ok': False,
            'error': 'Thời lượng tăng ca tối thiểu từ 15 phút trở lên.',
            'field_id': 'req_ot_to',
            'schedule': sched,
        }
    # On a scheduled working day, block OT window overlapping standard core shift hours
    if sched['is_workday'] and sched['start_hour'] < sched['end_hour']:
        # Allow lunch-break OT if break is configured; block overlap with active morning/afternoon working windows
        active_wins = (
            [sched['morning_window'], sched['afternoon_window']]
            if sched.get('half_day_configured') and sched.get('morning_window') and sched.get('afternoon_window')
            else [(sched['start_hour'], sched['end_hour'])]
        )
        for ws, we in active_wins:
            if f_hour < we and t_hour > ws:
                return {
                    'ok': False,
                    'error': (
                        f'Khung giờ tăng ca ({f_str}–{t_str}) bị trùng với giờ làm việc hành chính '
                        f'({float_hour_to_hhmm(ws)}–{float_hour_to_hhmm(we)}). Vui lòng chọn khung giờ ngoài ca hành chính.'
                    ),
                    'field_id': 'req_ot_from',
                    'schedule': sched,
                }
    # Check full-day approved leave on ot_date
    if employee and 'tp.request' in env:
        has_full_leave = env['tp.request'].sudo().search_count([
            ('company_id', '=', company.id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'leave_request'),
            ('approval_state', '=', 'approved'),
            ('leave_unit', '=', 'full_day'),
            ('leave_date_from', '<=', ot_date),
            ('leave_date_to', '>=', ot_date),
        ])
        if has_full_leave:
            return {
                'ok': False,
                'error': f'Ngày {format_date_vn(ot_date)} đang có đơn nghỉ phép cả ngày đã duyệt; không thể đăng ký tăng ca.',
                'field_id': 'req_ot_date',
                'schedule': sched,
            }
    day_kind_note = (
        f"Ngày lễ ({sched['holiday_name']})" if sched['is_holiday']
        else ('Ngày nghỉ theo lịch' if sched['is_rest_day'] else f"Ngày làm việc ({sched['start_str']}–{sched['end_str']})")
    )
    return {
        'ok': True,
        'error': '',
        'ot_date': ot_date,
        'time_from': f_str,
        'time_to': t_str,
        'planned_minutes': int(planned_min),
        'planned_hours': round(planned_min / 60.0, 2),
        'day_kind_note': day_kind_note,
        'schedule': sched,
    }


def compute_shift_swap_details(env, employee, company, swap_kind, from_date, to_date, from_shift_str='', to_shift_str='', exclude_request_id=None):
    """Validate per-employee shift swap / compensatory workday without modifying company calendar."""
    kind = swap_kind if swap_kind in ('shift_swap', 'comp_work') else 'shift_swap'
    if not from_date:
        return {'ok': False, 'error': 'Vui lòng chọn Ngày làm việc hiện tại cần đổi / nghỉ bù.', 'field_id': 'req_swap_from_date'}
    if not to_date:
        return {'ok': False, 'error': 'Vui lòng chọn Ngày thay thế / làm bù.', 'field_id': 'req_swap_to_date'}

    dept = employee.sudo().department_id if employee else False
    sched_from = resolve_attendance_day_schedule(env, company, department=dept, target_date=from_date)
    sched_to = resolve_attendance_day_schedule(env, company, department=dept, target_date=to_date)

    default_from_shift = f"{sched_from['start_str']}-{sched_from['end_str']}" if sched_from.get('start_str') and sched_from.get('end_str') else ''
    from_shift = (from_shift_str or '').strip() or default_from_shift
    to_shift_clean = (to_shift_str or '').strip()

    if kind == 'comp_work':
        if from_date == to_date:
            return {
                'ok': False,
                'error': 'Đơn Làm bù yêu cầu Ngày nghỉ gốc và Ngày làm bù phải là hai ngày khác nhau.',
                'field_id': 'req_swap_to_date',
            }
        if not sched_from['is_workday']:
            return {
                'ok': False,
                'error': f'Ngày gốc ({format_date_vn(from_date)}) không phải ngày làm việc theo lịch nên không cần đăng ký làm bù.',
                'field_id': 'req_swap_from_date',
            }
        if sched_to['is_workday']:
            return {
                'ok': False,
                'error': (
                    f'Ngày làm bù ({format_date_vn(to_date)}) vốn đã là ngày làm việc theo lịch; '
                    'không thể đăng ký làm bù vào ngày làm việc thường để tránh tính công trùng.'
                ),
                'field_id': 'req_swap_to_date',
            }
        if to_shift_clean:
            sh, _eh, win_str = parse_shift_window_strict(to_shift_clean)
            if sh is None:
                return {
                    'ok': False,
                    'error': 'Khung giờ ca làm bù phải đúng định dạng HH:MM-HH:MM (ví dụ 08:30-17:00).',
                    'field_id': 'req_swap_to_shift',
                }
            to_shift_clean = win_str
        else:
            to_shift_clean = default_from_shift
    else:
        # shift_swap: either swap across two different dates (workday -> rest day) OR swap shift hours on same workday
        if not sched_from['is_workday']:
            return {
                'ok': False,
                'error': f'Ngày ca hiện tại ({format_date_vn(from_date)}) không phải ngày làm việc theo lịch.',
                'field_id': 'req_swap_from_date',
            }
        if from_date == to_date:
            sh, _eh, win_str = parse_shift_window_strict(to_shift_clean)
            if sh is None:
                return {
                    'ok': False,
                    'error': 'Khi đổi ca trong cùng một ngày, bắt buộc nhập Khung giờ ca đề nghị thay thế theo định dạng HH:MM-HH:MM (ví dụ 07:30-16:00).',
                    'field_id': 'req_swap_to_shift',
                }
            if win_str == default_from_shift:
                return {
                    'ok': False,
                    'error': f'Khung giờ ca đề nghị ({win_str}) trùng với ca hiện tại ({default_from_shift}).',
                    'field_id': 'req_swap_to_shift',
                }
            to_shift_clean = win_str
        else:
            if sched_to['is_workday']:
                return {
                    'ok': False,
                    'error': (
                        f'Ngày đổi sang ({format_date_vn(to_date)}) đã là ngày làm việc theo lịch; '
                        'vui lòng chọn ngày nghỉ để hoán đổi hoặc chọn cùng ngày để đổi khung giờ ca.'
                    ),
                    'field_id': 'req_swap_to_date',
                }
            if to_shift_clean:
                sh, _eh, win_str = parse_shift_window_strict(to_shift_clean)
                if sh is None:
                    return {
                        'ok': False,
                        'error': 'Khung giờ ca đề nghị phải đúng định dạng HH:MM-HH:MM (ví dụ 08:30-17:00).',
                        'field_id': 'req_swap_to_shift',
                    }
                to_shift_clean = win_str
            else:
                to_shift_clean = default_from_shift

    return {
        'ok': True,
        'error': '',
        'swap_kind': kind,
        'from_date': from_date,
        'to_date': to_date,
        'from_shift': from_shift,
        'to_shift': to_shift_clean,
        'same_day': from_date == to_date,
        'schedule_from': sched_from,
        'schedule_to': sched_to,
    }


def compute_business_trip_details(env, company, department, date_from, date_to):
    """Compute calendar & working days for business trip / onsite work without inventing punches."""
    if not date_from or not date_to:
        return {'ok': False, 'error': 'Vui lòng chọn đầy đủ Từ ngày và Đến ngày.'}
    if date_to < date_from:
        return {'ok': False, 'error': 'Đến ngày không được trước Từ ngày.'}
    if (date_to - date_from).days > 180:
        return {'ok': False, 'error': 'Khoảng thời gian công tác vượt quá 180 ngày trong một đơn.'}
    working_dates = []
    calendar_dates = []
    cur = date_from
    while cur <= date_to:
        calendar_dates.append(cur.isoformat())
        sched = resolve_attendance_day_schedule(env, company, department=department, target_date=cur)
        if sched['is_workday']:
            working_dates.append(cur.isoformat())
        cur += timedelta(days=1)
    days_count = float(len(working_dates)) if working_dates else float(len(calendar_dates))
    return {
        'ok': True,
        'error': '',
        'days_count': days_count,
        'working_dates': working_dates,
        'calendar_dates': calendar_dates,
    }


def _float_to_time(hour_val):
    """Convert float hour (e.g. 8.5 -> 08:30, 17.0 -> 17:00) into datetime.time."""
    clamped = max(0.0, min(float(hour_val or 0.0), 23.983333))
    total_mins = round(clamped * 60.0)
    return time(min(total_mins // 60, 23), total_mins % 60)


def _split_day_windows(start_h, end_h, break_start=0.0, break_end=0.0):
    """Return sorted [(time_start, time_end)] windows inside one working day."""
    if end_h <= start_h:
        return []
    if break_end > break_start and start_h < break_end and end_h > break_start:
        windows = []
        if break_start > start_h:
            windows.append((_float_to_time(start_h), _float_to_time(break_start)))
        if end_h > break_end:
            windows.append((_float_to_time(break_end), _float_to_time(end_h)))
        return windows
    return [(_float_to_time(start_h), _float_to_time(end_h))]


def _parse_reference_hours(raw_str):
    """Parse '08:30-17:00' reference hours cleanly, falling back to (8.5, 17.0)."""
    match = re.match(r'^\s*(\d{1,2}):(\d{2})\s*[-–]\s*(\d{1,2}):(\d{2})\s*$', str(raw_str or ''))
    if not match:
        return 8.5, 17.0
    sh, sm, eh, em = (int(x) for x in match.groups())
    start_f = sh + sm / 60.0
    end_f = eh + em / 60.0
    if not (0.0 <= start_f < end_f <= 24.0):
        return 8.5, 17.0
    return start_f, end_f


def _resolve_company_holidays(env, company, calendar, tz_name, ref_day, horizon_days=120):
    """Fetch confirmed company-wide non-working leaves/holidays (resource_id=False)."""
    if 'resource.calendar.leaves' not in env:
        return []
    tz = ZoneInfo(tz_name or DEFAULT_TZ)
    start_bound = datetime.combine(ref_day - timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
    end_bound = datetime.combine(ref_day + timedelta(days=horizon_days), time(23, 59), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
    dom = [
        ('resource_id', '=', False),
        ('date_to', '>=', start_bound),
        ('date_from', '<=', end_bound),
    ]
    if company:
        dom += ['|', ('company_id', '=', False), ('company_id', '=', company.id)]
    if calendar:
        dom += ['|', ('calendar_id', '=', False), ('calendar_id', '=', calendar.id)]
    leaves = env['resource.calendar.leaves'].sudo().search(dom, order='date_from asc')
    ranges = []
    for lv in leaves:
        if lv.date_from and lv.date_to and lv.date_to > lv.date_from:
            ranges.append((
                lv.date_from.replace(tzinfo=UTC).astimezone(tz),
                lv.date_to.replace(tzinfo=UTC).astimezone(tz),
            ))
    return ranges


def resolve_company_working_schedule(env, company=None, department=None, ref_date=None):
    """Resolve verified working hours, holidays & timezone strictly from company config (never inventing unverified days).

    Priority:
      1. Confirmed ``tp.hr.attendance.rule`` for the company/department & reference date.
      2. Non-zero ``resource.calendar.attendance`` intervals on ``company.resource_calendar_id``.
      3. Confirmed ``tp_hr_attendance.reference_hours`` (Mon-Fri, fallback 08:30-17:00, lunch 12:00-13:00).
    """
    company = company or env.company
    partner = company.sudo().partner_id if company else None
    tz_name = (partner.tz if partner and partner.tz else None) or env.user.tz or DEFAULT_TZ
    try:
        ZoneInfo(tz_name)
    except (ZoneInfoNotFoundError, ValueError):
        tz_name = DEFAULT_TZ
    ref_day = ref_date or fields.Date.context_today(env.user)
    cal = company.sudo().resource_calendar_id if company else None
    holidays = _resolve_company_holidays(env, company, cal, tz_name, ref_day)

    # 1) Confirmed HR Attendance Rule
    if 'tp.hr.attendance.rule' in env and company:
        rules = env['tp.hr.attendance.rule'].sudo().search([
            ('company_id', '=', company.id),
            ('state', '=', 'confirmed'),
            ('date_from', '<=', ref_day),
            '|', ('date_to', '=', False), ('date_to', '>=', ref_day),
        ], order='date_from desc, id desc')
        dept_rule = rules.filtered(lambda r: department and r.department_ids and department in r.department_ids)[:1]
        comp_rule = rules.filtered(lambda r: not r.department_ids)[:1]
        chosen = dept_rule or comp_rule
        if chosen:
            day_flags = ('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')
            windows = _split_day_windows(chosen.start_hour, chosen.end_hour, chosen.break_start, chosen.break_end)
            day_windows = {idx: list(windows) for idx, f in enumerate(day_flags) if chosen[f] and windows}
            if day_windows:
                return {
                    'source': 'tp.hr.attendance.rule',
                    'tz_name': tz_name,
                    'day_windows': day_windows,
                    'holiday_ranges': holidays,
                }

    # 2) Non-zero resource.calendar intervals on company calendar
    if cal and cal.attendance_ids:
        valid_lines = cal.attendance_ids.filtered(lambda a: (a.hour_to or 0.0) > (a.hour_from or 0.0))
        if valid_lines:
            day_windows = {}
            for line in valid_lines.sorted(lambda a: (int(a.dayofweek), a.hour_from)):
                wd = int(line.dayofweek)
                day_windows.setdefault(wd, []).append((_float_to_time(line.hour_from), _float_to_time(line.hour_to)))
            return {
                'source': 'resource.calendar',
                'tz_name': tz_name,
                'day_windows': day_windows,
                'holiday_ranges': holidays,
            }

    # 3) Verified reference_hours parameter (server baseline '08:30-17:00', Mon-Fri)
    Param = env['ir.config_parameter'].sudo()
    get_param = getattr(Param, 'get_str', None) or getattr(Param, 'get_param', None)
    ref_raw = (get_param('tp_hr_attendance.reference_hours') if get_param else None) or '08:30-17:00'
    start_h, end_h = _parse_reference_hours(ref_raw)
    break_start, break_end = (12.0, 13.0) if (start_h < 12.0 and end_h > 13.0) else (0.0, 0.0)
    windows = _split_day_windows(start_h, end_h, break_start, break_end)
    return {
        'source': 'tp_hr_attendance.reference_hours',
        'tz_name': tz_name,
        'day_windows': {wd: list(windows) for wd in range(5)},
        'holiday_ranges': holidays,
    }


def add_working_hours(start_dt, hours, tz_name=DEFAULT_TZ, schedule=None):
    """Compute a deadline by adding working hours within verified working windows, skipping holidays.

    Defaults to Mon-Fri 08:30-17:00 with 12:00-13:00 lunch (7.5h/day) when no schedule is passed,
    and returns naive UTC datetime always >= start_dt.
    """
    if not start_dt or not hours or hours <= 0:
        return False
    effective_tz = (schedule or {}).get('tz_name') or tz_name or DEFAULT_TZ
    try:
        tz = ZoneInfo(effective_tz)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo(DEFAULT_TZ)
    day_windows = (schedule or {}).get('day_windows')
    if not day_windows:
        default_win = _split_day_windows(8.5, 17.0, 12.0, 13.0)
        day_windows = {wd: list(default_win) for wd in range(5)}
    holiday_ranges = list((schedule or {}).get('holiday_ranges') or [])

    current = start_dt.replace(tzinfo=UTC).astimezone(tz)
    remaining = float(hours) * 60.0  # minutes

    def _effective_day_slots(day, wins):
        slots = [
            (datetime.combine(day, ws, tzinfo=tz), datetime.combine(day, we, tzinfo=tz))
            for ws, we in wins
        ]
        if not holiday_ranges:
            return slots
        for hol_s, hol_e in holiday_ranges:
            next_slots = []
            for s_dt, e_dt in slots:
                if hol_e <= s_dt or hol_s >= e_dt:
                    next_slots.append((s_dt, e_dt))
                else:
                    if s_dt < hol_s:
                        next_slots.append((s_dt, hol_s))
                    if hol_e < e_dt:
                        next_slots.append((hol_e, e_dt))
            slots = next_slots
            if not slots:
                break
        return slots

    def next_window(dt_local):
        cur_day = dt_local.date()
        for offset in range(120):
            day = cur_day + timedelta(days=offset)
            wins = day_windows.get(day.weekday()) or []
            if not wins:
                continue
            for s_dt, e_dt in _effective_day_slots(day, wins):
                if dt_local < s_dt:
                    return s_dt, e_dt
                if s_dt <= dt_local < e_dt:
                    return dt_local, e_dt
        return dt_local, dt_local + timedelta(hours=1)

    for _step in range(5000):
        if remaining <= 0.001:
            break
        win_cur, win_end = next_window(current)
        avail = (win_end - win_cur).total_seconds() / 60.0
        if avail <= 0:
            current = win_cur + timedelta(minutes=1)
            continue
        if remaining <= avail:
            current = win_cur + timedelta(minutes=remaining)
            remaining = 0.0
            break
        remaining -= avail
        current = win_end
    return current.astimezone(UTC).replace(tzinfo=None)


def add_company_working_hours(env, start_dt, hours, company=None, department=None):
    """Add working hours using the company's confirmed working schedule."""
    if not start_dt or not hours or hours <= 0:
        return False
    ref_day = start_dt.date() if isinstance(start_dt, datetime) else fields.Date.context_today(env.user)
    sched = resolve_company_working_schedule(env, company=company, department=department, ref_date=ref_day)
    return add_working_hours(start_dt, hours, tz_name=sched['tz_name'], schedule=sched)


def elapsed_company_working_hours(env, start_dt, end_dt, company=None, department=None):
    """Return elapsed company working hours (excluding breaks/non-workdays) between two UTC datetimes."""
    if not start_dt or not end_dt or end_dt <= start_dt:
        return 0.0
    ref_day = start_dt.date() if isinstance(start_dt, datetime) else fields.Date.context_today(env.user)
    sched = resolve_company_working_schedule(env, company=company, department=department, ref_date=ref_day)
    try:
        tz = ZoneInfo(sched['tz_name'] or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo(DEFAULT_TZ)
    day_windows = sched.get('day_windows')
    if not day_windows:
        default_win = _split_day_windows(8.5, 17.0, 12.0, 13.0)
        day_windows = {wd: list(default_win) for wd in range(5)}

    cur_local = start_dt.replace(tzinfo=UTC).astimezone(tz)
    end_local = end_dt.replace(tzinfo=UTC).astimezone(tz)
    cur_date = cur_local.date()
    end_date = end_local.date()
    total_seconds = 0.0
    for _idx in range(400):
        if cur_date > end_date:
            break
        wins = day_windows.get(cur_date.weekday()) or []
        if wins:
            day_lo = cur_local if cur_date == cur_local.date() else datetime.combine(cur_date, time(0, 0), tzinfo=tz)
            day_hi = end_local if cur_date == end_date else datetime.combine(cur_date + timedelta(days=1), time(0, 0), tzinfo=tz)
            for w_start, w_end in wins:
                w_dt_start = datetime.combine(cur_date, w_start, tzinfo=tz)
                w_dt_end = datetime.combine(cur_date, w_end, tzinfo=tz)
                lo = max(day_lo, w_dt_start)
                hi = min(day_hi, w_dt_end)
                if hi > lo:
                    total_seconds += (hi - lo).total_seconds()
        cur_date += timedelta(days=1)
    return round(total_seconds / 3600.0, 2)


_SENSITIVE_PW_RE = re.compile(
    r'(?:^|[\s,;|(\[])(?:m[aâậ]t\s*kh[aẩ]u|matkhau|mk|pass(?:word|wd)?|pw|pin)\s*[:=]\s*\S+',
    re.IGNORECASE,
)


def has_sensitive_password_pattern(text):
    """Return True if free text looks like it contains an inline credential/password assignment."""
    if not text or not isinstance(text, str):
        return False
    return bool(_SENSITIVE_PW_RE.search(text))


def local_date_range_to_utc_bounds(date_from_str='', date_to_str='', tz_name=DEFAULT_TZ):
    """Convert YYYY-MM-DD inclusive local date bounds to naive UTC half-open [start, end_excl) datetimes."""
    try:
        tz = ZoneInfo(tz_name or DEFAULT_TZ)
    except (ZoneInfoNotFoundError, ValueError):
        tz = ZoneInfo(DEFAULT_TZ)
    df_str = (date_from_str or '').strip()
    dt_str = (date_to_str or '').strip()
    d_from = fields.Date.from_string(df_str) if df_str else None
    d_to = fields.Date.from_string(dt_str) if dt_str else None
    if d_from and d_to and d_from > d_to:
        raise UserError(_('Ngày bắt đầu không được lớn hơn ngày kết thúc.'))
    utc_from = datetime.combine(d_from, time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None) if d_from else None
    utc_to_excl = (
        datetime.combine(d_to + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        if d_to else None
    )
    return utc_from, utc_to_excl


def evaluate_visible_condition(condition, values_map):
    """Evaluate safe declarative visibility JSON without eval/Python expressions.

    Supports either:
      - ``{'field': 'need_car', 'op': 'eq'|'ne'|'in'|'truthy'|'falsy', 'value': ...}``
      - ``{'all': [cond, ...]}`` or ``{'any': [cond, ...]}``
    Empty or malformed conditions return True (never silently lock/lose data).
    """
    if not condition:
        return True
    if isinstance(condition, str):
        try:
            condition = json.loads(condition)
        except (json.JSONDecodeError, TypeError):
            return True
    if not isinstance(condition, dict) or not condition:
        return True
    if 'all' in condition and isinstance(condition['all'], list):
        return all(evaluate_visible_condition(c, values_map) for c in condition['all'])
    if 'any' in condition and isinstance(condition['any'], list):
        return any(evaluate_visible_condition(c, values_map) for c in condition['any'])

    fkey = (condition.get('field') or '').strip()
    if not fkey:
        return True
    op = (condition.get('op') or 'eq').strip().lower()
    actual = (values_map or {}).get(fkey)
    target = condition.get('value')

    if op == 'truthy':
        return bool(actual) and actual != []
    if op == 'falsy':
        return not actual or actual == []
    if op == 'in':
        choices = target if isinstance(target, (list, tuple, set)) else [target]
        if isinstance(actual, (list, tuple, set)):
            return any(item in choices for item in actual)
        return actual in choices
    if op == 'ne':
        return actual != target
    return actual == target


def format_dt_local(dt_value, tz_name=DEFAULT_TZ):
    if not dt_value:
        return ''
    tz = ZoneInfo(tz_name or DEFAULT_TZ)
    return dt_value.replace(tzinfo=UTC).astimezone(tz).strftime('%d/%m/%Y %H:%M')


def format_date_vn(d_value):
    if not d_value:
        return ''
    return d_value.strftime('%d/%m/%Y')
