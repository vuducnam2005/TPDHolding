import { Component, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { AdminEditDayDialog, AdminEditSheetRowDialog } from "../admin_edit";
import { cellNote, downloadBase64, formatDate, lateText, readStore, stepPeriod, writeStore } from "../common";
import { useAttendanceLive } from "../live";
import { AttPager, PersonDialog } from "../parts";

const STORE_KEY = "tp_hr_attendance.sheet";
const MODES = [["day", "Ngày"], ["week", "Tuần"], ["month", "Tháng"]];
const DAY_STATES = [
    ["", "Tất cả tình trạng"],
    ["attention", "Cần kiểm tra / thiếu giờ"],
    ["out_recorded", "Đủ vào/ra"],
    ["working", "Đang làm"],
    ["missing", "Thiếu giờ vào/ra"],
    ["review", "Cần kiểm tra"],
    ["absent", "Vắng theo lịch"],
    ["leave", "Nghỉ đã xác nhận"],
    ["no_punch", "Chưa chấm công"],
    ["rest", "Nghỉ theo lịch"],
    ["no_source", "Chưa có dữ liệu"],
];

export class AttendanceBoard extends Component {
    static template = "tp_hr_attendance.Board";
    static components = { AttPager, InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.ui = useService("ui");
        const saved = readStore(STORE_KEY);
        const params = this.props.action?.params || {};
        const period = params.from && params.to ? { mode: "range", from: params.from, to: params.to } : {};
        const initDept = saved.department || "";
        const initUnit = saved.unitScope || "";
        this.state = proxy({
            mode: ["day", "week", "month"].includes(saved.mode) ? saved.mode : "day",
            date: "",
            from: "",
            to: "",
            draftUnitScope: initUnit,
            draftDepartment: initDept,
            draftSearch: "",
            draftState: "",
            unitScope: initUnit,
            department: initDept,
            search: "",
            dayState: "",
            page: 1,
            pageSize: saved.pageSize || 100,
            mobileFilterOpen: false,
            mobileView: "cards",
            ...period,
            loading: true,
            refreshing: false,
            exporting: false,
            clearingNotes: {},
            serverError: null,
            attempt: 0,
            data: null,
            liveStatus: { phase: "idle", receivedClock: "", updatedAtMs: 0, serverOffsetMs: 0 },
        });
        this.modes = MODES;
        this.cellNote = cellNote;
        this.formatDate = formatDate;
        this.lateText = lateText;
        this.request = 0;
        this.live = useAttendanceLive({
            refresh: () => (this.state.loading || this.state.refreshing || this.state.exporting ? false : this.load({ silent: true })),
            relevant: (payload) => {
                const data = this.data;
                const dates = payload.dates || [];
                return Boolean(data) && (
                    !dates.length
                    || dates.some((day) => day >= data.start && day <= data.end)
                    || Boolean(payload.health && payload.health !== data.source?.health)
                );
            },
            onEvent: (payload) => {
                this.state.liveStatus = {
                    ...this.state.liveStatus,
                    phase: "processing",
                    receivedClock: payload?.received_clock || this.state.liveStatus?.receivedClock || "",
                };
            },
        });

        onWillStart(() => this.load());
        onWillUnmount(() => {
            this.request++;
        });
    }

    get data() {
        return this.state.data;
    }
    get dayStates() {
        const hasLeave = Boolean(this.data?.has_leave_source);
        return DAY_STATES.filter(([key]) => key !== "leave" || hasLeave);
    }
    get visibleDepartments() {
        const all = this.data?.departments || [];
        const scope = String(this.state.draftUnitScope || "");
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
    onDraftUnitChange(ev) {
        this.state.draftUnitScope = ev.target.value;
        if (this.state.draftDepartment) {
            const stillValid = this.visibleDepartments.some(
                (d) => String(d.id) === String(this.state.draftDepartment)
            );
            if (!stillValid) {
                this.state.draftDepartment = "";
            }
        }
    }
    get hasPendingFilterDiff() {
        return (
            String(this.state.draftUnitScope || "") !== String(this.state.unitScope || "") ||
            String(this.state.draftDepartment || "") !== String(this.state.department || "") ||
            this.state.draftSearch.trim() !== this.state.search ||
            this.state.draftState !== this.state.dayState
        );
    }
    get appliedChips() {
        const chips = [];
        if (this.state.unitScope) {
            const unit = (this.data?.units || []).find((u) => String(u.key) === String(this.state.unitScope));
            chips.push({ key: "unit", label: `Đơn vị: ${unit ? unit.label : this.state.unitScope}` });
        }
        if (this.state.department) {
            const dept = (this.data?.departments || []).find((d) => String(d.id) === String(this.state.department));
            chips.push({ key: "department", label: `Phòng: ${dept ? (this.state.unitScope ? (dept.local_name || dept.name) : dept.name) : this.state.department}` });
        }
        if (this.state.search) {
            chips.push({ key: "search", label: `Tìm: ${this.state.search}` });
        }
        if (this.state.dayState) {
            const st = DAY_STATES.find(([k]) => k === this.state.dayState);
            chips.push({ key: "state", label: `Tình trạng: ${st ? st[1] : this.state.dayState}` });
        }
        return chips;
    }
    get groups() {
        const groups = new Map();
        for (const row of this.data?.rows || []) {
            const key = row.department_id || 0;
            if (!groups.has(key)) {
                groups.set(key, { id: key, name: row.department || "Chưa có phòng ban", rows: [] });
            }
            groups.get(key).rows.push(row);
        }
        return [...groups.values()];
    }
    cellTitle(cell, row = null) {
        const base = `${this.formatDate(cell.date)} · ${cell.label || ""}`;
        const extras = [];
        if (cell.cleared) {
            extras.push("Admin hệ thống đã xóa công");
        }
        if (cell.day_note) {
            extras.push(cell.day_note.replaceAll("\n", " · "));
        }
        const text = extras.length ? `${base} · ${extras.join(" · ")}` : base;
        return row && this.canEditCell(row, cell) ? `${text} · Bấm để sửa / xóa` : text;
    }
    /** DEC-068 / DEC-076: System Admins edit any past/today cell, including their own (server flags; RPC re-checks). */
    canEditCell(row, cell) {
        return Boolean(this.data?.can_admin_edit && row.can_edit && cell.state !== "future");
    }
    canEditRow(row) {
        return Boolean(this.data?.can_admin_edit && row.can_edit);
    }
    isClearingNote(employeeId) {
        return Boolean(this.state.clearingNotes[employeeId]);
    }
    openRowEditor(row, focusField = "") {
        if (!this.canEditRow(row) || !this.data) {
            return;
        }
        this.dialog.add(AdminEditSheetRowDialog, {
            employee: { id: row.id, name: row.name, code: row.code },
            dateFrom: this.data.start,
            dateTo: this.data.end,
            focusField,
            onSaved: () => this.load({ silent: true }),
        });
    }
    onRowCellKeydown(ev, row, focusField = "") {
        if ((ev.key === "Enter" || ev.key === " ") && this.canEditRow(row)) {
            ev.preventDefault();
            this.openRowEditor(row, focusField);
        }
    }
    async clearRowNote(row) {
        if (!this.canEditRow(row) || !this.data || this.state.clearingNotes[row.id]) {
            return;
        }
        this.state.clearingNotes[row.id] = true;
        this.state.serverError = null;
        try {
            await this.orm.call("tp.hr.attendance.sheet.override", "tp_admin_clear_sheet_note", [
                row.id,
                this.data.start,
                this.data.end,
            ]);
            row.note = "";
            this.notification.add(`Đã xóa ghi chú của ${row.name}.`, { type: "success" });
            await this.load({ silent: true });
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "xóa ghi chú" });
            this.state.attempt++;
        } finally {
            delete this.state.clearingNotes[row.id];
        }
    }
    editCell(row, cell) {
        if (!this.canEditCell(row, cell)) {
            return;
        }
        const refresh = () => this.load({ silent: true });
        this.dialog.add(AdminEditDayDialog, {
            employee: { id: row.id, name: row.name, code: row.code },
            workDate: cell.date,
            currentIn: cell.in || "",
            currentOut: cell.out || "",
            onSaved: refresh,
            onDeleted: refresh,
        });
    }
    onCellKeydown(ev, row, cell) {
        if ((ev.key === "Enter" || ev.key === " ") && this.canEditCell(row, cell)) {
            ev.preventDefault();
            this.editCell(row, cell);
        }
    }
    /** Follows the loaded data, so a mode switch never renders day rows in the period table (or back). */
    get isDay() {
        return (this.data ? this.data.mode : this.state.mode) === "day";
    }
    get title() {
        const data = this.data;
        if (!data) {
            return "";
        }
        if (this.isDay) {
            return data.start === data.today ? `Hôm nay · ${data.period_label}` : data.period_label;
        }
        return data.period_label;
    }

    params() {
        return {
            mode: this.state.mode,
            date: this.state.date,
            from: this.state.from,
            to: this.state.to,
            unit_scope: this.state.unitScope,
            department_id: Number(this.state.department) || 0,
            search: this.state.search,
            state: this.state.dayState,
            page: this.state.page,
            page_size: this.state.pageSize,
        };
    }

    /** ``silent``: automatic refresh — no loading indicator, and a failure keeps the rows already shown. */
    async load({ silent = false } = {}) {
        const request = ++this.request;
        this.state[silent ? "refreshing" : "loading"] = true;
        if (!silent) {
            this.state.serverError = null;
        }
        try {
            const orm = silent ? this.orm.silent : this.orm;
            const data = await orm.call("tp.hr.attendance.day", "tp_sheet", [this.params()]);
            if (request !== this.request) {
                return;
            }
            const offsetMs = typeof data.source?.server_now_ts === "number" && data.source.server_now_ts
                ? data.source.server_now_ts - Date.now()
                : 0;
            Object.assign(this.state, {
                data,
                date: data.date,
                page: data.page,
                pageSize: data.page_size,
                serverError: null,
                liveStatus: {
                    phase: "updated",
                    receivedClock: this.state.liveStatus?.receivedClock || data.source?.gateway?.last_event_clock || "",
                    updatedAtMs: data.source?.updated_ts || Date.now(),
                    serverOffsetMs: offsetMs,
                },
            });
            if (data.mode === "range") {
                Object.assign(this.state, { from: data.start, to: data.end });
            }
            writeStore(STORE_KEY, { mode: data.mode === "range" ? "day" : data.mode, unitScope: this.state.unitScope, department: this.state.department, pageSize: data.page_size });
            this.live.loaded();
        } catch (error) {
            if (request === this.request && !silent) {
                this.state.serverError = saveError(error, { verb: "tải bảng chấm công" });
                this.state.attempt++;
            }
        } finally {
            if (request === this.request) {
                this.state.loading = false;
                this.state.refreshing = false;
                this.live.flush();
            }
        }
    }

    reset(changes) {
        Object.assign(this.state, { page: 1 }, changes);
        return this.load();
    }
    setMode(mode) {
        let anchor = this.state.mode === "range" ? this.state.from : this.state.date;
        const today = this.data?.today || "";
        if (
            this.state.mode === "month" &&
            (mode === "week" || mode === "day") &&
            today &&
            (!anchor || anchor.slice(0, 7) === today.slice(0, 7))
        ) {
            anchor = today;
        }
        return this.reset({ mode, date: anchor || "" });
    }
    step(delta) {
        return this.reset(stepPeriod(this.state.mode, this.data, delta));
    }
    goToday() {
        return this.reset({ mode: this.state.mode === "range" ? "day" : this.state.mode, date: this.data?.today || "" });
    }
    onDate(ev) {
        if (ev.target.value) {
            return this.reset({ date: ev.target.value });
        }
    }
    onMonth(ev) {
        if (ev.target.value) {
            return this.reset({ date: `${ev.target.value}-01` });
        }
    }
    onRange(key, ev) {
        const value = ev.target.value;
        if (!value) {
            return;
        }
        const changes = { [key]: value };
        const from = key === "from" ? value : this.state.from;
        const to = key === "to" ? value : this.state.to;
        if (to < from) {
            changes[key === "from" ? "to" : "from"] = value;
        }
        return this.reset(changes);
    }
    openRange() {
        if (this.state.mode === "range") {
            return;
        }
        const from = this.data?.start || this.state.date;
        return this.reset({ mode: "range", from, to: this.data?.end || from });
    }
    applyFilters() {
        return this.reset({
            unitScope: this.state.draftUnitScope,
            department: this.state.draftDepartment,
            search: this.state.draftSearch.trim(),
            dayState: this.state.draftState,
            mobileFilterOpen: false,
        });
    }
    onFilterKeydown(ev) {
        if (ev.key === "Enter") {
            ev.preventDefault();
            this.applyFilters();
        } else if (ev.key === "Escape" && this.state.mobileFilterOpen) {
            this.state.mobileFilterOpen = false;
        }
    }
    removeChip(key) {
        if (key === "unit") {
            Object.assign(this.state, { draftUnitScope: "", unitScope: "", draftDepartment: "", department: "" });
        } else if (key === "department") {
            Object.assign(this.state, { draftDepartment: "", department: "" });
        } else if (key === "search") {
            Object.assign(this.state, { draftSearch: "", search: "" });
        } else if (key === "state") {
            Object.assign(this.state, { draftState: "", dayState: "" });
        }
        this.state.page = 1;
        return this.load();
    }
    clearFilters() {
        return this.reset({
            draftUnitScope: "",
            draftDepartment: "",
            draftSearch: "",
            draftState: "",
            unitScope: "",
            department: "",
            search: "",
            dayState: "",
            mobileFilterOpen: false,
        });
    }
    setPage(page) {
        this.state.page = page;
        return this.load();
    }
    setSize(size) {
        return this.reset({ pageSize: size });
    }

    openPerson(row) {
        const params = this.isDay
            ? { employee_id: row.id, mode: "day", date: this.data.start }
            : { employee_id: row.id, mode: "range", from: this.data.start, to: this.data.end };
        this.dialog.add(PersonDialog, { params, onChanged: () => this.load({ silent: true }) });
    }
    get hasAiAssistant() {
        return Boolean(this.env.services?.tp_ai_assistant);
    }
    openAiAssistant() {
        this.env.services?.tp_ai_assistant?.toggleDrawer({
            surface: "attendance",
            pageContext: {
                view: "board",
                mode: this.state.mode,
                date: this.state.date,
                from: this.state.from,
                to: this.state.to,
            },
        });
    }
    async exportSheet() {
        if (this.state.exporting || !this.data) {
            return;
        }
        this.state.exporting = true;
        this.state.serverError = null;
        try {
            downloadBase64(await this.orm.call("tp.hr.attendance.day", "tp_export_sheet", [this.params()]));
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "xuất bảng chấm công" });
            this.state.attempt++;
        } finally {
            this.state.exporting = false;
            this.live.flush();
        }
    }
}

registry.category("actions").add("tp_hr_attendance.board", AttendanceBoard);
