/** @odoo-module */
import { Component, proxy, useProps, useScope } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { useService } from "@web/core/utils/hooks";
import { uuid } from "@web/core/utils/strings";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { withRpcTimeout } from "../shared/rpc_timeout";
import { confirmDialog } from "./schedule_form";
import { placeLabel, ScheduleFilters, useScheduleData } from "./schedule_shared";

// MEETING-SCHEDULE-GOV-001 — "Cài đặt" (Admin tối cao, Admin hệ thống): the meeting rooms, and the
// information fields every room carries. Both pages read one answer; the server checks each call.

const plain = (text) => String(text || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").replace(/đ/gi, "d").toLowerCase();

class MoveButtons extends Component {
    static template = "tp_personal_tools.ScheduleMoveButtons";
    props = useProps();
}

/** List + one editor dialog: what the two pages of "Cài đặt" have in common. */
class SettingsPage extends Component {
    static components = { InlineErrors, MoveButtons, ScheduleFilters };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.placeLabel = placeLabel;
        this.orm = withRpcTimeout(useService("orm"));
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.state = proxy({
            edit: null,
            errors: [],
            serverError: null,
            attempt: 0,
            busy: false,
            listError: null,
            gcalBusy: false,
            gcalResult: null,
            gcalError: null,
        });
        this._baseline = "";
        this._token = "";
        this.source = useScheduleData({
            api: this.props.api,
            model: "tp.meeting.room",
            method: "tp_room_settings",
            params: () => ({}),
        });
    }

    matches(...texts) {
        return plain(texts.join(" ")).includes(plain(this.props.params.q).trim());
    }

    filter(change) {
        Object.assign(this.props.params, change);
    }

    open(edit) {
        Object.assign(this.state, { edit, errors: [], serverError: null, attempt: 0, busy: false, listError: null });
        this._baseline = JSON.stringify(edit);
        this._token = uuid(); // a retried save never adds the same room twice
        browser.setTimeout(() => document.getElementById("tp_sg_set_first")?.focus({ preventScroll: true }), 60);
    }

    async close() {
        if (JSON.stringify(this.state.edit) !== this._baseline) {
            const ok = await confirmDialog(this.dialog, "Thông tin đang nhập chưa được lưu.", {
                title: "Đóng biểu mẫu?", confirmLabel: "Đóng, bỏ nội dung", cancelLabel: "Tiếp tục nhập",
            });
            if (!ok || this.tpScope.isDestroyed()) { return; }
        }
        this.state.edit = null;
    }

    onKeydown(ev) {
        if (ev.key === "Escape" && !ev.defaultPrevented) {
            ev.stopPropagation();
            this.close();
        }
    }

    /** One write, then the list is read again. An error shows in the form, or above the list. */
    async write(method, args, { verb, done = "", target = "listError" }) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state[target] = null;
        try {
            await this.orm.call("tp.meeting.room", method, args);
            if (this.tpScope.isDestroyed()) { return; }
            if (target === "serverError") {
                this.state.edit = null;
            }
            if (done) {
                this.notification.add(done, { type: "success" });
            }
            await this.source.load({ silent: true });
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.state[target] = saveError(err, { verb });
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.busy = false;
            }
        }
    }

    /** Send the form when the browser finds nothing wrong; the server has the last word. */
    async submit(errors, method, args, options) {
        this.state.attempt++;
        this.state.errors = errors;
        this.state.serverError = null;
        if (!errors.length) {
            await this.write(method, args, { ...options, target: "serverError" });
        }
    }
}

export class ScheduleRoomSettings extends SettingsPage {
    static template = "tp_personal_tools.ScheduleRoomSettings";

    options() {
        const rooms = this.source.state.data?.rooms || [];
        return { locations: [...new Set(rooms.map((r) => r.location).filter(Boolean))].sort() };
    }

    rooms() {
        const { room_state, location } = this.props.params;
        return this.source.state.data.rooms.filter(
            (r) =>
                (!room_state || r.active === (room_state === "active")) &&
                (!location || r.location === location) &&
                this.matches(r.name, r.code, r.location, r.equipment_note, ...r.details.map((d) => d.value)),
        );
    }

    /** Order is changed on the whole list only: a filtered neighbour is not the real one. */
    canMove(room, step) {
        const { room_state, location, q } = this.props.params;
        const active = this.source.state.data.rooms.filter((r) => r.active);
        const at = active.findIndex((r) => r.id === room.id);
        return !this.state.busy && !room_state && !location && !q && at >= 0 && Boolean(active[at + step]);
    }

    move(room, step) {
        return this.write("tp_room_settings_move", [room.id, step], { verb: "đổi thứ tự phòng" });
    }

    fields() {
        return this.source.state.data.fields.filter((f) => f.active);
    }

    edit(room = null) {
        const values = {};
        for (const field of this.fields()) {
            const value = room?.values[field.key] ?? false;
            values[field.key] = field.type === "boolean" ? Boolean(value) : value === false ? "" : String(value);
            if (field.type === "float") {
                values[field.key] = values[field.key].replace(".", ",");
            }
        }
        const { id = 0, name = "", code = "", location = "", capacity = 10, equipment_note = "", active = true, upcoming = 0 } = room || {};
        this.open({ id, name, code, location, capacity, equipment_note, active, upcoming, wasActive: active, values });
    }

