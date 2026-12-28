/** @odoo-module */
import { Component, onMounted, onWillDestroy, onWillStart, proxy, useProps, useScope } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { useService } from "@web/core/utils/hooks";
import { uuid } from "@web/core/utils/strings";
import { useSetupAction } from "@web/search/action_hook";
import { TpTime24Field } from "@tp_web_home/inputs/time24";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { TpMeetingParticipantPicker } from "../shared/meeting_participant_picker";
import { withRpcTimeout } from "../shared/rpc_timeout";
import { ScheduleAttachmentDropzone, ScheduleAttachmentList } from "./schedule_attachments";
import { durationLabel, endInfo, fmtDate, hhmm, minutesOf, placeLabel, ScheduleLookup } from "./schedule_shared";

const SCOPES = [
    { key: "internal", icon: "business", title: "Trong công ty", sub: "Đặt phòng họp" },
    { key: "external", icon: "directions_car", title: "Ngoài công ty", sub: "Họp khách hàng · Công tác · Hội thảo" },
];
const DURATIONS = [
    { key: "30", minutes: 30, label: "30 phút" },
    { key: "60", minutes: 60, label: "1 giờ" },
    { key: "90", minutes: 90, label: "1 giờ 30" },
    { key: "120", minutes: 120, label: "2 giờ" },
    { key: "morning", start: "08:00", minutes: 240, label: "Buổi sáng" },
    { key: "afternoon", start: "13:30", minutes: 240, label: "Buổi chiều" },
    { key: "custom", label: "Tùy chỉnh" },
    { key: "days", label: "Nhiều ngày", scope: "external" },
];

export function confirmDialog(dialog, body, { title, confirmLabel, cancelLabel = "Không" }) {
    return new Promise((resolve) => {
        dialog.add(
            ConfirmationDialog,
            { title, body, confirmLabel, cancelLabel, confirm: () => resolve(true), cancel: () => resolve(false) },
            { onClose: () => resolve(false) },
        );
    });
}

/** One booking form for both scopes. The server validates again and decides under the room lock. */
export class ScheduleForm extends Component {
    static template = "tp_personal_tools.ScheduleForm";
    static components = {
        InlineErrors,
        ScheduleAttachmentDropzone,
        ScheduleAttachmentList,
        ScheduleLookup,
        TpMeetingParticipantPicker,
        TpTime24Field,
    };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = withRpcTimeout(useService("orm"));
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.SCOPES = SCOPES;
        this.HOURS = Array.from({ length: 25 }, (_, i) => i);
        this.MINUTES = Array.from({ length: 12 }, (_, i) => i * 5);
        this.fmtDate = fmtDate;
        this.durationLabel = durationLabel;

        const { defaults, eventId = 0 } = this.props.options;
        this.defaults = defaults;
        this.state = proxy({
            form: this._newForm(),
            loading: Boolean(eventId),
            loadError: null,
            rooms: [],
            check: null,
            people: [],
            checking: false,
            busy: false,
            deletingAtt: false,
            attempt: 0,
            serverError: null,
            conflict: null,
            eventStatus: "",
            canManageAttachments: true,
            existingPre: [],
            existingPost: [],
            queuedPre: [],
            queuedPost: [],
            attErrors: [],
        });
        this._baseline = this._snapshot();
        this._token = uuid(); // one token per opened form: a retried save never books twice
        this._checkSeq = 0;
        this._timer = null;

