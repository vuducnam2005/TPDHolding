# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Single-source-of-truth Home layout catalog, schema validator, and permission/release filter.

Mirrors `static/src/navigation/nav_catalog.js` and `tp_branding/release_registry.py` so that:
1. No duplicate app registry is invented; every shortcut resolves to an existing NAV_GROUPS
   entry or server-verified `ir.ui.menu` XML ID (never numeric menu IDs or arbitrary URLs).
2. Visibility on Home ALWAYS equals:
       published company layout ∩ user's live menu permissions ∩ environment release status.
3. Non-editor payloads NEVER include metadata, labels, or counts of restricted/unreleased items.
4. Initial default layout preserves the exact 6-tile NAV_HOME_ORDER and 4-block Home layout.
"""

import copy
import hashlib
import json
import re
import unicodedata

from odoo.exceptions import ValidationError

SCHEMA_VERSION = 2
SUPPORTED_SCHEMA_VERSIONS = frozenset((1, 2))
MAX_PAYLOAD_BYTES = 65536
MAX_SECTIONS = 6
MAX_SHORTCUTS = 60
MAX_FOLDERS = 20
MAX_FOLDER_CHILDREN = 24
MAX_LABEL_LEN = 60
MAX_KPI_LABEL_LEN = 40
MAX_TITLE_LEN = 60
MAX_SUBTITLE_LEN = 120
MAX_SUMMARY_LEN = 200
MAX_REVISIONS_PER_COMPANY = 30

_ID_RE = re.compile(r"^[a-zA-Z0-9_-]{2,64}$")
_MENU_XMLID_RE = re.compile(r"^[a-z0-9_]+\.[a-zA-Z0-9_]+$")
_UNSAFE_TEXT_RE = re.compile(
    r"(<|>|javascript\s*:|vbscript\s*:|data\s*:|[\x00-\x1f\x7f])",
    re.IGNORECASE,
)

# Controlled SVG icons rendered by `tp_web_home.AdminIcon` (zero external runtime dependency).
ALLOWED_ICONS = (
    {"key": "users", "label": "Nhân sự / Nhóm người"},
    {"key": "office", "label": "Văn phòng số"},
    {"key": "bar-chart", "label": "Báo cáo & Biểu đồ"},
    {"key": "check-square", "label": "Công việc / Checklist"},
    {"key": "box", "label": "Kho thiết bị"},
    {"key": "contact", "label": "CRM / Đối tác"},
    {"key": "clock", "label": "Chấm công / Đồng hồ"},
    {"key": "calendar", "label": "Lịch làm việc / Phòng họp"},
    {"key": "kpi-bell", "label": "Thông báo"},
    {"key": "kpi-requests", "label": "Đề xuất & Phê duyệt"},
    {"key": "building", "label": "Tổ chức / Phòng ban"},
    {"key": "briefcase", "label": "Kinh doanh / Nghiệp vụ"},
    {"key": "target", "label": "Mục tiêu / Kế hoạch"},
    {"key": "file-text", "label": "Văn bản / Hồ sơ"},
    {"key": "contracts", "label": "Hợp đồng"},
    {"key": "projects", "label": "Dự án"},
    {"key": "folder", "label": "Thư mục / Nhóm"},
    {"key": "grid-four", "label": "Tổng hợp / Ứng dụng"},
    {"key": "star", "label": "Thường dùng / Nổi bật"},
    {"key": "shield", "label": "Quản trị / Bảo mật"},
    {"key": "settings", "label": "Cài đặt hệ thống"},
    {"key": "sliders", "label": "Cấu hình / Điều khiển"},
    {"key": "wrench", "label": "Bảo trì / Sửa chữa"},
    {"key": "layers", "label": "Thiết kế / Danh mục"},
    {"key": "hardhat", "label": "Kỹ thuật / Hiện trường"},
    {"key": "cube", "label": "Mô hình / Tài sản"},
    {"key": "calculator", "label": "Kế toán / Tài chính"},
    {"key": "wallet", "label": "Chi phí / Ví"},
    {"key": "receipt", "label": "Hóa đơn / Phiếu"},
    {"key": "landmark", "label": "Ngân hàng / Cơ quan"},
    {"key": "trending-up", "label": "Tăng trưởng / Xu hướng"},
    {"key": "compass", "label": "Điều hành"},
    {"key": "kanban", "label": "Bảng tiến độ"},
    {"key": "user-plus", "label": "Tuyển dụng / Tài khoản"},
    {"key": "message-circle", "label": "Trao đổi"},
    {"key": "link", "label": "Liên kết"},
    {"key": "home", "label": "Trang chủ"},
)
ALLOWED_ICON_KEYS = frozenset(i["key"] for i in ALLOWED_ICONS)

# Controlled WCAG-tested brand palettes matching `home_launcher.scss`.
ALLOWED_PALETTES = (
    {"key": "hr-admin", "label": "Ngọc lục bảo", "swatch": "#0F766E", "tint": "#E8F7F4"},
    {"key": "office", "label": "Xanh dương TPD", "swatch": "#1D5FBF", "tint": "#EAF2FE"},
    {"key": "planning", "label": "Tím kế hoạch", "swatch": "#6D3FC0", "tint": "#F1ECFD"},
    {"key": "todo", "label": "Xanh lá công việc", "swatch": "#236B4B", "tint": "#ECF8F2"},
    {"key": "equipment", "label": "Nâu đất kho vận", "swatch": "#874B39", "tint": "#FAF0ED"},
    {"key": "crm", "label": "Xanh hoàng gia", "swatch": "#2B4EA2", "tint": "#ECF2FD"},
    {"key": "attendance", "label": "Xanh biển sáng", "swatch": "#226D83", "tint": "#E9F7FC"},
    {"key": "requests", "label": "Tím phê duyệt", "swatch": "#633CA3", "tint": "#F2EBFE"},
    {"key": "calendar", "label": "Xanh da trời", "swatch": "#226094", "tint": "#EAF4FD"},
    {"key": "technical", "label": "Vàng hổ phách", "swatch": "#9C5C13", "tint": "#FEF6EC"},
    {"key": "accounting", "label": "Xanh lục tươi", "swatch": "#316B2F", "tint": "#EFFAF0"},
    {"key": "tadic", "label": "Xanh chàm", "swatch": "#343D8B", "tint": "#EEEEFD"},
    {"key": "all-apps", "label": "Xám ghi trung tính", "swatch": "#394156", "tint": "#ECEFF8"},
)
ALLOWED_PALETTE_KEYS = frozenset(p["key"] for p in ALLOWED_PALETTES)

ALLOWED_SIZES = (
    {"key": "sm", "label": "Nhỏ", "hint": "Gọn nhẹ, hiển thị nhiều ứng dụng"},
    {"key": "md", "label": "Vừa", "hint": "Tiêu chuẩn mặc định"},
    {"key": "lg", "label": "Lớn", "hint": "Thẻ nổi bật rộng 2 cột"},
)
ALLOWED_SIZE_KEYS = frozenset(s["key"] for s in ALLOWED_SIZES)

ALLOWED_ICON_SCALES = ("sm", "md", "lg")
ALLOWED_DENSITIES = ("compact", "comfortable", "spacious")
ALLOWED_COLUMNS = (0, 2, 3, 4)

ALLOWED_BANNER_STYLES = (
    {"key": "full", "label": "Đầy đủ"},
    {"key": "compact", "label": "Thu gọn"},
)
ALLOWED_BANNER_STYLE_KEYS = frozenset(s["key"] for s in ALLOWED_BANNER_STYLES)

ALLOWED_KPI_THEMES = (
    {"key": "blue", "label": "Xanh dương", "swatch": "#4E7DE8", "tint": "#EAF2FE"},
    {"key": "purple", "label": "Tím", "swatch": "#9464D8", "tint": "#F2EBFE"},
    {"key": "green", "label": "Xanh lá", "swatch": "#47A76A", "tint": "#ECF8F2"},
    {"key": "amber", "label": "Hổ phách", "swatch": "#E8AA40", "tint": "#FEF6EC"},
    {"key": "teal", "label": "Ngọc lục bảo", "swatch": "#0F766E", "tint": "#E8F7F4"},
    {"key": "rose", "label": "Đỏ san hô", "swatch": "#D9536F", "tint": "#FDF0F2"},
    {"key": "indigo", "label": "Xanh chàm", "swatch": "#4353B8", "tint": "#EEEEFD"},
    {"key": "slate", "label": "Xám ghi", "swatch": "#475569", "tint": "#EEF2F7"},
)
ALLOWED_KPI_THEME_KEYS = frozenset(t["key"] for t in ALLOWED_KPI_THEMES)
ALLOWED_KPI_COLUMNS = (0, 2, 3, 4)

KPI_CARD_DEFS = (
    {"key": "hr", "label": "Nhân sự", "scope": "admin", "default_theme": "blue", "default_icon": "kpi-hr"},
    {"key": "requests", "label": "Yêu cầu phê duyệt", "scope": "both", "default_theme": "purple", "default_icon": "kpi-requests"},
    {"key": "tasks", "label": "Công việc", "scope": "admin", "default_theme": "green", "default_icon": "kpi-tasks"},
    {"key": "announcements", "label": "Thông báo", "scope": "both", "default_theme": "amber", "default_icon": "kpi-bell"},
    {"key": "emp_tasks", "label": "Việc chưa hoàn thành", "scope": "employee", "default_theme": "blue", "default_icon": "kpi-tasks"},
    {"key": "emp_attendance", "label": "Chấm công hôm nay", "scope": "employee", "default_theme": "amber", "default_icon": "clock"},
    {"key": "emp_calendar", "label": "Lịch hẹn hôm nay", "scope": "employee", "default_theme": "green", "default_icon": "calendar"},
)
KPI_CARD_KEYS = frozenset(k["key"] for k in KPI_CARD_DEFS)
KPI_CARD_BY_KEY = {k["key"]: k for k in KPI_CARD_DEFS}

ALLOWED_DEFAULT_PERIODS = frozenset(("", "this_week", "this_month", "all"))

BLOCK_DEFS = (
    {"key": "banner", "label": "Banner thương hiệu", "default_span": "full", "required": False, "full_only": True},
    {"key": "kpi_bar", "label": "Thanh thẻ chỉ số (KPI)", "default_span": "full", "required": False, "full_only": True},
    {"key": "apps", "label": "Ứng dụng", "default_span": "wide", "required": True, "full_only": False},
    {"key": "agenda", "label": "Công việc hôm nay", "default_span": "narrow", "required": False, "full_only": False},
    {"key": "bar_chart", "label": "Tình hình công việc", "default_span": "wide", "required": False, "full_only": False},
    {"key": "donut_chart", "label": "Tỷ lệ công việc", "default_span": "narrow", "required": False, "full_only": False},
)
BLOCK_KEYS = frozenset(b["key"] for b in BLOCK_DEFS)
BLOCK_BY_KEY = {b["key"]: b for b in BLOCK_DEFS}
ALLOWED_BLOCK_SPANS = frozenset(("wide", "narrow", "half", "full"))

# Features explicitly withdrawn from Production (Category D vs Category C unreleased).
WITHDRAWN_FEATURES = frozenset((
    "contracts.workspace",
    "personal_tools.discuss",
    "odoo.raw_default_apps",
    "platform.legacy_menus",
))

# Canonical default Home tiles matching `NAV_HOME_ORDER` in `nav_catalog.js`.
DEFAULT_HOME_TARGET_KEYS = (
    "nav_group:hr_admin",
    "nav_group:office",
    "nav_group:planning",
    "nav_group:personal",
    "nav_group:equipment",
    "nav_group:crm",
)

# Canonical catalog definitions mirrored from `nav_catalog.js`.
# Every entry binds strictly to existing menu XML IDs & release feature keys.
CATALOG_ENTRIES = (
    # 1. Business groups & primary apps (`NAV_HOME_ORDER`)
    {
        "target_key": "nav_group:hr_admin",
        "entry_type": "group",
        "category": "Ứng dụng chính",
        "nav_group_key": "hr_admin",
        "label": "Nhân sự và Hành chính",
        "description": "Tổ chức, nhân sự, chấm công, lương, tuyển dụng và đánh giá.",
        "icon": "users",
        "palette": "hr-admin",
        "feature": "home.navigation_groups",
        "any_menu_xmlids": ("tp_hr_workspace.menu_hr", "tp_hr_attendance.menu_root"),
        "aliases": "nhan su hanh chinh hr cham cong to chuc phong ban",
    },
    {
        "target_key": "nav_group:office",
        "entry_type": "group",
        "category": "Ứng dụng chính",
        "nav_group_key": "office",
        "label": "Văn phòng số",
        "description": "Thông báo nội bộ, đề xuất phê duyệt, lịch làm việc, lịch họp và công tác.",
        "icon": "office",
        "palette": "office",
        "feature": "home.navigation_groups",
        "any_menu_xmlids": (
            "tp_digital_office.menu_digital_office_announcements",
            "tp_request.menu_root",
            "calendar.mail_menu_calendar",
            "tp_personal_tools.menu_meeting_room_booking",
        ),
        "aliases": "van phong so thong bao de xuat phe duyet lich phong hop",
    },
    {
        "target_key": "nav_group:planning",
        "entry_type": "group",
        "category": "Ứng dụng chính",
        "nav_group_key": "planning",
        "label": "Lập KH và Báo cáo",
        "description": "Lập kế hoạch mục tiêu và Báo cáo kết quả theo phạm vi.",
        "icon": "bar-chart",
        "palette": "planning",
        "feature": "home.navigation_groups",
        "allow_placeholder_hub": True,
        "any_menu_xmlids": ("tp_reporting.menu_plans", "tp_reporting.menu_overview", "tp_reporting.menu_root"),
        "aliases": "lap ke hoach bao cao muc tieu quy thang tuan planning reporting",
    },
    {
        "target_key": "nav_group:personal",
        "entry_type": "app",
        "category": "Ứng dụng chính",
        "nav_group_key": "personal",
        "label": "Việc cá nhân",
        "description": "Việc tự tạo và việc được giao, liên kết Lịch làm việc.",
        "icon": "check-square",
        "palette": "todo",
        "feature": "personal_tools.todo",
        "menu_xmlid": "project_todo.menu_todo_todos",
        "aliases": "viec ca nhan todo cong viec cua toi",
    },
    {
        "target_key": "nav_group:equipment",
        "entry_type": "app",
        "category": "Ứng dụng chính",
        "nav_group_key": "equipment",
        "label": "Kho thiết bị",
        "description": "Quản lý thiết bị văn phòng, bàn giao, sửa chữa và kiểm kê.",
        "icon": "box",
        "palette": "equipment",
        "feature": "equipment.workspace",
        "menu_xmlid": "tp_equipment.menu_root",
        "aliases": "kho thiet bi tai san equipment ban giao kiem ke",
    },
    {
        "target_key": "nav_group:crm",
        "entry_type": "app",
        "category": "Ứng dụng chính",
        "nav_group_key": "crm",
        "label": "CRM",
        "description": "Quản lý khách hàng, đối tác, nhà thầu phụ và chủ đầu tư.",
        "icon": "contact",
        "palette": "crm",
        "feature": "",
        "menu_xmlid": "crm.crm_menu_root",
        "aliases": "crm khach hang doi tac nha thau phu chu dau tu partner",
    },
    # 2. Direct functional shortcuts inside business groups (`nav_section:*`)
    {
        "target_key": "nav_section:hr_admin:organization",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "hr_admin",
        "nav_section_key": "organization",
        "label": "Tổ chức",
        "description": "Sơ đồ tổ chức, công ty thành viên, phòng ban, chức vụ và nơi làm việc.",
        "icon": "building",
        "palette": "hr-admin",
        "feature": "hr.workspace",
        "menu_xmlid": "tp_hr_workspace.menu_group_organization",
        "any_menu_xmlids": (
            "tp_hr_workspace.menu_hierarchy",
            "tp_hr_workspace.menu_departments",
            "tp_hr_workspace.menu_locations",
        ),
        "aliases": "to chuc so do phong ban chuc vu noi lam viec",
    },
    {
        "target_key": "nav_section:hr_admin:hr",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "hr_admin",
        "nav_section_key": "hr",
        "label": "Nhân sự",
        "description": "Tổng quan nhân sự và danh sách hồ sơ nhân viên.",
        "icon": "users",
        "palette": "hr-admin",
        "feature": "hr.workspace",
        "menu_xmlid": "tp_hr_workspace.menu_hr",
        "aliases": "nhan su ho so nhan vien danh ba",
    },
    {
        "target_key": "nav_section:hr_admin:attendance",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "hr_admin",
        "nav_section_key": "attendance",
        "label": "Chấm công",
        "description": "Tổng quan chấm công, công của tôi, bảng công và yêu cầu chấm công.",
        "icon": "clock",
        "palette": "attendance",
        "feature": "hr.attendance",
        "menu_xmlid": "tp_hr_attendance.menu_root",
        "aliases": "cham cong bang cong cong cua toi attendance",
    },
    {
        "target_key": "nav_section:office:announcements",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "office",
        "nav_section_key": "announcements",
        "label": "Thông báo nội bộ",
        "description": "Thông báo nhận, cần xác nhận và phát hành thông báo.",
        "icon": "kpi-bell",
        "palette": "office",
        "feature": "digital_office.announcements",
        "menu_xmlid": "tp_digital_office.menu_digital_office_announcements",
        "aliases": "thong bao noi bo announcement",
    },
    {
        "target_key": "nav_section:office:requests",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "office",
        "nav_section_key": "requests",
        "label": "Yêu cầu phê duyệt",
        "description": "Gửi đề nghị, duyệt đơn và theo dõi xử lý phê duyệt.",
        "icon": "kpi-requests",
        "palette": "requests",
        "feature": "request.workspace",
        "menu_xmlid": "tp_request.menu_root",
        "aliases": "yeu cau phe duyet de xuat don to trinh request",
    },
    {
        "target_key": "nav_section:office:calendar",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "office",
        "nav_section_key": "calendar",
        "label": "Lịch làm việc",
        "description": "Lịch cá nhân, nhóm, cuộc họp và liên kết công việc.",
        "icon": "calendar",
        "palette": "calendar",
        "feature": "personal_tools.calendar",
        "menu_xmlid": "calendar.mail_menu_calendar",
        "aliases": "lich lam viec calendar lich hop",
    },
    {
        "target_key": "nav_section:office:rooms",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "office",
        "nav_section_key": "rooms",
        "label": "Đặt lịch họp và công tác",
        "description": "Điều hành lịch họp trong công ty, lịch gặp khách hàng, công tác và hội thảo ngoài công ty.",
        "icon": "calendar",
        "palette": "office",
        "feature": "personal_tools.calendar",
        "menu_xmlid": "tp_personal_tools.menu_meeting_room_booking",
        "aliases": "dat phong hop meeting room phong hop dat lich hop va cong tac hop khach hang hoi thao ngoai cong ty",
    },
    {
        "target_key": "nav_section:planning:plans",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "planning",
        "nav_section_key": "plans",
        "label": "Lập kế hoạch mục tiêu",
        "description": "Mục tiêu quý, kế hoạch tháng và kế hoạch tuần.",
        "icon": "target",
        "palette": "planning",
        "feature": "reporting.workspace",
        "menu_xmlid": "tp_reporting.menu_plans",
        "aliases": "lap ke hoach muc tieu quy thang tuan",
    },
    {
        "target_key": "nav_section:planning:reports",
        "entry_type": "shortcut",
        "category": "Lối tắt chức năng",
        "nav_group_key": "planning",
        "nav_section_key": "reports",
        "label": "Báo cáo doanh nghiệp",
        "description": "Báo cáo cá nhân, phòng ban và công ty.",
        "icon": "bar-chart",
        "palette": "planning",
        "feature": "reporting.workspace",
        "menu_xmlid": "tp_reporting.menu_overview",
        "aliases": "bao cao doanh nghiep bao cao ket qua",
    },
    # 3. Direct leaf shortcuts (`menu:*`) — single action source, strictly menu-permissioned
    {
        "target_key": "menu:tp_hr_workspace.menu_hierarchy",
        "entry_type": "shortcut",
        "category": "Lối tắt nhanh",
        "label": "Sơ đồ tổ chức",
        "description": "Sơ đồ cơ cấu tổ chức và quản lý toàn công ty.",
        "icon": "building",
        "palette": "hr-admin",
        "feature": "hr.workspace",
        "menu_xmlid": "tp_hr_workspace.menu_hierarchy",
        "aliases": "so do to chuc org chart quan ly",
    },
    {
        "target_key": "menu:tp_hr_attendance.menu_mine",
        "entry_type": "shortcut",
        "category": "Lối tắt nhanh",
        "label": "Công của tôi",
        "description": "Xem ngày công, giờ vào ra và gửi đơn chấm công cá nhân.",
        "icon": "clock",
        "palette": "attendance",
        "feature": "hr.attendance",
        "menu_xmlid": "tp_hr_attendance.menu_mine",
        "aliases": "cong cua toi cham cong ca nhan",
    },
    {
        "target_key": "menu:tp_hr_attendance.menu_board",
        "entry_type": "shortcut",
        "category": "Lối tắt nhanh",
        "label": "Bảng chấm công",
        "description": "Bảng chấm công tổng hợp theo ngày, tuần, tháng.",
        "icon": "clock",
        "palette": "attendance",
        "feature": "hr.attendance",
        "menu_xmlid": "tp_hr_attendance.menu_board",
        "aliases": "bang cham cong bang cong",
    },
    {
        "target_key": "menu:tp_request.menu_to_approve",
        "entry_type": "shortcut",
        "category": "Lối tắt nhanh",
        "label": "Cần tôi duyệt",
        "description": "Danh sách yêu cầu đang chờ bạn phê duyệt.",
        "icon": "kpi-requests",
        "palette": "requests",
        "feature": "request.workspace",
        "menu_xmlid": "tp_request.menu_to_approve",
        "aliases": "can toi duyet phe duyet yeu cau",
    },
    {
        "target_key": "menu:tp_equipment.menu_handover_hub",
        "entry_type": "shortcut",
        "category": "Lối tắt nhanh",
        "label": "Cấp phát & thu hồi thiết bị",
        "description": "Quản lý phiếu bàn giao, điều chuyển và thu hồi thiết bị.",
        "icon": "box",
        "palette": "equipment",
        "feature": "equipment.workspace",
        "menu_xmlid": "tp_equipment.menu_handover_hub",
        "aliases": "cap phat thu hoi ban giao thiet bi",
    },
    {
        "target_key": "menu:base.menu_administration",
        "entry_type": "admin",
        "category": "Quản trị hệ thống",
        "label": "Cài đặt hệ thống",
        "description": "Thiết lập kỹ thuật, tài khoản và phân quyền hệ thống.",
        "icon": "settings",
        "palette": "all-apps",
        "feature": "admin.technical",
        "menu_xmlid": "base.menu_administration",
        "aliases": "cai dat he thong settings quan tri",
    },
    {
        "target_key": "menu:base.menu_management",
        "entry_type": "admin",
        "category": "Quản trị hệ thống",
        "label": "Quản lý ứng dụng",
        "description": "Danh sách module kỹ thuật đang cài đặt (Admin hệ thống).",
        "icon": "sliders",
        "palette": "all-apps",
        "feature": "admin.technical",
        "menu_xmlid": "base.menu_management",
        "aliases": "quan ly ung dung apps module",
    },
    # 4. Known non-released / withdrawn / undeveloped items so the catalog clearly
    # distinguishes A (available) vs C (unreleased) vs D (withdrawn) vs E (undeveloped)
    {
        "target_key": "menu:mail.menu_root_discuss",
        "entry_type": "app",
        "category": "Chức năng DEV / Thu hồi",
        "label": "Trao đổi",
        "description": "Ứng dụng trò chuyện độc lập.",
        "icon": "message-circle",
        "palette": "tadic",
        "feature": "personal_tools.discuss",
        "menu_xmlid": "mail.menu_root_discuss",
        "aliases": "trao doi discuss chat",
    },
    {
        "target_key": "menu:tp_enterprise_ops.menu_recruitment_pipeline",
        "entry_type": "shortcut",
        "category": "Chức năng DEV / Thu hồi",
        "label": "Tuyển dụng",
        "description": "Hồ sơ ứng viên và tiếp nhận nhân sự.",
        "icon": "user-plus",
        "palette": "hr-admin",
        "feature": "enterprise_ops.recruitment",
        "menu_xmlid": "tp_enterprise_ops.menu_recruitment_pipeline",
        "aliases": "tuyen dung ung vien recruitment",
    },
    {
        "target_key": "menu:tp_enterprise_ops.menu_payroll_reconcile",
        "entry_type": "shortcut",
        "category": "Chức năng DEV / Thu hồi",
        "label": "Đối soát tiền lương",
        "description": "Đối soát dữ liệu đầu vào tiền lương.",
        "icon": "receipt",
        "palette": "accounting",
        "feature": "enterprise_ops.payroll_reconcile",
        "menu_xmlid": "tp_enterprise_ops.menu_payroll_reconcile",
        "aliases": "luong doi soat payroll",
    },
    {
        "target_key": "menu:tp_digital_office.menu_digital_office_minutes",
        "entry_type": "shortcut",
        "category": "Chức năng DEV / Thu hồi",
        "label": "Biên bản họp",
        "description": "Lưu trữ và theo dõi biên bản họp.",
        "icon": "file-text",
        "palette": "office",
        "feature": "digital_office.meeting_minutes",
        "menu_xmlid": "tp_digital_office.menu_digital_office_minutes",
        "aliases": "bien ban hop meeting minutes",
    },
)

CATALOG_BY_KEY = {entry["target_key"]: entry for entry in CATALOG_ENTRIES}

STATUS_LABELS_VI = {
    "available": "Khả dụng",
    "no_access": "Không có quyền",
    "unreleased": "Chưa phát hành",
    "withdrawn": "Đã thu hồi khỏi Production",
    "undeveloped": "Chưa cài đặt / chưa phát triển",
}


def fold_text(value):
    text = (
        unicodedata.normalize("NFD", str(value or ""))
        .replace("đ", "d")
        .replace("Đ", "D")
    )
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", text).strip().lower()


def default_banner_config():
    return {
        "visible": True,
        "style": "full",
        "title": "",
        "subtitle": "",
    }


def default_kpi_bar_config():
    return {
        "visible": True,
        "columns": 0,
        "size": "md",
        "items": [
            {
                "key": d["key"],
                "visible": True,
                "label": "",
                "icon": "",
                "theme": "",
            }
            for d in KPI_CARD_DEFS
        ],
    }


def default_blocks_config():
    out = []
    for b in BLOCK_DEFS:
        entry = {
            "key": b["key"],
            "visible": True,
            "span": b["default_span"],
            "title": "",
            "show_subtitle": True,
        }
        if b["key"] == "bar_chart":
            entry["default_period"] = ""
        if b["key"] == "agenda":
            entry["max_items"] = 0
        out.append(entry)
    return out


def default_home_layout_config():
    """Return canonical default config matching exact current Home layout."""
    items = []
    for target_key in DEFAULT_HOME_TARGET_KEYS:
        short_id = target_key.split(":", 1)[1]
        items.append({
            "id": f"item_{short_id}",
            "kind": "shortcut",
            "target_key": target_key,
            "label": "",
            "icon": "",
            "palette": "",
            "size": "md",
        })
    return {
        "schema_version": SCHEMA_VERSION,
        "banner": default_banner_config(),
        "kpi_bar": default_kpi_bar_config(),
        "grid": {
            "columns": 0,
            "density": "comfortable",
            "icon_scale": "md",
            "default_tile_size": "md",
        },
        "sections": [
            {
                "id": "sec_main",
                "title": "",
                "items": items,
            },
        ],
        "blocks": default_blocks_config(),
    }


def upgrade_legacy_layout_config(config):
    """Non-destructively normalize v1 or partial configs to v2 whole-home shape."""
    if not isinstance(config, dict):
        return default_home_layout_config()
    out = copy.deepcopy(config)
    defaults = default_home_layout_config()

    # 1. Banner
    raw_banner = out.get("banner") if isinstance(out.get("banner"), dict) else {}
    banner = {
        "visible": bool(raw_banner.get("visible", True)),
        "style": raw_banner.get("style") if raw_banner.get("style") in ALLOWED_BANNER_STYLE_KEYS else "full",
        "title": raw_banner.get("title") if isinstance(raw_banner.get("title"), str) else "",
        "subtitle": raw_banner.get("subtitle") if isinstance(raw_banner.get("subtitle"), str) else "",
    }

    # 2. KPI bar
    raw_kpi = out.get("kpi_bar") if isinstance(out.get("kpi_bar"), dict) else {}
    kpi_items = []
    seen_kpi = set()
    for it in (raw_kpi.get("items") if isinstance(raw_kpi.get("items"), list) else []):
        if isinstance(it, dict) and it.get("key") in KPI_CARD_KEYS and it["key"] not in seen_kpi:
            seen_kpi.add(it["key"])
            kpi_items.append({
                "key": it["key"],
                "visible": bool(it.get("visible", True)),
                "label": it.get("label") if isinstance(it.get("label"), str) else "",
                "icon": it.get("icon") if it.get("icon") in ALLOWED_ICON_KEYS else "",
                "theme": it.get("theme") if it.get("theme") in ALLOWED_KPI_THEME_KEYS else "",
            })
    for d in KPI_CARD_DEFS:
        if d["key"] not in seen_kpi:
            kpi_items.append({"key": d["key"], "visible": True, "label": "", "icon": "", "theme": ""})
    kpi_cols = raw_kpi.get("columns", 0)
    kpi_bar = {
        "visible": bool(raw_kpi.get("visible", True)),
        "columns": kpi_cols if kpi_cols in ALLOWED_KPI_COLUMNS and not isinstance(kpi_cols, bool) else 0,
        "size": raw_kpi.get("size") if raw_kpi.get("size") in ALLOWED_SIZE_KEYS else "md",
        "items": kpi_items,
    }

    # 3. Blocks (prepend banner & kpi_bar if legacy v1 config only listed 4 blocks)
    raw_blocks = out.get("blocks") if isinstance(out.get("blocks"), list) else []
    norm_blocks = []
    seen_blocks = set()
    for rb in raw_blocks:
        if not isinstance(rb, dict):
            continue
        bkey = rb.get("key")
        if bkey not in BLOCK_KEYS or bkey in seen_blocks:
            continue
        seen_blocks.add(bkey)
        bdef = BLOCK_BY_KEY[bkey]
        span = "full" if bdef["full_only"] else (
            rb.get("span") if rb.get("span") in ALLOWED_BLOCK_SPANS else bdef["default_span"]
        )
        entry = {
            "key": bkey,
            "visible": True if bdef["required"] else bool(rb.get("visible", True)),
            "span": span,
            "title": rb.get("title") if isinstance(rb.get("title"), str) else "",
            "show_subtitle": bool(rb.get("show_subtitle", True)),
        }
        if bkey == "bar_chart":
            dp = rb.get("default_period", "")
            entry["default_period"] = dp if dp in ALLOWED_DEFAULT_PERIODS else ""
        if bkey == "agenda":
            mi = rb.get("max_items", 0)
            entry["max_items"] = mi if isinstance(mi, int) and not isinstance(mi, bool) and (mi == 0 or 3 <= mi <= 10) else 0
        norm_blocks.append(entry)

    # Prepend missing top tiers (banner, kpi_bar) in canonical order; append any other missing blocks
    missing_top = []
    for top_key in ("banner", "kpi_bar"):
        if top_key not in seen_blocks:
            seen_blocks.add(top_key)
            top_vis = banner["visible"] if top_key == "banner" else kpi_bar["visible"]
            missing_top.append({
                "key": top_key,
                "visible": top_vis,
                "span": "full",
                "title": "",
                "show_subtitle": True,
            })
    norm_blocks = missing_top + norm_blocks
    for b in BLOCK_DEFS:
        if b["key"] not in seen_blocks:
            entry = {
                "key": b["key"],
                "visible": True,
                "span": b["default_span"],
                "title": "",
                "show_subtitle": True,
            }
            if b["key"] == "bar_chart":
                entry["default_period"] = ""
            if b["key"] == "agenda":
                entry["max_items"] = 0
            norm_blocks.append(entry)

    # Keep banner.visible and kpi_bar.visible synchronized with blocks
    for blk in norm_blocks:
        if blk["key"] == "banner":
            banner["visible"] = bool(blk["visible"])
        elif blk["key"] == "kpi_bar":
            kpi_bar["visible"] = bool(blk["visible"])

    out["schema_version"] = SCHEMA_VERSION
    out["banner"] = banner
    out["kpi_bar"] = kpi_bar
    out["grid"] = out.get("grid") if isinstance(out.get("grid"), dict) else defaults["grid"]
    out["sections"] = out.get("sections") if isinstance(out.get("sections"), list) and out.get("sections") else defaults["sections"]
    out["blocks"] = norm_blocks
    return out


def canonical_config_json(config):
    return json.dumps(config, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def config_hash(config):
    return hashlib.sha256(canonical_config_json(config).encode("utf-8")).hexdigest()


def _release_info(env):
    ir_http = env["ir.http"]
    if hasattr(ir_http, "_tp_release_payload"):
        try:
            payload = ir_http._tp_release_payload() or {}
            if isinstance(payload, dict):
                return payload
        except Exception:  # noqa: BLE001
            pass
    return {"is_production": False, "features": {}, "unreleased_menu_xmlids": []}


def _is_feature_released(env, feature_key, release=None):
    if not feature_key:
        return True
    rel = release if release is not None else _release_info(env)
    if not rel.get("is_production"):
        return True
    features = rel.get("features") or {}
    if feature_key in features:
        return bool(features[feature_key])
    ir_http = env["ir.http"]
    if hasattr(ir_http, "_tp_is_feature_released"):
        return bool(ir_http._tp_is_feature_released(feature_key))
    return False


def _is_menu_xmlid_blocked(env, xmlid, release=None):
    if not xmlid:
        return False
    rel = release if release is not None else _release_info(env)
    if not rel.get("is_production"):
        return False
    blocked = set(rel.get("unreleased_menu_xmlids") or ())
    if xmlid in blocked:
        return True
    ir_http = env["ir.http"]
    if hasattr(ir_http, "_tp_is_menu_released"):
        return not bool(ir_http._tp_is_menu_released(xmlid))
    return False


def _get_user_visible_menu_ids(env, user):
    """Return set of menu IDs visible to `user` from Odoo's native group + release filter."""
    if not user or not user.exists() or not user.active or user.share:
        return set()
    try:
        loaded = env["ir.ui.menu"].with_user(user).load_menus(False) or {}
    except Exception:  # noqa: BLE001
        return set()
    return {mid for mid in loaded.keys() if isinstance(mid, int)}


