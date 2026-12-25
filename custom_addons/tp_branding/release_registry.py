# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Single source of truth for TANPHAT ONE release status vs RBAC permissions (REL-PRUNE-001 / DEC-084).

Visibility & access for any feature require BOTH:
1. The feature is released in the active environment (`production` vs `dev_review`).
2. The current user holds the backend ACL / scope permissions.

Environment is ALWAYS determined by server-side `is_dev_review_env(env)` (never by HTTP Host header).
"""

import json
import logging
import os
import re

from odoo.addons.tp_branding.env_info import (
    DEV_REVIEW_MODE,
    PRODUCTION_MODE,
    is_dev_review_env,
)

_logger = logging.getLogger(__name__)

RELEASE_CATALOG_VERSION = '2026.12.21-kd-prune-001'
UNRELEASED_ACTION_TAG = 'tp_branding.feature_unreleased'
UNRELEASED_MESSAGE = 'Chức năng này chưa được phát hành.'

_ENV_OVERRIDES_KEY = 'TP_RELEASE_OVERRIDES'
_PARAM_OVERRIDES_KEY = 'tp_release.production_overrides'
_MODEL_PATH_RE = re.compile(r'^/(?:app|odoo)/m-([a-z0-9_.]+)(?:[/?#]|$)')


def _feature(
    key,
    *,
    label,
    addon,
    production,
    dev_review=True,
    release_version='',
    basis='',
    menu_xmlids=(),
    action_xmlids=(),
    action_xmlid_prefixes=(),
    action_tags=(),
    action_tag_prefixes=(),
    url_exact=(),
    url_prefixes=(),
    url_slug_prefixes=(),
    dedicated_models=(),
    dedicated_rpc_methods=(),
    placeholder_keys=(),
    hash_unit_keys=(),
    controller_prefixes=(),
):
    return {
        'key': key,
        'label': label,
        'addon': addon,
        'production': bool(production),
        'dev_review': bool(dev_review),
        'release_version': release_version,
        'basis': basis,
        'menu_xmlids': tuple(menu_xmlids),
        'action_xmlids': tuple(action_xmlids),
        'action_xmlid_prefixes': tuple(action_xmlid_prefixes),
        'action_tags': tuple(action_tags),
        'action_tag_prefixes': tuple(action_tag_prefixes),
        'url_exact': tuple(url_exact),
        'url_prefixes': tuple(url_prefixes),
        'url_slug_prefixes': tuple(url_slug_prefixes),
        'dedicated_models': tuple(dedicated_models),
        'dedicated_rpc_methods': tuple(dedicated_rpc_methods),
        'placeholder_keys': tuple(placeholder_keys),
        'hash_unit_keys': tuple(hash_unit_keys),
        'controller_prefixes': tuple(controller_prefixes),
    }


RELEASE_FEATURES = (
    # ------------------------------------------------------------------
    # RELEASED ON PRODUCTION (production=True)
    # ------------------------------------------------------------------
    _feature(
        'home.core',
        label='Trang chủ TPD Holding',
        addon='tp_web_home',
        production=True,
        release_version='20.0.1.3.2',
        basis='UI-HOME-001..010, rel-20261207-002',
        menu_xmlids=('tp_web_home.menu_home',),
        action_xmlids=('tp_web_home.action_home',),
        action_tags=('tp_web_home.home',),
        url_exact=('/app', '/app/trang-chu', '/app/tp-home'),
    ),
    _feature(
        'auth.account_security',
        label='Đăng nhập & Tài khoản Bảo mật',
        addon='tp_web_login,tp_branding',
        production=True,
        release_version='20.0.2.9.0',
        basis='UI-LOGIN-002, BRAND-WHITELABEL-002, rel-20261207-002',
        action_xmlids=('tp_web_login.action_account_security',),
        action_tags=('tp_web_login.account_security',),
        url_prefixes=('/app/tai-khoan/bao-mat',),
    ),
    _feature(
        'hr.workspace',
        label='Nhân sự & Cơ cấu tổ chức',
        addon='tp_hr_workspace,tp_organization,tp_hr_bank',
        production=True,
        release_version='20.0.1.5.5',
        basis='Live 39 nhân viên, 14 phòng ban thật, DEC-059/061/062',
        menu_xmlids=('tp_hr_workspace.menu_hr',),
    ),
    _feature(
        'hr.attendance',
        label='Chấm công & Đồng bộ tự động',
        addon='tp_hr_attendance',
        production=True,
        release_version='20.0.4.0.17',
        basis='Live 1,442 ngày công, đồng bộ chấm công thực tế, DEC-080/082',
        menu_xmlids=('tp_hr_attendance.menu_root',),
    ),
    _feature(
        'request.workspace',
        label='Yêu cầu phê duyệt',
        addon='tp_request',
        production=True,
        release_version='20.0.2.7.0',
        basis='Live 21 phiếu thật (ATT_CORRECTION, EQUIP_ASSIGN, HR_LEAVE)',
        menu_xmlids=('tp_request.menu_root',),
    ),
    _feature(
        'equipment.workspace',
        label='Kho thiết bị văn phòng',
        addon='tp_equipment',
        production=True,
        release_version='20.0.1.7.5',
        basis='Live 55 thiết bị, 57 phiếu giao nhận, 58 bản ghi phần mềm',
        menu_xmlids=('tp_equipment.menu_root',),
    ),
    _feature(
        'digital_office.announcements',
        label='Thông báo nội bộ',
        addon='tp_digital_office',
        production=True,
        release_version='20.0.2.2.0',
        basis='Live thông báo TBNB-2026-0003 (11 người nhận), ANN-UI-002 / ANN-ADMIN-003 (DEC-073/074/075)',
        menu_xmlids=('tp_digital_office.menu_digital_office_root', 'tp_digital_office.menu_digital_office_announcements'),
        action_xmlids=('tp_digital_office.action_announcements',),
        action_tags=('tp_digital_office.announcements',),
        url_exact=('/app/van-phong-so', '/app/thong-bao-noi-bo'),
        url_prefixes=('/app/van-phong-so/thong-bao',),
    ),
    _feature(
        'enterprise_ops.ai_assistant',
        label='Trợ lý AI Nội bộ & Kho Nội quy',
        addon='tp_enterprise_ops',
        production=True,
        release_version='20.0.1.1.3',
        basis='Live 3 hội thoại thực tế, 33 audit logs, tài liệu Nội quy làm việc (22 mục), DEC-067/069/071/079',
        action_xmlids=(
            'tp_enterprise_ops.action_ai_assistant_workspace',
            'tp_enterprise_ops.action_knowledge_docs',
            'tp_enterprise_ops.action_knowledge_reader',
            'tp_enterprise_ops.action_knowledge_section',
        ),
        action_tags=('tp_enterprise_ops.ai_assistant',),
        url_exact=('/app/dieu-hanh/tro-ly-ai', '/app/tro-ly-ai'),
    ),
    _feature(
        'personal_tools.todo',
        label='Việc cá nhân',
        addon='tp_personal_tools,project_todo',
        production=True,
        release_version='20.0.2.1.0',
        basis='PERSONAL-TOOLS-001: Việc tự tạo + việc được giao (`project.task`, `project.task.stage.personal`), KPI & Agenda Trang chủ',
        menu_xmlids=('project_todo.menu_todo_todos',),
        action_xmlids=(
            'tp_personal_tools.action_personal_todo',
            'project_todo.project_task_action_todo',
        ),
        action_tags=('tp_personal_tools.todo_workspace',),
        url_exact=('/app/to-do', '/app/cong-viec-ca-nhan'),
        url_prefixes=('/app/ca-nhan/cong-viec',),
    ),
    _feature(
        'personal_tools.calendar',
        label='Lịch làm việc',
        addon='tp_personal_tools,calendar',
        production=True,
        release_version='20.0.2.1.0',
        basis='PERSONAL-TOOLS-001: Lịch làm việc cá nhân/nhóm/phòng họp (`calendar.event`, `tp.meeting.room`) & liên kết Việc cá nhân',
        menu_xmlids=(
            'calendar.mail_menu_calendar',
            'tp_personal_tools.menu_meeting_room_booking',
            'tp_personal_tools.menu_meeting_room_settings',
        ),
        action_xmlids=(
            'calendar.action_calendar_event',
            'tp_personal_tools.action_meeting_room_booking',
            'tp_personal_tools.action_room_booking_board',
        ),
        action_tags=('tp_personal_tools.room_booking',),
        url_exact=('/app/calendar', '/app/lich-lam-viec'),
        url_prefixes=(
            '/app/ca-nhan/lich-lam-viec',
            '/app/van-phong-so/lich-hop-cong-tac',
            '/app/van-phong-so/dat-phong-hop',
        ),
    ),
    _feature(
        'home.navigation_groups',
        label='Nhóm ứng dụng & sidebar điều hướng',
        addon='tp_web_home,tp_hr_workspace',
        production=True,
        release_version='20.0.3.1.0',
        basis='NAV-GROUPS-001/003: 5 ô Trang chủ, trang nhóm/trạng thái tĩnh, không dữ liệu nghiệp vụ, không thêm quyền',
        action_tags=('tp_web_home.nav_page',),
        action_xmlid_prefixes=('tp_web_home.action_nav_',),
        url_prefixes=('/app/ung-dung',),
    ),
    _feature(
        'admin.technical',
        label='Quản trị kỹ thuật hệ thống',
        addon='tp_admin_delegation,base,base_setup',
        production=True,
        release_version='20.0.3.0.0',
        basis='DEC-062 / DEC-076 / ADMIN-SYSTEM-MULTI-001 (chỉ Admin đúng quyền trong khu vực quản trị)',
        menu_xmlids=('base.menu_administration', 'base.menu_management'),
    ),

    # ------------------------------------------------------------------
    # WITHDRAWN FROM PRODUCTION (production=False, dev_review=True)
    # ------------------------------------------------------------------
    _feature(
        'contracts.workspace',
        label='Hợp đồng dự án & Danh mục hạng mục',
        addon='tp_contract,tp_project,tp_core',
        production=False,
        release_version='dev-only',
        basis='KD-PRUNE-001: gỡ hoàn toàn phân hệ KH-KD (tp_kd_workspace); giữ module nền Hợp đồng & Danh mục hạng mục ở trạng thái chưa phát hành Production',
        menu_xmlids=(
            'tp_contract.menu_tp_contracts',
        ),
        action_xmlids=('tp_core.action_work_items',),
        action_xmlid_prefixes=('tp_contract.',),
        url_prefixes=('/app/hop-dong', '/app/danh-muc-hang-muc', '/app/du-an/danh-muc-hang-muc'),
        url_slug_prefixes=('/app/hop-dong-',),
        dedicated_models=(
            'tp.contract',
            'tp.contract.revision',
            'tp.contract.document',
            'tp.contract.audit',
            'tp.contract.audit.amount',
            'tp.contract.outbox',
            'tp.contract.idempotency',
            'tp.contract.line',
            'tp.contract.line.amount',
            'tp.contract.submission',
            'tp.contract.submission.amount',
            'tp.contract.workflow',
            'tp.contract.native.draft',
            'tp.contract.native.amendment',
            'tp.contract.native.submit',
            'tp.contract.native.return',
            'tp.contract.native.rework',
            'tp.contract.native.draft.line',
            'tp.contract.native.amount.input',
            'tp.contract.native.return.issue',
            'tp.approval.reference',
            'tp.approval.reference.amount',
            'tp.work.item',
        ),
    ),
    _feature(
        'personal_tools.discuss',
        label='Trao đổi',
        addon='mail,tp_personal_tools',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-002: thu hồi ứng dụng trò chuyện độc lập Trao đổi khỏi Production (giữ mail, bus, thông báo & bình luận trên việc)',
        menu_xmlids=('mail.menu_root_discuss',),
        action_xmlids=('mail.action_discuss', 'mail.discuss_channel_action'),
        action_tags=('mail.action_discuss',),
        url_exact=('/app/discuss', '/app/trao-doi'),
        url_prefixes=('/app/ca-nhan/trao-doi', '/app/discuss', '/app/trao-doi'),
        dedicated_rpc_methods=(
            ('discuss.channel', 'tp_get_channel_creation_options'),
            ('discuss.channel', 'tp_preview_scoped_members'),
            ('discuss.channel', 'tp_create_scoped_channel'),
            ('discuss.channel', 'tp_sync_scoped_channel_members'),
            ('discuss.channel', 'tp_preview_message_for_task'),
            ('discuss.channel', 'tp_create_task_from_message'),
            ('discuss.channel', 'tp_list_share_targets'),
            ('discuss.channel', 'tp_list_shareable_personal_items'),
            ('discuss.channel', 'tp_share_record_to_channel'),
            ('discuss.channel', 'tp_create_internal_channel'),
        ),
    ),
    _feature(
        'home.placeholder_departments',
        label='Thẻ phòng ban khung (Thiết kế, Kỹ thuật, BIM-QC, Kế toán, TADIC)',
        addon='tp_web_home',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: thẻ Sắp ra mắt / Đang phát triển chưa có nghiệp vụ hoàn chỉnh',
        placeholder_keys=('design', 'technical', 'bim', 'accounting', 'tadic', 'tech', 'recruitment'),
        hash_unit_keys=('design', 'technical', 'bim', 'accounting', 'tadic', 'tech', 'recruitment'),
    ),
    _feature(
        'hr.department_workspace',
        label='Không gian Phòng ban của tôi (khung đang phát triển)',
        addon='tp_hr_workspace',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: màn hình hiển thị "Đang phát triển — Các chức năng chuyên môn sẽ được bổ sung sau"',
        menu_xmlids=('tp_hr_workspace.menu_department_workspace',),
        action_xmlids=('tp_hr_workspace.action_department_workspace',),
        action_tags=('tp_department_workspace',),
        url_prefixes=('/app/nhan-su/phong-ban-cua-toi',),
        dedicated_rpc_methods=(('res.users', 'get_tp_department_workspace'),),
    ),
    _feature(
        'digital_office.meeting_minutes',
        label='Biên bản họp',
        addon='tp_digital_office',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: 0 biên bản trên production, giao diện .tp-do-shell cũ chưa đồng bộ UI/UX mới',
        menu_xmlids=('tp_digital_office.menu_digital_office_minutes',),
        action_xmlids=('tp_digital_office.action_meeting_minutes',),
        action_tags=('tp_digital_office.meeting_minutes',),
        url_prefixes=('/app/van-phong-so/bien-ban-hop', '/app/bien-ban-hop'),
        dedicated_models=('tp.meeting.minute', 'tp.meeting.action.item'),
    ),
    _feature(
        'reporting.workspace',
        label='Báo cáo doanh nghiệp',
        addon='tp_reporting,tp_admin_delegation',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001 / CORP_REPORT_001: 0 dữ liệu, 17/17 test nghiệm thu NOT RUN, chưa đạt pilot',
        menu_xmlids=(
            'tp_reporting.menu_root',
            'tp_reporting.menu_overview',
            'tp_reporting.menu_plans',
            'tp_reporting.menu_personal',
            'tp_reporting.menu_department',
            'tp_reporting.menu_company',
            'tp_reporting.menu_directives',
            'tp_reporting.menu_config',
            'tp_reporting.menu_templates',
            'tp_reporting.menu_sections',
            'tp_reporting.menu_schedules',
            'tp_reporting.menu_obligations',
            'tp_reporting.menu_assignments',
            'tp_reporting.menu_metrics',
            'tp_reporting.menu_values',
            'tp_admin_delegation.menu_delegated_reports',
        ),
        action_xmlids=('tp_admin_delegation.action_delegated_reports',),
        action_xmlid_prefixes=('tp_reporting.',),
        action_tag_prefixes=('tp_reporting.',),
        url_prefixes=(
            '/app/bao-cao',
            '/app/quan-tri/bao-cao-uy-quyen',
            '/app/quan-tri-bao-cao-uy-quyen',
        ),
        url_slug_prefixes=('/app/bao-cao-',),
        dedicated_models=(
            'tp.report.plan',
            'tp.report.document',
            'tp.report.directive',
            'tp.report.schedule',
            'tp.report.obligation',
            'tp.report.template',
            'tp.report.section',
            'tp.report.section.content',
            'tp.report.assignment',
            'tp.report.metric',
            'tp.report.value',
            'tp.report.priority',
            'tp.report.rating',
            'tp.report.line',
            'tp.report.snapshot',
            'tp.report.event',
            'tp.report.review',
            'tp.reporting.export',
            'tp.reporting.completion',
            'tp.reporting.dashboard',
        ),
        controller_prefixes=('/tp_reporting/',),
    ),
    _feature(
        'enterprise_governance.workspace',
        label='Điều hành Lãnh đạo, WBS/CPM & Hồ sơ dự án NAS',
        addon='tp_enterprise_governance',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: 0 dữ liệu, NAS gate OFF, chưa kiểm thử nghiệm thu vận hành chính thức',
        menu_xmlids=(
            'tp_enterprise_governance.menu_governance_root',
            'tp_enterprise_governance.menu_governance_executive',
            'tp_enterprise_governance.menu_governance_wbs',
            'tp_enterprise_governance.menu_governance_dossiers',
        ),
        action_xmlids=(
            'tp_enterprise_governance.action_executive_dashboard',
            'tp_enterprise_governance.action_project_wbs_cpm',
            'tp_enterprise_governance.action_project_dossier_nas',
        ),
        action_tags=(
            'tp_enterprise_governance.executive_dashboard',
            'tp_enterprise_governance.project_wbs',
            'tp_enterprise_governance.project_dossiers',
        ),
        url_exact=('/app/dieu-hanh', '/app/du-an'),
        url_prefixes=(
            '/app/dieu-hanh/tong-quan',
            '/app/dieu-hanh/lanh-dao',
            '/app/dieu-hanh-tong-quan',
            '/app/du-an/wbs-tien-do',
            '/app/du-an-wbs-tien-do',
            '/app/du-an/ho-so-nas',
            '/app/du-an-ho-so-nas',
        ),
        dedicated_models=(
            'tp.financial.summary.entry',
            'tp.project.dossier',
            'tp.project.dossier.version',
            'tp.nas.folder.job',
            'tp.project.baseline',
            'tp.project.milestone.log',
        ),
        dedicated_rpc_methods=(
            ('project.project', 'tp_wbs_workspace_data'),
            ('project.project', 'action_apply_engineering_wbs_template'),
            ('project.project', 'action_recompute_cpm'),
            ('project.project', 'action_capture_baseline'),
            ('project.project', 'action_adjust_milestone'),
            ('project.task', 'action_update_wbs_progress'),
        ),
        controller_prefixes=('/tp/dossier/',),
    ),
    _feature(
        'enterprise_ops.recruitment',
        label='Tuyển dụng nhân sự',
        addon='tp_enterprise_ops',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: 0 ứng viên, 0 đề xuất tuyển dụng, chưa mở vận hành chính thức',
        menu_xmlids=(
            'tp_enterprise_ops.menu_recruitment_root',
            'tp_enterprise_ops.menu_recruitment_pipeline',
        ),
        action_xmlids=(
            'tp_enterprise_ops.action_recruitment_workspace',
            'tp_enterprise_ops.action_recruitment_requisition',
        ),
        action_tags=('tp_enterprise_ops.recruitment',),
        url_prefixes=('/app/tuyen-dung',),
        dedicated_models=('tp.recruitment.requisition', 'tp.applicant.evaluation'),
        dedicated_rpc_methods=(
            ('hr.applicant', 'tp_recruitment_workspace_data'),
            ('hr.applicant', 'tp_create_applicant'),
            ('hr.applicant', 'tp_move_applicant_stage'),
            ('hr.applicant', 'tp_schedule_interview'),
            ('hr.applicant', 'tp_hire_applicant_to_employee'),
        ),
    ),
    _feature(
        'enterprise_ops.payroll_reconcile',
        label='Đối soát đầu vào Tiền lương',
        addon='tp_enterprise_ops',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: Quy chế tiền lương đang pending_approval, chưa phát hành chính thức',
        menu_xmlids=('tp_enterprise_ops.menu_payroll_reconcile',),
        action_xmlids=('tp_enterprise_ops.action_payroll_reconcile_workspace',),
        action_tags=('tp_enterprise_ops.payroll_reconcile',),
        url_prefixes=('/app/nhan-su/doi-soat-luong', '/app/doi-soat-luong'),
        dedicated_models=('tp.payroll.policy', 'tp.payroll.input.sheet', 'tp.payroll.input.line'),
    ),
    _feature(
        'enterprise_ops.survey_equipment',
        label='Thiết bị khảo sát & Kiểm định',
        addon='tp_enterprise_ops',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: 0 thiết bị khảo sát chuyên dụng trên production (Kho thiết bị chung vẫn giữ)',
        menu_xmlids=('tp_enterprise_ops.menu_survey_gear',),
        action_xmlids=(
            'tp_enterprise_ops.action_survey_equipment_workspace',
            'tp_enterprise_ops.action_survey_equipment',
        ),
        action_tags=('tp_enterprise_ops.survey_equipment',),
        url_prefixes=(
            '/app/thiet-bi/khao-sat',
            '/app/khao-sat/thiet-bi-kiem-dinh',
            '/app/thiet-bi-khao-sat',
        ),
        dedicated_rpc_methods=(
            ('maintenance.equipment', 'tp_survey_workspace_data'),
            ('maintenance.equipment', 'tp_save_survey_calibration'),
        ),
    ),
    _feature(
        'platform.legacy_menus',
        label='Điểm vào nền TPD Holding trùng lặp cũ',
        addon='tp_core,tp_project,tp_contract',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: điểm vào trùng lặp ngoài Kế hoạch Kinh doanh (module nền vẫn cài đặt)',
        menu_xmlids=(
            'tp_core.menu_platform',
            'tp_project.menu_tp_projects',
            'tp_contract.menu_tp_contracts',
            'tp_core.menu_work_items',
        ),
        action_xmlids=('tp_project.action_tp_projects',),
        url_prefixes=('/app/du-an/danh-muc-nen', '/app/nen-du-an', '/app/du-an/danh-muc-cong-viec'),
    ),
    _feature(
        'odoo.raw_default_apps',
        label='Ứng dụng Odoo mặc định chưa hoàn thiện giao diện TPD Holding',
        addon='contacts,spreadsheet_dashboard,account,project,hr_timesheet,maintenance,hr,hr_recruitment,hr_expense,utm,base',
        production=False,
        release_version='dev-only',
        basis='REL-PRUNE-001: ứng dụng Odoo mặc định (chưa phát hành như nghiệp vụ TPD Holding; vẫn giữ cài đặt cho phụ thuộc)',
        menu_xmlids=(
            'contacts.menu_contacts',
            'spreadsheet_dashboard.spreadsheet_dashboard_menu_root',
            'account.menu_finance',
            'project.menu_main_pm',
            'hr_timesheet.timesheet_menu_root',
            'maintenance.menu_maintenance_title',
            'hr.menu_hr_root',
            'hr_recruitment.menu_hr_recruitment_root',
            'hr_expense.menu_hr_expense_root',
            'utm.menu_link_tracker_root',
            'base.menu_tests',
        ),
        action_xmlids=(
            'contacts.action_contacts',
            'spreadsheet_dashboard.ir_actions_dashboard_action',
            'account.open_account_journal_dashboard_kanban',
            'account.action_move_out_invoice',
            'account.action_move_in_invoice',
            'account.action_move_journal_line',
            'account.action_account_moves_all',
            'account.res_partner_action_customer',
            'account.res_partner_action_supplier',
            'project.open_view_project_all',
            'project.open_view_project_all_group_stage',
            'project.open_view_project_template',
            'project.action_view_all_task',
            'hr_timesheet.act_hr_timesheet_line',
            'hr_timesheet.timesheet_action_all',
            'maintenance.maintenance_dashboard_action',
            'maintenance.hr_equipment_action',
            'maintenance.hr_equipment_request_action',
            'hr.open_view_employee_list_my',
            'hr.hr_department_kanban_action',
            'hr_recruitment.action_hr_job',
            'hr_recruitment.crm_case_categ0_act_job',
            'hr_recruitment.action_hr_talent_pool',
            'hr_expense.hr_expense_actions_my_all',
            'hr_expense.hr_expense_actions_to_process',
            'hr_expense.hr_expense_actions_all',
            'utm.utm_campaign_action',
            'utm.utm_source_action',
            'utm.utm_medium_action',
        ),
        action_tags=('action_spreadsheet_dashboard',),
        url_exact=(
            '/app/contacts',
            '/app/dashboards',
            '/app/accounting',
            '/app/invoicing',
            '/app/customer-invoices',
            '/app/vendor-bills',
            '/app/project',
            '/app/all-tasks',
            '/app/timesheets',
            '/app/all-timesheets',
            '/app/maintenance',
            '/app/equipments',
            '/app/maintenance-requests',
            '/app/employees',
            '/app/departments',
            '/app/recruitment',
            '/app/recruitment-applications',
            '/app/talent-pool',
            '/app/expenses',
            '/app/expenses-to-process',
            '/app/expenses-analysis',
        ),
        dedicated_models=(
            'hr.expense',
            'hr.expense.sheet',
            'spreadsheet.dashboard',
            'utm.campaign',
            'utm.source',
            'utm.medium',
            'link.tracker',
        ),
    ),
)

FEATURE_BY_KEY = {spec['key']: spec for spec in RELEASE_FEATURES}


def _clean_path(path):
    raw = str(path or '').split('?', 1)[0].split('#', 1)[0].strip()
    if raw in ('/', ''):
        return '/'
    return raw.rstrip('/') or '/'


def _normalize_to_app_path(path):
    clean = _clean_path(path)
    if clean == '/odoo':
        return '/app'
    if clean.startswith('/odoo/'):
        return '/app/' + clean[len('/odoo/'):]
    if clean.startswith('/scoped_app/'):
        return '/app/' + clean[len('/scoped_app/'):]
    return clean


def _load_production_overrides(env=None):
    """Load optional boolean overrides for emergency single-feature rollback in production."""
    overrides = {}
    sources = []
    env_raw = (os.environ.get(_ENV_OVERRIDES_KEY) or '').strip()
    if env_raw:
        sources.append(env_raw)
    if env is not None:
        try:
            param_raw = (env['ir.config_parameter'].sudo().get_str(_PARAM_OVERRIDES_KEY) or '').strip()
            if param_raw:
                sources.append(param_raw)
        except Exception:  # noqa: BLE001
            pass

    for raw_json in sources:
        try:
            parsed = json.loads(raw_json)
        except (TypeError, ValueError):
            _logger.warning('Ignoring malformed JSON in release overrides')
            continue
        if not isinstance(parsed, dict):
            continue
        for k, val in parsed.items():
            if k in FEATURE_BY_KEY and isinstance(val, bool):
                overrides[k] = val
    return overrides


def get_release_mode(env=None):
    """Return authoritative release mode (`production` or `dev_review`), independent of HTTP Host."""
    return DEV_REVIEW_MODE if is_dev_review_env(env) else PRODUCTION_MODE


def get_feature_states(env=None):
    """Return `{feature_key: bool}` for all registered features in the current environment."""
    mode = get_release_mode(env)
    is_prod = (mode == PRODUCTION_MODE)
    overrides = _load_production_overrides(env) if is_prod else {}
    states = {}
    for spec in RELEASE_FEATURES:
        key = spec['key']
        if is_prod:
            released = bool(overrides.get(key, spec['production']))
        else:
            released = bool(spec['dev_review'])
        states[key] = released
    return states


def is_feature_released(env, feature_key):
    """Return True iff `feature_key` is released in the active environment."""
    if not feature_key:
        return True
    states = get_feature_states(env)
    return bool(states.get(feature_key, False))


def require_feature_released(env, feature_key):
    """Raise UserError when a feature is unreleased in the active environment."""
    if not is_feature_released(env, feature_key):
        from odoo.exceptions import UserError
        raise UserError(UNRELEASED_MESSAGE)


def get_unreleased_specs(env=None):
    states = get_feature_states(env)
    return tuple(spec for spec in RELEASE_FEATURES if not states.get(spec['key'], False))


def get_unreleased_menu_xmlids(env=None):
    blocked = set()
    for spec in get_unreleased_specs(env):
        blocked.update(spec['menu_xmlids'])
    return frozenset(blocked)


def is_menu_xmlid_released(env, xmlid):
    if not xmlid:
        return True
    return xmlid not in get_unreleased_menu_xmlids(env)


def _path_matches_prefix(clean_app_path, prefix):
    clean_p = _clean_path(prefix)
    return clean_app_path == clean_p or clean_app_path.startswith(clean_p + '/')


def find_unreleased_feature_for_url(env, path):
    """Match a branded/native webclient path against unreleased features without breaking allowed siblings."""
    clean = _normalize_to_app_path(path)
    if clean in ('/', '/app', '/app/trang-chu', '/app/tp-home'):
        return None

    m_model = _MODEL_PATH_RE.match(clean)
    model_from_path = m_model.group(1) if m_model else ''

    for spec in get_unreleased_specs(env):
        if clean in spec['url_exact']:
            return spec
        if any(_path_matches_prefix(clean, p) for p in spec['url_prefixes']):
            return spec
        if any(clean.startswith(sp) for sp in spec['url_slug_prefixes']):
            return spec
        if model_from_path and model_from_path in spec['dedicated_models']:
            return spec
    return None


def find_unreleased_feature_for_action(
    env,
    *,
    action_dict=None,
    xmlid=None,
    tag=None,
    path=None,
    res_model=None,
):
    """Return the blocking unreleased feature spec for an action metadata tuple, or None."""
    if action_dict and isinstance(action_dict, dict):
        xmlid = xmlid or action_dict.get('xml_id') or ''
        tag = tag or action_dict.get('tag') or ''
        path = path or action_dict.get('path') or ''
        if action_dict.get('type') != 'ir.actions.client':
            res_model = res_model or action_dict.get('res_model') or action_dict.get('model_name') or ''

    for spec in get_unreleased_specs(env):
        if xmlid:
            if xmlid in spec['action_xmlids']:
                return spec
            if any(xmlid.startswith(pfx) for pfx in spec['action_xmlid_prefixes']):
                return spec
        if tag:
            if tag in spec['action_tags']:
                return spec
            if any(tag.startswith(pfx) for pfx in spec['action_tag_prefixes']):
                return spec
        if path:
            candidate = f'/app/{str(path).lstrip("/")}'
            if candidate in spec['url_exact'] or any(_path_matches_prefix(candidate, p) for p in spec['url_prefixes']):
                return spec
            if any(candidate.startswith(sp) for sp in spec['url_slug_prefixes']):
                return spec
        if res_model and res_model in spec['dedicated_models']:
            return spec
    return None


def find_unreleased_feature_for_model(env, model_name):
    if not model_name:
        return None
    for spec in get_unreleased_specs(env):
        if model_name in spec['dedicated_models']:
            return spec
    return None


def find_unreleased_feature_for_rpc(env, model_name, method_name):
    if not model_name:
        return None
    for spec in get_unreleased_specs(env):
        if model_name in spec['dedicated_models']:
            return spec
        if method_name and (model_name, method_name) in spec['dedicated_rpc_methods']:
            return spec
    return None


def get_unreleased_action_ids_and_xmlids(env):
    """Resolve unreleased action numeric IDs & explicit XML IDs from `ir_model_data`."""
    specs = get_unreleased_specs(env)
    exact_xids = set()
    prefixes = []
    for spec in specs:
        exact_xids.update(spec['action_xmlids'])
        prefixes.extend(spec['action_xmlid_prefixes'])

    if env is None or not getattr(env, 'cr', None):
        return sorted(exact_xids), []

    clauses = []
    params = []
    for xid in sorted(exact_xids):
        if '.' in xid:
            mod, name = xid.split('.', 1)
            clauses.append("(module = %s AND name = %s)")
            params.extend([mod, name])
    for pfx in prefixes:
        mod = pfx.rstrip('.')
        if mod:
            clauses.append("(module = %s)")
            params.append(mod)

    if not clauses:
        return sorted(exact_xids), []

    query = f"""
        SELECT DISTINCT module || '.' || name, res_id
        FROM ir_model_data
        WHERE model IN ('ir.actions.act_window', 'ir.actions.client', 'ir.actions.server', 'ir.actions.report')
          AND ({' OR '.join(clauses)})
    """
    env.cr.execute(query, tuple(params))
    rows = env.cr.fetchall()
    resolved_xids = sorted(exact_xids | {r[0] for r in rows})
    resolved_ids = sorted({int(r[1]) for r in rows if r[1]})
    return resolved_xids, resolved_ids


def get_client_release_payload(env):
    """Serialize compact release-gate metadata for `session_info['tp_release']`."""
    mode = get_release_mode(env)
    states = get_feature_states(env)
    unreleased = get_unreleased_specs(env)

    menu_xmlids = set()
    action_xmlid_prefixes = set()
    action_tags = set()
    action_tag_prefixes = set()
    url_exact = set()
    url_prefixes = set()
    url_slug_prefixes = set()
    models_blocked = set()
    placeholder_keys = set()
    hash_unit_keys = set()
    for spec in unreleased:
        menu_xmlids.update(spec['menu_xmlids'])
        action_xmlid_prefixes.update(spec['action_xmlid_prefixes'])
        action_tags.update(spec['action_tags'])
        action_tag_prefixes.update(spec['action_tag_prefixes'])
        url_exact.update(spec['url_exact'])
        url_prefixes.update(spec['url_prefixes'])
        url_slug_prefixes.update(spec['url_slug_prefixes'])
        models_blocked.update(spec['dedicated_models'])
        placeholder_keys.update(spec['placeholder_keys'])
        hash_unit_keys.update(spec['hash_unit_keys'])

    action_xmlids, action_ids = get_unreleased_action_ids_and_xmlids(env)
    return {
        'catalog_version': RELEASE_CATALOG_VERSION,
        'mode': mode,
        'is_production': mode == PRODUCTION_MODE,
        'unreleased_message': UNRELEASED_MESSAGE,
        'features': states,
        'unreleased_menu_xmlids': sorted(menu_xmlids),
        'unreleased_action_xmlids': action_xmlids,
        'unreleased_action_xmlid_prefixes': sorted(action_xmlid_prefixes),
        'unreleased_action_ids': action_ids,
        'unreleased_action_tags': sorted(action_tags),
        'unreleased_action_tag_prefixes': sorted(action_tag_prefixes),
        'unreleased_url_exact': sorted(url_exact),
        'unreleased_url_prefixes': sorted(url_prefixes),
        'unreleased_url_slug_prefixes': sorted(url_slug_prefixes),
        'unreleased_models': sorted(models_blocked),
        'unreleased_placeholder_keys': sorted(placeholder_keys),
        'unreleased_hash_unit_keys': sorted(hash_unit_keys),
    }
