/** @odoo-module */
import { Component, onMounted, onWillDestroy, onWillStart, proxy, usePlugin, useProps, useScope } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { UIPlugin } from "@web/core/ui/ui_plugin";
import { useService } from "@web/core/utils/hooks";
import { TpRoomBookingBoard } from "../room_booking/room_booking";
import { withRpcTimeout } from "../shared/rpc_timeout";
import { ScheduleDetail } from "./schedule_detail";
import { ScheduleForm } from "./schedule_form";
import { ScheduleMine } from "./schedule_mine";
import { ScheduleFieldSettings, ScheduleRoomSettings } from "./schedule_settings";
import { ScheduleClock } from "./schedule_shared";
import { ScheduleDashboard, ScheduleExternal, ScheduleOfficial } from "./schedule_views";

// MEETING-SCHEDULE-GOV-001 — shell of "Đặt lịch họp và công tác": the pages opened from
// the sidebar (Tổng quan, Đặt lịch họp, Lịch họp của tôi, Cài đặt for admins), one booking form, one detail card, one
// realtime/polling loop. A page may hold two views; a view is mounted only while it is open.

const BUS_TYPES = [
    "tp_personal_tools/schedule_updated",
    "tp_personal_tools/room_booking_updated",
    "tp_personal_tools/calendar_updated",
];
const POLL_MS = 45000;
/** `page` is the sidebar entry a view belongs to; `slug` is its `?muc=` in the address bar. */
const VIEWS = [
    { key: "dashboard", page: "overview", slug: "tong-quan", icon: "bar_chart", label: "Biểu đồ điều hành", short: "Biểu đồ", component: ScheduleDashboard },
    { key: "official_schedule", page: "overview", slug: "lich-co-quan", icon: "table_view", label: "Lịch công tác tuần", short: "Lịch công tác tuần", component: ScheduleOfficial },
    { key: "room_board", page: "booking", slug: "phong-hop", icon: "groups", label: "Phòng họp trong công ty", short: "Phòng họp", component: TpRoomBookingBoard },
    { key: "external_list", page: "booking", slug: "ngoai-cong-ty", icon: "directions_car", label: "Công tác, họp bên ngoài", short: "Công tác, họp ngoài", component: ScheduleExternal },
    { key: "mine", page: "mine", slug: "cua-toi", icon: "person", label: "Lịch họp của tôi", component: ScheduleMine },
    { key: "room_settings", page: "settings", slug: "cai-dat", icon: "groups", label: "Phòng họp", short: "Phòng họp", component: ScheduleRoomSettings },
    { key: "field_settings", page: "settings", slug: "truong-thong-tin", icon: "tune", label: "Trường thông tin", short: "Trường thông tin", component: ScheduleFieldSettings },
];
const PAGES = {
    overview: { icon: "bar_chart", title: "Tổng quan lịch họp và công tác", lead: "Toàn bộ cuộc họp, chuyến công tác và phòng họp của công ty" },
    booking: { icon: "event_available", title: "Đặt lịch họp", lead: "Chọn loại lịch để đặt, hoặc bấm vào khung giờ trống của phòng họp" },
    mine: { icon: "person", title: "Lịch họp của tôi", lead: "Mọi lịch bạn tạo, chủ trì hoặc tham dự" },
    settings: { icon: "settings", title: "Cài đặt phòng họp", lead: "Phòng họp và các trường thông tin của phòng. Chỉ Admin tối cao và Admin hệ thống thấy mục này" },
};
const QUICK = {
    internal_professional: { icon: "groups", title: "Đặt phòng họp", note: "Họp trong công ty, giữ phòng" },
    external_client: { icon: "handshake", title: "Họp khách hàng, đối tác", note: "Bên ngoài công ty" },
    external_mission: { icon: "directions_car", title: "Đi công tác", note: "Cơ quan, địa phương, nhiều ngày" },
    external_conference: { icon: "campaign", title: "Hội nghị, hội thảo", note: "Sự kiện bên ngoài" },
    external_site: { icon: "location_on", title: "Khảo sát hiện trường", note: "Kiểm tra dự án" },
};
// A sidebar click names its page in the context, while the address still belongs to the screen being
// left. Back/Forward come without that context; a page load may restore it, so there the address wins.
let pageLoad = true;
const FILTERS = { scope: "", category: "", status: "", department_id: "", room_id: "", host_id: "", mine: false, q: "" };