def _resolve_menu_record(env, xmlid):
    if not xmlid or not _MENU_XMLID_RE.match(xmlid):
        return None
    rec = env.ref(xmlid, raise_if_not_found=False)
    if not rec or rec._name != "ir.ui.menu":
        return None
    rec = rec.sudo()
    if not rec.active:
        return None
    return rec


def _menu_has_accessible_action(menu_rec, visible_menu_ids):
    """True when `menu_rec` or any active descendant inside `visible_menu_ids` has an action."""
    if not menu_rec or menu_rec.id not in visible_menu_ids:
        return False
    if menu_rec.action:
        return True
    stack = list(menu_rec.child_id)
    seen = {menu_rec.id}
    while stack:
        node = stack.pop()
        if node.id in seen:
            continue
        seen.add(node.id)
        if node.active and node.id in visible_menu_ids:
            if node.action:
                return True
            stack.extend(node.child_id)
    return False


def _is_feature_withdrawn(feature_key, xmlid="", release=None):
    if feature_key in WITHDRAWN_FEATURES:
        return True
    if xmlid and release and release.get("is_production"):
        if xmlid in (
            "tp_contract.menu_tp_contracts",
            "mail.menu_root_discuss",
            "tp_core.menu_platform",
            "tp_project.menu_tp_projects",
            "tp_core.menu_work_items",
        ):
            return True
    return False


