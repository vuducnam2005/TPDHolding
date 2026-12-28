/** @odoo-module */
import { Component, onMounted, onWillDestroy, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { download } from "@web/core/network/download";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { ScheduleAttendanceCell, ScheduleDocBadges } from "./schedule_attachments";
import { ScheduleBars, ScheduleColumns, ScheduleDonut, ScheduleRooms } from "./schedule_charts";
import {
    num,
    ScheduleBadges,
    ScheduleCount,
    ScheduleFilters,
    SchedulePager,
    SchedulePeople,
    SchedulePeriod,
    ScheduleRow,
    STATUS_OPTIONS,
    useScheduleData,
} from "./schedule_shared";

const LIST_STEP = 6;
const RANK = { ongoing: 0, upcoming: 1, completed: 2 };

/** Shared by the views: `params` is owned by the shell, so filters survive a view switch. */
export class ScheduleView extends Component {
    props = useProps();

    get params() {
        return this.props.params;
    }

    change(values) {
        Object.assign(this.params, values);
        this.source.load({ silent: Boolean(this.source.state.data) });
    }
}

// ---------------------------------------------------------------------------
// Tổng quan · Biểu đồ điều hành
// ---------------------------------------------------------------------------
export class ScheduleDashboard extends ScheduleView {
    static template = "tp_personal_tools.ScheduleDashboard";
    static components = {
        InlineErrors, ScheduleBars, ScheduleColumns, ScheduleCount, ScheduleDonut, ScheduleFilters, SchedulePeriod, ScheduleRooms, ScheduleRow,
    };

    setup() {
        this.FILTERS = ["scope", "department_id", "room_id"];
        this.state = proxy({ shown: { internal: LIST_STEP, external: LIST_STEP } });
        this._timer = null;
        this.source = useScheduleData({
            api: this.props.api,
            method: "tp_schedule_dashboard",
            params: () => {
                const { period, date, department_id, room_id, mine, q, lobby } = this.params;
                return { period, date, department_id, room_id, mine, q, lobby };
            },
            onData: (data) => {
                // The next start or end changes a status on this screen: refresh right then.
                browser.clearTimeout(this._timer);
                if (data.refresh_in) {
                    this._timer = browser.setTimeout(
                        () => this.source.load({ silent: true }), Math.min(data.refresh_in, 3600) * 1000,
                    );
                }
            },
        });
        onWillDestroy(() => browser.clearTimeout(this._timer));
    }

    /** Nothing is drawn on a lobby screen until the masked answer is here. */
    data() {
        const data = this.source.state.data;
        return data && this.props.lobby && !data.public ? null : data;
    }

    /** Scope, status and category only sift the records already on the screen. */
    pick(values) {
        Object.assign(this.params, values);
        this.state.shown.internal = LIST_STEP;
        this.state.shown.external = LIST_STEP;
    }

    setScope(scope) {
        this.pick({ scope, category: "" });
    }

    toggleStatus(status) {
        this.pick({ status: this.params.status === status ? "" : status });
    }

    toggleCategory(category) {
        this.pick({ category: this.params.category === category ? "" : category });
    }

    scoped() {
        const { scope } = this.params;
        return (this.data()?.items || []).filter((i) => !scope || i.scope === scope);
    }

    statusRows() {
        const counts = { ongoing: 0, upcoming: 0, completed: 0 };
        for (const item of this.scoped()) {
            counts[item.status]++;
        }
        return STATUS_OPTIONS.slice(1).map(([key, label]) => ({ key, label, count: counts[key] }));
    }

    /** Only the kinds that occur, in the fixed order of the server, so a colour keeps its meaning. */
    categoryRows() {
        const { scope } = this.params;
        return (this.data()?.categories || [])
            .filter((c) => c.count && (!scope || c.scope === scope))
            .map((c) => ({ ...c, fixed: c.key.startsWith("private_") }));
    }

    list(scope) {
        const { status, category } = this.params;
        return this.scoped()
            .filter((i) => i.scope === scope && (!status || i.status === status) && (!category || i.category === category))
            .sort((a, b) => RANK[a.status] - RANK[b.status] || (a.status === "completed" ? b.start.localeCompare(a.start) : a.start.localeCompare(b.start)));
    }

    more(scope) {
        this.state.shown[scope] += 12;
    }

    kpis() {
        const { data } = this.source.state;
        const k = data.kpi;
        const { scope, status } = this.params;
        const previous = { day: "hôm trước", week: "tuần trước", month: "tháng trước" }[data.period.kind];
        return [
            {
                key: "total", tone: "navy", icon: "event_available", label: "Tổng số lịch", value: k.total,
                note: k.delta ? `${k.delta > 0 ? "+" : "−"}${Math.abs(k.delta)} so với ${previous}` : `Bằng ${previous}`,
                on: !scope && !status, click: () => this.pick({ scope: "", status: "", category: "" }),
            },
            {
                key: "internal", tone: "internal", icon: "business", label: "Trong công ty", value: k.internal,
                note: `Phòng họp dùng ${num(k.room_usage)}%`,
                on: scope === "internal", click: () => this.setScope(scope === "internal" ? "" : "internal"),
            },
            {
                key: "external", tone: "external", icon: "directions_car", label: "Ngoài công ty", value: k.external,
                note: `${k.external_turns} lượt người đi`,
                on: scope === "external", click: () => this.setScope(scope === "external" ? "" : "external"),
            },
            {
                key: "ongoing", tone: "ongoing", icon: "play_circle", label: "Đang diễn ra", value: k.ongoing, live: k.ongoing > 0,
                note: `${k.ongoing_internal} họp · ${k.ongoing_external} công tác`,
                on: status === "ongoing", click: () => this.toggleStatus("ongoing"),
            },
            {
                key: "upcoming", tone: "upcoming", icon: "schedule", label: "Chưa họp", value: k.upcoming,
                note: k.nearest_minutes === null ? "Không còn lịch sắp tới" : `Gần nhất: ${this.waiting(k.nearest_minutes)}`,
                on: status === "upcoming", click: () => this.toggleStatus("upcoming"),
            },
            {
                key: "completed", tone: "completed", icon: "task_alt", label: "Đã hoàn thành", value: k.completed,
                note: `${k.completed_pct}% tổng số lịch`,
                on: status === "completed", click: () => this.toggleStatus("completed"),
            },
        ];
    }

    waiting(minutes) {
        if (minutes < 60) {
            return minutes < 1 ? "sắp bắt đầu" : `${minutes} phút nữa`;
        }
        if (minutes < 1440) {
            return `${Math.floor(minutes / 60)} giờ ${minutes % 60} phút nữa`;
        }
        return `${Math.floor(minutes / 1440)} ngày nữa`;
    }

    chartTitle() {
        return { day: "Lịch theo giờ trong ngày", week: "Lịch theo ngày trong tuần", month: "Lịch theo ngày trong tháng" }[
            this.source.state.data.period.kind
        ];
    }

    openBucket(bucket) {
        if (this.params.period !== "day") {
            this.change({ period: "day", date: bucket.date });
        }
    }

    pickRoom(room) {
        if (room.busy) {
            this.props.api.openDetail(room.event_id);
        } else {
            this.bookRoom(room);
        }
    }

    bookRoom(room) {
        this.props.api.openForm({ scope: "internal", roomId: room.id, date: this.source.state.data.period.is_current ? "" : this.params.date });
    }
}

// ---------------------------------------------------------------------------
// Tổng quan · Lịch công tác tuần
// ---------------------------------------------------------------------------
export class ScheduleOfficial extends ScheduleView {
    static template = "tp_personal_tools.ScheduleOfficial";
    static components = {
        InlineErrors,
        ScheduleAttendanceCell,
        ScheduleBadges,
        ScheduleDocBadges,
        ScheduleFilters,
        SchedulePeriod,
    };

    setup() {
        this.FILTERS = ["scope", "category", "status", "department_id", "room_id", "host_id"];
        this.state = proxy({ exporting: false, exportError: null, attempt: 0 });
        this.source = useScheduleData({
            api: this.props.api, method: "tp_schedule_official", params: () => ({ ...this.params }),
        });
        // Printing (button or Ctrl+P) shows only the schedule sheet, on A4 landscape.
        const root = document.documentElement;
        const before = () => root.classList.add("tp-sg-printing");
        const after = () => root.classList.remove("tp-sg-printing");
        onMounted(() => {
            window.addEventListener("beforeprint", before);
            window.addEventListener("afterprint", after);
        });
        onWillDestroy(() => {
            window.removeEventListener("beforeprint", before);
            window.removeEventListener("afterprint", after);
            after();
        });
    }

    /** One table row per schedule, with the day and Sáng/Chiều cells spanning theirs. */
    rows() {
        const out = [];
        for (const day of this.source.state.data?.days || []) {
            const daySpan = day.sessions.reduce((sum, s) => sum + Math.max(1, s.rows.length), 0);
            day.sessions.forEach((session, s) => {
                const items = session.rows.length ? session.rows : [null];
                items.forEach((item, i) => {
                    out.push({
                        key: `${day.date}-${session.key}-${item ? item.id : 0}`,
                        day, session, item,
                        daySpan: s === 0 && i === 0 ? daySpan : 0,
                        sessionSpan: i === 0 ? items.length : 0,
                    });
                });
            });
        }
        return out;
    }

    print() {
        window.print();
    }

    async exportXlsx() {
        if (this.state.exporting) {
            return;
        }
        this.state.exporting = true;
        this.state.exportError = null;
        this.state.attempt++;
        try {
            const data = {};
            for (const [key, value] of Object.entries(this.params)) {
                if (value) {
                    data[key] = value === true ? "1" : String(value);
                }
            }
            await download({ url: "/tp_personal_tools/schedule/export", data });
        } catch (err) {
            this.state.exportError = saveError(err, { verb: "xuất Excel", write: false });
        } finally {
            this.state.exporting = false;
        }
    }
}

// ---------------------------------------------------------------------------
// Đặt lịch họp · Công tác, họp bên ngoài
// ---------------------------------------------------------------------------
export class ScheduleExternal extends ScheduleView {
    static template = "tp_personal_tools.ScheduleExternal";
    static components = { InlineErrors, ScheduleBadges, ScheduleDocBadges, ScheduleFilters, SchedulePager, SchedulePeople };

    setup() {
        this.STATUSES = STATUS_OPTIONS;
        this.FILTERS = ["category", "department_id", "host_id"];
        this.source = useScheduleData({
            api: this.props.api, method: "tp_schedule_external", params: () => ({ ...this.params }),
        });
    }

    /** Any new filter restarts at page 1; only the pager itself moves the page. */
    filter(values) {
        this.change({ page: 1, ...values });
    }

    onDate(key, ev) {
        this.filter({ [key]: ev.target.value });
    }

    count(status) {
        return this.source.state.data?.counts[status || "all"] || 0;
    }
}
