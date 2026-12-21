import { animationFrame, beforeEach, describe, expect, queryAll, queryAllTexts, queryOne, test } from "@odoo/hoot";
import { defineMailModels } from "@mail/../tests/mail_test_helpers";
import {
    contains,
    defineMenus,
    getService,
    MockServer,
    mountWithCleanup,
    onRpc,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { user } from "@web/core/user";
import { session } from "@web/session";
import { HomeButton } from "@tp_web_home/home/home_button";
import "@tp_web_home/home/navbar_apps_patch";
import { NavBar } from "@web/webclient/navbar/navbar";
import {
    ALL_APPS_KEY,
    ADMIN_MODULES,
    buildAdminCatalog,
    buildCatalog,
    buildDrawerGroups,
    buildEmployeeQuickGrid,
    buildQuickGrid,
    buildTiles,
    filterTiles,
    HOME_MENU_XMLID,
    homeSections,
    normalizeSearch,
    registerHomeModule,
    registerHomeSection,
    SECTIONS,
} from "@tp_web_home/home/home_catalog";
import {
    buildDepartmentBarSpec,
    buildStatusDonutSpec,
} from "@tp_web_home/home/home_charts";
import { HomeLauncher } from "@tp_web_home/home/home_launcher";

const HOME = { id: 2, xmlid: HOME_MENU_XMLID, name: "Trang chủ", actionID: 900, actionPath: "tp-home" };
const DISCUSS = { id: 3, xmlid: "mail.menu_root_discuss", name: "Discuss", actionID: 901, actionPath: "discuss" };
const CRM = { id: 4, xmlid: "crm.crm_menu_root", name: "CRM", actionID: 902, actionPath: "crm" };
const TP_ROOT = {
    id: 5,
    xmlid: "tp_core.menu_platform",
    name: "TANPHAT",
    actionID: 903,
    children: [
        { id: 51, xmlid: "tp_project.menu_tp_projects", name: "Projects", actionID: 903, actionPath: "tp-projects" },
        {
            id: 52,
            xmlid: "tp_core.menu_config",
            name: "Configuration",
            children: [{ id: 521, xmlid: "tp_core.menu_work_items", name: "Work Items", actionID: 904 }],
        },
    ],
};
const UNKNOWN = { id: 6, xmlid: "x_custom.menu_root", name: "Kho vật tư", actionID: 905 };
const SETTINGS = { id: 8, xmlid: "base.menu_administration", name: "Settings", actionID: 906, actionPath: "settings" };
const CONTRACTS = { id: 10, xmlid: "tp_contract.menu_tp_contracts", name: "TP Contracts", actionID: 908 };
const PROJECT = { id: 11, xmlid: "project.menu_main_pm", name: "Project", actionID: 909, actionPath: "project" };
const TODO = { id: 12, xmlid: "project_todo.menu_todo_todos", name: "To-do", actionID: 910, actionPath: "to-do" };
const CALENDAR = { id: 13, xmlid: "calendar.mail_menu_calendar", name: "Calendar", actionID: 911, actionPath: "calendar" };
const APPS = { id: 14, xmlid: "base.menu_management", name: "Apps", actionID: 912, actionPath: "apps" };
const HR = { id: 15, xmlid: "tp_hr_workspace.menu_hr", name: "TP HR", actionID: 913, actionPath: "tp-hr" };
const HR_CORE = { id: 17, xmlid: "hr.menu_hr_root", name: "Employees", actionID: 915, actionPath: "employees" };
const INVOICE = { id: 16, xmlid: "account.menu_finance", name: "Invoicing", actionID: 914 };
const ATT = { id: 21, xmlid: "tp_hr_attendance.menu_root", name: "Chấm công", actionID: 921 };
const REP = { id: 22, xmlid: "tp_reporting.menu_root", name: "Báo cáo", actionID: 922 };
const REQ = { id: 23, xmlid: "tp_request.menu_root", name: "Yêu cầu phê duyệt", actionID: 923 };
const EQP = { id: 24, xmlid: "tp_equipment.menu_root", name: "Kho thiết bị văn phòng", actionID: 924 };

const PROPS = { props: { action: {}, actionId: 900 } };

function node(menu) {
    return { ...menu, childrenTree: (menu.children || []).map(node) };
}

function tree(...menus) {
    return { id: "root", childrenTree: menus.map(node) };
}

const keys = (tiles) => tiles.map((tile) => tile.xmlid || tile.key);

function sampleAdminDashboard(overrides = {}) {
    return {
        home_mode: "admin",
        apps_title: "Ứng dụng theo phòng ban",
        meta: {
            home_mode: "admin",
            updated_at: "09:15:00 · 26/11/2026",
            updated_short: "09:15",
            timezone: "Asia/Ho_Chi_Minh",
        },
        cards: [
            {
                key: "hr",
                card_kind: "metric",
                label: "Nhân sự",
                status: "ok",
                count: 39,
                badge_text: "Đang làm việc",
                badge_kind: "neutral",
                can_open: true,
                theme: "blue",
                icon_name: "kpi-hr",
                drilldown: { type: "rpc_action", method: "get_tp_home_hr_drilldown_action" },
            },
            {
                key: "requests",
                card_kind: "metric",
                label: "Yêu cầu phê duyệt",
                status: "ok",
                count: 5,
                badge_text: "Chờ bạn duyệt",
                badge_kind: "purple",
                can_open: true,
                theme: "purple",
                icon_name: "kpi-requests",
                drilldown: {
                    type: "client_action",
                    action_xmlid: "tp_request.action_to_approve",
                    menu_xmlid: "tp_request.menu_root",
                    request_mode: "to_approve",
                    request_tab: "all",
                },
            },
            {
                key: "tasks",
                card_kind: "metric",
                label: "Công việc",
                status: "ok",
                count: 14,
                badge_text: "Phạm vi quản lý",
                badge_kind: "green",
                can_open: true,
                theme: "green",
                icon_name: "kpi-tasks",
                drilldown: { type: "rpc_action", method: "get_tp_home_task_drilldown_action", params: {} },
            },
            {
                key: "announcements",
                card_kind: "metric",
                label: "Thông báo",
                status: "ok",
                count: 7,
                badge_text: "Chưa đọc",
                badge_kind: "amber",
                can_open: true,
                theme: "amber",
                icon_name: "kpi-bell",
                drilldown: { type: "rpc_action", method: "get_tp_home_announcements_drilldown_action" },
            },
        ],
        kpis: {},
        agenda: {
            status: "ok",
            today_display: "26/11/2026",
            timezone: "Asia/Ho_Chi_Minh",
            items: [
                {
                    uid_key: "event-10",
                    kind: "meeting",
                    kind_label: "Cuộc họp",
                    source_label: "",
                    tone: "green",
                    id: 10,
                    title: "Họp điều phối dự án cầu đường",
                    time_label: "08:30 – 09:30",
                    status_label: "Lịch hôm nay",
                    res_model: "calendar.event",
                    res_id: 10,
                    route: "",
                    linked_task: null,
                },
            ],
            total_today: 1,
            has_more: false,
            ...(overrides.agenda || {}),
        },
        charts: {
            status: "ok",
            mode: "admin",
            total: 14,
            scope_key: "managed",
            scope_label: "Phạm vi quản lý",
            scope_options: [
                { key: "managed", label: "Phạm vi quản lý" },
                { key: "my_work", label: "Công việc của tôi" },
            ],
            can_filter_department: true,
            department_key: "",
            department_label: "Tất cả phòng ban",
            department_options: [
                { key: "", label: "Tất cả phòng ban" },
                { key: "1", label: "KH-KD" },
            ],
            period_key: "this_month",
            period_label: "Tháng 11/2026",
            period_options: [
                { key: "this_week", label: "Trong tuần này" },
                { key: "this_month", label: "Trong tháng này" },
                { key: "all", label: "Tất cả kỳ" },
            ],
            bar: {
                kind: "department",
                title: "Tình hình công việc",
                series: [
                    { key: "done", label: "Hoàn thành", color: "#4E7DE8" },
                    { key: "incomplete", label: "Chưa hoàn thành", color: "#BBD4FA" },
                ],
                rows: [
                    {
                        department_key: "1",
                        department_name: "KH-KD",
                        done_count: 8,
                        incomplete_count: 6,
                        total_count: 14,
                    },
                ],
            },
            donut: {
                title: "Tỷ lệ công việc",
                center_count: 14,
                center_label: "Công việc",
                slices: [
                    { key: "done", label: "Hoàn thành", color: "#79BE81", count: 8, percent: 57, exact_percent: 57.1 },
                    { key: "in_progress", label: "Đang thực hiện", color: "#4E7DE8", count: 4, percent: 29, exact_percent: 28.6 },
                    { key: "waiting", label: "Chờ xử lý", color: "#E8AA40", count: 1, percent: 7, exact_percent: 7.1 },
                    { key: "overdue", label: "Quá hạn", color: "#DD6A64", count: 1, percent: 7, exact_percent: 7.1 },
                ],
            },
            ...(overrides.charts || {}),
        },
        ...overrides,
    };
}

function sampleEmployeeDashboard(overrides = {}) {
    return {
        home_mode: "employee",
        apps_title: "Ứng dụng của bạn",
        meta: {
            home_mode: "employee",
            updated_at: "09:20:00 · 26/11/2026",
            updated_short: "09:20",
            timezone: "Asia/Ho_Chi_Minh",
        },
        cards: [
            {
                key: "emp_tasks",
                card_kind: "metric",
                label: "Việc chưa hoàn thành",
                status: "ok",
                count: 3,
                badge_text: "Trong tuần này",
                badge_kind: "blue",
                can_open: true,
                theme: "blue",
                icon_name: "kpi-tasks",
                drilldown: {
                    type: "rpc_action",
                    method: "get_tp_home_task_drilldown_action",
                    params: { bar_segment: "incomplete" },
                },
            },
            {
                key: "emp_attendance",
                card_kind: "status",
                label: "Chấm công hôm nay",
                status: "ok",
                count: null,
                display_text: "Đang làm",
                badge_text: "Vào: 08:26",
                badge_kind: "green",
                can_open: true,
                theme: "amber",
                icon_name: "clock",
                drilldown: {
                    type: "client_action",
                    action_xmlid: "tp_hr_attendance.action_mine",
                    menu_xmlid: "tp_hr_attendance.menu_root",
                    attendance_today: "2026-11-26",
                },
            },
            {
                key: "announcements",
                card_kind: "metric",
                label: "Thông báo",
                status: "ok",
                count: 2,
                badge_text: "Chưa đọc",
                badge_kind: "neutral",
                can_open: true,
                theme: "purple",
                icon_name: "kpi-bell",
                drilldown: { type: "rpc_action", method: "get_tp_home_announcements_drilldown_action" },
            },
            {
                key: "emp_calendar",
                card_kind: "metric",
                label: "Lịch hẹn hôm nay",
                status: "ok",
                count: 1,
                badge_text: "Lịch 14:00",
                badge_kind: "green",
                can_open: true,
                theme: "green",
                icon_name: "calendar",
                drilldown: {
                    type: "rpc_action",
                    method: "get_tp_home_calendar_drilldown_action",
                },
            },
        ],
        kpis: {},
        agenda: {
            status: "ok",
            today_display: "26/11/2026",
            timezone: "Asia/Ho_Chi_Minh",
            items: [
                {
                    uid_key: "task-55",
                    kind: "task",
                    kind_label: "Công việc",
                    source_label: "Dự án",
                    tone: "amber",
                    id: 55,
                    title: "Bàn giao bản vẽ mặt cắt",
                    time_label: "Hạn hôm nay",
                    status_label: "Chờ xác nhận",
                    res_model: "project.task",
                    res_id: 55,
                    route: "/app/ca-nhan/cong-viec/55",
                    linked_task: null,
                },
            ],
            total_today: 1,
            has_more: false,
        },
        charts: {
            status: "ok",
            mode: "employee",
            total: 5,
            done_total: 2,
            incomplete_total: 3,
            scope_key: "my_work",
            scope_label: "Công việc của tôi",
            scope_options: [{ key: "my_work", label: "Công việc của tôi" }],
            can_filter_department: false,
            department_key: "",
            department_label: "Tất cả phòng ban",
            department_options: [{ key: "", label: "Tất cả phòng ban" }],
            period_key: "this_week",
            period_label: "Tuần này (23/11–29/11)",
            period_options: [
                { key: "this_week", label: "Trong tuần này" },
                { key: "this_month", label: "Trong tháng này" },
                { key: "all", label: "Tất cả kỳ" },
            ],
            bar: {
                kind: "daily",
                title: "Công việc của tôi theo ngày",
                subtitle: "Phân bố theo hạn hoàn thành trong kỳ (việc chưa có hạn tách riêng)",
                rows: [
                    { day_key: "2026-11-23", day_label: "T2 23/11", full_label: "T2 23/11/2026", done_count: 1, incomplete_count: 0, total_count: 1 },
                    { day_key: "2026-11-24", day_label: "T3 24/11", full_label: "T3 24/11/2026", done_count: 0, incomplete_count: 0, total_count: 0 },
                    { day_key: "2026-11-26", day_label: "T5 26/11", full_label: "T5 26/11/2026", done_count: 1, incomplete_count: 2, total_count: 3 },
                    { day_key: "undated", day_label: "Chưa đặt hạn", full_label: "Công việc chưa đặt ngày hạn", done_count: 0, incomplete_count: 1, total_count: 1 },
                ],
            },
            donut: {
                title: "Tỷ lệ công việc của tôi",
                subtitle: "Tổng 5 việc (chưa xong: 3)",
                center_count: 5,
                center_label: "Công việc",
                slices: [
                    { key: "done", label: "Hoàn thành", color: "#79BE81", count: 2, percent: 40, exact_percent: 40.0 },
                    { key: "in_progress", label: "Đang thực hiện", color: "#4E7DE8", count: 1, percent: 20, exact_percent: 20.0 },
                    { key: "waiting", label: "Chờ xử lý / xác nhận", color: "#E8AA40", count: 1, percent: 20, exact_percent: 20.0 },
                    { key: "overdue", label: "Quá hạn", color: "#DD6A64", count: 1, percent: 20, exact_percent: 20.0 },
                ],
            },
        },
        ...overrides,
    };
}

defineMailModels();

beforeEach(() => patchWithCleanup(session, { tp_admin_delegation: false, tp_home_dashboard: false }));

function asEmployee() {
    patchWithCleanup(user, { isSystem: false });
}

describe("catalog & chart specs", () => {
    test("delegated equipment copy describes its checked scope", () => {
        const registered = ADMIN_MODULES.some((item) => item.key === "equipment");
        if (!registered) {
            ADMIN_MODULES.push({
                key: "equipment",
                group: "departments",
                name: "Kho thiết bị văn phòng",
                xmlid: "tp_equipment.menu_root",
                status: "Chỉ quản trị hệ thống",
            });
        }
        try {
            const catalog = buildAdminCatalog(
                tree({ id: 18, xmlid: "tp_equipment.menu_root", actionID: 916 }),
                { isSystem: false, isDelegated: true }
            );
            const equipment = catalog.modules.find((item) => item.key === "equipment");
            expect(equipment.status).toBe("Theo phạm vi ủy quyền");
            expect(equipment.description).toBe("Thiết bị ngoài phòng trong phạm vi được quản lý");
            expect(equipment.copy).not.toMatch(/Chỉ quản trị hệ thống/);
        } finally {
            if (!registered) {
                ADMIN_MODULES.pop();
            }
        }
    });

    test("employee quick grid exposes authorized daily apps without unauthorized placeholders or system tools", () => {
        const menus = tree(SETTINGS, APPS, UNKNOWN, PROJECT, CONTRACTS, INVOICE, DISCUSS, ATT, REQ, REP, CALENDAR, TP_ROOT, TODO);
        const catalog = buildCatalog(menus, { isSystem: false, homeMode: "employee" });
        expect(catalog.tools).toEqual([]);
        expect(catalog.system).toEqual([]);
        expect(catalog.all).toEqual([]);
        // NAV-GROUPS-001: Home shows the business groups (never an extra "Tất cả ứng dụng" tile);
        // Lập KH is absent because this account has no reporting function in the menu tree.
        expect(catalog.quickGrid.map((g) => g.gridLabel)).toEqual([
            "Nhân sự và Hành chính",
            "Văn phòng số",
            "Việc cá nhân",
        ]);
        expect(catalog.quickGrid.map((g) => g.palette)).toEqual(["hr-admin", "office", "todo"]);
        expect(catalog.quickGrid.some((g) => g.key === ALL_APPS_KEY)).toBe(false);

        // Employee with only 2 apps packs cleanly and retains each module's own stable palette (never nth-child)
        const minimalCat = buildCatalog(tree(ATT, TODO), { isSystem: false, homeMode: "employee" });
        const minimalGrid = buildEmployeeQuickGrid(minimalCat);
        expect(minimalGrid.map((g) => g.gridLabel)).toEqual([
            "Chấm công",
            "Việc cá nhân",
            "Tất cả ứng dụng",
        ]);
        expect(minimalGrid.map((g) => g.palette)).toEqual([
            "attendance",
            "todo",
            "all-apps",
        ]);
    });

    test("system administrators get the group tiles and admin drawer tools", () => {
        const savedModules = ADMIN_MODULES.map((m) => ({ ...m }));
        try {
            registerHomeModule({
                key: "equipment",
                group: "warehouse",
                order: 10,
                requiresMenu: true,
                name: "Kho thiết bị văn phòng",
                icon: "monitor",
                xmlid: EQP.xmlid,
            });
            registerHomeModule({
                key: "attendance",
                group: "hr",
                order: 20,
                requiresMenu: true,
                name: "Chấm công",
                icon: "clock",
                xmlid: ATT.xmlid,
            });
            const catalog = buildCatalog(
                tree(APPS, SETTINGS, CRM, DISCUSS, CONTRACTS, UNKNOWN, HR, EQP, ATT),
                { isSystem: true, homeMode: "admin" }
            );
            expect(keys(catalog.system)).toEqual([ALL_APPS_KEY, SETTINGS.xmlid, APPS.xmlid]);
            expect(catalog.tools.map((t) => t.label)).toEqual(["Cài đặt", "Quản lý ứng dụng", "Tất cả ứng dụng"]);
            expect(catalog.quickGrid.map((g) => g.gridLabel)).toEqual([
                "Nhân sự và Hành chính",
                "Kho thiết bị",
                "CRM",
            ]);
            expect(catalog.quickGrid.map((g) => g.palette)).toEqual(["hr-admin", "equipment", "crm"]);
            const drawerGroups = buildDrawerGroups(catalog);
            expect(drawerGroups.some((g) => g.key === "system")).toBe(true);
            // Apps outside the 6 groups stay reachable under "Ứng dụng khác được cấp".
            const other = drawerGroups.find((g) => g.key === "other_apps");
            expect(other.items.some((i) => i.xmlid === CONTRACTS.xmlid)).toBe(true);
        } finally {
            ADMIN_MODULES.splice(0, ADMIN_MODULES.length, ...savedModules);
        }
    });

    test("searchableFunctions excludes system administration when isSystem is false", () => {
        const menus = tree(SETTINGS, APPS, CRM, PROJECT, DISCUSS, CALENDAR, TODO, TP_ROOT);
        const employee = buildCatalog(menus, { isSystem: false });
        expect(filterTiles(employee.searchableFunctions, "cai dat")).toEqual([]);
        expect(filterTiles(employee.searchableFunctions, "settings")).toEqual([]);
        expect(filterTiles(employee.searchableFunctions, "thiet ke")).toEqual([]);
        expect(filterTiles(employee.searchableFunctions, "khkd")).toEqual([]);

        const admin = buildCatalog(menus, { isSystem: true });
        expect(filterTiles(admin.searchableFunctions, "thiet ke").map((t) => t.key)).toEqual(["design"]);
        expect(filterTiles(admin.searchableFunctions, "cai dat").map((t) => t.xmlid)).toEqual([
            SETTINGS.xmlid,
            APPS.xmlid,
        ]);
    });

    test("REL-PRUNE-001 production release removes placeholders, unreleased menus, and redundant All Apps button", () => {
        const PROD_RELEASE = {
            mode: "production",
            is_production: true,
            features: {
                "home.core": true,
                "home.placeholder_departments": false,
                "digital_office.meeting_minutes": false,
                "digital_office.announcements": true,
                "reporting.workspace": false,
                "hr.workspace": true,
                "hr.attendance": true,
                "request.workspace": true,
                "equipment.workspace": true,
                "personal_tools.todo": true,
                "personal_tools.calendar": true,
                "enterprise_ops.recruitment": false,
                "enterprise_ops.payroll_reconcile": false,
            },
            unreleased_menu_xmlids: [
                "tp_reporting.menu_root",
                "tp_hr_workspace.menu_department_workspace",
                "tp_enterprise_governance.menu_governance_root",
                "tp_enterprise_ops.menu_recruitment_root",
            ],
            unreleased_placeholder_keys: ["design", "technical", "bim", "accounting", "tadic", "tech", "recruitment"],
        };
        const DO = { id: 25, xmlid: "tp_digital_office.menu_digital_office_root", name: "Văn phòng số", actionID: 925 };
        const REQ = { id: 24, xmlid: "tp_request.menu_root", name: "Yêu cầu phê duyệt", actionID: 924 };
        const adminMenus = tree(SETTINGS, APPS, CRM, DISCUSS, HR, EQP, ATT, REQ, DO, TODO, CALENDAR, REP);
        const adminCatalog = buildCatalog(adminMenus, {
            isSystem: true,
            homeMode: "admin",
            release: PROD_RELEASE,
        });
        // NAV-GROUPS-001: the 5 applications, in the agreed order.
        expect(adminCatalog.quickGrid.map((g) => g.gridLabel)).toEqual([
            "Nhân sự và Hành chính",
            "Văn phòng số",
            "Lập KH và Báo cáo",
            "Việc cá nhân",
            "Kho thiết bị",
        ]);
        expect(filterTiles(adminCatalog.searchableFunctions, "thiet ke")).toEqual([]);
        // Unreleased reporting is only reachable as static "Chưa phát hành" status pages.
        const reportHits = filterTiles(adminCatalog.searchableFunctions, "bao cao");
        expect(reportHits.length > 0).toBe(true);
        expect(reportHits.every((t) => !t.navLeaf || t.navLeaf.navKind === "page")).toBe(true);
        expect(reportHits.some((t) => t.menu?.xmlid?.startsWith("tp_reporting."))).toBe(false);
        expect(filterTiles(adminCatalog.searchableFunctions, "bien ban hop")).toEqual([]);
        expect(
            adminCatalog.entries.find((e) => e.xmlid === "tp_digital_office.menu_digital_office_root")?.name
        ).toBe("Thông báo nội bộ");

        // Regular employee whose permitted apps all fit in Quick Grid sees no redundant All Apps tile.
        const empMenus = tree(HR, ATT, REQ, DO);
        const empCatalog = buildCatalog(empMenus, {
            isSystem: false,
            homeMode: "employee",
            release: PROD_RELEASE,
        });
        expect(empCatalog.quickGrid.map((g) => g.key)).toEqual([
            "nav-hr_admin",
            "nav-office",
            "nav-planning",
        ]);
        expect(empCatalog.quickGrid.some((g) => g.key === ALL_APPS_KEY)).toBe(false);
    });

    test("chart spec builders handle both admin department bars and employee daily bars", () => {
        const adminDash = sampleAdminDashboard();
        const deptSpec = buildDepartmentBarSpec(adminDash.charts);
        expect(deptSpec.data.labels).toEqual(["KH-KD"]);

        const empDash = sampleEmployeeDashboard();
        const dailySpec = buildDepartmentBarSpec(empDash.charts);
        expect(dailySpec.data.labels).toEqual(["T2 23/11", "T3 24/11", "T5 26/11", "Chưa đặt hạn"]);
        expect(dailySpec.data.datasets[0].data).toEqual([1, 0, 1, 0]);
        expect(dailySpec.data.datasets[1].data).toEqual([0, 0, 2, 1]);

        const zeroDonut = buildStatusDonutSpec({
            ...empDash.charts,
            total: 0,
            donut: { center_count: 0, center_label: "Công việc", slices: [] },
        });
        expect(zeroDonut.data.labels).toEqual(["Chưa có công việc"]);
        expect(buildDepartmentBarSpec({ ...empDash.charts, bar: { kind: "daily", rows: [] } })).toBe(null);
    });
});

describe("5-tier HomeLauncher (Admin & Employee Modes)", () => {
    test("Admin mode renders executive KPIs, department grid, and department charts", async () => {
        patchWithCleanup(user, { isSystem: true });
        defineMenus([HOME, HR, EQP, ATT, DISCUSS, TODO, CALENDAR]);
        patchWithCleanup(session, { tp_home_dashboard: true });
        onRpc("res.users", "get_tp_home_dashboard", () => sampleAdminDashboard());
        onRpc("res.users", "get_tp_home_hr_drilldown_action", () => ({
            type: "ir.actions.act_window",
            res_model: "hr.employee",
            views: [[false, "list"]],
        }));

        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();

        expect(".o_tp_web_home").toHaveAttribute("data-home-mode", "admin");
        expect("#tp_home_dept_apps_heading").toHaveText("Ứng dụng");
        const tileCount = queryAllTexts(".tp-apps-panel .tp-dept-tile .tp-dept-tile-name").length;
        expect(tileCount).toBeGreaterThan(0);
        expect(".tp-apps-panel .tp-dept-tile .tp-dept-tile-waves").toHaveCount(tileCount);
        expect(".tp-apps-panel .tp-dept-tile .tp-dept-tile-icon").toHaveCount(tileCount);
        expect(".tp-apps-panel .tp-dept-tile .tp-dept-tile-arrow").toHaveCount(tileCount);
        expect(queryAllTexts(".tp-kpi-label")).toEqual([
            "Nhân sự",
            "Yêu cầu phê duyệt",
            "Công việc",
            "Thông báo",
        ]);
        expect('[data-kpi="announcements"] .tp-kpi-value').toHaveText("7");
        expect(".tp-bar-panel .tp-panel-title").toHaveText("Tình hình công việc");
        expect(".tp-donut-panel .tp-panel-title").toHaveText("Tỷ lệ công việc");

        patchWithCleanup(getService("action"), {
            doAction: (act, opts) => {
                expect.step(`action:${act.res_model || act}:${Boolean(opts?.clearBreadcrumbs)}`);
            },
        });
        await contains('[data-kpi="hr"]').click();
        expect(getService("menu").getCurrentApp()?.xmlid).toBe("tp_hr_workspace.menu_hr");
        await contains('[data-kpi="requests"]').click();
        expect.verifySteps([
            "action:hr.employee:true",
            "action:tp_request.action_to_approve:true",
        ]);
    });

    test("HomeButton.syncAppWithAction preserves target module app when actionStack[0] still holds stale tp-home", async () => {
        patchWithCleanup(user, { isSystem: true });
        defineMenus([
            HOME,
            {
                ...HR,
                children: [{ id: 151, appID: HR.id, xmlid: "tp_hr_workspace.menu_employees", name: "Danh sách nhân viên", actionID: 528 }],
            },
            {
                ...EQP,
                children: [{ id: 241, appID: EQP.id, xmlid: "tp_equipment.menu_equipment_all", name: "Thiết bị", actionID: 593 }],
            },
        ]);
        patchWithCleanup(router, {
            current: { actionStack: [{ action: "tp-home" }] },
        });
        const hb = await mountWithCleanup(HomeButton);
        const menuService = getService("menu");
        const actionService = getService("action");

        // Simulate drilling down from Home into TP HR Danh sách nhân viên while router stack[0] is still tp-home
        const hrApp = menuService.getAll().find((m) => m.xmlid === "tp_hr_workspace.menu_hr");
        menuService.setCurrentMenu(hrApp);
        patchWithCleanup(actionService, {
            currentController: {
                action: {
                    id: 528,
                    res_model: "hr.employee",
                    context: { tp_hr_leaf: "tp_hr_workspace.menu_employees" },
                },
            },
        });
        hb.env.bus.trigger("ACTION_MANAGER:UI-UPDATED");
        expect(menuService.getCurrentApp()?.xmlid).toBe("tp_hr_workspace.menu_hr");
    });

    test("Employee mode renders 4 personal cards (including Attendance status), Ứng dụng của bạn, and daily personal charts without Admin KPIs", async () => {
        asEmployee();
        defineMenus([HOME, HR, ATT, REQ, REP, TODO, CALENDAR, DISCUSS]);
        patchWithCleanup(session, { tp_home_dashboard: true });

        let drillTaskArgs = null;
        onRpc("res.users", "get_tp_home_dashboard", () => sampleEmployeeDashboard());
        onRpc("res.users", "get_tp_home_task_drilldown_action", ({ args }) => {
            drillTaskArgs = args[0];
            return {
                type: "ir.actions.act_window",
                res_model: "project.task",
                views: [[false, "list"]],
            };
        });
        onRpc("res.users", "get_tp_home_announcements_drilldown_action", () => ({
            type: "ir.actions.act_window",
            res_model: "tp.announcement",
            views: [[false, "list"]],
        }));
        onRpc("res.users", "get_tp_home_calendar_drilldown_action", () => ({
            type: "ir.actions.act_window",
            res_model: "calendar.event",
            views: [[false, "calendar"]],
        }));

        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();

        expect(".o_tp_web_home").toHaveAttribute("data-home-mode", "employee");
        expect('[data-kpi="stock"]').toHaveCount(0);
        expect('[data-kpi="emp_requests"]').toHaveCount(0);
        expect(queryAllTexts(".tp-kpi-label")).toEqual([
            "Việc chưa hoàn thành",
            "Chấm công hôm nay",
            "Thông báo",
            "Lịch hẹn hôm nay",
        ]);
        expect('[data-kpi="emp_tasks"] .tp-kpi-value').toHaveText("3");
        expect('[data-kpi="emp_tasks"] .tp-kpi-pill').toHaveText("Trong tuần này");
        expect('[data-kpi="announcements"] .tp-kpi-value').toHaveText("2");
        expect('[data-kpi="emp_calendar"] .tp-kpi-value').toHaveText("1");
        expect('[data-kpi="emp_attendance"] .tp-kpi-status-value').toHaveText("Đang làm");
        expect('[data-kpi="emp_attendance"] .tp-kpi-pill').toHaveText("Vào: 08:26");

        expect("#tp_home_dept_apps_heading").toHaveText("Ứng dụng");
        expect(queryAllTexts(".tp-dept-tile-name")).toEqual([
            "Nhân sự và Hành chính",
            "Văn phòng số",
            "Việc cá nhân",
        ]);
        expect(".tp-apps-panel .tp-apps-all-link").toHaveText("Tất cả ứng dụng");

        expect(".tp-bar-panel .tp-panel-title").toHaveText("Công việc của tôi theo ngày");
        expect(".tp-donut-panel .tp-panel-title").toHaveText("Tỷ lệ công việc của tôi");
        expect(".tp-donut-center-num").toHaveText("5");

        patchWithCleanup(getService("action"), {
            doAction: (act) => expect.step(`action:${act.res_model || act}`),
        });
        await contains('[data-kpi="emp_tasks"]').click();
        expect(drillTaskArgs.bar_segment).toBe("incomplete");
        await contains('[data-kpi="emp_attendance"]').click();
        await contains('[data-kpi="announcements"]').click();
        await contains('[data-kpi="emp_calendar"]').click();
        expect.verifySteps([
            "action:project.task",
            "action:tp_hr_attendance.action_mine",
            "action:tp.announcement",
            "action:calendar.event",
        ]);
    });

    test("unlinked employee account renders clear attendance message without crashing Home", async () => {
        asEmployee();
        defineMenus([HOME, ATT, TODO]);
        patchWithCleanup(session, { tp_home_dashboard: true });
        const unlinkedPayload = sampleEmployeeDashboard();
        unlinkedPayload.cards[1] = {
            key: "emp_attendance",
            card_kind: "status",
            label: "Chấm công hôm nay",
            status: "unlinked_employee",
            count: null,
            display_text: "Chưa xác định hồ sơ nhân viên",
            sub_text: "Liên hệ người quản lý tài khoản / HR để gắn hồ sơ",
            badge_text: "",
            can_open: true,
            theme: "amber",
            icon_name: "clock",
            drilldown: { type: "client_action", action_xmlid: "tp_hr_attendance.action_mine" },
        };
        onRpc("res.users", "get_tp_home_dashboard", () => unlinkedPayload);

        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();

        expect('[data-kpi="emp_attendance"]').toHaveAttribute("data-kpi-status", "unlinked_employee");
        expect('[data-kpi="emp_attendance"] .tp-kpi-status-value').toHaveText("Chưa xác định hồ sơ nhân viên");
        expect('[data-kpi="emp_attendance"] .tp-kpi-sub-hint').toHaveText(/Liên hệ người quản lý/);
    });

    test("loading and failure never render cached entries; retry applies fresh menus", async () => {
        asEmployee();
        defineMenus([HOME, CRM, SETTINGS]);
        await mountWithCleanup(HomeButton);
        const service = getService("menu");
        const reload = service.reload.bind(service);
        let release;
        const pending = new Promise((resolve) => {
            release = resolve;
        });
        patchWithCleanup(service, {
            reload: async () => {
                await pending;
                throw new Error("offline");
            },
        });
        await mountWithCleanup(HomeLauncher, PROPS);
        expect(".o_tp_web_home_loading").toHaveCount(1);
        expect(".tp-entry").toHaveCount(0);
        expect(".o_tp_web_home_search_input").toHaveAttribute("disabled");
        release();
        await animationFrame();
        expect(".o_tp_web_home_error").toHaveCount(1);
        expect(".tp-entry").toHaveCount(0);
        MockServer.current.menus = [CRM, DISCUSS];
        patchWithCleanup(service, { reload });
        await contains(".o_tp_web_home_error button").click();
        await animationFrame();
        expect(queryAllTexts(".tp-dept-tile-name")).toEqual([
            "CRM",
        ]);
    });

    test("Hamburger drawer, Help dialog, and All Apps panel open and close via Escape", async () => {
        asEmployee();
        defineMenus([HOME, CRM, DISCUSS, TODO, CALENDAR]);
        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();

        await contains(".tp-home-hamburger").click();
        await animationFrame();
        expect("#tp_home_nav_drawer").toHaveCount(1);
        queryOne("#tp_home_nav_drawer").dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true })
        );
        await animationFrame();
        expect("#tp_home_nav_drawer").toHaveCount(0);

        await contains(".tp-home-help-btn").click();
        await animationFrame();
        expect(".tp-home-help-dialog").toHaveCount(1);
        queryOne(".tp-home-help-dialog").dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true })
        );
        await animationFrame();
        expect(".tp-home-help-dialog").toHaveCount(0);

        await contains('[data-tool="all-apps"]').click();
        await animationFrame();
        expect("#tp_home_all_apps").toHaveCount(1);
        expect(queryAllTexts("#tp_home_all_apps .o_tp_web_home_label")).toEqual([
            "Việc cá nhân",
            "Lịch làm việc",
            "Trao đổi",
            "CRM",
        ]);
        queryOne("#tp_home_all_apps").dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true })
        );
        await animationFrame();
        expect("#tp_home_all_apps").toHaveCount(0);
    });

    test("non-admin cannot forge #unit deep link hash; admin #unit hash synchronizes placeholder detail", async () => {
        asEmployee();
        defineMenus([HOME, CRM]);
        browser.location.hash = "#unit=design";
        try {
            const empHome = await mountWithCleanup(HomeLauncher, PROPS);
            await animationFrame();
            expect("[data-detail-title]").toHaveCount(0);
            empHome.env.bus.trigger("test:cleanup");
        } finally {
            browser.location.hash = "";
        }

        patchWithCleanup(user, { isSystem: true });
        defineMenus([HOME, HR]);
        browser.location.hash = "";
        try {
            await mountWithCleanup(HomeLauncher, PROPS);
            await animationFrame();

            browser.location.hash = "#unit=tech";
            window.dispatchEvent(new HashChangeEvent("hashchange"));
            await animationFrame();
            expect("[data-detail-title]").toHaveText("Phòng Kỹ Thuật");

            await contains("[data-back]").click();
            await animationFrame();
            expect("[data-detail-title]").toHaveCount(0);
        } finally {
            browser.location.hash = "";
        }
    });

    test("navbar search ignores IME composition, groups permitted functions, and never leaks admin items to employee", async () => {
        asEmployee();
        defineMenus([SETTINGS, APPS, DISCUSS, CRM, CALENDAR]);
        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();

        patchWithCleanup(getService("menu"), { selectMenu: (menu) => expect.step(menu.xmlid) });
        const input = queryOne(".o_tp_web_home_search_input");
        await contains(".o_tp_web_home_search_input").edit("khach hang", { confirm: false });
        expect(".tp-home-search-dropdown").toHaveCount(1);
        expect(queryAllTexts(".tp-search-hit-title")).toEqual(["CRM"]);

        input.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
        input.dispatchEvent(new KeyboardEvent("keydown", { key: "Enter", bubbles: true, isComposing: true }));
        expect.verifySteps([]);
        input.dispatchEvent(new CompositionEvent("compositionend", { bubbles: true }));

        await contains(".o_tp_web_home_search_input").press("Enter");
        expect.verifySteps([CRM.xmlid]);

        for (const q of ["cai dat", "settings", "thiet ke", "tuyen dung"]) {
            await contains(".o_tp_web_home_search_input").edit(q, { confirm: false });
            await contains(".o_tp_web_home_search_input").press("Enter");
            expect(".tp-search-empty").toHaveCount(1);
        }
        expect.verifySteps([]);
    });

    test("plain click selects real menu; modified click preserves native link; broken icon falls back to monogram", async () => {
        patchWithCleanup(user, { isSystem: true });
        defineMenus([HOME, TODO, { ...UNKNOWN, webIconData: "data:image/png;base64,broken" }]);
        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();

        patchWithCleanup(getService("menu"), {
            selectMenu: (menu) => expect.step(`select ${menu.xmlid}`),
        });
        await contains('.tp-entry[data-menu-xmlid="project_todo.menu_todo_todos"]').click();
        expect.verifySteps(["select project_todo.menu_todo_todos"]);

        let nativeDefault = null;
        const observe = (ev) => {
            nativeDefault = !ev.defaultPrevented;
            ev.preventDefault();
        };
        document.addEventListener("click", observe);
        try {
            queryOne('.tp-entry[data-menu-xmlid="project_todo.menu_todo_todos"]').dispatchEvent(
                new MouseEvent("click", { bubbles: true, cancelable: true, ctrlKey: true })
            );
        } finally {
            document.removeEventListener("click", observe);
        }
        expect(nativeDefault).toBe(true);

        await contains('[data-tool="all-apps"]').click();
        await animationFrame();
        queryOne("#tp_home_all_apps .o_tp_web_home_icon_img").dispatchEvent(new Event("error"));
        await animationFrame();
        expect("#tp_home_all_apps .o_tp_web_home_icon_monogram").toHaveText("KV");
    });

    test("menu reload drops revoked entry and adds no extra global listeners", async () => {
        asEmployee();
        defineMenus([CONTRACTS, HR]);
        await mountWithCleanup(HomeLauncher, PROPS);
        await animationFrame();
        expect(queryAllTexts(".tp-dept-tile-name")).toEqual(["Nhân sự và Hành chính"]);

        const added = [];
        for (const target of [browser, window, document]) {
            patchWithCleanup(target, { addEventListener: (type) => added.push(type) });
        }

        MockServer.current.menus = [CONTRACTS];
        await getService("menu").reload();
        await animationFrame();
        expect(queryAllTexts(".tp-dept-tile-name")).toEqual([]);
        expect(added).toEqual([]);
    });
});