def evaluate_target_status(env, target_key, user, visible_menu_ids, release=None):
    """Classify a `target_key` into A/B/C/D/E:
    - 'available' (A): released, installed, and visible to `user`
    - 'no_access' (B): released & installed, but `user` lacks permission
    - 'unreleased' (C): feature not released in current environment
    - 'withdrawn' (D): withdrawn from Production
    - 'undeveloped' (E): menu/module not installed or unknown
    """
    rel = release if release is not None else _release_info(env)
    spec = CATALOG_BY_KEY.get(target_key)

    if spec:
        feature = spec.get("feature") or ""
        if feature and not _is_feature_released(env, feature, rel):
            status = "withdrawn" if _is_feature_withdrawn(feature, spec.get("menu_xmlid", ""), rel) else "unreleased"
            return {
                "status": status,
                "reason": STATUS_LABELS_VI[status],
                "spec": spec,
                "menu_xmlid": spec.get("menu_xmlid", ""),
            }

        menu_xmlid = spec.get("menu_xmlid") or ""
        any_xmlids = spec.get("any_menu_xmlids") or ()

        if menu_xmlid and _is_menu_xmlid_blocked(env, menu_xmlid, rel):
            status = "withdrawn" if _is_feature_withdrawn(feature, menu_xmlid, rel) else "unreleased"
            return {
                "status": status,
                "reason": STATUS_LABELS_VI[status],
                "spec": spec,
                "menu_xmlid": menu_xmlid,
            }

        # Placeholder group hub (e.g. `nav_group:planning` where `home.navigation_groups` is released)
        if spec.get("allow_placeholder_hub"):
            return {
                "status": "available",
                "reason": STATUS_LABELS_VI["available"],
                "spec": spec,
                "menu_xmlid": "",
            }

        candidate_xmlids = [menu_xmlid] if menu_xmlid else list(any_xmlids)
        installed_menus = []
        for xid in candidate_xmlids:
            if not xid:
                continue
            if _is_menu_xmlid_blocked(env, xid, rel):
                continue
            mrec = _resolve_menu_record(env, xid)
            if mrec:
                installed_menus.append(mrec)

        if not installed_menus:
            # Check if every candidate was blocked by release rather than uninstalled
            if candidate_xmlids and all(_is_menu_xmlid_blocked(env, x, rel) for x in candidate_xmlids):
                return {
                    "status": "unreleased",
                    "reason": STATUS_LABELS_VI["unreleased"],
                    "spec": spec,
                    "menu_xmlid": menu_xmlid,
                }
            return {
                "status": "undeveloped",
                "reason": STATUS_LABELS_VI["undeveloped"],
                "spec": spec,
                "menu_xmlid": menu_xmlid,
            }

        for mrec in installed_menus:
            if _menu_has_accessible_action(mrec, visible_menu_ids):
                return {
                    "status": "available",
                    "reason": STATUS_LABELS_VI["available"],
                    "spec": spec,
                    "menu_xmlid": menu_xmlid or candidate_xmlids[0],
                }

        return {
            "status": "no_access",
            "reason": STATUS_LABELS_VI["no_access"],
            "spec": spec,
            "menu_xmlid": menu_xmlid,
        }

    # Dynamic `menu:<xmlid>` target (any other released, permitted active menu with action)
    if isinstance(target_key, str) and target_key.startswith("menu:"):
        xmlid = target_key[5:]
        if not _MENU_XMLID_RE.match(xmlid) or xmlid == "tp_web_home.menu_home":
            return {"status": "undeveloped", "reason": "Khóa menu không hợp lệ", "spec": None, "menu_xmlid": ""}
        if _is_menu_xmlid_blocked(env, xmlid, rel):
            status = "withdrawn" if _is_feature_withdrawn("", xmlid, rel) else "unreleased"
            return {"status": status, "reason": STATUS_LABELS_VI[status], "spec": None, "menu_xmlid": xmlid}
        mrec = _resolve_menu_record(env, xmlid)
        if not mrec or not mrec.action:
            return {"status": "undeveloped", "reason": STATUS_LABELS_VI["undeveloped"], "spec": None, "menu_xmlid": xmlid}
        if mrec.id in visible_menu_ids:
            dyn_spec = {
                "target_key": target_key,
                "entry_type": "app" if not mrec.parent_id else "shortcut",
                "category": "Ứng dụng khác",
                "label": mrec.name or xmlid,
                "description": mrec.complete_name or mrec.name or "",
                "icon": "grid-four",
                "palette": "all-apps",
                "menu_xmlid": xmlid,
                "aliases": fold_text(f"{mrec.name or ''} {mrec.complete_name or ''}"),
            }
            return {
                "status": "available",
                "reason": STATUS_LABELS_VI["available"],
                "spec": dyn_spec,
                "menu_xmlid": xmlid,
            }
        return {"status": "no_access", "reason": STATUS_LABELS_VI["no_access"], "spec": None, "menu_xmlid": xmlid}

    return {"status": "undeveloped", "reason": "Khóa ứng dụng không tồn tại", "spec": None, "menu_xmlid": ""}


