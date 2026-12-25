/** @odoo-module */
import { Component, proxy, useProps, useScope } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { useService } from "@web/core/utils/hooks";
import { uuid } from "@web/core/utils/strings";
import { MobileFilterToggle } from "@tp_web_home/mobile/mobile_filter_toggle";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { addDaysIso, fmtDate, hhmm, minutesOf, placeLabel, useScheduleData, weekdayOf } from "../schedule/schedule_shared";
import { withRpcTimeout } from "../shared/rpc_timeout";

// OFFICE-ROOM-002 / MEETING-SCHEDULE-GOV-001 — tab "Sơ đồ phòng họp": day board (rooms × time) and
// the room catalogue. Selecting a cell reserves nothing: the booking form asks the server, which
// checks again under the room lock.

const CELL_MIN = 30;
const DEFAULT_WIN = [7 * 60, 20 * 60];

export class TpRoomBookingBoard extends Component {
    static template = "tp_personal_tools.RoomBookingBoard";
    static components = { InlineErrors, MobileFilterToggle };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = withRpcTimeout(useService("orm"));
        this.notification = useService("notification");
        this.hhmm = hhmm;
        this.placeLabel = placeLabel;
        this.state = proxy({
            rooms: { open: false, items: [], loading: false, edit: null, errors: [], serverError: null, attempt: 0, busy: false },
        });
        this._scrolledDate = "";
        this.source = useScheduleData({
            api: this.props.api,
            model: "tp.meeting.room",
            method: "tp_room_board",
            params: () => ({
                date: this.props.params.date, // empty = today, so the board follows midnight
                room_id: Number(this.props.params.room_id) || 0,
                min_capacity: Number(this.props.params.min_capacity) || 0,
            }),
            onData: (board) => {
                if (this._scrolledDate !== board.date) {
                    this._scrolledDate = board.date;
                    this.scrollToNow();
                }
            },
        });
    }

    // ------------------------------------------------------------------
    // Date and filters
    // ------------------------------------------------------------------
    get board() {
        return this.source.state.data;
    }

    isMobile() {
        return this.props.api.isMobile();
    }

    isToday() {
        return Boolean(this.board) && this.board.date === this.board.today;
    }

    dayTitle() {
        const b = this.board;
        if (!b) {
            return "";
        }
        const rel = { [b.today]: "Hôm nay", [addDaysIso(b.today, 1)]: "Ngày mai", [addDaysIso(b.today, -1)]: "Hôm qua" }[b.date];
        return `${weekdayOf(b.date)}, ${fmtDate(b.date)}${rel ? " · " + rel : ""}`;
    }

    nowMinutes() {
        return minutesOf((this.board?.now || "").slice(11, 16));
    }

    change(values) {
        Object.assign(this.props.params, values);
        this.source.load({ silent: Boolean(this.board) });
    }

    goDate(iso) {
        this.change({ date: iso && iso !== this.board?.today ? iso : "" });
    }

    shiftDay(delta) {
        if (this.board) {
            this.goDate(addDaysIso(this.board.date, delta));
        }
    }

    hasFilters() {
        return Boolean(this.props.params.room_id) || Number(this.props.params.min_capacity) > 0;
    }

    resetFilters() {
        this.change({ room_id: "", min_capacity: "0" });
    }

    // ------------------------------------------------------------------
    // Layout helpers
    // ------------------------------------------------------------------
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

    /** Live state of one room, shown while the board is on today. */
    liveState(roomId) {
        if (!this.isToday()) {
            return null;
        }
        const now = this.nowMinutes();
        const busy = this.roomBookings(roomId).find((b) => this.blockStart(b) <= now && this.blockEnd(b) > now);
        return busy ? { busy: true, label: `Đang họp đến ${busy.stop_label}` } : { busy: false, label: "Đang trống" };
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

    book(roomId, start) {
        const free = this.gapAfter(roomId, start);
        this.props.api.openForm({
            scope: "internal", roomId, date: this.board.date, startTime: hhmm(start), duration: free >= 60 || free < 30 ? 60 : 30,
        });
    }

    onSegmentBook(room, seg) {
        this.book(room.id, Math.ceil(seg.s / 15) * 15);
    }

    // ------------------------------------------------------------------
    // Room configuration (managers only; the server checks again)
    // ------------------------------------------------------------------
    async openRooms() {
        if (this.tpScope.isDestroyed() || this.props.api.openRoomSettings()) { return; }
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

    /** Everything known about a room, as the tooltip of its name. */
    roomInfo(room) {
        const lines = room.details.map((it) => `${it.label}: ${it.value}`);
        return [room.equipment_note && `Thiết bị: ${room.equipment_note}`, ...lines].filter(Boolean).join("\n");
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
            await this.source.load({ silent: true });
            if (this.tpScope.isDestroyed()) { return; }
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._roomsSeq) { return; }
            r.serverError = saveError(err, { verb: "lưu phòng họp" });
        } finally {
            if (this.tpScope.isDestroyed() || seq !== this._roomsSeq) { return; }
            r.busy = false;
        }
    }
}
