/** @odoo-module */
import { Component, onMounted, onWillDestroy, onWillStart, onWillUpdateProps, proxy, useProps, useScope } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { ConnectionLostError } from "@web/core/network/rpc";
import { useService } from "@web/core/utils/hooks";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";
import { saveError } from "@tp_web_home/validation/validation";
import { withRpcTimeout } from "../shared/rpc_timeout";
import { ScheduleDocBadges } from "./schedule_attachments";

// MEETING-SCHEDULE-GOV-001 — helpers and small parts shared by the pages of
// "Đặt lịch họp và công tác". The server decides every number, status and mask.

export const SCOPE_OPTIONS = [
    ["", "Tất cả"],
    ["internal", "Trong công ty"],
    ["external", "Ngoài công ty"],
];
export const STATUS_OPTIONS = [
    ["", "Tất cả"],
    ["ongoing", "Đang diễn ra"],
    ["upcoming", "Chưa họp"],
    ["completed", "Đã hoàn thành"],
];
export const STATUS_ICON = {
    ongoing: "play_circle",
    upcoming: "schedule",
    completed: "check_circle",
    cancelled: "event_busy",
};
export const PAGE_SIZES = [10, 20, 50];
const WEEKDAYS = ["Thứ hai", "Thứ ba", "Thứ tư", "Thứ năm", "Thứ sáu", "Thứ bảy", "Chủ nhật"];

const pad = (n) => String(n).padStart(2, "0");

export function minutesOf(hhmmText) {
    const m = /^(\d{1,2}):(\d{2})/.exec(hhmmText || "");
    return m ? Number(m[1]) * 60 + Number(m[2]) : NaN;
}

export function hhmm(minutes) {
    const m = ((minutes % 1440) + 1440) % 1440;
    return `${pad(Math.floor(m / 60))}:${pad(m % 60)}`;
}

/** A place typed as a bare number ("4") says nothing on its own. */
export function placeLabel(place) {
    return /^\d+$/.test(place || "") ? `Vị trí ${place}` : place || "";
}

export function addDaysIso(iso, days) {
    const [y, mo, d] = iso.split("-").map(Number);
    const dt = new Date(Date.UTC(y, mo - 1, d + days));
    return `${dt.getUTCFullYear()}-${pad(dt.getUTCMonth() + 1)}-${pad(dt.getUTCDate())}`;
}

export function fmtDate(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
    return m ? `${m[3]}/${m[2]}/${m[1]}` : "";
}

export function weekdayOf(iso) {
    const [y, mo, d] = iso.split("-").map(Number);
    return WEEKDAYS[(new Date(Date.UTC(y, mo - 1, d)).getUTCDay() + 6) % 7];
}

export function durationLabel(minutes) {
    const days = Math.floor(minutes / 1440);
    const h = Math.floor((minutes % 1440) / 60);
    const m = minutes % 60;
    return [days && `${days} ngày`, h && `${h} giờ`, m && `${m} phút`].filter(Boolean).join(" ") || "0 phút";
}

/** End of a meeting as shown before booking: "Kết thúc lúc 10:30" (+ date when past midnight). */
export function endInfo(dateIso, startHHmm, duration) {
    const start = minutesOf(startHHmm);
    if (!dateIso || Number.isNaN(start) || !(duration > 0)) {
        return null;
    }
    const total = start + duration;
    const dayShift = Math.floor(total / 1440);
    const endDate = dayShift ? addDaysIso(dateIso, dayShift) : dateIso;
    const endTime = hhmm(total);
    return {
        endDate,
        endTime,
        crosses: dayShift > 0,
        label: dayShift ? `Kết thúc lúc ${endTime} ngày ${fmtDate(endDate)}` : `Kết thúc lúc ${endTime}`,
    };
}

/** 1234.5 -> "1.234,5" */
export function num(value) {
    return Number(value || 0).toLocaleString("vi-VN", { maximumFractionDigits: 1 });
}

