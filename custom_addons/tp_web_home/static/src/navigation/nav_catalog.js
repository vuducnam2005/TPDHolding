import { router } from "@web/core/browser/router";
import { session } from "@web/session";

/**
 * NAV-GROUPS-001 — single navigation catalog of TPD Holding.
 *
 * One source for the Home tiles, the 9-dot switcher / "Tất cả ứng dụng", the grouped
 * sidebar, function search, the navbar breadcrumb and the release status of every entry.
 *
 * The catalog only references existing menu XML IDs. Entries are resolved against the menu
 * tree the server already filtered by groups and release (`/web/webclient/load_menus`), so it
 * never grants access: a section whose real menus are all out of scope disappears, unless it is
 * a declared placeholder ("Chưa phát hành" / "Chưa phát triển") that opens a static status page
 * without calling any business API.
 */

export const NAV_PAGE_TAG = "tp_web_home.nav_page";
export const NAV_ROUTE_PREFIX = "/app/ung-dung";

export const LEGACY_NAV_SECTION_MAP = Object.freeze({
    "planning:quarter": "plans",
    "planning:month": "plans",
    "planning:week": "plans",
    "planning:follow": "reports",
});

export const NAV_STATUS = Object.freeze({
    ACTIVE: "active",
    UNRELEASED: "unreleased",
    UNDEVELOPED: "undeveloped",
});

export const NAV_STATUS_LABELS = Object.freeze({
    active: "Đang sử dụng",
    unreleased: "Chưa phát hành",
    undeveloped: "Chưa phát triển",
});

/** Home order agreed with the user (5 business applications + CRM; "Tất cả ứng dụng" is secondary). */
export const NAV_HOME_ORDER = ["hr_admin", "office", "planning", "personal", "equipment", "crm"];

/**
 * Leaf spec kinds inside a section:
 * - `app`: the section expands the menu tree of that root app (sub-groups + leaves).
 * - `leaves: [{ menu }]`: explicit menu leaves (server-filtered).
 * - `leaves: [{ action, requireMenu, context, label, key }]`: an existing action opened with a
 *   search context, shown only when `requireMenu` is in the user's filtered menu tree.
 * A section without any source is "Chưa phát triển"; a section whose `feature` is not released
 * in the current environment is "Chưa phát hành". Both open the static status page.
 */
/** ANN-NAV-004 — one "Thông báo" page leaf (same client action, page in the context). */
function annLeaf(page, label, muc) {
    return {
        action: "tp_digital_office.action_announcements",
        requireMenu: "tp_digital_office.menu_digital_office_announcements",
        context: { tp_ann_page: page },
        key: `ann_${page}`,
        label,
        href: `/app/van-phong-so/thong-bao?muc=${muc}`,
    };
}

/** MEETING-SCHEDULE-GOV-001 — one page of "Đặt lịch họp và công tác" (same client action). */
function schedLeaf(page, label, muc, requireMenu = "tp_personal_tools.menu_meeting_room_booking") {
    return {
        action: "tp_personal_tools.action_room_booking_board",
        requireMenu,
        context: { tp_sched_page: page },
        key: `sched_${page}`,
        label,
        href: `/app/van-phong-so/lich-hop-cong-tac?muc=${muc}`,
    };
}