    async testAndRetryGcal() {
        if (this.state.gcalBusy) {
            return;
        }
        this.state.gcalBusy = true;
        this.state.gcalError = null;
        this.state.gcalResult = null;
        try {
            const res = await this.orm.call("tp.meeting.room", "tp_room_settings_gcal_test_retry", []);
            if (this.tpScope.isDestroyed()) {
                return;
            }
            this.state.gcalResult = res;
            if (res?.status && this.source.state.data) {
                this.source.state.data.google_calendar = res.status;
            }
            if (res?.ok) {
                this.notification.add(res.message || "Đã kiểm tra kết nối Google Calendar.", { type: "success" });
            } else {
                this.state.gcalError = saveError(new Error(res?.message || "Chưa kết nối được Google Calendar."), {
                    verb: "kiểm tra kết nối Google Calendar",
                });
            }
        } catch (err) {
            if (this.tpScope.isDestroyed()) {
                return;
            }
            this.state.gcalError = saveError(err, { verb: "kiểm tra kết nối Google Calendar" });
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.gcalBusy = false;
            }
        }
    }

    async save() {
        const { id, upcoming, wasActive, ...vals } = this.state.edit;
        const errors = [];
        const need = (ok, field, label, message) => ok || errors.push({ id: field, label, location: "Phòng họp", message });
        need(vals.name.trim(), "tp_sg_set_first", "Tên phòng", "Vui lòng nhập tên phòng họp.");
        need(vals.code.trim(), "tp_sg_set_code", "Mã phòng", "Vui lòng nhập mã phòng (ví dụ: PH-T3-01).");
        need(Number.isInteger(+vals.capacity) && +vals.capacity >= 1, "tp_sg_set_capacity", "Sức chứa", "Sức chứa phải là số nguyên từ 1 người trở lên.");
        if (!errors.length && wasActive && !vals.active && upcoming) {
            const ok = await confirmDialog(
                this.dialog,
                `Phòng “${vals.name}” còn ${upcoming} lịch sắp tới. Các lịch này vẫn được giữ, nhưng không ai đặt thêm được phòng này.`,
                { title: "Ngừng dùng phòng?", confirmLabel: "Ngừng dùng", cancelLabel: "Quay lại" },
            );
            if (!ok || this.tpScope.isDestroyed()) { return; }
        }
        await this.submit(errors, "tp_room_settings_save", [id, { ...vals, capacity: +vals.capacity }, this._token], {
            verb: "lưu phòng họp",
            done: id ? "Đã cập nhật phòng họp." : "Đã thêm phòng họp.",
        });
    }
}

export class ScheduleFieldSettings extends SettingsPage {
    static template = "tp_personal_tools.ScheduleFieldSettings";

    fields() {
        return this.source.state.data.fields.filter((f) => this.matches(f.label, f.type_label, ...f.options.map((o) => o.label)));
    }

    canMove(field, step) {
        const all = this.source.state.data.fields;
        return !this.state.busy && !this.props.params.q && Boolean(all[all.findIndex((f) => f.key === field.key) + step]);
    }

    move(field, step) {
        return this.write("tp_room_field_move", [field.key, step], { verb: "đổi thứ tự trường thông tin" });
    }

    edit(field = null) {
        const { key = "", label = "", type = "char", options = [], shown = true, active = true } = field || {};
        this.open({ key, label, type, shown, active, options: options.map((o, i) => ({ ...o, id: i })) });
        this._optionId = options.length;
        if (!options.length) {
            this.addOption();
            this._baseline = JSON.stringify(this.state.edit);
        }
    }

    addOption() {
        this.state.edit.options.push({ id: this._optionId++, key: "", label: "" });
    }

    removeOption(option) {
        this.state.edit.options = this.state.edit.options.filter((o) => o.id !== option.id);
    }

    async save() {
        const { key, label, type, shown, active, options } = this.state.edit;
        const errors = [];
        if (!label.trim()) {
            errors.push({ id: "tp_sg_set_first", label: "Tên trường", location: "Trường thông tin", message: "Vui lòng nhập tên trường thông tin." });
        }
        if (type === "selection" && !options.some((o) => o.label.trim())) {
            errors.push({ id: "tp_sg_set_options", label: "Các lựa chọn", location: "Trường thông tin", message: "Danh sách chọn cần ít nhất một lựa chọn." });
        }
        const vals = { label, type, shown, active, options: options.map((o) => ({ key: o.key, label: o.label })) };
        await this.submit(errors, "tp_room_field_save", [key, vals], {
            verb: "lưu trường thông tin",
            done: key ? "Đã cập nhật trường thông tin." : "Đã thêm trường thông tin.",
        });
    }

    async remove(field) {
        const body = field.used
            ? `Thông tin đã nhập ở ${field.used} phòng sẽ mất và không khôi phục được. Nếu chỉ muốn ẩn, hãy bấm Sửa rồi bỏ chọn “Đang dùng”.`
            : "Chưa phòng nào nhập thông tin này.";
        const ok = await confirmDialog(this.dialog, body, { title: `Xóa trường “${field.label}”?`, confirmLabel: "Xóa trường", cancelLabel: "Không xóa" });
        if (!ok || this.tpScope.isDestroyed()) { return; }
        await this.write("tp_room_field_delete", [field.key], { verb: "xóa trường thông tin", done: "Đã xóa trường thông tin." });
    }
}