def _clean_plain_text(value, field_label, max_len, required=False):
    if value is None:
        text = ""
    elif isinstance(value, str):
        text = re.sub(r"\s+", " ", value).strip()
    else:
        raise ValidationError(f"{field_label} phải là văn bản thuần.")
    if required and not text:
        raise ValidationError(f"Vui lòng nhập {field_label}.")
    if len(text) > max_len:
        raise ValidationError(f"{field_label} không được vượt quá {max_len} ký tự.")
    if text and _UNSAFE_TEXT_RE.search(text):
        raise ValidationError(f"{field_label} chứa ký tự hoặc mã không được phép (chỉ nhận văn bản thuần).")
    return text


def _validate_id(raw_id, seen_ids, kind_label):
    if not isinstance(raw_id, str) or not _ID_RE.match(raw_id):
        raise ValidationError(f"Mã định danh {kind_label} không hợp lệ.")
    if raw_id in seen_ids:
        raise ValidationError(f"Mã định danh '{raw_id}' bị trùng lặp trong cấu hình bố cục.")
    seen_ids.add(raw_id)
    return raw_id


def _validate_icon(raw_icon):
    if raw_icon in (None, ""):
        return ""
    if not isinstance(raw_icon, str) or raw_icon not in ALLOWED_ICON_KEYS:
        raise ValidationError(f"Biểu tượng '{raw_icon}' không nằm trong bộ biểu tượng cho phép.")
    return raw_icon