export const NAV_GROUPS = [
    {
        key: "hr_admin",
        label: "Nhân sự và Hành chính",
        tooltip: "Nhân sự, chấm công, lương, tuyển dụng và đánh giá",
        description:
            "Hồ sơ nhân viên, phòng ban và phòng ảo, chấm công, lương, tuyển dụng và đánh giá trong một không gian.",
        slug: "nhan-su-hanh-chinh",
        homeIcon: "users",
        icon: "groups",
        palette: "hr-admin",
        kind: "group",
        aliases: "nhan su hanh chinh hr cham cong luong tuyen dung danh gia nhan vien phong ban",
        sections: [
            {
                key: "organization",
                label: "Tổ chức",
                icon: "account_tree",
                slug: "to-chuc",
                description: "Sơ đồ tổ chức và quản lý, công ty con, phòng ban và đơn vị, chức vụ, nơi làm việc và danh mục ngân hàng.",
                feature: "hr.workspace",
                app: "tp_hr_workspace.menu_hr",
                submenuRoot: "tp_hr_workspace.menu_group_organization",
                alwaysCollapsible: true,
                aliases: "so do to chuc cong ty con don vi thanh vien xn22.12 tacico cong nghe to chuc phong ban phong ao chuc vu noi lam viec ngan hang",
            },
            {
                key: "hr",
                label: "Nhân sự",
                icon: "badge",
                slug: "nhan-su",
                description: "Tổng quan nhân sự, hồ sơ nhân viên, lương, tuyển dụng và đánh giá.",
                feature: "hr.workspace",
                app: "tp_hr_workspace.menu_hr",
                exclude: ["tp_hr_workspace.menu_group_organization"],
                alwaysCollapsible: true,
                extraLeaves: [
                    {
                        key: "payroll",
                        pageSectionKey: "payroll",
                        label: "Lương",
                        feature: "enterprise_ops.payroll_reconcile",
                        menu: "tp_enterprise_ops.menu_payroll_reconcile",
                    },
                    {
                        key: "recruitment",
                        pageSectionKey: "recruitment",
                        label: "Tuyển dụng",
                        feature: "enterprise_ops.recruitment",
                        menu: "tp_enterprise_ops.menu_recruitment_pipeline",
                    },
                    {
                        key: "evaluation",
                        pageSectionKey: "evaluation",
                        label: "Đánh giá",
                        undeveloped: true,
                    },
                ],
                aliases: "nhan vien ho so tong quan nhan su luong tuyen dung danh gia",
            },
            {
                key: "attendance",
                label: "Chấm công",
                icon: "schedule",
                slug: "cham-cong",
                description: "Tổng quan, công của tôi, bảng công, yêu cầu chấm công và quản trị theo quyền.",
                feature: "hr.attendance",
                app: "tp_hr_attendance.menu_root",
                inline: ["tp_hr_attendance.menu_group_attendance"],
                order: [
                    "tp_hr_attendance.menu_dashboard",
                    "tp_hr_attendance.menu_mine",
                    "tp_hr_attendance.menu_board",
                    "tp_request.menu_att_requests_hub",
                    "tp_hr_attendance.menu_face_data",
                ],
                labels: { "tp_request.menu_att_requests_hub": "Yêu cầu chấm công" },
                alwaysCollapsible: true,
                aliases: "cham cong bang cong cong cua toi du lieu khuon mat may cham cong yeu cau cham cong",
            },
        ],
        detailPages: [
            {
                key: "payroll",
                label: "Lương",
                icon: "receipt_long",
                slug: "luong",
                description: "Đối soát dữ liệu đầu vào tiền lương. Chưa có chức năng tính lương.",
                feature: "enterprise_ops.payroll_reconcile",
                leaves: [{ menu: "tp_enterprise_ops.menu_payroll_reconcile" }],
                placeholderNote:
                    "Phần đối soát dữ liệu đầu vào tiền lương đã có ở môi trường phát triển nhưng chưa phát hành chính thức. Hệ thống chưa có chức năng tính lương.",
                aliases: "luong tien luong doi soat payroll",
            },
            {
                key: "recruitment",
                label: "Tuyển dụng",
                icon: "person_add",
                slug: "tuyen-dung",
                description: "Hồ sơ ứng viên và tiếp nhận nhân sự.",
                feature: "enterprise_ops.recruitment",
                leaves: [{ menu: "tp_enterprise_ops.menu_recruitment_pipeline" }],
                placeholderNote:
                    "Không gian tuyển dụng đã có ở môi trường phát triển nhưng chưa phát hành chính thức.",
                aliases: "tuyen dung ung vien recruitment",
            },
            {
                key: "evaluation",
                label: "Đánh giá",
                icon: "verified",
                slug: "danh-gia",
                description: "Đánh giá nhân sự theo kỳ.",
                placeholderNote: "Chức năng đánh giá nhân sự chưa được phát triển.",
                aliases: "danh gia nhan su kpi",
            },
        ],
    },
    {
        key: "office",
        label: "Văn phòng số",
        tooltip: "Thông báo nội bộ, đề xuất và phê duyệt, lịch làm việc, đặt phòng họp",
        description:
            "Thông báo nội bộ, đề xuất và phê duyệt, lịch làm việc và đặt phòng họp dùng chung dữ liệu hiện có.",
        slug: "van-phong-so",
        homeIcon: "office",
        icon: "inbox",
        palette: "office",
        kind: "group",
        aliases: "van phong so thong bao phe duyet de xuat yeu cau lich phong hop",
        sections: [
            {
                // ANN-NAV-004: the announcement workspace has no own left/horizontal menu any more;
                // its pages are these four leaves (one action, the page travels in the context and
                // the URL keeps ?muc= so bookmarks, bell links, F5 and Back/Forward still work).
                // Which leaves a user sees is decided by the workspace's own nav data (adapter).
                key: "announcements",
                label: "Thông báo",
                icon: "campaign",
                slug: "thong-bao-noi-bo",
                description: "Thông báo nội bộ chính thức, tệp đính kèm và xác nhận đã đọc theo phạm vi được phân quyền.",
                feature: "digital_office.announcements",
                leaves: [
                    annLeaf("inbox", "Thông báo nhận", "nhan"),
                    annLeaf("created", "Thông báo đã tạo", "ban-nhap"),
                    annLeaf("all", "Toàn bộ thông báo", "toan-bo"),
                    annLeaf("admin", "Quản trị thông báo", "quyen-phat"),
                ],
                aliases: "thong bao noi bo announcement can xac nhan ban nhap da phat quyen phat nhat ky",
            },
            {
                key: "requests",
                label: "Đề xuất và Phê duyệt",
                icon: "fact_check",
                slug: "de-xuat-phe-duyet",
                description: "Hệ thống Yêu cầu phê duyệt hiện có: đơn của tôi, cần tôi duyệt, đã xử lý.",
                feature: "request.workspace",
                app: "tp_request.menu_root",
                aliases: "de xuat phe duyet yeu cau request to trinh",
            },
            {
                key: "calendar",
                label: "Lịch làm việc",
                icon: "calendar_today",
                slug: "lich-lam-viec",
                description: "Lịch cá nhân, nhóm và phòng ban; lời mời, nhắc lịch và liên kết việc.",
                feature: "personal_tools.calendar",
                leaves: [
                    { menu: "calendar.mail_menu_calendar", label: "Lịch làm việc" },
                    // Hidden wherever "Biên bản họp" is not released (release-blocked menu).
                    { menu: "tp_digital_office.menu_digital_office_minutes", label: "Biên bản họp" },
                ],
                aliases: "lich lam viec calendar lich hop bien ban hop",
            },
            {
                key: "rooms",
                label: "Đặt lịch họp và công tác",
                icon: "event_available",
                slug: "dat-phong-hop",
                description: "Điều hành lịch họp nội bộ trong công ty và lịch họp khách hàng, đi công tác, hội thảo ngoài công ty.",
                feature: "personal_tools.calendar",
                leaves: [
                    schedLeaf("overview", "Tổng quan", "tong-quan"),
                    schedLeaf("booking", "Đặt lịch họp", "phong-hop"),
                    schedLeaf("mine", "Lịch họp của tôi", "cua-toi"),
                    schedLeaf("settings", "Cài đặt", "cai-dat", "tp_personal_tools.menu_meeting_room_settings"),
                ],
                aliases: "dat phong hop phong hop meeting room dat lich hop va cong tac hop khach hang hoi thao ngoai cong ty trong cong ty tong quan lich hop cua toi",
            },
        ],
    },
    {
        key: "planning",
        label: "Lập KH và Báo cáo",
        tooltip: "Lập kế hoạch và Báo cáo",
        description: "Lập kế hoạch mục tiêu (Quý → Tháng → Tuần) và Báo cáo kết quả theo phạm vi được giao.",
        slug: "lap-ke-hoach-bao-cao",
        homeIcon: "bar-chart",
        icon: "monitoring",
        palette: "planning",
        kind: "group",
        aliases: "lap ke hoach bao cao lap ke hoach muc tieu muc tieu quy ke hoach thang tuan planning reporting",
        sections: [
            {
                key: "plans",
                label: "Lập kế hoạch mục tiêu",
                icon: "flag",
                slug: "lap-ke-hoach-muc-tieu",
                description: "Lập kế hoạch theo chuỗi phân cấp Mục tiêu quý → Kế hoạch tháng → Kế hoạch tuần.",
                feature: "reporting.workspace",
                leaves: [
                    { menu: "tp_reporting.menu_plans", label: "Tổng hợp kế hoạch mục tiêu" },
                    {
                        key: "plans_quarter",
                        action: "tp_reporting.action_plans",
                        requireMenu: "tp_reporting.menu_plans",
                        context: { search_default_period_type: "quarter" },
                        label: "Mục tiêu quý",
                    },
                    {
                        key: "plans_month",
                        action: "tp_reporting.action_plans",
                        requireMenu: "tp_reporting.menu_plans",
                        context: { search_default_period_type: "month" },
                        label: "Kế hoạch tháng",
                    },
                    {
                        key: "plans_week",
                        action: "tp_reporting.action_plans",
                        requireMenu: "tp_reporting.menu_plans",
                        context: { search_default_period_type: "week" },
                        label: "Kế hoạch tuần",
                    },
                ],
                aliases: "lap ke hoach muc tieu quy thang tuan giao viec",
            },
            {
                key: "reports",
                label: "Báo cáo",
                icon: "bar_chart",
                slug: "bao-cao",
                description: "Tổng quan, báo cáo cá nhân/phòng ban/công ty, theo dõi duyệt và cấu hình mẫu lịch.",
                feature: "reporting.workspace",
                leaves: [
                    { menu: "tp_reporting.menu_overview" },
                    { menu: "tp_reporting.menu_personal" },
                    { menu: "tp_reporting.menu_department" },
                    { menu: "tp_reporting.menu_company" },
                    { menu: "tp_reporting.menu_directives" },
                    { submenu: "tp_reporting.menu_config" },
                ],
                aliases: "bao cao ket qua tong quan theo doi duyet chi dao mau lich",
            },
        ],
    },
    {
        key: "personal",
        label: "Việc cá nhân",
        tooltip: "Việc cá nhân — việc tự tạo và việc được giao",
        description: "Việc tự tạo và việc được giao, liên kết với Lịch làm việc.",
        homeIcon: "check-square",
        palette: "todo",
        kind: "app",
        menu: "project_todo.menu_todo_todos",
        feature: "personal_tools.todo",
        aliases: "viec ca nhan todo cong viec cua toi",
    },
    {
        key: "equipment",
        label: "Kho thiết bị",
        tooltip: "Kho thiết bị văn phòng — thiết bị, bàn giao và kiểm kê",
        description: "Thiết bị, bàn giao và kiểm kê.",
        homeIcon: "box",
        palette: "equipment",
        kind: "app",
        menu: "tp_equipment.menu_root",
        feature: "equipment.workspace",
        aliases: "kho thiet bi tai san equipment",
    },
    {
        key: "crm",
        label: "CRM",
        tooltip: "CRM — Quản lý khách hàng, đối tác, nhà thầu phụ và chủ đầu tư",
        description: "Quản lý khách hàng, đối tác và các bên hợp tác.",
        homeIcon: "contact",
        palette: "crm",
        kind: "app",
        menu: "crm.crm_menu_root",
        aliases: "crm khach hang doi tac chu dau tu tong thau lien danh nha thau phu nha cung cap tu van partner danh ba",
    },
];