export function isConnectionError(err) {
    const name = err?.data?.name || err?.exceptionName || err?.name || "";
    return err instanceof ConnectionLostError || /ConnectionLost|NetworkError/.test(name);
}

/**
 * One read-only data source of a tab: skeleton on the first load, silent refresh afterwards, and an
 * older answer arriving late never overwrites a newer screen. `api.register` lets the shell refresh
 * whichever tab is open after a bus message, a save, a reconnection or the periodic poll.
 */
export function useScheduleData({ api, method, model = "calendar.event", params, onData }) {
    const scope = useScope();
    const orm = withRpcTimeout(useService("orm"));
    const state = proxy({ data: null, loading: true, refreshing: false, error: null });
    let seq = 0;
    async function load({ silent = false } = {}) {
        if (scope.isDestroyed()) { return; }
        const mine = ++seq;
        state.refreshing = true;
        if (!silent) {
            state.loading = true;
        }
        try {
            const data = await orm.silent.call(model, method, [params()]);
            if (scope.isDestroyed() || mine !== seq) { return; }
            state.data = data;
            state.error = null;
            api.synced();
            onData?.(data);
        } catch (err) {
            if (scope.isDestroyed() || mine !== seq) { return; }
            if (isConnectionError(err)) {
                api.lost();
            }
            if (!silent || !state.data) {
                state.error = saveError(err, { verb: "tải dữ liệu lịch", write: false });
            }
        } finally {
            if (!scope.isDestroyed() && mine === seq) {
                state.loading = false;
                state.refreshing = false;
            }
        }
    }
    const unregister = api.register(load);
    onWillStart(() => {
        load(); // not awaited: the tab shows its skeleton at once
    });
    onWillDestroy(() => {
        unregister();
        seq++;
    });
    return { state, load };
}

/** Text field with a suggestion list: hosts (must pick) and partner organisations (free text). */
export class ScheduleLookup extends Component {
    static template = "tp_personal_tools.ScheduleLookup";
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.state = proxy({ query: null, items: [], open: false, loading: false, active: -1 });
        this._seq = 0;
        this._timer = null;
        onWillDestroy(() => {
            this._seq++;
            browser.clearTimeout(this._timer);
        });
    }

    text() {
        return this.state.query === null ? this.props.value || "" : this.state.query;
    }

    onFocus() {
        if (this.props.mustPick) {
            this.state.query = "";
            this.search(0);
        }
    }

    onInput(ev) {
        this.state.query = ev.target.value;
        if (!this.props.mustPick) {
            this.props.onText?.(ev.target.value);
        }
        this.search(250);
    }

    search(delay) {
        browser.clearTimeout(this._timer);
        this._timer = browser.setTimeout(async () => {
            const seq = ++this._seq;
            this.state.loading = true;
            const items = await this.props.search(this.state.query || "").catch(() => []);
            if (this.tpScope.isDestroyed() || seq !== this._seq) { return; }
            this.state.items = items;
            this.state.active = -1;
            this.state.loading = false;
            this.state.open = this.state.query !== null && (items.length > 0 || Boolean(this.props.mustPick));
        }, delay);
    }

    pick(item) {
        this.close();
        this.props.onPick(item);
    }

    close() {
        this._seq++;
        browser.clearTimeout(this._timer);
        this.state.open = false;
        this.state.loading = false;
        this.state.query = null;
    }

    onKeydown(ev) {
        const { items, active, open } = this.state;
        if (!open) {
            return;
        }
        if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
            ev.preventDefault();
            const step = ev.key === "ArrowDown" ? 1 : -1;
            this.state.active = items.length ? (active + step + items.length) % items.length : -1;
        } else if (ev.key === "Enter" && items[active]) {
            ev.preventDefault();
            this.pick(items[active]);
        } else if (ev.key === "Escape") {
            ev.stopPropagation();
            this.close();
        }
    }
}