export class TpScheduleApp extends Component {
    static template = "tp_personal_tools.ScheduleApp";
    static components = { ScheduleClock, ScheduleDetail, ScheduleForm };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = withRpcTimeout(useService("orm"));
        this.busService = useService("bus_service");
        this.ui = usePlugin(UIPlugin);
        this.loaders = new Set();
        this._timer = null;
        this._poll = null;
        this.defaults = null;

        const context = this.props.action?.context || {};
        const view = this._entryView(context);
        const eventId = Number(context.tp_event_id || this.props.resId || this.props.action?.params?.resId) || 0;
        this.state = proxy({
            tab: view.key,
            detailId: eventId,
            form: null,
            formKey: 0,
            lobby: false,
            offline: false,
            updated: 0,
            offset: 0, // server clock − device clock, in seconds
            tz: undefined,
            params: {
                dashboard: { ...FILTERS, period: "day", date: "", lobby: false },
                official_schedule: { ...FILTERS, period: "week", date: "" },
                room_board: { date: "", room_id: "", min_capacity: "0" },
                external_list: { ...FILTERS, date_from: "", date_to: "", page: 1, page_size: 10 },
                mine: { status: "all", role: "", scope: "", q: "", day: "", week: "", page: 1, page_size: 10 },
                room_settings: { room_state: "", location: "", q: "" },
                field_settings: { q: "" },
            },
        });
        this.api = {
            register: (load) => {
                this.loaders.add(load);
                return () => this.loaders.delete(load);
            },
            synced: () => {
                this.state.updated = Date.now();
                this.state.offline = false;
            },
            lost: () => {
                this.state.offline = true;
            },
            refresh: () => this.refresh(),
            openDetail: (id) => this.openDetail(id),
            openForm: (options) => this.openForm(options),
            openRoomSettings: () => this.openRoomSettings(),
            toggleLobby: () => this.toggleLobby(),
            isMobile: () => this.ui.size() <= 1,
        };

        this._syncSidebar();
        onWillStart(async () => {
            await this.loadDefaults();
            if (this.view().page === "settings" && !this.defaults?.can_configure) {
                this.state.tab = VIEWS[0].key; // an address typed or shared by an admin
                this._syncSidebar();
            }
        });