export const NAV_GROUP_BY_KEY = Object.fromEntries(NAV_GROUPS.map((g) => [g.key, g]));

/** Groups that own a sidebar (business groups); "app" groups keep their own application. */
export function isSidebarGroup(group) {
    return Boolean(group && group.kind === "group");
}

export function navPageXmlid(groupKey, sectionKey = "") {
    return sectionKey
        ? `tp_web_home.action_nav_${groupKey}_${sectionKey}`
        : `tp_web_home.action_nav_${groupKey}`;
}

export function findGroupSectionSpec(group, sectionKey) {
    if (!group || !sectionKey) {
        return null;
    }
    return (
        group.sections?.find((s) => s.key === sectionKey) ||
        group.detailPages?.find((s) => s.key === sectionKey) ||
        null
    );
}

export function navPageUrl(groupKey, sectionKey = "") {
    const group = NAV_GROUP_BY_KEY[groupKey];
    if (!group?.slug) {
        return "";
    }
    const section = findGroupSectionSpec(group, sectionKey);
    return section ? `${NAV_ROUTE_PREFIX}/${group.slug}/${section.slug}` : `${NAV_ROUTE_PREFIX}/${group.slug}`;
}

/** Every hub/status page declared by the catalog: one ir.actions.client + one branded route each. */
export function navPageDefinitions() {
    const pages = [];
    for (const group of NAV_GROUPS) {
        if (!isSidebarGroup(group)) {
            continue;
        }
        pages.push({ group: group.key, section: "", xmlid: navPageXmlid(group.key), url: navPageUrl(group.key) });
        for (const section of [...(group.sections || []), ...(group.detailPages || [])]) {
            pages.push({
                group: group.key,
                section: section.key,
                xmlid: navPageXmlid(group.key, section.key),
                url: navPageUrl(group.key, section.key),
            });
        }
    }
    return pages;
}