/** Period switch: Ngày / Tuần / Tháng, previous / current / next and a date picker. */
export class SchedulePeriod extends Component {
    static template = "tp_personal_tools.SchedulePeriod";
    props = useProps();

    setup() {
        this.KINDS = [["day", "Ngày"], ["week", "Tuần"], ["month", "Tháng"]];
    }

    currentLabel() {
        return { day: "Hôm nay", week: "Tuần này", month: "Tháng này" }[this.props.params.period];
    }

    /** An empty date means "today", so a screen left open overnight follows the calendar. */
    go(date) {
        const info = this.props.info;
        this.props.onChange({ date: info && date === info.today ? "" : date || "" });
    }
}

const FILTERS = {
    role: { label: "Vai trò của tôi", all: "Tất cả vai trò" },
    scope: { label: "Phạm vi", all: "Tất cả phạm vi" },
    category: { label: "Loại hình", all: "Tất cả loại hình" },
    status: { label: "Trạng thái", all: "Tất cả trạng thái" },
    department_id: { label: "Phòng ban", all: "Tất cả phòng ban" },
    room_id: { label: "Phòng họp", all: "Tất cả phòng họp" },
    host_id: { label: "Chủ trì", all: "Tất cả người chủ trì" },
    room_state: { label: "Tình trạng", all: "Tất cả tình trạng" },
    location: { label: "Vị trí", all: "Tất cả vị trí" },
};

/** Filter bar of one tab (DEC-044): `fields` picks the selects, `params` keeps the values. */
export class ScheduleFilters extends Component {
    static template = "tp_personal_tools.ScheduleFilters";
    static components = { MobileFilterToggle };
    props = useProps();

    setup() {
        this._timer = null;
        onWillDestroy(() => browser.clearTimeout(this._timer));
    }

    selects() {
        const { fields, params, options, hosts } = this.props;
        const values = {
            role: [["host", "Tôi chủ trì"], ["created", "Tôi tạo"], ["joined", "Tôi tham dự"]],
            scope: SCOPE_OPTIONS.slice(1),
            status: STATUS_OPTIONS.slice(1),
            category: (options?.categories || [])
                .filter((c) => !params.scope || c.scope === params.scope)
                .map((c) => [c.key, c.label]),
            department_id: (options?.departments || []).map((d) => [d.id, d.name]),
            room_id: (options?.rooms || []).map((r) => [r.id, r.name]),
            host_id: (hosts || []).map((h) => [h.id, h.name]),
            room_state: [["active", "Đang dùng"], ["off", "Ngừng dùng"]],
            location: (options?.locations || []).map((name) => [name, placeLabel(name)]),
        };
        return fields.map((key) => ({
            key,
            ...FILTERS[key],
            value: String(params[key] || ""),
            options: values[key].map(([value, label]) => ({ value: String(value), label })),
        }));
    }

    onSelect(key, ev) {
        const change = { [key]: ev.target.value };
        if (key === "scope") {
            change.category = "";
            if (ev.target.value === "external") {
                change.room_id = "";
            }
        }
        this.props.onChange(change);
    }

    onQuery(ev) {
        const q = ev.target.value;
        browser.clearTimeout(this._timer);
        this._timer = browser.setTimeout(() => this.props.onChange({ q }), 350);
    }

    active() {
        const { fields, params } = this.props;
        const keys = [...fields, "q", "mine"];
        return keys.filter((key) => params[key]);
    }

    values() {
        return this.active().map((key) => this.props.params[key]);
    }

    clear() {
        browser.clearTimeout(this._timer);
        this.props.onChange(Object.fromEntries(this.active().map((key) => [key, key === "mine" ? false : ""])));
    }
}

/** Seconds since 1970 on the server's clock (`offset` = server − device), read again every `step` ms. */
export function useClock(offset, step) {
    const read = () => Math.floor(Date.now() / 1000) + offset();
    const state = proxy({ now: read() });
    let timer = null;
    const next = () => {
        // Aim at the next full step, so the seconds neither skip nor stutter.
        timer = browser.setTimeout(() => {
            state.now = read();
            next();
        }, step - (Date.now() % step));
    };
    onMounted(next);
    onWillDestroy(() => browser.clearTimeout(timer));
    return state;
}