def _validate_palette(raw_palette):
    if raw_palette in (None, ""):
        return ""
    if not isinstance(raw_palette, str) or raw_palette not in ALLOWED_PALETTE_KEYS:
        raise ValidationError(f"Màu sắc '{raw_palette}' không nằm trong bảng màu thương hiệu cho phép.")
    return raw_palette


def _validate_size(raw_size):
    if raw_size in (None, ""):
        return "md"
    if not isinstance(raw_size, str) or raw_size not in ALLOWED_SIZE_KEYS:
        raise ValidationError(f"Kích thước thẻ '{raw_size}' không hợp lệ (chỉ nhận sm, md, lg).")
    return raw_size


def _collect_target_keys(config):
    keys = set()
    for sec in (config or {}).get("sections") or []:
        for item in sec.get("items") or []:
            if item.get("kind") == "shortcut" and item.get("target_key"):
                keys.add(item["target_key"])
            elif item.get("kind") == "folder":
                for child in item.get("children") or []:
                    if child.get("target_key"):
                        keys.add(child["target_key"])
    return keys


def validate_and_normalize_layout(env, raw_config, *, user, allow_existing_keys=None):
    """Strictly validate layout payload on backend and return normalized canonical dict."""
    if not isinstance(raw_config, dict):
        raise ValidationError("Dữ liệu bố cục trang chủ không đúng định dạng.")

    try:
        raw_bytes = len(json.dumps(raw_config, ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValidationError("Dữ liệu bố cục trang chủ không thể tuần tự hóa JSON.") from exc
    if raw_bytes > MAX_PAYLOAD_BYTES:
        raise ValidationError("Kích thước cấu hình bố cục vượt quá giới hạn cho phép (64 KB).")

    schema_version = raw_config.get("schema_version", SCHEMA_VERSION)
    if schema_version not in SUPPORTED_SCHEMA_VERSIONS:
        raise ValidationError(f"Phiên bản schema bố cục không được hỗ trợ: {schema_version}.")

    # 0a. Banner config (optional for v1 payloads)
    raw_banner = raw_config.get("banner")
    if raw_banner is None:
        norm_banner = default_banner_config()
    else:
        if not isinstance(raw_banner, dict):
            raise ValidationError("Cấu hình Banner Trang chủ không đúng định dạng.")
        b_style = raw_banner.get("style", "full")
        if b_style not in ALLOWED_BANNER_STYLE_KEYS:
            raise ValidationError(f"Kiểu hiển thị Banner không hợp lệ: '{b_style}'.")
        b_title = _clean_plain_text(raw_banner.get("title", ""), "Tiêu đề Banner", MAX_TITLE_LEN, required=False)
        b_sub = _clean_plain_text(raw_banner.get("subtitle", ""), "Khẩu hiệu Banner", MAX_SUBTITLE_LEN, required=False)
        norm_banner = {
            "visible": bool(raw_banner.get("visible", True)),
            "style": b_style,
            "title": b_title,
            "subtitle": b_sub,
        }

    # 0b. KPI bar config (optional for v1 payloads)
    raw_kpi = raw_config.get("kpi_bar")
    if raw_kpi is None:
        norm_kpi_bar = default_kpi_bar_config()
    else:
        if not isinstance(raw_kpi, dict):
            raise ValidationError("Cấu hình thanh thẻ chỉ số KPI không đúng định dạng.")
        kpi_cols = raw_kpi.get("columns", 0)
        if isinstance(kpi_cols, bool) or not isinstance(kpi_cols, int) or kpi_cols not in ALLOWED_KPI_COLUMNS:
            raise ValidationError("Số cột thanh chỉ số KPI không hợp lệ.")
        kpi_size = _validate_size(raw_kpi.get("size", "md"))
        raw_kpi_items = raw_kpi.get("items")
        if raw_kpi_items is None:
            norm_kpi_items = default_kpi_bar_config()["items"]
        else:
            if not isinstance(raw_kpi_items, list):
                raise ValidationError("Danh sách thẻ chỉ số KPI không hợp lệ.")
            seen_kpi = set()
            norm_kpi_items = []
            for ki in raw_kpi_items:
                if not isinstance(ki, dict):
                    raise ValidationError("Thẻ chỉ số KPI không đúng định dạng.")
                kkey = ki.get("key")
                if kkey not in KPI_CARD_KEYS or kkey in seen_kpi:
                    raise ValidationError(f"Khóa thẻ chỉ số KPI không hợp lệ hoặc bị trùng: '{kkey}'.")
                seen_kpi.add(kkey)
                klabel = _clean_plain_text(ki.get("label", ""), "Tiêu đề thẻ KPI", MAX_KPI_LABEL_LEN, required=False)
                kicon = _validate_icon(ki.get("icon", ""))
                ktheme = ki.get("theme", "") or ""
                if not isinstance(ktheme, str):
                    raise ValidationError("Màu thẻ chỉ số KPI không hợp lệ.")
                ktheme = ktheme.strip()
                if ktheme and ktheme not in ALLOWED_KPI_THEME_KEYS:
                    raise ValidationError(f"Màu thẻ chỉ số KPI '{ktheme}' không thuộc bảng màu chuẩn.")
                norm_kpi_items.append({
                    "key": kkey,
                    "visible": bool(ki.get("visible", True)),
                    "label": klabel,
                    "icon": kicon,
                    "theme": ktheme,
                })
            for d in KPI_CARD_DEFS:
                if d["key"] not in seen_kpi:
                    norm_kpi_items.append({
                        "key": d["key"],
                        "visible": True,
                        "label": "",
                        "icon": "",
                        "theme": "",
                    })
        norm_kpi_bar = {
            "visible": bool(raw_kpi.get("visible", True)),
            "columns": kpi_cols,
            "size": kpi_size,
            "items": norm_kpi_items,
        }

    # 1. Grid settings
    raw_grid = raw_config.get("grid")
    if raw_grid is None:
        raw_grid = {}
    if not isinstance(raw_grid, dict):
        raise ValidationError("Cấu hình lưới hiển thị không hợp lệ.")
    columns = raw_grid.get("columns", 0)
    if isinstance(columns, bool) or not isinstance(columns, int) or columns not in ALLOWED_COLUMNS:
        raise ValidationError("Số cột lưới không hợp lệ.")
    density = raw_grid.get("density", "comfortable")
    if density not in ALLOWED_DENSITIES:
        raise ValidationError("Mật độ khoảng cách lưới không hợp lệ.")
    icon_scale = raw_grid.get("icon_scale", "md")
    if icon_scale not in ALLOWED_ICON_SCALES:
        raise ValidationError("Kích thước biểu tượng không hợp lệ.")
    default_tile_size = _validate_size(raw_grid.get("default_tile_size", "md"))

    # 2. Sections, tiles, and 1-level folders
    raw_sections = raw_config.get("sections")
    if not isinstance(raw_sections, list) or not raw_sections:
        raise ValidationError("Bố cục phải có ít nhất một vùng ứng dụng.")
    if len(raw_sections) > MAX_SECTIONS:
        raise ValidationError(f"Số vùng ứng dụng không được vượt quá {MAX_SECTIONS}.")

    release = _release_info(env)
    visible_menu_ids = _get_user_visible_menu_ids(env, user)
    existing_keys = set(allow_existing_keys or ())

    seen_ids = set()
    seen_targets = set()
    total_shortcuts = 0
    total_folders = 0
    norm_sections = []

    def _validate_shortcut(raw_item, in_folder=False):
        nonlocal total_shortcuts
        item_id = _validate_id(raw_item.get("id"), seen_ids, "thẻ ứng dụng")
        if raw_item.get("url") or raw_item.get("href"):
            raise ValidationError("Không cho phép lưu URL tùy ý do trình duyệt gửi lên.")
        target_key = raw_item.get("target_key")
        if not isinstance(target_key, str) or not target_key.strip():
            raise ValidationError("Thẻ ứng dụng thiếu khóa catalog hợp lệ.")
        target_key = target_key.strip()
        if target_key in seen_targets:
            raise ValidationError(f"Ứng dụng '{target_key}' đã được ghim trên trang chủ (không cho trùng lặp).")

        check = evaluate_target_status(env, target_key, user, visible_menu_ids, release)
        st = check["status"]
        if st in ("unreleased", "withdrawn"):
            raise ValidationError(
                f"Không thể thêm '{check['spec']['label'] if check.get('spec') else target_key}': {check['reason']}."
            )
        if st == "undeveloped" and target_key not in existing_keys:
            raise ValidationError(
                f"Không thể thêm '{target_key}': ứng dụng chưa được cài đặt hoặc không tồn tại."
            )
        if st == "no_access" and target_key not in existing_keys:
            raise ValidationError(
                f"Bạn không có quyền truy cập ứng dụng '{check['spec']['label'] if check.get('spec') else target_key}'."
            )

        total_shortcuts += 1
        if total_shortcuts > MAX_SHORTCUTS:
            raise ValidationError(f"Tổng số lối tắt trên trang chủ không được vượt quá {MAX_SHORTCUTS}.")
        seen_targets.add(target_key)

        label = _clean_plain_text(raw_item.get("label", ""), "Tên hiển thị", MAX_LABEL_LEN, required=False)
        icon = _validate_icon(raw_item.get("icon", ""))
        palette = _validate_palette(raw_item.get("palette", ""))
        item_out = {
            "id": item_id,
            "kind": "shortcut",
            "target_key": target_key,
            "label": label,
            "icon": icon,
            "palette": palette,
        }
        if not in_folder:
            item_out["size"] = _validate_size(raw_item.get("size", "md"))
        return item_out

    for idx, raw_sec in enumerate(raw_sections):
        if not isinstance(raw_sec, dict):
            raise ValidationError("Vùng ứng dụng không đúng định dạng.")
        sec_id = _validate_id(raw_sec.get("id"), seen_ids, "vùng ứng dụng")
        sec_title = _clean_plain_text(
            raw_sec.get("title", ""),
            "Tên vùng ứng dụng",
            MAX_TITLE_LEN,
            required=False,
        )
        raw_items = raw_sec.get("items")
        if not isinstance(raw_items, list):
            raise ValidationError("Danh sách thẻ trong vùng ứng dụng không hợp lệ.")

        norm_items = []
        for raw_item in raw_items:
            if not isinstance(raw_item, dict):
                raise ValidationError("Phần tử trong vùng ứng dụng không đúng định dạng.")
            kind = raw_item.get("kind")
            if kind == "shortcut":
                norm_items.append(_validate_shortcut(raw_item, in_folder=False))
            elif kind == "folder":
                total_folders += 1
                if total_folders > MAX_FOLDERS:
                    raise ValidationError(f"Số nhóm ứng dụng không được vượt quá {MAX_FOLDERS}.")
                folder_id = _validate_id(raw_item.get("id"), seen_ids, "nhóm ứng dụng")
                folder_label = _clean_plain_text(
                    raw_item.get("label", ""),
                    "Tên nhóm ứng dụng",
                    MAX_LABEL_LEN,
                    required=True,
                )
                folder_icon = _validate_icon(raw_item.get("icon", ""))
                folder_palette = _validate_palette(raw_item.get("palette", ""))
                folder_size = _validate_size(raw_item.get("size", "md"))
                raw_children = raw_item.get("children")
                if not isinstance(raw_children, list):
                    raise ValidationError(f"Danh sách ứng dụng trong nhóm '{folder_label}' không hợp lệ.")
                if len(raw_children) > MAX_FOLDER_CHILDREN:
                    raise ValidationError(
                        f"Nhóm '{folder_label}' không được chứa quá {MAX_FOLDER_CHILDREN} ứng dụng."
                    )
                norm_children = []
                for child in raw_children:
                    if not isinstance(child, dict):
                        raise ValidationError("Ứng dụng trong nhóm không đúng định dạng.")
                    if child.get("kind") != "shortcut":
                        raise ValidationError(
                            "Chỉ hỗ trợ một cấp nhóm ứng dụng; không được lồng nhóm bên trong nhóm."
                        )
                    norm_children.append(_validate_shortcut(child, in_folder=True))
                norm_items.append({
                    "id": folder_id,
                    "kind": "folder",
                    "label": folder_label,
                    "icon": folder_icon,
                    "palette": folder_palette,
                    "size": folder_size,
                    "children": norm_children,
                })
            else:
                raise ValidationError(f"Loại phần tử không hợp lệ: '{kind}'.")

        # Avoid saving meaningless empty extra sections (first main section may remain empty if admin unpinned all)
        if idx > 0 and not norm_items:
            continue
        norm_sections.append({
            "id": sec_id,
            "title": sec_title,
            "items": norm_items,
        })

    if not norm_sections:
        norm_sections.append({"id": "sec_main", "title": "", "items": []})

    # 3. Whole-home blocks layout (Banner, Thanh KPI, Ứng dụng, Công việc hôm nay, Tình hình công việc, Tỷ lệ công việc)
    raw_blocks = raw_config.get("blocks")
    if raw_blocks is None:
        norm_blocks = default_blocks_config()
    else:
        if not isinstance(raw_blocks, list):
            raise ValidationError("Cấu hình thứ tự các khối Trang chủ không hợp lệ.")
        seen_blocks = set()
        norm_blocks = []
        for rb in raw_blocks:
            if not isinstance(rb, dict):
                raise ValidationError("Khối Trang chủ không đúng định dạng.")
            bkey = rb.get("key")
            if bkey not in BLOCK_KEYS or bkey in seen_blocks:
                raise ValidationError(f"Khóa khối Trang chủ không hợp lệ hoặc bị trùng: '{bkey}'.")
            seen_blocks.add(bkey)
            bdef = BLOCK_BY_KEY[bkey]
            visible = bool(rb.get("visible", True))
            if bdef["required"] and not visible:
                raise ValidationError("Không được ẩn khối Ứng dụng chính của Trang chủ.")
            span = rb.get("span", bdef["default_span"])
            if span not in ALLOWED_BLOCK_SPANS:
                raise ValidationError(f"Độ rộng khối '{bkey}' không hợp lệ.")
            if bdef["full_only"]:
                span = "full"
            btitle = _clean_plain_text(rb.get("title", ""), "Tiêu đề khối Trang chủ", MAX_TITLE_LEN, required=False)
            entry = {
                "key": bkey,
                "visible": visible,
                "span": span,
                "title": btitle,
                "show_subtitle": bool(rb.get("show_subtitle", True)),
            }
            if bkey == "bar_chart":
                dp = rb.get("default_period", "") or ""
                if dp not in ALLOWED_DEFAULT_PERIODS:
                    raise ValidationError(f"Kỳ mặc định của biểu đồ công việc không hợp lệ: '{dp}'.")
                entry["default_period"] = dp
            if bkey == "agenda":
                mi = rb.get("max_items", 0)
                if isinstance(mi, bool) or not isinstance(mi, int) or (mi != 0 and not (3 <= mi <= 10)):
                    raise ValidationError("Số dòng tối đa của khối Công việc hôm nay phải từ 3 đến 10 (hoặc 0 mặc định).")
                entry["max_items"] = mi
            norm_blocks.append(entry)

        # Preserve v1 compatibility: prepend missing banner/kpi_bar at top; append any other missing blocks
        missing_top = []
        for top_key in ("banner", "kpi_bar"):
            if top_key not in seen_blocks:
                seen_blocks.add(top_key)
                top_vis = norm_banner["visible"] if top_key == "banner" else norm_kpi_bar["visible"]
                missing_top.append({
                    "key": top_key,
                    "visible": top_vis,
                    "span": "full",
                    "title": "",
                    "show_subtitle": True,
                })
        norm_blocks = missing_top + norm_blocks
        for b in BLOCK_DEFS:
            if b["key"] not in seen_blocks:
                entry = {
                    "key": b["key"],
                    "visible": True,
                    "span": b["default_span"],
                    "title": "",
                    "show_subtitle": True,
                }
                if b["key"] == "bar_chart":
                    entry["default_period"] = ""
                if b["key"] == "agenda":
                    entry["max_items"] = 0
                norm_blocks.append(entry)

    # Synchronize banner.visible & kpi_bar.visible with their entries in blocks
    for blk in norm_blocks:
        if blk["key"] == "banner":
            norm_banner["visible"] = bool(blk["visible"])
        elif blk["key"] == "kpi_bar":
            norm_kpi_bar["visible"] = bool(blk["visible"])

    return {
        "schema_version": SCHEMA_VERSION,
        "banner": norm_banner,
        "kpi_bar": norm_kpi_bar,
        "grid": {
            "columns": columns,
            "density": density,
            "icon_scale": icon_scale,
            "default_tile_size": default_tile_size,
        },
        "sections": norm_sections,
        "blocks": norm_blocks,
    }


def filter_layout_for_user(env, config, user, *, fallback_on_corrupt=True):
    """Project company layout strictly onto `user`'s live permissions ∩ environment release.

    Security guarantee (Section 5 & 13):
    - Restricted / unreleased shortcuts are stripped BEFORE returning to the browser.
    - Folders with 0 visible children for this user are completely removed.
    - No restricted metadata or hidden counts ever leak to the client.
    """
    if not isinstance(config, dict) or not isinstance(config.get("sections"), list):
        if fallback_on_corrupt:
            config = default_home_layout_config()
        else:
            return default_home_layout_config()

    release = _release_info(env)
    visible_menu_ids = _get_user_visible_menu_ids(env, user)

    def _project_shortcut(item):
        target_key = item.get("target_key") or ""
        ev = evaluate_target_status(env, target_key, user, visible_menu_ids, release)
        if ev["status"] != "available":
            return None
        spec = ev["spec"] or {}
        orig_label = spec.get("label") or target_key
        custom_label = item.get("label") or ""
        return {
            "id": item.get("id") or f"item_{target_key}",
            "kind": "shortcut",
            "target_key": target_key,
            "label": custom_label,
            "display_label": custom_label or orig_label,
            "original_label": orig_label,
            "icon": item.get("icon") or "",
            "effective_icon": item.get("icon") or spec.get("icon") or "grid-four",
            "palette": item.get("palette") or "",
            "effective_palette": item.get("palette") or spec.get("palette") or "all-apps",
            "size": item.get("size") or "md",
            "nav_group_key": spec.get("nav_group_key") or "",
            "nav_section_key": spec.get("nav_section_key") or "",
            "menu_xmlid": ev.get("menu_xmlid") or spec.get("menu_xmlid") or "",
            "description": spec.get("description") or "",
            "aliases": spec.get("aliases") or "",
        }

    filtered_sections = []
    for sec in config.get("sections") or []:
        sec_items = []
        for item in sec.get("items") or []:
            kind = item.get("kind")
            if kind == "shortcut":
                proj = _project_shortcut(item)
                if proj:
                    sec_items.append(proj)
            elif kind == "folder":
                visible_children = []
                for child in item.get("children") or []:
                    c_proj = _project_shortcut(child)
                    if c_proj:
                        visible_children.append(c_proj)
                # Empty folder after permission/release filtering MUST NOT appear!
                if not visible_children:
                    continue
                sec_items.append({
                    "id": item.get("id"),
                    "kind": "folder",
                    "label": item.get("label") or "Nhóm ứng dụng",
                    "display_label": item.get("label") or "Nhóm ứng dụng",
                    "icon": item.get("icon") or "",
                    "palette": item.get("palette") or "",
                    "effective_palette": item.get("palette") or visible_children[0]["effective_palette"],
                    "size": item.get("size") or "md",
                    "visible_count": len(visible_children),
                    "children": visible_children,
                })
        if sec_items:
            filtered_sections.append({
                "id": sec.get("id") or "sec_main",
                "title": sec.get("title") or "",
                "items": sec_items,
            })

    norm_cfg = upgrade_legacy_layout_config(config)
    return {
        "schema_version": SCHEMA_VERSION,
        "banner": copy.deepcopy(norm_cfg["banner"]),
        "kpi_bar": copy.deepcopy(norm_cfg["kpi_bar"]),
        "grid": copy.deepcopy(norm_cfg["grid"]),
        "sections": filtered_sections,
        "blocks": copy.deepcopy(norm_cfg["blocks"]),
    }


def build_admin_catalog_payload(env, user, current_config):
    """Build catalog list for the 'Thêm ứng dụng' drawer (ONLY for Supreme/System Admin)."""
    release = _release_info(env)
    visible_menu_ids = _get_user_visible_menu_ids(env, user)
    pinned_keys = _collect_target_keys(current_config)

    items = []
    seen_targets = set()

    for spec in CATALOG_ENTRIES:
        tkey = spec["target_key"]
        seen_targets.add(tkey)
        ev = evaluate_target_status(env, tkey, user, visible_menu_ids, release)
        st = ev["status"]
        # Do not clutter the add drawer with withdrawn/undeveloped items unless needed for status audit,
        # keep explicit status code A/B/C/D/E so UI renders Category A as pinnable and C/D/E as locked info.
        items.append({
            "target_key": tkey,
            "entry_type": spec["entry_type"],
            "category": spec["category"],
            "label": spec["label"],
            "description": spec.get("description") or "",
            "icon": spec.get("icon") or "grid-four",
            "palette": spec.get("palette") or "all-apps",
            "nav_group_key": spec.get("nav_group_key") or "",
            "nav_section_key": spec.get("nav_section_key") or "",
            "menu_xmlid": ev.get("menu_xmlid") or spec.get("menu_xmlid") or "",
            "aliases": spec.get("aliases") or "",
            "pinned": tkey in pinned_keys,
            "availability": st,
            "availability_label": STATUS_LABELS_VI.get(st, st),
            "can_pin": st == "available",
        })

    # Discover any additional active, released, permitted root apps not already listed above
    covered_xmlids = {
        spec.get("menu_xmlid") for spec in CATALOG_ENTRIES if spec.get("menu_xmlid")
    } | {
        "tp_web_home.menu_home",
        "tp_hr_workspace.menu_hr",
        "tp_hr_attendance.menu_root",
        "tp_request.menu_root",
        "tp_digital_office.menu_digital_office_root",
        "calendar.mail_menu_calendar",
        "tp_reporting.menu_root",
    }
    root_menus = env["ir.ui.menu"].sudo().search([
        ("parent_id", "=", False),
        ("active", "=", True),
        ("id", "in", list(visible_menu_ids)),
    ], order="sequence, id")
    xmlids_by_id = root_menus.get_external_id()
    for mrec in root_menus:
        xid = xmlids_by_id.get(mrec.id) or ""
        if not xid or xid in covered_xmlids:
            continue
        tkey = f"menu:{xid}"
        if tkey in seen_targets:
            continue
        ev = evaluate_target_status(env, tkey, user, visible_menu_ids, release)
        if ev["status"] != "available":
            continue
        seen_targets.add(tkey)
        items.append({
            "target_key": tkey,
            "entry_type": "app",
            "category": "Ứng dụng khác",
            "label": mrec.name or xid,
            "description": mrec.complete_name or mrec.name or "",
            "icon": "grid-four",
            "palette": "all-apps",
            "nav_group_key": "",
            "nav_section_key": "",
            "menu_xmlid": xid,
            "aliases": fold_text(mrec.name or xid),
            "pinned": tkey in pinned_keys,
            "availability": "available",
            "availability_label": STATUS_LABELS_VI["available"],
            "can_pin": True,
        })

    return items


def audit_layout_availability(env, config, user):
    """Quick audit of unavailable/withdrawn/broken items currently referenced in a layout."""
    release = _release_info(env)
    visible_menu_ids = _get_user_visible_menu_ids(env, user)
    issues = []

    def _check(item, container_name):
        tkey = item.get("target_key") or ""
        ev = evaluate_target_status(env, tkey, user, visible_menu_ids, release)
        if ev["status"] != "available":
            spec = ev.get("spec") or {}
            issues.append({
                "item_id": item.get("id") or "",
                "target_key": tkey,
                "label": item.get("label") or spec.get("label") or tkey,
                "container": container_name,
                "status": ev["status"],
                "reason": ev["reason"],
            })

    for sec in (config or {}).get("sections") or []:
        sec_name = sec.get("title") or "Vùng ứng dụng chính"
        for item in sec.get("items") or []:
            if item.get("kind") == "shortcut":
                _check(item, sec_name)
            elif item.get("kind") == "folder":
                f_name = item.get("label") or "Nhóm"
                children = item.get("children") or []
                if not children:
                    issues.append({
                        "item_id": item.get("id") or "",
                        "target_key": "",
                        "label": f_name,
                        "container": sec_name,
                        "status": "empty_folder",
                        "reason": "Nhóm đang trống, sẽ tự ẩn với người dùng",
                    })
                for child in children:
                    _check(child, f"Nhóm {f_name}")
    return issues


def summarize_layout_diff(old_config, new_config):
    """Generate a concise Vietnamese summary comparing two layouts for revision history."""
    old_keys = _collect_target_keys(old_config)
    new_keys = _collect_target_keys(new_config)
    added = len(new_keys - old_keys)
    removed = len(old_keys - new_keys)
    old_folders = sum(
        1 for s in (old_config or {}).get("sections", [])
        for it in s.get("items", []) if it.get("kind") == "folder"
    )
    new_folders = sum(
        1 for s in (new_config or {}).get("sections", [])
        for it in s.get("items", []) if it.get("kind") == "folder"
    )
    parts = []
    if added:
        parts.append(f"+{added} ứng dụng")
    if removed:
        parts.append(f"-{removed} ứng dụng")
    if new_folders != old_folders:
        parts.append(f"{new_folders} nhóm")
    if (old_config or {}).get("banner") != (new_config or {}).get("banner"):
        parts.append("chỉnh Banner")
    if (old_config or {}).get("kpi_bar") != (new_config or {}).get("kpi_bar"):
        parts.append("chỉnh thanh thẻ KPI")
    if (old_config or {}).get("grid") != (new_config or {}).get("grid"):
        parts.append("đổi kích thước/lưới")
    if (old_config or {}).get("blocks") != (new_config or {}).get("blocks"):
        parts.append("đổi bố cục/tiêu đề khối")
    if not parts:
        parts.append("sắp xếp / đổi hiển thị Trang chủ")
    return "Cập nhật trang chủ: " + ", ".join(parts)