// ----------------------------------------------------------------------------
// Release helpers (same semantics as tp_branding.release_guard, kept here because
// tp_web_home loads first and must not import tp_branding).
// ----------------------------------------------------------------------------

export function navRelease(releaseOverride) {
    return releaseOverride !== undefined ? releaseOverride : session?.tp_release || null;
}

export function isNavFeatureReleased(release, featureKey) {
    if (!featureKey || !release?.is_production) {
        return true;
    }
    if (release.features && featureKey in release.features) {
        return Boolean(release.features[featureKey]);
    }
    return false;
}

function isMenuBlocked(release, xmlid) {
    if (!release?.is_production || !xmlid) {
        return false;
    }
    return (release.unreleased_menu_xmlids || []).includes(xmlid);
}

// ----------------------------------------------------------------------------
// Resolution against the server-filtered menu tree
// ----------------------------------------------------------------------------

export function indexMenus(rootTree) {
    const byXmlid = new Map();
    const walk = (node) => {
        if (!node) {
            return;
        }
        if (node.xmlid) {
            byXmlid.set(node.xmlid, node);
        }
        for (const child of node.childrenTree || []) {
            walk(child);
        }
    };
    walk(rootTree);
    return byXmlid;
}

function menuHref(menu, debug = "") {
    if (!menu) {
        return "";
    }
    let href = "";
    try {
        href = router.stateToUrl({ action: menu.actionPath || menu.actionID });
    } catch {
        href = "";
    }
    return debug && href ? `${href}?debug=${encodeURIComponent(debug)}` : href;
}

function menuLeaf(menu, { label = "", sectionKey = "", debug = "" } = {}) {
    return {
        ...menu,
        name: label || menu.name,
        navKind: "menu",
        navKey: `menu:${menu.xmlid || menu.id}`,
        sectionKey,
        href: menuHref(menu, debug),
    };
}

