/** @odoo-module */
import { Component, onMounted, onWillDestroy, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import {
    addDaysIso,
    durationLabel,
    fmtDate,
    ScheduleBadges,
    ScheduleCount,
    ScheduleFilters,
    SchedulePager,
    SchedulePeople,
    useScheduleData,
    weekdayOf,
} from "./schedule_shared";
import { ScheduleView } from "./schedule_views";

// MEETING-SCHEDULE-GOV-001 — "Lịch họp của tôi": the meeting to go to next with a live clock, my
// week at a glance, then every schedule I created, host or join as a timeline.

const DAY = 86400;
const RING = 2 * Math.PI * 52;
const BUCKETS = {
    ongoing: "Đang diễn ra",
    upcoming: "Sắp tới",
    completed: "Đã hoàn thành",
    cancelled: "Đã hủy",
};
const pad = (n) => String(n).padStart(2, "0");

/** Seconds since 1970 on the server's clock (`offset` = server − device), re-read every `step` ms. */
function useClock(offset, step) {
    const read = () => Math.floor(Date.now() / 1000) + offset();
    const state = proxy({ now: read() });
    let timer = null;
    onMounted(() => {
        timer = browser.setInterval(() => {
            state.now = read();
        }, step);
    });
    onWillDestroy(() => browser.clearInterval(timer));
    return state;
}

/** Big card on top: countdown to the next schedule, or the time left of the running one. */
export class ScheduleFocus extends Component {
    static template = "tp_personal_tools.ScheduleFocus";
    static components = { SchedulePeople };
    props = useProps();

    setup() {
        this.RING = RING;
        this.clock = useClock(() => this.props.offset, 1000);
    }

    live() {
        return this.clock.now >= this.props.item.start_ts;
    }

    left() {
        const { start_ts, stop_ts } = this.props.item;
        return Math.max(0, (this.live() ? stop_ts : start_ts) - this.clock.now);
    }

    countdown() {
        const left = this.left();
        if (left >= DAY) {
            return `${Math.floor(left / DAY)} ngày ${Math.floor((left % DAY) / 3600)} giờ`;
        }
        return `${pad(Math.floor(left / 3600))}:${pad(Math.floor((left % 3600) / 60))}:${pad(left % 60)}`;
    }

    /** Running: share already spent. Coming: fills up over the last 24 hours. */
    share() {
        const { start_ts, stop_ts } = this.props.item;
        const part = this.live() ? (this.clock.now - start_ts) / Math.max(1, stop_ts - start_ts) : 1 - this.left() / DAY;
        return Math.min(1, Math.max(0, part));
    }

    dash() {
        return `${(RING * this.share()).toFixed(1)} ${RING.toFixed(1)}`;
    }
}

/** Thin bar inside a running schedule of the timeline. */
export class ScheduleProgress extends Component {
    static template = "tp_personal_tools.ScheduleProgress";
    props = useProps();

    setup() {
        this.clock = useClock(() => this.props.offset, 15000);
    }

    pct() {
        const { start_ts, stop_ts } = this.props.item;
        return Math.round(Math.min(100, Math.max(0, (100 * (this.clock.now - start_ts)) / Math.max(1, stop_ts - start_ts))));
    }
}

export class ScheduleMine extends ScheduleView {
    static template = "tp_personal_tools.ScheduleMine";
    static components = {
        InlineErrors, ScheduleBadges, ScheduleCount, ScheduleFilters, ScheduleFocus, SchedulePager, SchedulePeople, ScheduleProgress,
    };

    setup() {
        this.TABS = [["all", "Tất cả"], ...Object.entries(BUCKETS)];
        this.FILTERS = ["role", "scope"];
        this.fmtDate = fmtDate;
        this.offset = 0;
        this._timer = null;
        this._fresh = false;
        // `round` restarts the entrance animation after a choice, never after a silent refresh.
        this.state = proxy({ round: 0, slide: "" });
        this.source = useScheduleData({
            api: this.props.api, method: "tp_schedule_mine", params: () => ({ ...this.params }),
            onData: (data) => {
                this.offset = data.now_ts - Math.floor(Date.now() / 1000);
                if (this._fresh) {
                    this._fresh = false;
                    this.state.round++;
                }
                this.wake(data);
            },
        });
        onWillDestroy(() => browser.clearTimeout(this._timer));
    }

    /** The next start or end changes the top card and the groups: read again right then. */
    wake(data) {
        browser.clearTimeout(this._timer);
        const item = data.focus;
        if (item) {
            const wait = (item.start_ts > data.now_ts ? item.start_ts : item.stop_ts) - data.now_ts + 1;
            if (wait < 3600) {
                this._timer = browser.setTimeout(() => this.source.load({ silent: true }), wait * 1000);
            }
        }
    }

    getOffset() {
        return this.offset;
    }

    filter(values) {
        this._fresh = true;
        this.change({ page: 1, ...values });
    }

    // ------------------------------------------------------------------ week strip
    goWeek(date, slide) {
        this.state.slide = slide;
        this.filter({ week: date, day: "" });
    }

    pickDay(date) {
        this.filter({ day: this.params.day === date ? "" : date, status: "all" });
    }

    shortDay(day) {
        return { "Thứ hai": "T2", "Thứ ba": "T3", "Thứ tư": "T4", "Thứ năm": "T5", "Thứ sáu": "T6", "Thứ bảy": "T7" }[day.weekday] || "CN";
    }

    dayLabel(day) {
        const n = day.internal + day.external;
        return `${day.weekday} ${day.label}: ${n ? `${day.internal} trong công ty, ${day.external} ngoài công ty` : "không có lịch"}`;
    }

    dots(day) {
        return [...Array(day.internal).fill("internal"), ...Array(day.external).fill("external")].slice(0, 4).map((scope, i) => ({ scope, key: i }));
    }

    tiles() {
        const { week } = this.source.state.data;
        const span = week.is_current ? "trong tuần này" : "trong tuần đang xem";
        return [
            { key: "today", label: "Hôm nay", value: week.today, icon: "schedule", note: "lịch của bạn" },
            { key: "week", label: "Trong tuần", value: week.total, icon: "event_available", note: week.label },
            { key: "hosting", label: "Tôi chủ trì", value: week.hosting, icon: "person", note: span },
            { key: "external", label: "Ngoài công ty", value: week.external, icon: "directions_car", note: span },
        ];
    }

    // ------------------------------------------------------------------ timeline
    /** Buckets (đang diễn ra, sắp tới…) of days of schedules, in the order the server sent them. */
    groups() {
        const { items, today } = this.source.state.data;
        const out = [];
        items.forEach((item, index) => {
            let bucket = out[out.length - 1];
            if (bucket?.key !== item.status) {
                bucket = { key: item.status, label: BUCKETS[item.status], days: [] };
                out.push(bucket);
            }
            const date = item.status === "ongoing" ? today : item.start.slice(0, 10);
            let day = bucket.days[bucket.days.length - 1];
            if (day?.date !== date) {
                day = { date, label: this.dayTitle(date, today), rows: [] };
                bucket.days.push(day);
            }
            day.rows.push({ item, index });
        });
        return out;
    }

    dayTitle(date, today) {
        const near = { [today]: "Hôm nay", [addDaysIso(today, 1)]: "Ngày mai", [addDaysIso(today, -1)]: "Hôm qua" }[date];
        return `${near || weekdayOf(date)}, ${fmtDate(date)}`;
    }

    duration(item) {
        return item.allday ? "Cả ngày" : durationLabel(Math.round((item.stop_ts - item.start_ts) / 60));
    }

    emptyText() {
        if (this.params.day) {
            return `Bạn không có lịch vào ngày ${fmtDate(this.params.day)}`;
        }
        return {
            all: "Bạn chưa có lịch họp hoặc công tác phù hợp",
            ongoing: "Bạn không có lịch nào đang diễn ra",
            upcoming: "Bạn chưa có lịch sắp tới",
            completed: "Chưa có lịch đã hoàn thành",
            cancelled: "Chưa có lịch đã hủy",
        }[this.params.status];
    }
}