        this._onBus = () => this.scheduleRefresh(250 + Math.random() * 750); // spread many open screens
        this._onRoomBus = this._onBus.bind(this);
        this._onCalendarBus = this._onBus.bind(this);
        this._onWake = () => document.visibilityState === "visible" && this.scheduleRefresh(150);
        this._onOffline = () => this.api.lost();
        this._onFullscreen = () => {
            if (!document.fullscreenElement && this.state.lobby) {
                this.setLobby(false);
            }
        };
        const callbacks = [this._onBus, this._onRoomBus, this._onCalendarBus];
        onMounted(() => {
            BUS_TYPES.forEach((type, i) => this.busService.subscribe(type, callbacks[i]));
            this.busService.addEventListener?.("BUS:RECONNECT", this._onWake);
            this.busService.start?.();
            document.addEventListener("visibilitychange", this._onWake);
            document.addEventListener("fullscreenchange", this._onFullscreen);
            browser.addEventListener("focus", this._onWake);
            browser.addEventListener("pageshow", this._onWake);
            browser.addEventListener("online", this._onWake);
            browser.addEventListener("offline", this._onOffline);
            this._poll = browser.setInterval(() => document.visibilityState === "visible" && this.refresh(), POLL_MS);
            this._mounted = true;
            this.syncUrl();
        });
        onWillDestroy(() => {
            BUS_TYPES.forEach((type, i) => this.busService.unsubscribe(type, callbacks[i]));
            this.busService.removeEventListener?.("BUS:RECONNECT", this._onWake);
            document.removeEventListener("visibilitychange", this._onWake);
            document.removeEventListener("fullscreenchange", this._onFullscreen);
            browser.removeEventListener("focus", this._onWake);
            browser.removeEventListener("pageshow", this._onWake);
            browser.removeEventListener("online", this._onWake);
            browser.removeEventListener("offline", this._onOffline);
            browser.clearInterval(this._poll);
            browser.clearTimeout(this._timer);
            if (this.state.lobby && document.fullscreenElement) {
                document.exitFullscreen().catch(() => {});
            }
        });
    }

    // ------------------------------------------------------------------ data
    async loadDefaults() {
        try {
            this.defaults = await this.orm.silent.call("calendar.event", "tp_schedule_form_defaults", []);
            this.state.offset = this.defaults.now_ts - Math.floor(Date.now() / 1000);
            this.state.tz = this.defaults.tz;
        } catch {
            this.defaults = null; // asked again when the form opens
        }
    }

    refresh() {
        browser.clearTimeout(this._timer);
        return Promise.all([...this.loaders].map((load) => load({ silent: true })));
    }

    scheduleRefresh(delay) {
        browser.clearTimeout(this._timer);
        this._timer = browser.setTimeout(() => this.refresh(), delay);
    }

    // ------------------------------------------------------------------ pages, views and URL
    view() {
        return VIEWS.find((v) => v.key === this.state.tab);
    }

    page() {
        return PAGES[this.view().page];
    }

    /** The views of the open page; a page with a single view shows no switch. */
    siblings() {
        const views = VIEWS.filter((v) => v.page === this.view().page);
        return views.length > 1 ? views : [];
    }

    setTab(key) {
        this.state.tab = key;
        this.syncUrl();
        this._syncSidebar();
    }

    /** The room list of the booking page leads admins to "Cài đặt"; false for everyone else. */
    openRoomSettings() {
        if (this.defaults?.can_configure) {
            this.setTab("room_settings");
            return true;
        }
        return false;
    }

    _entryView(context) {
        const fromUrl = pageLoad || !context.tp_sched_page;
        pageLoad = false;
        const slug = router.current?.muc || new URLSearchParams(browser.location.search).get("muc");
        const routed = fromUrl ? VIEWS.find((v) => v.slug === slug) : null;
        return routed || VIEWS.find((v) => v.page === context.tp_sched_page) || VIEWS[0];
    }

    /** The grouped sidebar picks its entry from the action context (same contract as Thông báo). */
    _syncSidebar() {
        const ctx = this.props.action?.context;
        const { page } = this.view();
        if (ctx && ctx.tp_sched_page !== page) {
            ctx.tp_sched_page = page;
            if (this._mounted) {
                this.env.bus.trigger("TP_NAV:SYNC");
            }
        }
    }

    syncUrl() {
        try {
            this.props.updateActionState?.({ resId: this.state.detailId || false, muc: this.view().slug });
        } catch {
            // the address bar is best effort; the screen itself is already right
        }
    }

    // ------------------------------------------------------------------ dialogs
    /** Booking page: one card per kind of schedule, the form opens already set to it. */
    quick() {
        return Object.entries(QUICK).map(([category, card]) => ({ ...card, category, scope: category.split("_")[0] }));
    }

    openDetail(id) {
        this.state.detailId = id;
        this.syncUrl();
    }

    closeDetail() {
        this.state.detailId = 0;
        this.syncUrl();
    }

    async openForm(options = {}) {
        if (!this.defaults) {
            await this.loadDefaults();
            if (this.tpScope.isDestroyed()) { return; }
        }
        this.closeDetail();
        this.state.formKey++;
        this.state.form = {
            scope: this.state.tab === "external_list" ? "external" : "internal",
            ...options,
            defaults: this.defaults || { categories: [], alarms: [], default_category: {}, my_employee: null, today: "" },
        };
    }

    closeForm(saved) {
        this.state.form = null;
        if (saved) {
            this.refresh();
        }
    }

    // ------------------------------------------------------------------ lobby screen
    /** A lobby screen is read by anyone: the server masks private schedules, the viewer's own too. */
    setLobby(on) {
        this.state.lobby = on;
        this.state.params.dashboard.lobby = on;
        this.refresh();
    }

    async toggleLobby() {
        this.setLobby(!this.state.lobby);
        try {
            if (this.state.lobby) {
                await document.documentElement.requestFullscreen?.();
            } else if (document.fullscreenElement) {
                await document.exitFullscreen();
            }
        } catch {
            // The browser refused full screen: the board still fills the window.
        }
    }
}

registry.category("actions").add("tp_personal_tools.room_booking", TpScheduleApp);