function actionLeaf(spec, menu, { sectionKey = "", debug = "" } = {}) {
    return {
        id: `act:${spec.key || spec.action}`,
        xmlid: spec.action,
        menuXmlid: spec.requireMenu || "",
        name: spec.label || menu?.name || "",
        navKind: "action",
        navKey: `act:${spec.key || spec.action}`,
        actionXmlid: spec.action,
        actionID: menu?.actionID,
        actionPath: menu?.actionPath,
        appID: menu?.appID,
        context: { ...(spec.context || {}) },
        sectionKey,
        href: spec.href ? (debug ? `${spec.href}&debug=${encodeURIComponent(debug)}` : spec.href) : menuHref(menu, debug),
    };
}

export function pageLeaf(groupKey, section, status, extra = {}) {
    const pageSectionKey = section?.key || "";
    const label = extra.label || (section ? section.label : NAV_GROUP_BY_KEY[groupKey]?.label || "");
    const effStatus = status || NAV_STATUS.ACTIVE;
    return {
        id: `page:${groupKey}.${pageSectionKey}`,
        xmlid: navPageXmlid(groupKey, pageSectionKey),
        name: label,
        navKind: "page",
        navKey: `page:${groupKey}.${pageSectionKey}`,
        actionXmlid: navPageXmlid(groupKey, pageSectionKey),
        groupKey,
        sectionKey: extra.sectionKey || pageSectionKey,
        pageSectionKey,
        status: effStatus,
        statusLabel: extra.statusLabel || NAV_STATUS_LABELS[effStatus] || "",
        href: navPageUrl(groupKey, pageSectionKey),
    };
}

function orderLeaves(leaves, order) {
    if (!order?.length) {
        return leaves;
    }
    const rank = (leaf) => {
        const idx = order.indexOf(leaf.xmlid);
        return idx < 0 ? order.length : idx;
    };
    return leaves
        .map((leaf, idx) => ({ leaf, idx }))
        .sort((a, b) => rank(a.leaf) - rank(b.leaf) || a.idx - b.idx)
        .map((x) => x.leaf);
}

function appEntries(section, app, menus, group, release, debug) {
    const labels = section.labels || {};
    const inline = new Set(section.inline || []);
    const exclude = new Set(section.exclude || []);
    const entries = [];
    if (section.submenuRoot) {
        const subRoot = menus.get(section.submenuRoot);
        if (!subRoot || isMenuBlocked(release, section.submenuRoot)) {
            return [];
        }
        const subChildren = subRoot.childrenTree || [];
        for (const node of subChildren) {
            if (isMenuBlocked(release, node.xmlid) || exclude.has(node.xmlid)) {
                continue;
            }
            if (node.actionID) {
                entries.push({ type: "leaf", leaf: menuLeaf(node, { label: labels[node.xmlid], sectionKey: section.key, debug }) });
            }
        }
        return entries;
    }
    const children = app.childrenTree || [];
    if (!children.length && app.actionID) {
        return [{ type: "leaf", leaf: menuLeaf(app, { label: labels[app.xmlid] || section.label, sectionKey: section.key, debug }) }];
    }
    const inlined = [];
    for (const node of children) {
        if (isMenuBlocked(release, node.xmlid) || exclude.has(node.xmlid)) {
            continue;
        }
        const leaves = (node.childrenTree || []).filter(
            (c) => c.actionID && !isMenuBlocked(release, c.xmlid) && !exclude.has(c.xmlid)
        );
        if (leaves.length) {
            const mapped = leaves.map((l) => menuLeaf(l, { label: labels[l.xmlid], sectionKey: section.key, debug }));
            if (inline.has(node.xmlid)) {
                inlined.push(...mapped);
            } else {
                entries.push({ type: "group", key: node.xmlid || String(node.id), id: node.id, name: node.name, xmlid: node.xmlid, leaves: mapped });
            }
        } else if (node.actionID) {
            inlined.push(menuLeaf(node, { label: labels[node.xmlid], sectionKey: section.key, debug }));
        }
    }
    const firstLeaves = orderLeaves(inlined, section.order).map((leaf) => ({ type: "leaf", leaf }));
    const extraLeaves = [];
    for (const spec of section.extraLeaves || []) {
        const secKey = spec.pageSectionKey || spec.key;
        if (spec.feature) {
            if (!isNavFeatureReleased(release, spec.feature)) {
                extraLeaves.push({
                    type: "leaf",
                    leaf: pageLeaf(group.key, { key: secKey, label: spec.label }, NAV_STATUS.UNRELEASED, {
                        sectionKey: section.key,
                    }),
                });
            } else if (spec.menu) {
                const menuNode = menus.get(spec.menu);
                if (menuNode && menuNode.actionID && !isMenuBlocked(release, spec.menu)) {
                    extraLeaves.push({
                        type: "leaf",
                        leaf: menuLeaf(menuNode, { label: spec.label, sectionKey: section.key, debug }),
                    });
                }
            }
        } else if (spec.undeveloped) {
            extraLeaves.push({
                type: "leaf",
                leaf: pageLeaf(group.key, { key: secKey, label: spec.label }, NAV_STATUS.UNDEVELOPED, {
                    sectionKey: section.key,
                }),
            });
        }
    }
    return [...firstLeaves, ...entries, ...extraLeaves];
}

