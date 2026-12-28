import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { ConnectionAbortedError, ConnectionLostError } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { computeInitials } from "@tp_web_home/identity/identity_service";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { AdminDeleteDayDialog, AdminEditDayDialog } from "./admin_edit";
import { CHART_COLORS, baseOptions, useLiveChart } from "./charts";
import { GROUP_COLORS, OVERVIEW_GROUP_ORDER, STATE_ORDER, attendanceIssue, downloadBase64, formatDate, readStore, stepPeriod, writeStore } from "./common";
import { GroupDialog } from "./group_dialog";
import { useAttendanceLive } from "./live";
import { AttPager, PersonDialog } from "./parts";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

const STORE_KEY = "tp_hr_attendance.overview.v2";
const MODES = [["day", "Ngày"], ["week", "Tuần"], ["month", "Tháng"], ["range", "Khoảng ngày"]];
const HIGHLIGHT_MS = 2400;
const MAX_SILENT_FAILURES = 6;
const GROUP_CARDS = [
    { key: "working", icon: "login" },
    { key: "done", icon: "logout" },
];

export class AttendanceDashboard extends Component {
    static template = "tp_hr_attendance.Dashboard";
    static components = { AttPager, InlineErrors, MobileFilterToggle };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.tpIdentity = this.env.services?.tp_identity || null;
        this.tpAvatarPreview = this.env.services?.tp_avatar_preview || null;
        this._unsubAvatar = null;
        const saved = readStore(STORE_KEY);
        const mode = MODES.some(([key]) => key === saved.mode) ? saved.mode : "day";
        const range = mode === "range" && saved.from && saved.to;
        this.state = proxy({
            mode: mode === "range" && !range ? "day" : mode,
            followCurrent: !range,
            date: "",
            from: range ? saved.from : "",
            to: range ? saved.to : "",
            unitScope: saved.unitScope || "",
            department: saved.department || "",
            search: saved.search || "",
            status: saved.status || "attention",
            page: 1,
            pageSize: saved.pageSize || 100,
            loading: true,
            refreshing: false,
            exporting: false,
            offline: Boolean(browser.navigator && browser.navigator.onLine === false),
            serverError: null,
            syncWarning: null,
            authError: null,
            screenUpdatedAt: "",
            screenUpdatedDate: "",
            attempt: 0,
            data: null,
            fresh: {},
            failedAvatars: {},
            liveStatus: { phase: "idle", receivedClock: "", updatedAtMs: 0, serverOffsetMs: 0 },
        });
        this.modes = MODES;
        this.groupCards = GROUP_CARDS;
        this.groupDialogs = new Set();
        this.formatDate = formatDate;
        this.attendanceIssue = attendanceIssue;
        this.request = 0;
        this.clock = { tz: "Asia/Ho_Chi_Minh", today: "", nextDay: "", nextMidnightMs: null, offsetMs: 0 };
        this.timers = { search: null, highlight: null };
        this.donut = useLiveChart(() => this.donutSpec());
        this.trend = useLiveChart(() => this.trendSpec());
        this.lateChart = useLiveChart(() => this.lateSpec());
        this.autoRefresh = useAttendanceLive({
            refresh: (opts) => this.refresh(opts),
            relevant: (payload) => this.isRelevant(payload),
            shouldRollover: () => this.shouldRollover(),
            listenResumeEvents: true,
            maxFailures: MAX_SILENT_FAILURES,
            onOffline: () => this.onOffline(),
            onOnline: () => this.onOnline(),
            onEvent: (payload) => this.onLiveBusEvent(payload),
        });

        if (this.tpIdentity && typeof this.tpIdentity.onAvatarChange === "function") {
            this._unsubAvatar = this.tpIdentity.onAvatarChange((items) => {
                for (const item of items || []) {
                    const eid = Number(item?.employee_id || 0);
                    if (eid && this.state.failedAvatars[eid]) {
                        delete this.state.failedAvatars[eid];
                    }
                }
            });
        }