/** The time now, ticking every second in the user's time zone. */
export class ScheduleClock extends Component {
    static template = "tp_personal_tools.ScheduleClock";
    props = useProps();

    setup() {
        this.clock = useClock(() => this.props.offset || 0, 1000);
        const options = { hourCycle: "h23", hour: "2-digit", minute: "2-digit", second: "2-digit" };
        this._time = new Intl.DateTimeFormat("en-GB", { ...options, timeZone: this.props.tz });
        this._date = new Intl.DateTimeFormat("en-CA", { timeZone: this.props.tz });
    }

    time(seconds = this.clock.now) {
        return this._time.format(seconds * 1000);
    }

    day() {
        const iso = this._date.format(this.clock.now * 1000);
        return `${weekdayOf(iso)}, ${fmtDate(iso)}`;
    }

    title() {
        const at = this.props.updated;
        return at ? `Dữ liệu cập nhật lúc ${this.time(Math.floor(at / 1000) + (this.props.offset || 0))}` : "";
    }
}

/** Status + scope badges with icon and text (never colour alone). */
export class ScheduleBadges extends Component {
    static template = "tp_personal_tools.ScheduleBadges";
    props = useProps();

    icon() {
        return STATUS_ICON[this.props.item.status];
    }
}

/** Animation is off when the device or the display options of the sidebar ask for it. */
export function reducedMotion() {
    return browser.matchMedia("(prefers-reduced-motion: reduce)").matches || document.body.classList.contains("o_tp_hr_reduce_motion");
}

/** A number that counts up to its value, and from the old to the new one after a refresh. */
export class ScheduleCount extends Component {
    static template = "tp_personal_tools.ScheduleCount";
    props = useProps();

    setup() {
        this.num = num;
        this.state = proxy({ shown: reducedMotion() ? this.props.value : 0 });
        this._target = null;
        this._frame = 0;
        onMounted(() => this.run(this.props.value));
        onWillUpdateProps((next) => this.run(next.value));
        onWillDestroy(() => browser.cancelAnimationFrame(this._frame));
    }

    run(target) {
        if (target === this._target) {
            return;
        }
        const from = this._target ?? 0;
        this._target = target;
        browser.cancelAnimationFrame(this._frame);
        if (reducedMotion() || document.visibilityState !== "visible") {
            this.state.shown = target;
            return;
        }
        const begin = performance.now();
        const step = (at) => {
            const part = Math.min(1, Math.max(0, (at - begin) / 600));
            this.state.shown = Math.round(from + (target - from) * (1 - (1 - part) ** 3));
            if (part < 1) {
                this._frame = browser.requestAnimationFrame(step);
            }
        };
        this._frame = browser.requestAnimationFrame(step);
    }
}

export class SchedulePeople extends Component {
    static template = "tp_personal_tools.SchedulePeople";
    props = useProps();

    title() {
        return (this.props.item.attendance || []).join(", ");
    }
}

/** One schedule as a card row: dashboard tracking blocks and "Lịch của tôi". */
export class ScheduleRow extends Component {
    static template = "tp_personal_tools.ScheduleRow";
    static components = { ScheduleBadges, ScheduleDocBadges, SchedulePeople };
    props = useProps();
}

export class SchedulePager extends Component {
    static template = "tp_personal_tools.SchedulePager";
    props = useProps();

    setup() {
        this.PAGE_SIZES = PAGE_SIZES;
    }

    pages() {
        return Math.max(1, Math.ceil((this.props.total || 0) / this.props.size));
    }

    range() {
        const from = (this.props.page - 1) * this.props.size + 1;
        return `${from}–${Math.min(this.props.total, from + this.props.size - 1)} / ${this.props.total}`;
    }
}