function explicitEntries(section, menus, release, debug) {
    const entries = [];
    for (const spec of section.leaves || []) {
        if (spec.menu) {
            const menu = menus.get(spec.menu);
            if (menu && menu.actionID && !isMenuBlocked(release, spec.menu)) {
                entries.push({ type: "leaf", leaf: menuLeaf(menu, { label: spec.label, sectionKey: section.key, debug }) });
            }
        } else if (spec.action) {
            const gate = spec.requireMenu ? menus.get(spec.requireMenu) : null;
            if (gate && !isMenuBlocked(release, spec.requireMenu)) {
                entries.push({ type: "leaf", leaf: actionLeaf(spec, gate, { sectionKey: section.key, debug }) });
            }
        } else if (spec.submenu) {
            const node = menus.get(spec.submenu);
            if (node && !isMenuBlocked(release, spec.submenu)) {
                const leaves = (node.childrenTree || [])
                    .filter((c) => c.actionID && !isMenuBlocked(release, c.xmlid))
                    .map((l) => menuLeaf(l, { sectionKey: section.key, debug }));
                if (leaves.length) {
                    entries.push({ type: "group", key: node.xmlid, id: node.id, name: spec.label || node.name, xmlid: node.xmlid, leaves });
                }
            }
        }
    }
    return entries;
}

/**
 * Resolve one section. Returns `null` when the section must stay hidden (released feature, but
 * every real menu inside is out of the user's scope).
 */
export function resolveSection(group, section, menus, { release = null, debug = "" } = {}) {
    const base = {
        key: section.key,
        groupKey: group.key,
        label: section.label,
        icon: section.icon || "apps",
        description: section.description || "",
        placeholderNote: section.placeholderNote || "",
        aliases: section.aliases || "",
        pageXmlid: navPageXmlid(group.key, section.key),
        pageUrl: navPageUrl(group.key, section.key),
    };
    const hasSource = Boolean(section.app || section.leaves?.length);
    if (!hasSource) {
        return finalizePlaceholder(group, section, base, NAV_STATUS.UNDEVELOPED);
    }
    if (section.feature && !isNavFeatureReleased(release, section.feature)) {
        return finalizePlaceholder(group, section, base, NAV_STATUS.UNRELEASED);
    }
    let entries = [];
    if (section.app) {
        const app = menus.get(section.app);
        if (app && !isMenuBlocked(release, section.app)) {
            entries = appEntries(section, app, menus, group, release, debug);
        }
    } else {
        entries = explicitEntries(section, menus, release, debug);
    }
    if (!entries.length) {
        return null;
    }
    const leaves = entries.flatMap((e) => (e.type === "leaf" ? [e.leaf] : e.leaves));
    const direct = section.alwaysCollapsible ? false : (entries.length === 1 && entries[0].type === "leaf");
    return {
        ...base,
        alwaysCollapsible: Boolean(section.alwaysCollapsible),
        status: NAV_STATUS.ACTIVE,
        statusLabel: NAV_STATUS_LABELS.active,
        direct,
        entries,
        leaves,
        target: leaves[0],
        appXmlids: [...new Set([section.app, ...leaves.map((l) => appXmlidOf(l, menus))].filter(Boolean))],
    };
}

function finalizePlaceholder(group, section, base, status) {
    const leaf = pageLeaf(group.key, section, status);
    return {
        ...base,
        status,
        statusLabel: NAV_STATUS_LABELS[status],
        direct: true,
        entries: [{ type: "leaf", leaf }],
        leaves: [leaf],
        target: leaf,
        appXmlids: [],
    };
}

const appIdToXmlid = new WeakMap();
function appXmlidOf(leaf, menus) {
    if (!leaf?.appID) {
        return "";
    }
    let cache = appIdToXmlid.get(menus);
    if (!cache) {
        cache = new Map();
        for (const node of menus.values()) {
            if (node.id === node.appID || !node.appID) {
                cache.set(node.id, node.xmlid);
            }
        }
        appIdToXmlid.set(menus, cache);
    }
    return cache.get(leaf.appID) || "";
}

