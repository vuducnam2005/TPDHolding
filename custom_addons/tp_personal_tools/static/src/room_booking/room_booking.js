/** @odoo-module */
import { withRpcTimeout } from "../shared/rpc_timeout";
import { useScope, Component, computed, onMounted, onWillStart, onWillDestroy, proxy, usePlugin, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { ConnectionLostError } from "@web/core/network/rpc";
import { registry } from "@web/core/registry";
import { UIPlugin } from "@web/core/ui/ui_plugin";
import { useService } from "@web/core/utils/hooks";
import { uuid } from "@web/core/utils/strings";
import { useSetupAction } from "@web/search/action_hook";
import { TpTime24Field } from "@tp_web_home/inputs/time24";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { TpMeetingParticipantPicker } from "../shared/meeting_participant_picker";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";

// OFFICE-ROOM-002 — "Đặt phòng họp": day board (rooms × time) on the shared calendar data.
// Selecting a cell reserves nothing; only `tp_room_book` (checked again under the room lock) books.

const BUS_TYPE = "tp_personal_tools/room_booking_updated";
const CALENDAR_BUS_TYPE = "tp_personal_tools/calendar_updated";
const POLL_MS = 20000;
const CELL_MIN = 30;
const DEFAULT_WIN = [7 * 60, 20 * 60];
const DURATION_PRESETS = [
    [30, "30 phút"],
    [60, "1 giờ"],
    [90, "1 giờ 30 phút"],
    [120, "2 giờ"],
];
const WEEKDAYS = ["Thứ hai", "Thứ ba", "Thứ tư", "Thứ năm", "Thứ sáu", "Thứ bảy", "Chủ nhật"];
const MY_TABS = [
    ["upcoming", "Sắp tới"],
    ["past", "Đã qua"],
    ["cancelled", "Đã hủy"],
];

const pad = (n) => String(n).padStart(2, "0");

export function minutesOf(hhmm) {
    const m = /^(\d{1,2}):(\d{2})/.exec(hhmm || "");
    return m ? Number(m[1]) * 60 + Number(m[2]) : NaN;
}

export function hhmm(minutes) {
    const m = ((minutes % 1440) + 1440) % 1440;
    return `${pad(Math.floor(m / 60))}:${pad(m % 60)}`;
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

export function durationLabel(minutes) {
    const h = Math.floor(minutes / 60);
    const m = minutes % 60;
    if (h && m) {
        return `${h} giờ ${m} phút`;
    }
    return h ? `${h} giờ` : `${m} phút`;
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

function weekdayOf(iso) {
    const [y, mo, d] = iso.split("-").map(Number);
    const wd = new Date(Date.UTC(y, mo - 1, d)).getUTCDay(); // 0 = Sunday
    return WEEKDAYS[(wd + 6) % 7];
}

function emptyForm() {
    return {
        eventId: 0,
        title: "",
        roomId: 0,
        date: "",
        startTime: "09:00",
        duration: 60,
        customMode: false,
        customH: 1,
        customM: 0,
        attendees: [],
        participantSelection: null,
        participantSummary: null,
        participantDigest: "",
        notes: "",
        privacy: "public",
        alarmId: 0,
        keepAlarmIds: null,
        writeDate: "",
        recurrency: false,
    };
}

function isConnectionError(err) {
    const name = err?.data?.name || err?.exceptionName || err?.name || "";
    return err instanceof ConnectionLostError || /ConnectionLost|NetworkError/.test(name);
}

export class TpRoomBookingBoard extends Component {
    static template = "tp_personal_tools.RoomBookingBoard";
    static components = { InlineErrors, TpMeetingParticipantPicker, TpTime24Field, MobileFilterToggle };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = withRpcTimeout(useService("orm"));
        this.action = useService("action");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.busService = useService("bus_service");
        this.ui = usePlugin(UIPlugin);
        this.DURATION_PRESETS = DURATION_PRESETS;
        this.MY_TABS = MY_TABS;
        this.fmtDate = fmtDate;
        this.durationLabel = durationLabel;
        this.hhmm = hhmm;

        const ctx = this.props.action?.context || {};
        this.state = proxy({
            view: ctx.tp_room_view === "mine" ? "mine" : "board",
            date: "",
            followToday: true,
            board: null,
            loading: true,
            refreshing: false,
            loadError: null,
            offline: false,
            lastUpdated: null,
            filters: { location: "", min_capacity: "0" },
            selection: null, // {roomId, start} — visual only, nothing is reserved
            detail: null,
            formOpen: false,
            form: emptyForm(),
            formBaseline: "",
            check: null,
            checking: false,
            busy: false,
            attempt: 0,
            serverError: null,
            conflict: null,
            alarms: [],
            mine: { scope: "upcoming", items: [], total: 0, page: 1, pageSize: 10, counts: {}, loading: false, error: null },
            rooms: { open: false, items: [], loading: false, edit: null, errors: [], serverError: null, attempt: 0, busy: false },
        });
        this._seq = 0;
        this._mineSeq = 0;
        this._formSeq = 0;
        this._checkSeq = 0;
        this._checkTimer = null;
        this._busTimer = null;
        this._pollTimer = null;
        this._pendingToken = "";

        useSetupAction({
            beforeLeave: async () => {
                if (!this.formDirty()) {
                    return true;
                }
                return this._confirm(
                    "Thông tin đặt phòng đang nhập chưa được lưu. Rời trang sẽ mất nội dung này.",
                    { title: "Rời trang?", confirmLabel: "Rời trang", cancelLabel: "Ở lại" }
                );
            },
            beforeUnload: (ev) => {
                if (this.formDirty()) {
                    ev.preventDefault();
                    ev.returnValue = "";
                }
            },
        });

        onWillStart(async () => {
            await this.loadBoard();
            if (this.tpScope.isDestroyed()) { return; }
            if (this.state.view === "mine") {
                await this.loadMine();
                if (this.tpScope.isDestroyed()) { return; }
            }
        });

        this._onBus = (payload) => this.onBusUpdate(payload);
        this._onCalendarBus = (payload) => this.onBusUpdate(payload);
        this._onVisible = () => {
            if (document.visibilityState === "visible") {
                this.refresh();
            }
        };
        this._onOnline = () => {
            this.state.offline = false;
            this.refresh();
        };
        this._onOffline = () => {
            this.state.offline = true;
        };
        this._onReconnect = () => this.refresh();

        onMounted(() => {
            this.busService.subscribe(BUS_TYPE, this._onBus);
            this.busService.subscribe(CALENDAR_BUS_TYPE, this._onCalendarBus);
            if (typeof this.busService.addEventListener === "function") {
                this.busService.addEventListener("BUS:RECONNECT", this._onReconnect);
            }
            this.busService.start?.();
            document.addEventListener("visibilitychange", this._onVisible);
            browser.addEventListener("focus", this._onVisible);
            browser.addEventListener("pageshow", this._onVisible);
            browser.addEventListener("online", this._onOnline);
            browser.addEventListener("offline", this._onOffline);
            this._pollTimer = browser.setInterval(() => {
                if (document.visibilityState === "visible") {
                    this.refresh();
                }
            }, POLL_MS);
            this.scrollToNow();
        });

        onWillDestroy(() => {
            this.busService.unsubscribe(BUS_TYPE, this._onBus);
            this.busService.unsubscribe(CALENDAR_BUS_TYPE, this._onCalendarBus);
            if (typeof this.busService.removeEventListener === "function") {
                this.busService.removeEventListener("BUS:RECONNECT", this._onReconnect);
            }
            document.removeEventListener("visibilitychange", this._onVisible);
            browser.removeEventListener("focus", this._onVisible);
            browser.removeEventListener("pageshow", this._onVisible);
            browser.removeEventListener("online", this._onOnline);
            browser.removeEventListener("offline", this._onOffline);
            browser.clearInterval(this._pollTimer);
            browser.clearTimeout(this._checkTimer);
            browser.clearTimeout(this._busTimer);
            browser.clearTimeout(this._focusTimer);
            this._seq++;
            this._checkSeq++;
            this._mineSeq++;
        });
    }

    // ------------------------------------------------------------------
    // Layout helpers
    // ------------------------------------------------------------------
    isMobile() {
        return this.ui.size() <= 1;
    }

    get board() {
        return this.state.board;
    }

    isToday() {
        return Boolean(this.board) && this.board.date === this.board.today;
    }

    dayTitle() {
        const b = this.board;
        if (!b) {
            return "";
        }
        const rel = b.date === b.today ? "Hôm nay" : b.date === addDaysIso(b.today, 1) ? "Ngày mai" : b.date === addDaysIso(b.today, -1) ? "Hôm qua" : "";
        return `${weekdayOf(b.date)}, ${fmtDate(b.date)}${rel ? " · " + rel : ""}`;
    }

    lastUpdatedLabel() {
        const d = this.state.lastUpdated;
        return d ? `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}` : "";
    }

    nowMinutes() {
        const n = this.board?.now || "";
        return minutesOf(n.slice(11, 16));
    }

    /** Visible window: 07:00–20:00, widened to show any booking of the day. */
    window() {
        let [lo, hi] = DEFAULT_WIN;
        for (const b of this.board?.bookings || []) {
            const s = this.blockStart(b);
            const e = this.blockEnd(b);
            lo = Math.min(lo, Math.floor(s / 60) * 60);
            hi = Math.max(hi, Math.ceil(e / 60) * 60);
        }
        return [Math.max(0, lo), Math.min(1440, hi)];
    }

    hours() {
        const [lo, hi] = this.window();
        const out = [];
        for (let m = lo; m < hi; m += 60) {
            out.push(m);
        }
        return out;
    }

    blockStart(b) {
        return b.start.slice(0, 10) < this.board.date ? 0 : minutesOf(b.start.slice(11, 16));
    }

    blockEnd(b) {
        return b.stop.slice(0, 10) > this.board.date ? 1440 : minutesOf(b.stop.slice(11, 16));
    }

    pct(minutes) {
        const [lo, hi] = this.window();
        return ((minutes - lo) / (hi - lo)) * 100;
    }

    blockStyle(b) {
        const [lo, hi] = this.window();
        const s = Math.max(lo, this.blockStart(b));
        const e = Math.min(hi, this.blockEnd(b));
        return `left:${this.pct(s)}%;width:${Math.max(0.6, this.pct(e) - this.pct(s))}%;`;
    }

    nowStyle() {
        return `left:${this.pct(this.nowMinutes())}%;`;
    }

    showNowLine() {
        if (!this.isToday()) {
            return false;
        }
        const n = this.nowMinutes();
        const [lo, hi] = this.window();
        return n >= lo && n <= hi;
    }

    roomBookings(roomId) {
        return (this.board?.bookings || []).filter((b) => b.room_id === roomId);
    }

    cellState(roomId, start) {
        const end = start + CELL_MIN;
        for (const b of this.roomBookings(roomId)) {
            if (this.blockStart(b) < end && this.blockEnd(b) > start) {
                return "busy";
            }
        }
        if (this.isToday() && end <= this.nowMinutes()) {
            return "past";
        }
        return "free";
    }

    cells(roomId) {
        const [lo, hi] = this.window();
        const out = [];
        for (let m = lo; m < hi; m += CELL_MIN) {
            out.push({ start: m, state: this.cellState(roomId, m) });
        }
        return out;
    }

    cellStyle(start) {
        return `left:${this.pct(start)}%;width:${this.pct(start + CELL_MIN) - this.pct(start)}%;`;
    }

    isCellSelected(roomId, start) {
        const sel = this.state.selection;
        if (!sel || sel.roomId !== roomId || sel.date !== this.board?.date) {
            return false;
        }
        return start >= sel.start && start < sel.start + sel.duration;
    }

    cellLabel(room, cell) {
        const range = `${hhmm(cell.start)}–${hhmm(cell.start + CELL_MIN)}`;
        if (cell.state === "past") {
            return `${room.name}, ${range}: đã qua`;
        }
        return `${room.name}, ${range}: còn trống — bấm để đặt`;
    }

    blockLabel(b) {
        const who = b.organizer ? ` · ${b.organizer}` : "";
        return `Đã đặt ${b.start_label}–${b.stop_label}: ${b.title}${who}`;
    }

    /** Mobile: ordered free / busy segments of one room within the visible window. */
    segments(roomId) {
        const [lo, hi] = this.window();
        const startFrom = this.isToday() ? Math.max(lo, Math.ceil(this.nowMinutes() / 15) * 15) : lo;
        const busy = this.roomBookings(roomId)
            .map((b) => ({ s: this.blockStart(b), e: this.blockEnd(b), b }))
            .sort((x, y) => x.s - y.s);
        const out = [];
        let cursor = startFrom;
        for (const it of busy) {
            if (it.e <= startFrom) {
                continue;
            }
            if (it.s > cursor) {
                out.push({ kind: "free", s: cursor, e: Math.min(it.s, hi) });
            }
            out.push({ kind: "busy", s: Math.max(it.s, startFrom), e: it.e, b: it.b });
            cursor = Math.max(cursor, it.e);
        }
        if (cursor < hi) {
            out.push({ kind: "free", s: cursor, e: hi });
        }
        return out.filter((seg) => seg.kind === "busy" || seg.e - seg.s >= 15);
    }

    scrollToNow() {
        if (!this.isToday() || this.isMobile()) {
            return;
        }
        browser.requestAnimationFrame(() => {
            const wrap = document.querySelector(".tp-rb-grid-scroll");
            const line = wrap?.querySelector(".tp-rb-now");
            if (wrap && line) {
                const target = line.offsetLeft - wrap.clientWidth / 3;
                wrap.scrollLeft = Math.max(0, target);
            }
        });
    }

    // ------------------------------------------------------------------
    // Data
    // ------------------------------------------------------------------
    async loadBoard({ silent = false } = {}) {
        if (this.tpScope.isDestroyed()) { return; }
        const seq = ++this._seq;
        const wantedDate = this.state.followToday ? "" : this.state.date;
        if (silent) {
            this.state.refreshing = true;
        } else {
            this.state.loading = true;
        }
        try {
            const data = await this.orm.silent.call("tp.meeting.room", "tp_room_board", [
                {
                    date: wantedDate,
                    location: this.state.filters.location,
                    min_capacity: Number(this.state.filters.min_capacity) || 0,
                },
            ]);
            if (this.tpScope.isDestroyed()) { return; }
            if (seq !== this._seq) {
                return; // an older answer arriving late never overwrites a newer screen
            }
            this.state.board = data;
            this.state.date = data.date;
            if (this.state.followToday && data.date !== data.today) {
                this.state.date = data.today;
            }
            this.state.loadError = null;
            this.state.offline = false;
            this.state.lastUpdated = new Date();
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            if (seq !== this._seq) {
                return;
            }
            if (isConnectionError(err)) {
                this.state.offline = true;
            } else if (!silent || !this.state.board) {
                this.state.loadError = saveError(err, { verb: "tải lịch phòng", write: false });
            }
        } finally {
            if (this.tpScope.isDestroyed()) { return; }
            if (seq === this._seq) {
                this.state.loading = false;
                this.state.refreshing = false;
            }
        }
    }

    async refresh() {
        if (this.tpScope.isDestroyed()) { return; }
        await this.loadBoard({ silent: true });
        if (this.tpScope.isDestroyed()) { return; }
        if (this.state.view === "mine") {
            await this.loadMine({ silent: true });
            if (this.tpScope.isDestroyed()) { return; }
        }
        if (this.state.formOpen && !this.state.busy) {
            this.scheduleCheck(0);
        }
    }

    onBusUpdate(payload) {
        if (this.tpScope.isDestroyed()) { return; }
        const dates = payload?.dates || [];
        if (dates.length && this.board && !dates.includes(this.board.date) && this.state.view !== "mine") {
            return;
        }
        browser.clearTimeout(this._busTimer);
        this._busTimer = browser.setTimeout(() => this.refresh(), 250);
    }

    async goDate(iso) {
        if (this.tpScope.isDestroyed()) { return; }
        if (!iso) {
            return;
        }
        this.state.followToday = iso === this.board?.today;
        this.state.date = iso;
        this.state.selection = null;
        await this.loadBoard();
        if (this.tpScope.isDestroyed()) { return; }
        this.scrollToNow();
    }

    goToday() {
        this.state.followToday = true;
        return this.goDate(this.board?.today || "");
    }

    shiftDay(delta) {
        return this.goDate(addDaysIso(this.state.date, delta));
    }

    onDateInput(ev) {
        if (ev.target.value) {
            this.goDate(ev.target.value);
        }
    }

    onFilter(key, ev) {
        this.state.filters[key] = ev.target.value;
        this.loadBoard();
    }

    resetFilters() {
        this.state.filters.location = "";
        this.state.filters.min_capacity = "0";
        this.loadBoard();
    }

    hasFilters() {
        return Boolean(this.state.filters.location) || Number(this.state.filters.min_capacity) > 0;
    }

    async setView(view) {
        if (this.tpScope.isDestroyed()) { return; }
        if (view === this.state.view) {
            return;
        }
        this.state.view = view;
        if (view === "mine") {
            await this.loadMine();
            if (this.tpScope.isDestroyed()) { return; }
        } else {
            await this.loadBoard({ silent: true });
            if (this.tpScope.isDestroyed()) { return; }
            this.scrollToNow();
        }
    }

    async loadMine({ silent = false } = {}) {
        if (this.tpScope.isDestroyed()) { return; }
        const seq = ++this._mineSeq;
        const mine = this.state.mine;
        if (!silent) {
            mine.loading = true;
        }
        try {
            const res = await this.orm.silent.call("tp.meeting.room", "tp_room_my_bookings", [
                { scope: mine.scope, page: mine.page, page_size: mine.pageSize },
            ]);
            if (this.tpScope.isDestroyed()) { return; }
            if (seq !== this._mineSeq) { return; }
            mine.items = res.items;
            mine.total = res.total;
            mine.page = res.page;
            mine.counts = res.counts || {};
            mine.error = null;
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._mineSeq) { return; }
            if (isConnectionError(err)) {
                this.state.offline = true;
            } else {
                mine.error = saveError(err, { verb: "tải lịch đã đặt", write: false });
            }
        } finally {
            if (this.tpScope.isDestroyed()) { return; }
            if (seq === this._mineSeq) { mine.loading = false; }
        }
    }

    setMineScope(scope) {
        this.state.mine.scope = scope;
        this.state.mine.page = 1;
        return this.loadMine();
    }

    minePages() {
        return Math.max(1, Math.ceil((this.state.mine.total || 0) / this.state.mine.pageSize));
    }

    mineGo(delta) {
        const next = Math.min(this.minePages(), Math.max(1, this.state.mine.page + delta));
        if (next !== this.state.mine.page) {
            this.state.mine.page = next;
            this.loadMine();
        }
    }

    async showOnBoard(item) {
        if (this.tpScope.isDestroyed()) { return; }
        this.state.view = "board";
        await this.goDate(item.date);
        if (this.tpScope.isDestroyed()) { return; }
    }

    // ------------------------------------------------------------------
    // Booking detail
    // ------------------------------------------------------------------
    openDetail(b) {
        this.state.detail = { ...b, roomName: this.roomName(b.room_id) };
    }

    closeDetail() {
        this.state.detail = null;
    }

    roomName(roomId) {
        return (this.board?.rooms || []).find((r) => r.id === roomId)?.name || "";
    }

    openCalendar() {
        this.closeDetail();
        this.action.doAction("calendar.action_calendar_event");
    }

    // ------------------------------------------------------------------
    // Booking form
    // ------------------------------------------------------------------
    formDirty() {
        return this.state.formOpen && JSON.stringify(this._formSnapshot()) !== this.state.formBaseline;
    }

    _formSnapshot() {
        const f = this.state.form;
        return [
            f.title,
            f.roomId,
            f.date,
            f.startTime,
            this.duration(),
            f.attendees.map((a) => a.partner_id),
            f.participantSelection,
            f.notes,
            f.privacy,
            f.alarmId,
        ];
    }

    async _ensureAlarms() {
        if (this.tpScope.isDestroyed()) { return; }
        if (this.state.alarms.length) {
            return;
        }
        try {
            const alarms = await this.orm.silent.searchRead(
                "calendar.alarm",
                [["alarm_type", "=", "notification"]],
                ["id", "name"],
                { order: "duration_minutes asc, id asc" }
            );
            if (this.tpScope.isDestroyed()) { return; }
            this.state.alarms = alarms;
        } catch {
            if (this.tpScope.isDestroyed()) { return; }
            this.state.alarms = [];
        }
    }

    _openForm(form) {
        if (this.tpScope.isDestroyed()) { return; }
        this._formSeq++;
        this._checkSeq++;
        this.state.form = form;
        this.state.busy = false;
        this.state.formOpen = true;
        this.state.attempt = 0;
        this.state.serverError = null;
        this.state.conflict = null;
        this.state.check = null;
        this.state.formBaseline = JSON.stringify(this._formSnapshot());
        this._pendingToken = "";
        this._ensureAlarms();
        this.scheduleCheck(0);
        browser.clearTimeout(this._focusTimer);
        this._focusTimer = browser.setTimeout(() => {
            if (!this.tpScope.isDestroyed() && this.state.formOpen) {
                document.getElementById("tp_rb_title")?.focus();
            }
        }, 60);
    }

    defaultStart() {
        if (!this.isToday()) {
            return "09:00";
        }
        const n = Math.ceil((this.nowMinutes() + 1) / 30) * 30;
        return n >= 1440 ? "23:30" : hhmm(n);
    }

    gapAfter(roomId, start) {
        let gap = 1440 - start;
        for (const b of this.roomBookings(roomId)) {
            const s = this.blockStart(b);
            if (s >= start) {
                gap = Math.min(gap, s - start);
            }
        }
        return gap;
    }

    async newBooking({ roomId = 0, start = null } = {}) {
        if (this.tpScope.isDestroyed()) { return; }
        if (this.formDirty() && !(await this._confirm("Bỏ nội dung đang nhập để bắt đầu lượt đặt mới?", { title: "Đặt phòng mới", confirmLabel: "Bỏ nội dung" }))) {
            return;
        }
        if (this.tpScope.isDestroyed()) { return; }
        const rooms = this.board?.rooms || [];
        const rid = roomId || rooms[0]?.id || 0;
        const startTime = start === null ? this.defaultStart() : hhmm(start);
        const gap = rid ? this.gapAfter(rid, minutesOf(startTime)) : 60;
        const duration = gap >= 60 ? 60 : gap >= 30 ? 30 : 60;
        const form = { ...emptyForm(), roomId: rid, date: this.state.date, startTime, duration };
        this.state.selection = rid ? { roomId: rid, date: this.state.date, start: minutesOf(startTime), duration } : null;
        this._openForm(form);
    }

    onCellClick(room, cell) {
        if (cell.state !== "free") {
            return;
        }
        this.newBooking({ roomId: room.id, start: cell.start });
    }

    onSegmentBook(room, seg) {
        this.newBooking({ roomId: room.id, start: Math.ceil(seg.s / 15) * 15 });
    }

    async editBooking(eventId) {
        if (this.tpScope.isDestroyed()) { return; }
        const seq = ++this._formSeq;
        this.closeDetail();
        try {
            const d = await this.orm.call("tp.meeting.room", "tp_room_booking_form_data", [eventId]);
            if (this.tpScope.isDestroyed()) { return; }
            if (seq !== this._formSeq) { return; }
            if (!d.can_edit) {
                this.notification.add("Bạn chỉ xem được lịch này; chỉ người chủ trì mới được sửa.", { type: "warning" });
                return;
            }
            const preset = DURATION_PRESETS.some(([m]) => m === d.duration_minutes);
            const alarmIds = d.alarm_ids || [];
            this.state.selection = { roomId: d.room_id, date: d.date, start: minutesOf(d.start_time), duration: d.duration_minutes };
            this._openForm({
                ...emptyForm(),
                eventId: d.id,
                title: d.title,
                roomId: d.room_id,
                date: d.date,
                startTime: d.start_time,
                duration: d.duration_minutes,
                customMode: !preset,
                customH: Math.floor(d.duration_minutes / 60),
                customM: d.duration_minutes % 60,
                attendees: (d.attendees || []).filter((a) => !a.is_organizer).map((a) => ({ partner_id: a.partner_id, user_id: a.user_id, name: a.name })),
                participantSelection: d.participant_selection || null,
                participantSummary: d.participant_summary || null,
                participantDigest: d.participant_summary?.digest || "",
                notes: d.notes || "",
                privacy: d.privacy || "public",
                alarmId: alarmIds[0] || 0,
                keepAlarmIds: alarmIds.length > 1 ? alarmIds : null,
                writeDate: d.write_date || "",
                recurrency: Boolean(d.recurrency),
            });
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.notification.add(saveError(err, { verb: "mở lịch họp", write: false }).message, { type: "danger" });
        }
    }

    async closeForm() {
        if (this.tpScope.isDestroyed()) { return; }
        if (this.formDirty() && !(await this._confirm("Thông tin đặt phòng đang nhập chưa được lưu.", { title: "Đóng biểu mẫu?", confirmLabel: "Đóng, bỏ nội dung", cancelLabel: "Tiếp tục nhập" }))) {
            return;
        }
        if (this.tpScope.isDestroyed()) { return; }
        this._checkSeq++;
        this._formSeq++;
        browser.clearTimeout(this._checkTimer);
        browser.clearTimeout(this._focusTimer);
        this.state.formOpen = false;
        this.state.busy = false;
        this.state.selection = null;
        this.state.check = null;
        this.state.conflict = null;
    }

    duration = computed(() => {
        const f = this.state.form;
        if (f.customMode) {
            return (Number(f.customH) || 0) * 60 + (Number(f.customM) || 0);
        }
        return Number(f.duration) || 0;
    });

    endInfo = computed(() => {
        const f = this.state.form;
        return endInfo(f.date, f.startTime, this.duration());
    });

    setPreset(minutes) {
        this.state.form.customMode = false;
        this.state.form.duration = minutes;
        this._formChanged();
    }

    setCustom() {
        const f = this.state.form;
        f.customMode = true;
        const d = Number(f.duration) || 60;
        f.customH = Math.floor(d / 60);
        f.customM = d % 60;
        this._formChanged();
    }

    onField(key, ev) {
        const raw = ev.target.value;
        this.state.form[key] = ["roomId", "customH", "customM", "alarmId"].includes(key) ? Number(raw) || 0 : raw;
        if (key === "alarmId") {
            this.state.form.keepAlarmIds = null;
        }
        if (["roomId", "date", "customH", "customM"].includes(key)) {
            this._formChanged();
        }
    }

    onStartTime(value) {
        this.state.form.startTime = value || "";
        this._formChanged();
    }

    onAttendees(list) {
        this.state.form.attendees = list;
    }

    onParticipantSelectionChange({ selection, summary, digest }) {
        this.state.form.participantSelection = selection;
        this.state.form.participantSummary = summary;
        this.state.form.participantDigest = digest || "";
    }

    _formChanged() {
        this._checkSeq++;
        this.state.check = null;
        const f = this.state.form;
        const start = minutesOf(f.startTime);
        if (f.roomId && f.date && !Number.isNaN(start)) {
            this.state.selection = { roomId: f.roomId, date: f.date, start, duration: this.duration() };
        }
        this.state.conflict = null;
        this.scheduleCheck(300);
    }

    applySuggestion(s) {
        const f = this.state.form;
        f.roomId = s.room_id;
        f.date = s.date;
        f.startTime = s.start_time;
        this._formChanged();
        if (s.date !== this.state.date) {
            this.goDate(s.date);
        }
    }

    scheduleCheck(delay = 300) {
        if (this.tpScope.isDestroyed()) { return; }
        browser.clearTimeout(this._checkTimer);
        this._checkTimer = browser.setTimeout(() => this.runCheck(), delay);
    }

    async runCheck() {
        if (this.tpScope.isDestroyed()) { return; }
        const f = this.state.form;
        if (!this.state.formOpen || !f.roomId || !f.date || Number.isNaN(minutesOf(f.startTime)) || !(this.duration() > 0)) {
            this.state.check = null;
            return;
        }
        const seq = ++this._checkSeq;
        this.state.checking = true;
        try {
            const res = await this.orm.silent.call("tp.meeting.room", "tp_room_check_slot", [
                { room_id: f.roomId, date: f.date, start_time: f.startTime, duration_minutes: this.duration(), event_id: f.eventId },
            ]);
            if (this.tpScope.isDestroyed()) { return; }
            if (seq === this._checkSeq) {
                this.state.check = res;
            }
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            if (seq === this._checkSeq) {
                this.state.check = { error: saveError(err, { verb: "kiểm tra phòng", write: false }).message };
            }
        } finally {
            if (this.tpScope.isDestroyed()) { return; }
            if (seq === this._checkSeq) {
                this.state.checking = false;
            }
        }
    }

    fieldErrors() {
        if (!this.state.attempt) {
            return [];
        }
        const f = this.state.form;
        const errors = [];
        if (!f.title.trim()) {
            errors.push({ id: "tp_rb_title", label: "Tiêu đề cuộc họp", location: "Thông tin cuộc họp", message: "Vui lòng nhập tiêu đề cuộc họp." });
        }
        if (!f.roomId) {
            errors.push({ id: "tp_rb_room", label: "Phòng họp", location: "Thời gian & phòng", message: "Vui lòng chọn phòng họp." });
        }
        if (!f.date) {
            errors.push({ id: "tp_rb_date", label: "Ngày họp", location: "Thời gian & phòng", message: "Vui lòng chọn ngày họp." });
        }
        if (Number.isNaN(minutesOf(f.startTime))) {
            errors.push({ id: "tp_rb_start", label: "Giờ bắt đầu", location: "Thời gian & phòng", message: "Vui lòng chọn giờ bắt đầu." });
        }
        const d = this.duration();
        if (!(d > 0)) {
            errors.push({ id: "tp_rb_duration", label: "Thời lượng họp", location: "Thời gian & phòng", message: "Thời lượng họp phải lớn hơn 0." });
        } else if (d > 1440) {
            errors.push({ id: "tp_rb_duration", label: "Thời lượng họp", location: "Thời gian & phòng", message: "Thời lượng tối đa 24 giờ cho một lần đặt." });
        }
        return errors;
    }

    async submit() {
        if (this.tpScope.isDestroyed()) { return; }
        if (this.state.busy) {
            return; // double click: the first request is still running
        }
        this.state.attempt++;
        this.state.serverError = null;
        if (this.fieldErrors().length) {
            return;
        }
        const f = this.state.form;
        // Keep the token through errors: a prior success must never become a second create.
        const formSeq = this._formSeq;
        const token = this._pendingToken || uuid();
        this._pendingToken = token;
        this.state.busy = true;
        try {
            const res = await this.orm.call("tp.meeting.room", "tp_room_book", [
                {
                    event_id: f.eventId,
                    title: f.title.trim(),
                    room_id: f.roomId,
                    date: f.date,
                    start_time: f.startTime,
                    duration_minutes: this.duration(),
                    partner_ids: f.attendees.map((a) => a.partner_id),
                    participant_selection: f.participantSelection,
                    participant_digest: f.participantDigest,
                    notes: f.notes,
                    privacy: f.privacy,
                    alarm_ids: f.keepAlarmIds || (f.alarmId ? [f.alarmId] : []),
                    expected_write_date: f.writeDate,
                },
                token,
            ]);
            if (this.tpScope.isDestroyed() || formSeq !== this._formSeq) { return; }
            if (!res.ok) {
                this.state.conflict = res;
                this.state.check = { available: false, summary: res.summary, conflict: res.conflict, suggestions: res.suggestions };
                await this.loadBoard({ silent: true });
                if (this.tpScope.isDestroyed()) { return; }
                return;
            }
            this._pendingToken = "";
            const s = res.summary;
            this.notification.add(
                `${f.eventId ? "Đã cập nhật lịch họp" : "Đã đặt phòng"}: ${s.room_name}, ${s.date_label} ${s.start_time}–${s.stop_time}.`,
                { type: "success" }
            );
            this.state.formOpen = false;
            this.state.selection = null;
            this.state.check = null;
            this.state.conflict = null;
            if (s.date !== this.state.date) {
                this.state.followToday = s.date === this.board?.today;
                this.state.date = s.date;
            }
            await this.loadBoard({ silent: true });
            if (this.tpScope.isDestroyed()) { return; }
            if (this.state.view === "mine") {
                await this.loadMine({ silent: true });
                if (this.tpScope.isDestroyed()) { return; }
            }
        } catch (err) {
            if (this.tpScope.isDestroyed() || formSeq !== this._formSeq) { return; }
            this.state.serverError = saveError(err, { verb: f.eventId ? "lưu lịch họp" : "đặt phòng" });
        } finally {
            if (this.tpScope.isDestroyed() || formSeq !== this._formSeq) { return; }
            this.state.busy = false;
        }
    }

    async cancelBooking(item) {
        if (this.tpScope.isDestroyed()) { return; }
        const label = item.range_label || `${item.start_label}–${item.stop_label}`;
        const ok = await this._confirm(
            `Hủy cuộc họp “${item.title}” (${label})? Khung giờ sẽ được giải phóng cho người khác và người tham dự nhận thông báo hủy. Lịch sử vẫn được lưu.`,
            { title: "Hủy lịch họp", confirmLabel: "Hủy lịch họp", cancelLabel: "Không hủy" }
        );
        if (this.tpScope.isDestroyed()) { return; }
        if (!ok) {
            return;
        }
        try {
            await this.orm.call("tp.meeting.room", "tp_room_cancel_booking", [item.id, item.write_date || ""]);
            if (this.tpScope.isDestroyed()) { return; }
            this.notification.add("Đã hủy lịch họp và giải phóng phòng.", { type: "success" });
            this.closeDetail();
            await this.loadBoard({ silent: true });
            if (this.tpScope.isDestroyed()) { return; }
            if (this.state.view === "mine") {
                await this.loadMine({ silent: true });
                if (this.tpScope.isDestroyed()) { return; }
            }
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.notification.add(saveError(err, { verb: "hủy lịch họp" }).message, { type: "danger" });
            await this.refresh();
            if (this.tpScope.isDestroyed()) { return; }
        }
    }

    // ------------------------------------------------------------------
    // Room configuration (managers only; the server checks again)
    // ------------------------------------------------------------------
    async openRooms() {
        if (this.tpScope.isDestroyed()) { return; }
        const seq = this._roomsSeq = (this._roomsSeq || 0) + 1;
        const r = this.state.rooms;
        r.open = true;
        r.loading = true;
        r.serverError = null;
        try {
            const items = await this.orm.searchRead(
                "tp.meeting.room",
                [],
                ["id", "code", "name", "location", "capacity", "equipment_note", "active"],
                { context: { active_test: false }, order: "active desc, sequence asc, name asc" }
            );
            if (this.tpScope.isDestroyed()) { return; }
            if (seq !== this._roomsSeq) { return; }
            r.items = items;
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._roomsSeq) { return; }
            r.serverError = saveError(err, { verb: "tải danh mục phòng", write: false });
        } finally {
            if (this.tpScope.isDestroyed() || seq !== this._roomsSeq) { return; }
            r.loading = false;
        }
    }

    async addFirstRoom() {
        if (this.tpScope.isDestroyed()) { return; }
        const pending = this.openRooms();
        const seq = this._roomsSeq;
        await pending;
        if (this.tpScope.isDestroyed() || seq !== this._roomsSeq || !this.state.rooms.open) { return; }
        this.editRoom();
    }

    backToRooms() {
        this._roomsSeq = (this._roomsSeq || 0) + 1;
        this.state.rooms.busy = false;
        this.state.rooms.edit = null;
        this.state.rooms.errors = [];
        this.state.rooms.serverError = null;
        this.state.rooms.attempt = 0;
    }

    closeRooms() {
        this._roomsSeq = (this._roomsSeq || 0) + 1;
        this.state.rooms.busy = false;
        this.state.rooms.loading = false;
        this.state.rooms.open = false;
        this.state.rooms.edit = null;
        this.state.rooms.errors = [];
        this.state.rooms.serverError = null;
        this.state.rooms.attempt = 0;
    }

    editRoom(room = null) {
        this._roomsSeq = (this._roomsSeq || 0) + 1;
        const r = this.state.rooms;
        r.busy = false;
        r.errors = [];
        r.serverError = null;
        r.attempt = 0;
        r.edit = room
            ? { ...room, location: room.location || "", equipment_note: room.equipment_note || "" }
            : { id: 0, code: "", name: "", location: "", capacity: 10, equipment_note: "", active: true };
        r.token = uuid();
    }

    onRoomField(key, ev) {
        const v = ev.target.type === "checkbox" ? ev.target.checked : ev.target.value;
        this.state.rooms.edit[key] = v;
    }

    async saveRoom() {
        if (this.tpScope.isDestroyed()) { return; }
        const r = this.state.rooms;
        const e = r.edit;
        const seq = this._roomsSeq;
        r.attempt++;
        const errors = [];
        if (!String(e.name || "").trim()) {
            errors.push({ id: "tp_rb_room_name", label: "Tên phòng", location: "Phòng họp", message: "Vui lòng nhập tên phòng họp." });
        }
        if (!String(e.code || "").trim()) {
            errors.push({ id: "tp_rb_room_code", label: "Mã phòng", location: "Phòng họp", message: "Vui lòng nhập mã phòng (ví dụ: PH-T3-01)." });
        }
        if (!(Number(e.capacity) >= 1)) {
            errors.push({ id: "tp_rb_room_cap", label: "Sức chứa", location: "Phòng họp", message: "Sức chứa phải từ 1 người trở lên." });
        }
        r.errors = errors;
        r.serverError = null;
        if (errors.length || r.busy) {
            return;
        }
        r.busy = true;
        try {
            await this.orm.call("tp.meeting.room", "tp_save_meeting_room", [
                e.id || 0,
                { name: e.name, code: e.code, location: e.location, capacity: Number(e.capacity), equipment_note: e.equipment_note, active: Boolean(e.active) },
                r.token,
            ]);
            if (this.tpScope.isDestroyed()) { return; }
            if (seq !== this._roomsSeq) { return; }
            this.notification.add(e.id ? "Đã cập nhật phòng họp." : "Đã thêm phòng họp.", { type: "success" });
            r.busy = false;
            r.edit = null;
            await this.openRooms();
            if (this.tpScope.isDestroyed()) { return; }
            await this.loadBoard({ silent: true });
            if (this.tpScope.isDestroyed()) { return; }
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._roomsSeq) { return; }
            r.serverError = saveError(err, { verb: "lưu phòng họp" });
        } finally {
            if (this.tpScope.isDestroyed() || seq !== this._roomsSeq) { return; }
            r.busy = false;
        }
    }

    // ------------------------------------------------------------------
    _confirm(body, { title = "Xác nhận", confirmLabel = "Đồng ý", cancelLabel = "Hủy" } = {}) {
        return new Promise((resolve) => {
            let done = false;
            const finish = (v) => {
                if (!done) {
                    done = true;
                    resolve(v);
                }
            };
            this.dialog.add(
                ConfirmationDialog,
                { title, body, confirmLabel, cancelLabel, confirm: () => finish(true), cancel: () => finish(false) },
                { onClose: () => finish(false) }
            );
        });
    }

    onFormKeydown(ev) {
        if (ev.key === "Escape") {
            ev.stopPropagation();
            this.closeForm();
        }
    }
}

registry.category("actions").add("tp_personal_tools.room_booking", TpRoomBookingBoard);