        useSetupAction({
            beforeLeave: async () =>
                !this.dirty() ||
                confirmDialog(this.dialog, "Thông tin đặt lịch đang nhập chưa được lưu. Rời trang sẽ mất nội dung này.", {
                    title: "Rời trang?", confirmLabel: "Rời trang", cancelLabel: "Ở lại",
                }),
            beforeUnload: (ev) => {
                if (this.dirty()) {
                    ev.preventDefault();
                    ev.returnValue = "";
                }
            },
        });
        const unregister = this.props.api.register(() => this.runCheck());
        onWillStart(() => {
            if (eventId) {
                this.loadEvent(eventId);
            }
        });
        onMounted(() => {
            if (!eventId) {
                document.getElementById("tp_sg_title")?.focus({ preventScroll: true });
                this.scheduleCheck(0);
            }
        });
        onWillDestroy(() => {
            unregister();
            this._checkSeq++;
            browser.clearTimeout(this._timer);
        });
    }

    // ------------------------------------------------------------------ state
    _newForm() {
        const o = this.props.options;
        const d = this.defaults;
        const minutes = o.duration || 60;
        return {
            eventId: 0,
            scope: o.scope,
            title: "",
            categories: {
                internal: d.default_category.internal || "",
                external: d.default_category.external || "",
                ...(o.category ? { [o.scope]: o.category } : {}),
            },
            roomId: o.roomId || 0,
            date: o.date || d.today,
            startTime: o.startTime || (o.date && o.date !== d.today ? "09:00" : d.next_start || "09:00"),
            preset: String(minutes),
            customH: 1,
            customM: 0,
            stopDate: "",
            stopTime: "17:30",
            place: "",
            partnerId: 0,
            partnerName: "",
            host: d.my_employee,
            partnerIds: [],
            selection: null,
            summary: null,
            digest: "",
            preparation: "",
            notes: "",
            privacy: "public",
            alarmIds: [],
            writeDate: "",
            recurrency: false,
        };
    }

    async loadEvent(eventId) {
        try {
            const d = await this.orm.silent.call("calendar.event", "tp_schedule_form_data", [eventId]);
            if (this.tpScope.isDestroyed()) { return; }
            if (!d.can_edit) {
                this.state.loadError = {
                    title: "Bạn chỉ xem được lịch này", message: "Chỉ người tạo lịch hoặc người quản lý lịch mới được sửa.",
                };
                return;
            }
            const s = d.schedule;
            const preset = DURATIONS.find((p) => p.minutes === d.duration_minutes && (!p.start || p.start === d.start_time));
            const many = s.scope === "external" && d.stop_date !== d.date;
            Object.assign(this.state.form, {
                eventId: d.id,
                scope: s.scope,
                title: d.title,
                categories: { ...this.state.form.categories, [s.scope]: s.category || this.state.form.categories[s.scope] },
                roomId: d.room_id || 0,
                date: d.date,
                startTime: d.start_time,
                preset: many ? "days" : preset ? preset.key : "custom",
                customH: Math.floor(d.duration_minutes / 60),
                customM: d.duration_minutes % 60,
                stopDate: d.stop_date,
                stopTime: d.stop_time,
                place: s.external_location,
                partnerId: s.partner_unit_id,
                partnerName: s.partner_unit_name,
                host: s.host,
                partnerIds: (d.attendees || []).filter((a) => !a.is_organizer).map((a) => a.partner_id),
                selection: d.participant_selection || null,
                summary: d.participant_summary || null,
                digest: d.participant_summary?.digest || "",
                preparation: s.preparation_note,
                notes: d.notes || "",
                privacy: d.privacy || "public",
                alarmIds: d.alarm_ids || [],
                writeDate: d.write_date || "",
                recurrency: Boolean(d.recurrency),
            });
            this.state.eventStatus = d.status || "";
            this.state.canManageAttachments = Boolean(d.can_manage_attachments ?? d.can_edit);
            this.state.existingPre = d.pre_attachments || [];
            this.state.existingPost = d.post_attachments || [];
            this._baseline = this._snapshot();
            this.scheduleCheck(0);
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.state.loadError = saveError(err, { verb: "mở lịch", write: false });
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.loading = false;
            }
        }
    }

    _snapshot() {
        const { summary: _summary, digest: _digest, writeDate: _writeDate, ...rest } = this.state.form;
        return JSON.stringify(rest);
    }

    dirty() {
        const hasQueued = this.state.queuedPre.length > 0 || this.state.queuedPost.length > 0;
        return !this.state.loading && !this.state.loadError && (this._snapshot() !== this._baseline || hasQueued);
    }

    // ------------------------------------------------------------------ attachments
    preAttachmentItems() {
        return [...this.state.existingPre, ...this.state.queuedPre];
    }

    postAttachmentItems() {
        return [...this.state.existingPost, ...this.state.queuedPost];
    }

    onQueueFiles(stage, files) {
        this.state.attErrors = [];
        const target = stage === "post_meeting" ? this.state.queuedPost : this.state.queuedPre;
        for (const item of files) {
            target.push({ ...item, stage });
        }
    }

    onFileErrors(stage, messages) {
        const loc = stage === "post_meeting" ? "Tài liệu sau cuộc họp" : "Tài liệu chuẩn bị";
        const anchor = stage === "post_meeting" ? "tp_sg_post_docs" : "tp_sg_pre_docs";
        this.state.attErrors = (messages || []).map((message, idx) => ({
            id: anchor,
            label: `Tệp đính kèm (${idx + 1})`,
            location: loc,
            message,
        }));
        this.state.attempt++;
    }

    async onDeleteAttachment(stage, item) {
        if (item.queued) {
            if (stage === "post_meeting") {
                this.state.queuedPost = this.state.queuedPost.filter((f) => f.key !== item.key);
            } else {
                this.state.queuedPre = this.state.queuedPre.filter((f) => f.key !== item.key);
            }
            return;
        }
        if (this.state.deletingAtt || !this.state.form.eventId) {
            return;
        }
        const ok = await confirmDialog(this.dialog, `Xóa tài liệu “${item.name}” khỏi lịch này?`, {
            title: "Xóa tài liệu đính kèm", confirmLabel: "Xóa tệp", cancelLabel: "Giữ lại",
        });
        if (!ok || this.tpScope.isDestroyed()) {
            return;
        }
        this.state.deletingAtt = true;
        this.state.serverError = null;
        try {
            const res = await this.orm.silent.call("calendar.event", "tp_schedule_delete_attachment", [
                this.state.form.eventId,
                item.id,
            ]);
            if (this.tpScope.isDestroyed()) { return; }
            this.state.existingPre = res.pre_attachments || [];
            this.state.existingPost = res.post_attachments || [];
            this.notification.add("Đã xóa tài liệu đính kèm.", { type: "success" });
            this.props.api.refresh();
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.state.serverError = saveError(err, { verb: "xóa tài liệu" });
            this.state.attempt++;
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.deletingAtt = false;
            }
        }
    }

    // ------------------------------------------------------------------ fields
    durations() {
        return DURATIONS.filter((d) => !d.scope || d.scope === this.state.form.scope);
    }

    categories() {
        return this.defaults.categories.filter((c) => c.scope === this.state.form.scope);
    }

    setScope(scope) {
        const f = this.state.form;
        if (f.scope === scope) {
            return;
        }
        f.scope = scope;
        if (scope === "internal" && f.preset === "days") {
            f.preset = "60";
        }
        this.changed();
    }

    setCategory(key) {
        this.state.form.categories[this.state.form.scope] = key;
    }

    setPreset(preset) {
        const f = this.state.form;
        if (preset.key === "custom") {
            const minutes = this.minutes() || 60;
            f.customH = Math.min(24, Math.floor(minutes / 60));
            f.customM = minutes % 60;
        } else if (preset.key === "days") {
            const end = endInfo(f.date, f.startTime, this.minutes());
            f.stopDate = f.stopDate && f.stopDate >= f.date ? f.stopDate : end?.endDate || f.date;
            f.stopTime = f.stopTime || "17:30";
        } else if (preset.start) {
            f.startTime = preset.start;
        }
        f.preset = preset.key;
        this.changed();
    }

    /** Minutes of a same-day booking; multi-day trips use an end date instead. */
    minutes() {
        const f = this.state.form;
        if (f.preset === "custom") {
            return (Number(f.customH) || 0) * 60 + (Number(f.customM) || 0);
        }
        return DURATIONS.find((d) => d.key === f.preset)?.minutes || 0;
    }

    end() {
        const f = this.state.form;
        if (f.preset === "days") {
            return f.stopDate && f.stopTime
                ? { endDate: f.stopDate, endTime: f.stopTime, crosses: f.stopDate !== f.date, label: `Kết thúc lúc ${f.stopTime} ngày ${fmtDate(f.stopDate)}` }
                : null;
        }
        return endInfo(f.date, f.startTime, this.minutes());
    }

    set(key, value, recheck = false) {
        this.state.form[key] = value;
        if (recheck) {
            this.changed();
        }
    }

    onParticipants({ selection, summary, digest }) {
        const f = this.state.form;
        const before = JSON.stringify(f.selection);
        f.selection = selection;
        f.summary = summary;
        f.digest = digest || "";
        if (before !== JSON.stringify(selection)) {
            this.scheduleCheck(400);
        }
    }

    pickHost(item) {
        this.state.form.host = item.data;
        this.scheduleCheck(100);
    }

    async searchHosts(query) {
        const res = await this.orm.silent.call("calendar.event", "tp_meeting_participant_options", [0, "employees", query, 20]);
        return (res?.employees || []).map((e) => ({
            key: e.employee_id, title: e.name, sub: [e.job_title, e.department_name].filter(Boolean).join(" · "), avatar: e.avatar_url, data: e,
        }));
    }

    async searchPartners(query) {
        const rows = await this.orm.silent.call("calendar.event", "tp_schedule_partner_options", [query]);
        return rows.map((r) => ({ key: r.id, title: r.name, data: r }));
    }

    pickPartner(item) {
        Object.assign(this.state.form, { partnerId: item.data.id, partnerName: item.data.name });
    }

    onPartnerText(text) {
        Object.assign(this.state.form, { partnerId: 0, partnerName: text });
    }

    room() {
        return this.state.rooms.find((r) => r.id === this.state.form.roomId);
    }

    roomOption(room) {
        const state = room.is_available ? "✓ Còn trống" : "⚠ Đã có lịch";
        return `${state} · ${room.name} (${room.capacity} người${room.location ? " · " + placeLabel(room.location) : ""})`;
    }

    changed() {
        this._checkSeq++;
        this.state.check = null;
        this.state.conflict = null;
        this.scheduleCheck(300);
    }

    // ------------------------------------------------------------------ live check
    scheduleCheck(delay) {
        browser.clearTimeout(this._timer);
        this._timer = browser.setTimeout(() => this.runCheck(), delay);
    }

    slotVals() {
        const f = this.state.form;
        const slot = { event_id: f.eventId, date: f.date, start_time: f.startTime, duration_minutes: this.minutes() };
        if (f.preset === "days") {
            Object.assign(slot, { stop_date: f.stopDate, stop_time: f.stopTime });
        }
        return slot;
    }

    slotOk() {
        const f = this.state.form;
        if (!f.date || Number.isNaN(minutesOf(f.startTime))) {
            return false;
        }
        if (f.preset === "days") {
            return Boolean(f.stopDate) && !Number.isNaN(minutesOf(f.stopTime)) && `${f.stopDate}T${f.stopTime}` > `${f.date}T${f.startTime}`;
        }
        return this.minutes() > 0 && this.minutes() <= 1440;
    }

    async runCheck() {
        if (this.tpScope.isDestroyed() || this.state.busy || this.state.loading || !this.slotOk()) { return; }
        const f = this.state.form;
        const seq = ++this._checkSeq;
        this.state.checking = true;
        try {
            const res = await this.orm.silent.call("calendar.event", "tp_schedule_form_check", [{
                ...this.slotVals(),
                room_id: f.scope === "internal" ? f.roomId : 0,
                participant_selection: f.selection,
                schedule: { scope: f.scope, host_employee_id: f.host?.employee_id || 0 },
            }]);
            if (this.tpScope.isDestroyed() || seq !== this._checkSeq) { return; }
            this.state.check = res.slot;
            this.state.people = res.people;
            if (res.rooms.length) {
                this.state.rooms = res.rooms;
            }
        } catch (err) {
            if (this.tpScope.isDestroyed() || seq !== this._checkSeq) { return; }
            this.state.check = { error: saveError(err, { verb: "kiểm tra lịch", write: false }).message };
        } finally {
            if (!this.tpScope.isDestroyed() && seq === this._checkSeq) {
                this.state.checking = false;
            }
        }
    }

    applySuggestion(s) {
        Object.assign(this.state.form, { roomId: s.room_id, date: s.date, startTime: s.start_time });
        this.changed();
    }

    // ------------------------------------------------------------------ save
    fieldErrors() {
        if (!this.state.attempt) {
            return [];
        }
        const f = this.state.form;
        const errors = [...this.state.attErrors];
        const add = (id, label, message) => errors.push({ id, label, location: "Thông tin lịch", message });
        if (!f.title.trim()) {
            add("tp_sg_title", "Nội dung", "Vui lòng nhập nội dung họp / công tác.");
        }
        if (!f.date) {
            add("tp_sg_date", "Ngày", "Vui lòng chọn ngày.");
        }
        if (Number.isNaN(minutesOf(f.startTime))) {
            add("tp_sg_start", "Giờ bắt đầu", "Vui lòng chọn giờ bắt đầu.");
        }
        if (f.preset === "days") {
            if (!f.stopDate || Number.isNaN(minutesOf(f.stopTime))) {
                add("tp_sg_stop", "Kết thúc", "Vui lòng chọn ngày và giờ kết thúc.");
            } else if (!errors.length && !this.slotOk()) {
                add("tp_sg_stop", "Kết thúc", "Thời gian kết thúc phải sau thời gian bắt đầu.");
            }
        } else if (!(this.minutes() > 0) || this.minutes() > 1440) {
            add("tp_sg_duration", "Thời lượng", "Thời lượng phải lớn hơn 0 và tối đa 24 giờ.");
        }
        if (f.scope === "internal" && !f.roomId) {
            add("tp_sg_room", "Phòng họp", "Vui lòng chọn phòng họp.");
        }
        return errors;
    }

    async submit() {
        if (this.state.busy || this.state.loading) {
            return; // double click: the first request is still running
        }
        this.state.attErrors = [];
        this.state.attempt++;
        this.state.serverError = null;
        if (this.fieldErrors().length) {
            return;
        }
        const f = this.state.form;
        const external = f.scope === "external";
        const attachments = [...this.state.queuedPre, ...this.state.queuedPost].map((item) => ({
            stage: item.stage,
            name: item.name,
            mimetype: item.mimetype,
            base64: item.base64,
        }));
        this.state.busy = true;
        this._checkSeq++;
        this.state.checking = false;
        let saved = false;
        try {
            const res = await this.orm.silent.call("calendar.event", "tp_schedule_save", [
                {
                    ...this.slotVals(),
                    title: f.title.trim(),
                    room_id: external ? 0 : f.roomId,
                    partner_ids: f.partnerIds,
                    participant_selection: f.selection,
                    participant_digest: f.digest,
                    notes: f.notes,
                    privacy: f.privacy,
                    alarm_ids: f.alarmIds,
                    expected_write_date: f.writeDate,
                    attachments,
                    schedule: {
                        scope: f.scope,
                        category: f.categories[f.scope],
                        external_location: external ? f.place.trim() : "",
                        partner_unit_id: external ? f.partnerId : 0,
                        partner_unit_name: external ? f.partnerName.trim() : "",
                        host_employee_id: f.host?.employee_id || 0,
                        preparation_note: f.preparation,
                    },
                },
                this._token,
            ]);
            if (this.tpScope.isDestroyed()) { return; }
            if (!res.ok) {
                this.state.conflict = res.conflict;
                this.state.check = { available: false, conflict: res.conflict, suggestions: res.suggestions };
                this.state.attempt++;
                return;
            }
            saved = true;
            this.state.queuedPre = [];
            this.state.queuedPost = [];
            this.notification.add(f.eventId ? "Đã cập nhật lịch." : external ? "Đã đặt lịch ngoài công ty." : "Đã đặt phòng họp.", { type: "success" });
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.state.serverError = saveError(err, { verb: f.eventId ? "lưu lịch" : "đặt lịch" });
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.busy = false;
            }
        }
        if (saved) {
            this._baseline = this._snapshot();
            this.props.onClose(true);
        }
    }

    async close() {
        if (this.dirty()) {
            const ok = await confirmDialog(this.dialog, "Thông tin đặt lịch đang nhập chưa được lưu.", {
                title: "Đóng biểu mẫu?", confirmLabel: "Đóng, bỏ nội dung", cancelLabel: "Tiếp tục nhập",
            });
            if (!ok || this.tpScope.isDestroyed()) { return; }
        }
        this.props.onClose(false);
    }

    onKeydown(ev) {
        if (ev.key === "Escape" && !ev.defaultPrevented) {
            ev.stopPropagation();
            this.close();
        }
    }
}