        onWillStart(() => this.load());
        onWillUnmount(() => {
            browser.clearTimeout(this.timers.search);
            browser.clearTimeout(this.timers.highlight);
            if (typeof this._unsubAvatar === "function") {
                this._unsubAvatar();
                this._unsubAvatar = null;
            }
            this.closeGroup?.();
            this.request++; // Ignore any answer that arrives after leaving the screen.
        });
    }

    // ----------------------------------------------------------------- view data
    get data() {
        return this.state.data;
    }
    get kpis() {
        return this.state.data?.kpis;
    }
    get groups() {
        return this.state.data?.groups;
    }
    get heading() {
        const data = this.data;
        if (!data) {
            return "";
        }
        if (data.mode === "day") {
            return data.start === data.today ? `Hôm nay · ${data.period_label}` : data.period_label;
        }
        return data.mode === "week" ? `Tuần ${data.period_label} (T2–CN)` : data.period_label;
    }
    get statusOptions() {
        const data = this.data;
        const options = [["attention", "Cần kiểm tra / thiếu giờ"], ["all", "Tất cả"], ["late", "Có đi muộn"]];
        for (const key of STATE_ORDER) {
            if (data && (key !== "leave" || data.has_leave_source)) {
                options.push([key, data.labels[key]]);
            }
        }
        return options;
    }
    get statusTitle() {
        const found = this.statusOptions.find(([key]) => key === this.state.status);
        return found ? found[1] : "Danh sách";
    }
    get unit() {
        return this.data?.mode === "day" ? "người" : "nhân viên-ngày";
    }
    /** Total employees included in the displayed donut groups (excludes the removed "not_started" group). */
    get donutTotal() {
        const counts = this.groups?.counts;
        if (!counts) {
            return 0;
        }
        return OVERVIEW_GROUP_ORDER.reduce((sum, key) => sum + (Number(counts[key]) || 0), 0);
    }
    /** Donut legend: displayed groups ("Đã check in", "Đã check out", plus "Chưa có dữ liệu khuôn mặt" when > 0). */
    get legend() {
        const groups = this.groups;
        const total = this.donutTotal;
        if (!groups || !total) {
            return [];
        }
        return OVERVIEW_GROUP_ORDER.filter((key) => key !== "unknown" || groups.counts.unknown).map((key) => ({
            key, label: groups.labels[key], value: groups.counts[key],
            percent: Math.round((groups.counts[key] * 1000) / total) / 10,
        }));
    }
    get donutLabel() {
        const parts = this.legend.map((item) => `${item.label}: ${item.value} nhân viên (${item.percent}%)`);
        return [`Biểu đồ tình trạng ngày ${this.groups.date_label}, tổng ${this.donutTotal} nhân viên`, ...parts].join(". ");
    }
    get lateKnown() {
        return (this.data?.trend || []).some((day) => day.late_minutes !== null);
    }
    get isFollowingCurrent() {
        return Boolean(this.state.followCurrent && this.state.mode !== "range");
    }
    get hasFilters() {
        const state = this.state;
        return Boolean(state.unitScope || state.department || state.search || state.status !== "attention" || state.mode !== "day" || !state.followCurrent);
    }
    get visibleDepartments() {
        const all = this.data?.departments || [];
        const scope = String(this.state.unitScope || "");
        if (!scope) {
            return all.map((d) => ({ ...d, displayName: d.name }));
        }
        if (scope === "mother") {
            return all.filter((d) => !d.subsidiary_id).map((d) => ({ ...d, displayName: d.local_name || d.name }));
        }
        return all
            .filter((d) => String(d.subsidiary_id || "") === scope)
            .map((d) => ({ ...d, displayName: d.local_name || d.name }));
    }
    /** Derived strictly from backend máy chấm công/cron health — never from latest punch timestamp. */
    get sourceStatus() {
        const source = this.data?.source;
        if (!source) {
            return { tone: "neutral", label: "Đang kiểm tra", at: "" };
        }
        if (!source.connected) {
            return { tone: "neutral", label: source.label || "Chưa kết nối nguồn tự động", at: source.updated_at || "" };
        }
        if (source.kind === "device") {
            const gw = source.gateway || {};
            if (gw.intake_paused || source.health === "off") {
                return { tone: "neutral", label: "Đã khóa nhận dữ liệu", at: source.updated_at || "" };
            }
            if (gw.status === "offline" || source.health === "error") {
                return { tone: "danger", label: "Mất kết nối bộ nhận", at: source.error_at || source.updated_at || "" };
            }
            if ((gw.queue_depth || 0) > 0) {
                return { tone: "warn", label: `Có sự kiện chờ xử lý (${gw.queue_depth})`, at: source.updated_at || "" };
            }
            return { tone: "ok", label: "Máy chấm công trực tiếp hoạt động", at: source.updated_at || "" };
        }
        if (source.health === "error") {
            return { tone: "danger", label: "Lỗi đồng bộ nguồn", at: source.error_at || source.updated_at || "" };
        }
        if (!source.auto || source.health === "off") {
            return { tone: "neutral", label: "Đồng bộ tự động đang tắt", at: source.updated_at || "" };
        }
        if (source.health === "stale") {
            return {
                tone: "warn",
                label: source.updated_at ? "Đồng bộ nguồn đang chậm" : "Chờ đồng bộ nguồn",
                at: source.updated_at || "",
            };
        }
        return { tone: "ok", label: "Đồng bộ tự động bình thường", at: source.updated_at || "" };
    }
    shouldRollover() {
        return Boolean(
            this.state.followCurrent &&
            this.state.mode !== "range" &&
            !this.state.authError &&
            typeof this.clock.nextMidnightMs === "number" &&
            Date.now() + this.clock.offsetMs >= this.clock.nextMidnightMs
        );
    }
    percent(value, total) {
        return total ? Math.round((value * 100) / total) : 0;
    }
    isFresh(key) {
        return Boolean(this.state.fresh[key]);
    }
    recentHasAvatar(row) {
        const eid = Number(row?.employee_id || 0);
        if (!eid) {
            return false;
        }
        if (this.tpIdentity) {
            void this.tpIdentity.state.versionSeq;
            const liveHas = this.tpIdentity.hasImage("hr.employee", eid);
            const ver = this.tpIdentity.getVersion("hr.employee", eid) || row.avatar_version || "";
            if (this.state.failedAvatars[eid] && this.state.failedAvatars[eid] === String(ver)) {
                return false;
            }
            if (this.tpIdentity.isEntityFailed("hr.employee.public", eid)) {
                return false;
            }
            if (liveHas !== null) {
                return liveHas;
            }
        } else if (this.state.failedAvatars[eid]) {
            return false;
        }
        return Boolean(row.has_avatar);
    }
    recentAvatarUrl(row) {
        const eid = Number(row?.employee_id || 0);
        if (!eid) {
            return "";
        }
        const serverVer = row.avatar_version || "";
        if (this.tpIdentity) {
            return this.tpIdentity.versionedUrl("hr.employee.public", eid, "avatar_128", serverVer);
        }
        return row.avatar_url || `/web/image/hr.employee.public/${eid}/avatar_128${serverVer ? `?unique=${encodeURIComponent(serverVer)}` : ""}`;
    }
    recentAvatarInitials(row) {
        return computeInitials(row?.name);
    }
    recentAvatarTone(row) {
        const eid = Math.abs(Number(row?.employee_id || 0));
        return eid % 6;
    }
    onRecentAvatarError(row, ev) {
        const eid = Number(row?.employee_id || 0);
        if (!eid) {
            return;
        }
        const ver = (this.tpIdentity?.getVersion("hr.employee", eid)) || row.avatar_version || "";
        this.state.failedAvatars[eid] = String(ver);
        this.tpIdentity?.markEntityFailed("hr.employee.public", eid, ev);
    }
    openRecentAvatarPreview(row, ev) {
        if (!this.tpAvatarPreview || !this.recentHasAvatar(row)) {
            return;
        }
        ev?.preventDefault?.();
        const eid = Number(row?.employee_id || 0);
        if (!eid) {
            return;
        }
        const serverVer = row.avatar_version || "";
        const fullUrl = this.tpIdentity
            ? this.tpIdentity.versionedUrl("hr.employee.public", eid, "avatar_1920", serverVer)
            : `/web/image/hr.employee.public/${eid}/avatar_1920${serverVer ? `?unique=${encodeURIComponent(serverVer)}` : ""}`;
        const subtitle = [row.code, row.department, row.job_title].filter(Boolean).join(" · ");
        this.tpAvatarPreview.open({
            url: fullUrl,
            fallbackUrl: this.recentAvatarUrl(row),
            title: row.name || "",
            subtitle,
        });
    }
    onRecentAvatarKeydown(row, ev) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            ev.stopPropagation();
            this.openRecentAvatarPreview(row, ev);
        }
    }

    // -------------------------------------------------------------------- charts
    donutSpec() {
        const items = this.legend.filter((item) => item.value);
        if (!items.length) {
            return null;
        }
        return {
            type: "doughnut",
            cacheKey: `${this.data?.date || ""}|${this.data?.today || ""}|${this.groups?.date || ""}`,
            data: {
                labels: items.map((item) => item.label),
                datasets: [{
                    data: items.map((item) => item.value),
                    backgroundColor: items.map((item) => GROUP_COLORS[item.key]),
                    borderColor: "#ffffff", borderWidth: 2, hoverOffset: 8,
                }],
            },
            options: baseOptions({
                cutout: "66%",
                layout: { padding: 8 },
                interaction: { mode: "nearest", intersect: true },
                onClick: (_event, elements) => elements.length && this.openGroup(items[elements[0].index].key),
                onHover: (event, elements) => {
                    event.native.target.style.cursor = elements.length ? "pointer" : "default";
                },
                plugins: {
                    tooltip: {
                        callbacks: {
                            label: (context) => ` ${context.label}: ${context.parsed} nhân viên (${items[context.dataIndex].percent}%)`,
                            footer: () => "Bấm để xem danh sách",
                        },
                    },
                },
            }),
        };
    }

    trendSpec() {
        const trend = this.data?.trend || [];
        if (!trend.length) {
            return null;
        }
        const dim = (color, day) => (this.data.mode === "day" && !day.selected ? `${color}59` : color);
        const labels = this.groups.labels;
        const series = ["working", "done", "not_started"].map((key) => [key, labels[key], GROUP_COLORS[key]]);
        return {
            type: "bar",
            cacheKey: `${this.data?.date || ""}|${this.data?.today || ""}|${this.groups?.date || ""}`,
            data: {
                labels: trend.map((day) => `${day.weekday} ${day.label}`),
                datasets: series.map(([key, label, color]) => ({
                    label, key,
                    data: trend.map((day) => (day.future ? null : day.groups[key])),
                    backgroundColor: trend.map((day) => dim(color, day)),
                    borderRadius: 4, maxBarThickness: 18, categoryPercentage: 0.78, barPercentage: 0.9,
                })),
            },
            options: baseOptions({
                onClick: (_event, elements) => elements.length && this.openDay(trend[elements[0].index]),
                onHover: (event, elements) => {
                    event.native.target.style.cursor = elements.length ? "pointer" : "default";
                },
                scales: {
                    x: { grid: { display: false }, ticks: { color: CHART_COLORS.text, autoSkip: true, maxRotation: 0 } },
                    y: { beginAtZero: true, suggestedMax: Math.max(1, this.kpis?.people || 1),
                         ticks: { precision: 0, color: CHART_COLORS.muted }, grid: { color: CHART_COLORS.grid } },
                },
                plugins: {
                    tooltip: {
                        callbacks: {
                            title: (items) => {
                                const day = trend[items[0].dataIndex];
                                return `${day.weekday_full} ${formatDate(day.date)}`;
                            },
                            label: (context) => ` ${context.dataset.label}: ${context.parsed.y ?? "—"} nhân viên`,
                            footer: (items) => {
                                const day = trend[items[0].dataIndex];
                                if (day.future) {
                                    return "Chưa đến";
                                }
                                const unknown = day.groups.unknown ? `${labels.unknown}: ${day.groups.unknown} · ` : "";
                                return `${unknown}bấm để xem ngày này`;
                            },
                        },
                    },
                },
            }),
        };
    }

    lateSpec() {
        const trend = this.data?.trend || [];
        if (!trend.some((day) => day.late_minutes !== null)) {
            return null;
        }
        return {
            type: "bar",
            cacheKey: `${this.data?.date || ""}|${this.data?.today || ""}|${this.groups?.date || ""}`,
            data: {
                labels: trend.map((day) => `${day.weekday} ${day.label}`),
                datasets: [{
                    label: "Tổng phút muộn",
                    data: trend.map((day) => day.late_minutes),
                    backgroundColor: trend.map((day) => (day.late_complete ? CHART_COLORS.warn : `${CHART_COLORS.warn}80`)),
                    borderRadius: 4, maxBarThickness: 22,
                }],
            },
            options: baseOptions({
                scales: {
                    x: { grid: { display: false }, ticks: { color: CHART_COLORS.text, autoSkip: true, maxRotation: 0 } },
                    y: { beginAtZero: true, ticks: { precision: 0, color: CHART_COLORS.muted }, grid: { color: CHART_COLORS.grid } },
                },
                plugins: {
                    tooltip: {
                        callbacks: {
                            title: (items) => {
                                const day = trend[items[0].dataIndex];
                                return `${day.weekday_full} ${formatDate(day.date)}`;
                            },
                            label: (context) => {
                                const day = trend[context.dataIndex];
                                return day.late_minutes === null ? " Chưa có số liệu đi muộn"
                                    : ` ${day.late_minutes} phút · ${day.late_people} người đi muộn`;
                            },
                            footer: (items) => {
                                const day = trend[items[0].dataIndex];
                                return day.late_minutes !== null && !day.late_complete ? "Một số người chưa có số liệu đi muộn" : "";
                            },
                        },
                    },
                },
            }),
        };
    }

    // ---------------------------------------------------------------- loading
    params({ resetPage = false } = {}) {
        const state = this.state;
        const follow = Boolean(state.followCurrent && state.mode !== "range");
        return {
            mode: state.mode,
            date: follow ? "" : state.date,
            follow_current: follow,
            from: state.mode === "range" ? state.from : "",
            to: state.mode === "range" ? state.to : "",
            unit_scope: state.unitScope,
            department_id: Number(state.department) || 0,
            search: state.search,
            status: state.status,
            page: resetPage ? 1 : state.page,
            page_size: state.pageSize,
        };
    }
    scopeKey(params) {
        const { page, page_size, status, ...scope } = params;
        return JSON.stringify(scope);
    }

    classifyAuthError(error) {
        const name = String(error?.exceptionName || error?.data?.name || error?.name || "");
        const message = String(error?.data?.message || error?.message || "").trim();
        if (error?.code === 100 || /SessionExpired/i.test(name)) {
            return {
                kind: "session_expired",
                title: "Phiên đăng nhập đã hết hạn",
                message: message || "Phiên làm việc đã kết thúc hoặc hết thời hạn. Vui lòng đăng nhập lại để tiếp tục theo dõi Tổng quan chấm công.",
                reloginUrl: `/dang-nhap?redirect=${encodeURIComponent(browser.location?.pathname || "/app/cham-cong/tong-quan")}`,
            };
        }
        if (/AccessError|AccessDenied/i.test(name)) {
            return {
                kind: "access_denied",
                title: "Không còn quyền truy cập",
                message: message || "Tài khoản hiện tại không còn quyền xem Tổng quan chấm công. Vui lòng đăng nhập tài khoản phù hợp hoặc liên hệ quản trị viên.",
                reloginUrl: `/dang-nhap?redirect=${encodeURIComponent(browser.location?.pathname || "/app/cham-cong/tong-quan")}`,
            };
        }
        return null;
    }

    isConnectionFailure(error) {
        const name = String(error?.data?.name || error?.exceptionName || error?.name || "");
        return Boolean(
            error instanceof ConnectionLostError ||
            error instanceof ConnectionAbortedError ||
            /ConnectionLost|ConnectionAborted|NetworkError|Failed to fetch/i.test(name) ||
            (browser.navigator && browser.navigator.onLine === false)
        );
    }

    /** ``silent``: an automatic refresh — keep the screen as it is, then highlight only what changed. */
    async load({ silent = false, rollover = false } = {}) {
        const request = ++this.request;
        const resetPage = Boolean(rollover || this.shouldRollover());
        const params = this.params({ resetPage });
        const sentScope = this.scopeKey(params);
        this.state[silent ? "refreshing" : "loading"] = true;
        if (!silent) {
            this.state.serverError = null;
        }
        let needsPage1Reload = false;
        try {
            const orm = silent ? this.orm.silent : this.orm;
            const data = await orm.call("tp.hr.attendance.day", "tp_overview", [params]);
            if (request !== this.request) {
                return;
            }
            const before = this.state.data;
            // Reject delayed out-of-order / stale-day silent responses so yesterday can never overwrite today.
            if (silent && before?.server_time?.now_ms && data.server_time?.now_ms && data.server_time.now_ms < before.server_time.now_ms) {
                return;
            }
            if (silent && this.state.followCurrent && before?.today && data.today && data.today < before.today) {
                return;
            }
            const currentScope = this.scopeKey(this.params());
            if (silent && sentScope !== currentScope) {
                return;
            }
            if (data.server_time) {
                this.clock = {
                    tz: data.server_time.tz || "Asia/Ho_Chi_Minh",
                    today: data.server_time.today || data.today,
                    nextDay: data.server_time.next_day || "",
                    nextMidnightMs: data.server_time.next_midnight_ms ?? null,
                    offsetMs: typeof data.server_time.now_ms === "number" ? data.server_time.now_ms - Date.now() : 0,
                };
            }
            const periodChanged = Boolean(
                before && (
                    before.start !== data.start ||
                    before.end !== data.end ||
                    before.date !== data.date ||
                    before.groups?.date !== data.groups?.date
                )
            );
            const sameScope = silent && before && !periodChanged && this.loadedScope === sentScope;
            this.loadedScope = sentScope;
            this.autoRefresh.loaded({ msUntilNextDay: data.server_time?.ms_until_next_day ?? null });

            needsPage1Reload = Boolean(periodChanged && this.state.followCurrent && params.page > 1 && data.page > 1);
            const offsetMs = typeof data.source?.server_now_ts === "number" && data.source.server_now_ts
                ? data.source.server_now_ts - Date.now()
                : (typeof data.server_time?.now_ms === "number" ? data.server_time.now_ms - Date.now() : 0);
            Object.assign(this.state, {
                data,
                status: data.status,
                page: needsPage1Reload ? 1 : data.page,
                pageSize: data.page_size,
                serverError: null,
                syncWarning: null,
                authError: null,
                offline: false,
                screenUpdatedAt: data.server_time?.now_label || data.source?.updated_at || "",
                screenUpdatedDate: data.groups?.date_label || "",
                liveStatus: {
                    phase: "updated",
                    receivedClock: this.state.liveStatus?.receivedClock || data.source?.gateway?.last_event_clock || "",
                    updatedAtMs: data.source?.updated_ts || data.server_time?.now_ms || Date.now(),
                    serverOffsetMs: offsetMs,
                },
            });
            if (!this.state.followCurrent && data.mode !== "range") {
                this.state.date = data.date;
            } else if (this.state.followCurrent && data.mode !== "range") {
                this.state.date = "";
            }
            if (data.mode === "range") {
                Object.assign(this.state, { from: data.start, to: data.end });
            }
            if (periodChanged) {
                browser.clearTimeout(this.timers.highlight);
                this.state.fresh = {};
            } else if (sameScope) {
                this.highlight(before, data);
            }
            if (silent || periodChanged) {
                for (const dialog of this.groupDialogs) {
                    dialog.refresh({ periodChanged }); // An open read-only group list tracks dashboard rollover.
                }
            }
            writeStore(STORE_KEY, {
                mode: data.mode,
                from: data.mode === "range" ? data.start : "",
                to: data.mode === "range" ? data.end : "",
                unitScope: this.state.unitScope,
                department: this.state.department,
                search: this.state.search,
                status: data.status,
                pageSize: data.page_size,
            });
        } catch (error) {
            if (request !== this.request) {
                return;
            }
            const auth = this.classifyAuthError(error);
            if (auth) {
                this.state.authError = auth;
                this.state.syncWarning = null;
                this.autoRefresh.pause();
                return;
            }
            const connectionFail = this.isConnectionFailure(error);
            if (connectionFail && browser.navigator?.onLine === false) {
                this.state.offline = true;
            }
            if (silent) {
                const { failures, autoPaused } = this.autoRefresh.failed();
                const pastMidnight = this.shouldRollover();
                this.state.syncWarning = {
                    kind: connectionFail ? "offline" : "error",
                    failures,
                    autoPaused,
                    pastMidnight,
                    dateLabel: this.groups?.date_label || this.state.screenUpdatedDate || formatDate(this.data?.start),
                    updatedAt: this.state.screenUpdatedAt || "—",
                    message: connectionFail
                        ? (this.state.offline
                            ? "Mất kết nối mạng; chưa tải được dữ liệu chấm công mới."
                            : "Không kết nối được máy chủ; hệ thống sẽ tự thử lại định kỳ.")
                        : "Chưa cập nhật được dữ liệu mới từ máy chủ; dữ liệu hiện tại được giữ nguyên.",
                };
            } else {
                this.state.serverError = saveError(error, { verb: "tải tổng quan chấm công", write: false });
                this.state.attempt++;
            }
        } finally {
            if (request === this.request) {
                this.state.loading = false;
                this.state.refreshing = false;
                if (needsPage1Reload && !this.state.authError) {
                    this.refresh({ rollover: true });
                } else if (!this.state.authError) {
                    this.autoRefresh.flush(); // A notification or midnight rollover queued during this load.
                }
            }
        }
    }

    highlight(before, after) {
        const fresh = {};
        const seen = new Set((before.recent || []).map((row) => row.key));
        for (const row of after.recent || []) {
            if (!seen.has(row.key)) {
                fresh[row.key] = true;
            }
        }
        if (before.groups?.date === after.groups?.date) {
            for (const key of OVERVIEW_GROUP_ORDER) {
                if (before.groups.counts[key] !== after.groups.counts[key]) {
                    fresh[`group:${key}`] = true;
                }
            }
        }
        if (!Object.keys(fresh).length) {
            return;
        }
        this.state.fresh = fresh;
        browser.clearTimeout(this.timers.highlight);
        this.timers.highlight = browser.setTimeout(() => {
            this.state.fresh = {};
        }, HIGHLIGHT_MS);
    }

    onLiveBusEvent(payload) {
        this.state.liveStatus = {
            ...this.state.liveStatus,
            phase: "processing",
            receivedClock: payload?.received_clock || this.state.liveStatus?.receivedClock || "",
        };
    }

    /** Automatic refresh (bus / poll / wake / rollover): never while loading, exporting, or logged out. */
    refresh({ rollover = false } = {}) {
        if (this.state.authError || this.state.loading || this.state.refreshing || this.state.exporting) {
            return false;
        }
        this.load({ silent: true, rollover });
    }

    onOffline() {
        this.state.offline = true;
        if (!this.data || this.state.authError) {
            return;
        }
        this.state.syncWarning = {
            kind: "offline",
            failures: this.state.syncWarning?.failures || 0,
            autoPaused: false,
            pastMidnight: this.shouldRollover(),
            dateLabel: this.groups?.date_label || this.state.screenUpdatedDate || formatDate(this.data?.start),
            updatedAt: this.state.screenUpdatedAt || "—",
            message: "Mất kết nối mạng; chưa thể tải dữ liệu chấm công mới.",
        };
    }

    onOnline() {
        this.state.offline = false;
        if (this.state.syncWarning && !this.state.authError) {
            this.state.syncWarning = {
                ...this.state.syncWarning,
                kind: "reconnecting",
                autoPaused: false,
                message: "Đã có mạng trở lại; đang đồng bộ dữ liệu mới nhất…",
            };
        }
    }

    retryNow() {
        this.state.offline = Boolean(browser.navigator && browser.navigator.onLine === false);
        this.state.authError = null;
        this.state.serverError = null;
        this.autoRefresh.resume({ triggerNow: false });
        return this.load({ silent: Boolean(this.data), rollover: this.shouldRollover() });
    }

    onRelogin() {
        const target = this.state.authError?.reloginUrl || "/dang-nhap";
        if (browser.location?.assign) {
            browser.location.assign(target);
        } else if (browser.location) {
            browser.location.href = target;
        }
    }

    /** A bus notification matters when it touches a shown day (period or trend), changes health, or crosses midnight. */
    isRelevant(payload) {
        const data = this.data;
        if (!data) {
            return false;
        }
        if (this.isFollowingCurrent && this.shouldRollover()) {
            return true;
        }
        const trend = data.trend || [];
        const low = trend.length && trend[0].date < data.start ? trend[0].date : data.start;
        const high = trend.length && trend[trend.length - 1].date > data.end ? trend[trend.length - 1].date : data.end;
        const dates = payload.dates || [];
        return !dates.length || dates.some((day) => day >= low && day <= high)
            || Boolean(payload.health && payload.health !== data.source?.health);
    }

    // ---------------------------------------------------------------- filters
    reset(changes) {
        Object.assign(this.state, { page: 1 }, changes);
        return this.load();
    }
    setMode(mode) {
        if (mode === this.state.mode) {
            return;
        }
        if (mode === "range") {
            const data = this.data;
            return this.reset({ mode, followCurrent: false, date: "", from: data?.start || "", to: data?.end || "" });
        }
        if (this.state.mode === "range") {
            const pinned = this.data?.start || this.state.from || "";
            return this.reset({ mode, followCurrent: !pinned, date: pinned, from: "", to: "" });
        }
        return this.reset({
            mode,
            date: this.state.followCurrent ? "" : (this.state.date || this.data?.date || ""),
        });
    }
    step(delta) {
        if (this.data) {
            return this.reset({ followCurrent: false, ...stepPeriod(this.state.mode, this.data, delta) });
        }
    }
    goToday() {
        return this.reset({
            mode: this.state.mode === "range" ? "day" : this.state.mode,
            followCurrent: true,
            date: "",
            from: "",
            to: "",
        });
    }
    onDate(ev) {
        if (ev.target.value) {
            return this.reset({ followCurrent: false, date: ev.target.value });
        }
    }
    onMonth(ev) {
        if (ev.target.value) {
            return this.reset({ followCurrent: false, date: `${ev.target.value}-01` });
        }
    }
    onRange(side, ev) {
        const value = ev.target.value;
        if (!value) {
            return;
        }
        const next = { followCurrent: false, from: this.state.from, to: this.state.to, [side]: value };
        if (next.from && next.to && next.to < next.from) {
            next[side === "from" ? "to" : "from"] = value;
        }
        return this.reset(next);
    }
    onUnitScope(ev) {
        const nextUnit = ev.target.value;
        const changes = { unitScope: nextUnit };
        if (this.state.department) {
            const all = this.data?.departments || [];
            const valid = !nextUnit
                ? true
                : nextUnit === "mother"
                ? all.some((d) => String(d.id) === String(this.state.department) && !d.subsidiary_id)
                : all.some((d) => String(d.id) === String(this.state.department) && String(d.subsidiary_id || "") === nextUnit);
            if (!valid) {
                changes.department = "";
            }
        }
        return this.reset(changes);
    }
    onDepartment(ev) {
        return this.reset({ department: ev.target.value });
    }
    onSearch(ev) {
        const value = ev.target.value;
        browser.clearTimeout(this.timers.search);
        this.timers.search = browser.setTimeout(() => this.reset({ search: value.trim() }), 300);
    }
    onStatus(ev) {
        return this.setStatus(ev.target.value);
    }
    setStatus(status) {
        return this.reset({ status });
    }
    clearFilters() {
        browser.clearTimeout(this.timers.search);
        return this.reset({
            mode: "day", followCurrent: true, date: "", from: "", to: "", unitScope: "", department: "", search: "", status: "attention",
        });
    }
    openDay(day) {
        if (day && !day.future) {
            return this.reset({ mode: "day", followCurrent: false, date: day.date });
        }
    }
    setPage(page) {
        this.state.page = page;
        return this.load();
    }
    setSize(size) {
        return this.reset({ pageSize: size });
    }

    // ---------------------------------------------------------------- actions
    /** Scope of the group dialog: exactly what the dashboard shows (period, department, search, classification day). */
    groupScope() {
        const data = this.data;
        return {
            mode: data.mode, date: data.date, from: data.start, to: data.end,
            unit_scope: this.state.unitScope,
            department_id: Number(this.state.department) || 0, search: this.state.search, class_date: data.groups.date,
        };
    }
    /** One group list at a time: opening another card replaces the open dialog (never a hidden combination). */
    openGroup(group) {
        if (!this.data?.groups) {
            return;
        }
        this.closeGroup?.();
        const groups = this.data.groups;
        const close = this.dialog.add(GroupDialog, {
            group, labels: groups.labels, counts: groups.counts, count: groups.counts[group], date: groups.date,
            scope: () => this.groupScope(),
            onChanged: () => this.load({ silent: true }),
            register: (dialog) => {
                this.groupDialogs.add(dialog);
                return () => this.groupDialogs.delete(dialog);
            },
        }, { onClose: () => {
            if (this.closeGroup === close) {
                this.closeGroup = null;
            }
        } });
        this.closeGroup = close;
    }
    openPerson(row) {
        this.dialog.add(PersonDialog, {
            params: { employee_id: row.employee_id, mode: "week", date: row.date },
            onChanged: () => this.load({ silent: true }),
        });
    }
    openRecentEdit(row) {
        if (!this.data?.can_admin_edit || !row?.employee_id || !this.data?.recent_info?.date) {
            return;
        }
        const refresh = () => this.load({ silent: true });
        this.dialog.add(AdminEditDayDialog, {
            employee: { id: row.employee_id, name: row.name, code: row.code },
            workDate: this.data.recent_info.date,
            onSaved: refresh,
            onDeleted: refresh,
        });
    }
    editRow(row, ev) {
        ev?.stopPropagation();
        if (!this.data?.can_admin_edit || !row?.employee_id || !row?.date) {
            return;
        }
        const refresh = () => this.load({ silent: true });
        this.dialog.add(AdminEditDayDialog, {
            employee: { id: row.employee_id, name: row.name, code: row.code },
            workDate: row.date,
            currentIn: row.in || "",
            currentOut: row.out || "",
            onSaved: refresh,
            onDeleted: refresh,
        });
    }
    deleteRow(row, ev) {
        ev?.stopPropagation();
        if (!this.data?.can_admin_edit || !row?.employee_id || !row?.date || !row.can_delete) {
            return;
        }
        this.dialog.add(AdminDeleteDayDialog, {
            employee: { id: row.employee_id, name: row.name, code: row.code },
            workDate: row.date,
            onDeleted: () => this.load({ silent: true }),
        });
    }
    openBoard() {
        return this.action.doAction("tp_hr_attendance.action_board");
    }
    get hasAiAssistant() {
        return Boolean(this.env.services?.tp_ai_assistant);
    }
    openAiAssistant() {
        this.env.services?.tp_ai_assistant?.toggleDrawer({
            surface: "attendance",
            pageContext: {
                view: "dashboard",
                mode: this.state.mode,
                follow_current: this.isFollowingCurrent,
                date: this.data?.date || this.state.date,
                from: this.data?.start || this.state.from,
                to: this.data?.end || this.state.to,
            },
        });
    }
    async exportExcel() {
        if (this.state.exporting || !this.data) {
            return;
        }
        const data = this.data;
        const exportParams = {
            mode: data.mode,
            date: data.date,
            from: data.start,
            to: data.end,
            unit_scope: this.state.unitScope,
            department_id: Number(this.state.department) || 0,
            search: this.state.search,
        };
        Object.assign(this.state, { exporting: true, serverError: null });
        try {
            const file = await this.orm.call("tp.hr.attendance.day", "tp_export_sheet", [exportParams]);
            downloadBase64(file);
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "xuất Excel", note: "Dữ liệu trên màn hình không thay đổi." });
            this.state.attempt++;
        } finally {
            this.state.exporting = false;
            this.autoRefresh.flush();
        }
    }
}

registry.category("actions").add("tp_hr_attendance.dashboard", AttendanceDashboard);