/** Resolve a whole catalog group; `null` when the group cannot be shown to this user. */
export function resolveGroup(group, menus, { release = null, debug = "" } = {}) {
    if (!group) {
        return null;
    }
    if (group.kind === "app") {
        if (group.feature && !isNavFeatureReleased(release, group.feature)) {
            return null;
        }
        const menu = menus.get(group.menu);
        if (!menu || !menu.actionID || isMenuBlocked(release, group.menu)) {
            return null;
        }
        return {
            ...group,
            sections: [],
            leaves: [menuLeaf(menu, { label: group.label, debug })],
            menuNode: menu,
            href: menuHref(menu, debug),
            appXmlids: [group.menu],
        };
    }
    const sections = (group.sections || [])
        .map((section) => resolveSection(group, section, menus, { release, debug }))
        .filter(Boolean);
    // A business group appears when the user can open at least one real function in it, or when
    // its functions are announced but not yet released here. A group made only of "Chưa phát
    // triển" entries stays hidden.
    const visible = sections.some((s) => s.status === NAV_STATUS.ACTIVE || s.status === NAV_STATUS.UNRELEASED);
    if (!visible) {
        return null;
    }
    const detailPages = (group.detailPages || [])
        .map((section) => resolveSection(group, section, menus, { release, debug }))
        .filter(Boolean);
    const hub = pageLeaf(group.key, null, NAV_STATUS.ACTIVE);
    return {
        ...group,
        sections,
        detailPages,
        leaves: sections.flatMap((s) => s.leaves),
        hub,
        href: hub.href,
        hubXmlid: hub.actionXmlid,
        appXmlids: [...new Set([...sections, ...detailPages].flatMap((s) => s.appXmlids))],
    };
}

export function resolveNavGroups(rootTree, { release: releaseOverride = undefined, debug = "" } = {}) {
    const release = navRelease(releaseOverride);
    const menus = indexMenus(rootTree);
    return NAV_GROUPS.map((group) => resolveGroup(group, menus, { release, debug })).filter(Boolean);
}

/** Root app XML IDs covered by the catalog (whatever the user may open). */
export function catalogAppXmlids() {
    const out = new Set();
    for (const group of NAV_GROUPS) {
        if (group.menu) {
            out.add(group.menu);
        }
        for (const section of group.sections || []) {
            if (section.app) {
                out.add(section.app);
            }
        }
    }
    return out;
}

/** Static membership: which sidebar group owns a root app XML ID (sections with `app`). */
export function groupKeyForApp(appXmlid) {
    if (!appXmlid) {
        return "";
    }
    for (const group of NAV_GROUPS) {
        if (!isSidebarGroup(group)) {
            continue;
        }
        if ((group.sections || []).some((s) => s.app === appXmlid)) {
            return group.key;
        }
    }
    return "";
}

/** Root apps that the grouped sidebar replaces (their legacy sidebars must stay silent). */
export const GROUPED_APP_XMLIDS = Object.freeze([
    "tp_hr_workspace.menu_hr",
    "tp_hr_attendance.menu_root",
    "tp_request.menu_root",
    "tp_digital_office.menu_digital_office_root",
    "calendar.mail_menu_calendar",
    "tp_reporting.menu_root",
]);

export function isGroupedApp(appXmlid) {
    return GROUPED_APP_XMLIDS.includes(appXmlid);
}

/** Static app → group for grouped apps whose sections use explicit leaves (calendar). */
const EXTRA_APP_GROUP = {
    "calendar.mail_menu_calendar": "office",
    "tp_digital_office.menu_digital_office_root": "office",
    "tp_reporting.menu_root": "planning",
};

export function groupKeyForGroupedApp(appXmlid) {
    return groupKeyForApp(appXmlid) || EXTRA_APP_GROUP[appXmlid] || "";
}

/** Does a resolved leaf correspond to the action currently displayed? */
export function leafMatchesAction(leaf, action) {
    if (!leaf || !action) {
        return false;
    }
    if (leaf.navKind === "page") {
        const params = action.params || {};
        const groupKey = params.group || "";
        const rawSection = params.section || "";
        const sectionKey = (rawSection && LEGACY_NAV_SECTION_MAP[`${groupKey}:${rawSection}`]) || rawSection;
        return (
            action.tag === NAV_PAGE_TAG &&
            groupKey === leaf.groupKey &&
            sectionKey === leaf.sectionKey
        );
    }
    const sameAction =
        (leaf.actionID && action.id === leaf.actionID) ||
        (leaf.actionPath && action.path === leaf.actionPath) ||
        (leaf.actionXmlid && action.xml_id === leaf.actionXmlid);
    if (!sameAction) {
        return false;
    }
    if (leaf.navKind === "action") {
        const ctx = action.context || {};
        return Object.entries(leaf.context || {}).every(([k, v]) => ctx[k] === v);
    }
    return true;
}

/** Breadcrumb label "Nhóm › Mục › Trang" used by the navbar and the mobile context line. */
export function navCrumbParts(group, section, leaf) {
    const parts = [];
    if (group) {
        parts.push(group.label);
    }
    if (section && (!group || section.label !== group.label)) {
        parts.push(section.label);
    }
    if (leaf && leaf.name && (!section || leaf.name !== section.label)) {
        parts.push(leaf.name);
    }
    return parts;
}

// ----------------------------------------------------------------------------
// Home tiles, "Tất cả ứng dụng" / 9-dot groups and function search (same catalog)
// ----------------------------------------------------------------------------

function foldText(value) {
    return String(value || "")
        .normalize("NFD")
        .replace(/[̀-ͯ]/g, "")
        .replace(/đ/g, "d")
        .replace(/Đ/g, "D")
        .toLowerCase()
        .replace(/[^a-z0-9]+/g, " ")
        .replace(/\s+/g, " ")
        .trim();
}