describe("home button", () => {
    test("selects the Home menu, with a native href and accessible label", async () => {
        defineMenus([HOME, DISCUSS]);
        await mountWithCleanup(HomeButton);
        expect(".o_tp_web_home_button").toHaveAttribute("href", "/odoo/tp-home");
        expect(".o_tp_web_home_button").toHaveAttribute("aria-label", "Trang chủ");
        patchWithCleanup(getService("menu"), {
            selectMenu: (menu) => expect.step(`select ${HOME_MENU_XMLID}`),
        });
        await contains(".o_tp_web_home_button").click();
        expect.verifySteps([`select ${HOME_MENU_XMLID}`]);
    });
});

describe("Unified 9-dot Navbar App Switcher (UI-APPS-001)", () => {
    test("9-dot navbar button opens grouped switcher, filters by tab & accent-free search, highlights current app, and preserves currentApp when navigation is cancelled", async () => {
        patchWithCleanup(user, { isSystem: true });
        patchWithCleanup(session, { tp_home_is_admin: true });
        defineMenus([HOME, HR, ATT, REP, REQ, CONTRACTS, TODO, CALENDAR, DISCUSS, EQP, TP_ROOT, PROJECT, CRM, SETTINGS, APPS]);

        await mountWithCleanup(NavBar);
        const menuSvc = getService("menu");
        menuSvc.setCurrentMenu(HR.id);
        await animationFrame();

        // Unified Vietnamese app name in navbar brand ("TP HR" -> "Quản lý nhân sự")
        expect(".o_menu_brand").toHaveText("Quản lý nhân sự");
        // Exactly one 9-dot button with proper ARIA attributes
        expect(".o_navbar_apps_menu .tp-apps-trigger-btn").toHaveCount(1);
        expect(".o_navbar_apps_menu .tp-apps-trigger-btn").toHaveAttribute("aria-label", "Mở ứng dụng");
        expect(".o_navbar_apps_menu .tp-apps-trigger-btn").toHaveAttribute("aria-expanded", "false");

        await contains(".o_navbar_apps_menu .tp-apps-trigger-btn").click();
        await animationFrame();
        expect(".o_navbar_apps_menu .tp-apps-trigger-btn").toHaveAttribute("aria-expanded", "true");
        expect("#tp_app_switcher_panel").toHaveCount(1);
        expect("#tp_apps_switcher_heading").toHaveText("Ứng dụng TPD Holding");
        expect("#tp_app_switcher_panel .tp-apps-home-btn").toHaveText("Trang chủ");

        // Current app ("Quản lý nhân sự") is marked with aria-current="page" and "Đang mở" badge
        expect('#tp_app_switcher_panel .tp-apps-card[data-menu-xmlid="tp_hr_workspace.menu_hr"]').toHaveAttribute(
            "aria-current",
            "page"
        );
        expect(
            '#tp_app_switcher_panel .tp-apps-card[data-menu-xmlid="tp_hr_workspace.menu_hr"] .tp-apps-badge.is-open'
        ).toHaveText(/Đang mở/);

        // TP_ROOT ("TANPHAT") container is expanded into clear destination titles, never shown as vague "TANPHAT"
        const allTitles = queryAllTexts("#tp_app_switcher_panel .tp-apps-card-title");
        expect(allTitles.includes("TP Projects — Dự án cầu đường")).toBe(true);
        expect(allTitles.includes("Danh mục công việc")).toBe(true);
        expect(allTitles.includes("Quản lý dự án & Nhiệm vụ")).toBe(true);
        expect(allTitles.includes("Khách hàng & Đối tác")).toBe(true);
        expect(allTitles.includes("TANPHAT")).toBe(false);

        // Category tab filtering + search combination (NAV-GROUPS-001: one tab per group)
        await contains('#tp_app_switcher_panel .tp-apps-tab[data-tab-key="nav_office"]').click();
        await animationFrame();
        expect(queryAllTexts("#tp_app_switcher_panel .tp-apps-card-title")).toEqual([
            "Đề xuất và Phê duyệt",
            "Lịch làm việc",
        ]);

        await contains("#tp_app_switcher_panel .tp-apps-search-input").edit("lich hop", { confirm: false });
        await animationFrame();
        expect(queryAllTexts("#tp_app_switcher_panel .tp-apps-card-title")).toEqual(["Lịch làm việc"]);

        // First Escape clears non-empty search when search input is focused; second Escape closes and restores focus
        queryOne("#tp_app_switcher_panel .tp-apps-search-input").focus();
        queryOne("#tp_app_switcher_panel .tp-apps-search-input").dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true })
        );
        await animationFrame();
        expect("#tp_app_switcher_panel").toHaveCount(1);
        expect(queryOne("#tp_app_switcher_panel .tp-apps-search-input").value).toBe("");

        // Simulate cancelled dirty-form navigation: doAction aborts without firing ACTION_MANAGER:UPDATE or onActionReady
        patchWithCleanup(getService("action"), {
            doAction: async () => {
                // User clicked "Stay on page" on unsaved form dialog -> neither onActionReady nor ACTION_MANAGER:UPDATE runs
            },
        });
        await contains('#tp_app_switcher_panel .tp-apps-tab[data-tab-key="all"]').click();
        await animationFrame();
        await contains('#tp_app_switcher_panel .tp-apps-card[data-menu-xmlid="tp_contract.menu_tp_contracts"]').click();
        await animationFrame();
        // Current app MUST remain HR, never overwritten prematurely!
        expect(menuSvc.getCurrentApp()?.xmlid).toBe("tp_hr_workspace.menu_hr");

        // Escape closes panel
        queryOne("#tp_app_switcher_panel").dispatchEvent(
            new KeyboardEvent("keydown", { key: "Escape", bubbles: true })
        );
        await animationFrame();
        expect("#tp_app_switcher_panel").toHaveCount(0);
        expect(".o_navbar_apps_menu .tp-apps-trigger-btn").toHaveAttribute("aria-expanded", "false");
    });

    test("Employee 9-dot switcher hides system administration & unauthorized placeholders and matches Home All-Apps catalog 100%", async () => {
        asEmployee();
        patchWithCleanup(session, { tp_home_is_admin: false, tp_home_is_delegated: false });
        defineMenus([HOME, HR, ATT, REQ, REP, TODO, CALENDAR, DISCUSS, SETTINGS, APPS]);

        await mountWithCleanup(NavBar);
        await contains(".o_navbar_apps_menu .tp-apps-trigger-btn").click();
        await animationFrame();

        const navSwitchTitles = queryAllTexts("#tp_app_switcher_panel .tp-apps-card-title");
        expect(navSwitchTitles.includes("Cài đặt")).toBe(false);
        expect(navSwitchTitles.includes("Quản lý ứng dụng")).toBe(false);
        expect(navSwitchTitles.includes("Phòng Thiết kế")).toBe(false);
        expect(queryAllTexts("#tp_app_switcher_panel .tp-apps-tab").includes("Quản trị")).toBe(false);

        const catalog = buildCatalog(getService("menu").getMenuAsTree("root"), {
            isSystem: false,
            homeMode: "employee",
        });
        const homeDrawerTitles = buildDrawerGroups(catalog).flatMap((g) =>
            g.items.map((i) => i.name || i.label)
        );
        expect(navSwitchTitles).toEqual(homeDrawerTitles);
    });
});