function groupEntryLeaf(group) {
    return group.kind === "app" ? group.leaves[0] : group.hub;
}

/** The 5 Home tiles in the agreed order (a group the user cannot open is simply absent). */
export function buildNavHomeTiles(groups) {
    const byKey = Object.fromEntries((groups || []).map((g) => [g.key, g]));
    return NAV_HOME_ORDER.map((key) => byKey[key])
        .filter(Boolean)
        .map((group) => {
            const leaf = groupEntryLeaf(group);
            return {
                key: `nav-${group.key}`,
                kind: "nav",
                navGroupKey: group.key,
                navLeaf: leaf,
                xmlid: group.kind === "app" ? group.menu : group.hubXmlid,
                name: group.label,
                label: group.label,
                gridLabel: group.label,
                gridIcon: group.homeIcon,
                svgIcon: group.homeIcon,
                tooltip: group.tooltip || group.label,
                palette: group.palette,
                href: leaf?.href || group.href || "",
                search: foldText(`${group.label} ${group.tooltip || ""} ${group.aliases || ""}`),
            };
        });
}

function sectionItem(group, section) {
    const status = section.status;
    const leaf = section.target;
    return {
        key: `nav-${group.key}-${section.key}`,
        kind: "nav",
        navGroupKey: group.key,
        navLeaf: leaf,
        xmlid: leaf?.xmlid || section.pageXmlid,
        name: section.label,
        label: section.label,
        hint: group.label,
        palette: group.palette,
        switcherIcon: group.homeIcon,
        svgIcon: group.homeIcon,
        href: leaf?.href || section.pageUrl,
        status: status === NAV_STATUS.ACTIVE ? "" : NAV_STATUS_LABELS[status],
        badgeKind:
            status === NAV_STATUS.UNRELEASED ? "developing" : status === NAV_STATUS.UNDEVELOPED ? "unstarted" : "active",
        search: foldText(`${section.label} ${group.label} ${section.aliases || ""}`),
    };
}

function matchesQuery(item, query) {
    const words = foldText(query).split(" ").filter(Boolean);
    if (!words.length) {
        return true;
    }
    const text = ` ${item.search || ""}`;
    return words.every((word) => text.includes(` ${word}`));
}

/** One drawer group per catalog group, sections as items (status shown on placeholders). */
export function buildNavDrawerGroups(groups, query = "") {
    const out = [];
    const byKey = Object.fromEntries((groups || []).map((g) => [g.key, g]));
    for (const key of NAV_HOME_ORDER) {
        const group = byKey[key];
        if (!group) {
            continue;
        }
        let items;
        if (group.kind === "app") {
            items = [
                {
                    ...buildNavHomeTiles([group])[0],
                    switcherIcon: group.homeIcon,
                    hint: "",
                    status: "",
                    badgeKind: "active",
                },
            ];
        } else {
            items = group.sections.map((section) => sectionItem(group, section));
        }
        items = items.filter((item) => matchesQuery(item, query));
        if (items.length) {
            out.push({ key: `nav_${group.key}`, label: group.label, tabLabel: group.label, items });
        }
    }
    return out;
}

/** Function search: every reachable leaf as "Nhóm › Mục", plus each group and section. */
export function buildNavSearchItems(groups) {
    const items = [];
    for (const group of groups || []) {
        const tile = buildNavHomeTiles([group])[0];
        if (tile) {
            items.push({ ...tile, categoryLabel: "Ứng dụng", hint: "" });
        }
        if (group.kind !== "group") {
            continue;
        }
        for (const section of group.sections) {
            const sItem = sectionItem(group, section);
            items.push({ ...sItem, categoryLabel: group.label });
            for (const leaf of section.leaves) {
                if ((leaf.navKind === "page" && !leaf.pageSectionKey) || leaf === section.target) {
                    continue;
                }
                items.push({
                    key: `nav-${group.key}-${section.key}-${leaf.navKey}`,
                    kind: "nav",
                    navGroupKey: group.key,
                    navLeaf: leaf,
                    xmlid: leaf.xmlid,
                    name: leaf.name,
                    label: leaf.name,
                    hint: `${group.label} › ${section.label}`,
                    categoryLabel: `${group.label} › ${section.label}`,
                    href: leaf.href,
                    palette: group.palette,
                    svgIcon: group.homeIcon,
                    search: foldText(`${leaf.name} ${section.label} ${group.label} ${section.aliases || ""}`),
                });
            }
        }
    }
    return items;
}

/** Root apps whose functions the catalog already presents (excluded from "Ứng dụng khác"). */
export function coveredAppXmlids(groups) {
    const out = new Set(GROUPED_APP_XMLIDS);
    for (const group of groups || []) {
        for (const xmlid of group.appXmlids || []) {
            out.add(xmlid);
        }
        if (group.menu) {
            out.add(group.menu);
        }
    }
    return out;
}
