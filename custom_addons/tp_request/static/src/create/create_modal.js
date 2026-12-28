/** @odoo-module **/
import { Component, onMounted, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { askUnsavedChoice } from "@tp_web_home/back/back_navigation";
import { TpTime24Field } from "@tp_web_home/inputs/time24";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import {
    TpRequestCustomFields,
    collectCustomFieldErrors,
    defaultCustomValues,
} from "../custom_fields/custom_fields";
import { formatFileSize } from "../prefs";
import { TpRequestAdminPicker } from "../route/admin_picker";

function todayLocalIso() {
    const d = new Date();
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

function makeSubmitKey() {
    return `tp_${Date.now()}_${Math.random().toString(36).slice(2, 10)}`;
}

function emptyFormState() {
    return {
        title: "",
        description: "",
        priority: "normal",
        needed_date: "",
        project_id: "",
        follower_user_ids: [],
        equipment_id: "",
        equipment_category_id: "",
        equipment_quantity: 1,
        equipment_desired_spec: "",
        equipment_issue_detail: "",
        it_category: "",
        it_device_id: "",
        it_urgency_impact: "self",
        att_work_date: "",
        att_requested_in: "08:30",
        att_requested_out: "17:00",
        leave_kind: "annual",
        leave_unit: "full_day",
        leave_date_from: "",
        leave_date_to: "",
        leave_days_count: 1,
        leave_handover_employee_id: "",
        leave_handover_note: "",
        late_date: "",
        late_expected_time: "09:00",
        trip_destination: "",
        trip_transport: "",
        expense_kind: "advance",
        requested_amount: "",
        beneficiary_note: "",
    };
}

export class TpRequestCreateModal extends Component {
    static template = "tp_request.CreateModal";
    static components = { InlineErrors, TpTime24Field, TpRequestAdminPicker, TpRequestCustomFields };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.tpIdentity = this.env.services?.tp_identity || null;
        this.formatFileSize = formatFileSize;

        this.state = proxy({
            loading: true,
            step: "pick", // 'pick' | 'form'
            bootstrap: null,
            typeQuery: "",
            categoryFilter: "all",
            followerQuery: "",
            selectedType: null,
            preview: null,
            previewLoading: false,
            routeChoice: { admin_user_ids: [], system_admin: false },
            submitting: false,
            uploading: false,
            attempt: 0,
            fieldErrors: [],
            serverError: null,
            clientSubmitKey: "",
            initialSnapshot: "",
            form: emptyFormState(),
            customValues: {},
            attachments: [],
        });

        this._dirtyReported = false;
        this._beforeUnload = (ev) => {
            if (this.isDirty) {
                ev.preventDefault();
                ev.returnValue = "";
            }
        };
        this._onKeyDown = (ev) => {
            if (ev.key === "Escape" && !this.state.submitting) {
                ev.preventDefault();
                this.close();
            }
        };

        onWillStart(() => this.loadBootstrap());
        useSetupAction({
            beforeLeave: async () => await this.guardLeave(),
        });
        onMounted(() => {
            window.addEventListener("beforeunload", this._beforeUnload);
            window.addEventListener("keydown", this._onKeyDown);
            this._reportDirty();
        });
        onWillUnmount(() => {
            window.removeEventListener("beforeunload", this._beforeUnload);
            window.removeEventListener("keydown", this._onKeyDown);
            this.props.onDirtyChange?.(false);
        });
    }

    _currentSnapshot() {
        return JSON.stringify({ form: this.state.form, customValues: this.state.customValues });
    }

    avatarUrl(url) {
        return this.tpIdentity && url ? this.tpIdentity.versionedUrl(url) : (url || "");
    }

    get isDirty() {
        if (this.state.step !== "form" || !this.state.initialSnapshot) {
            return false;
        }
        return this.state.attachments.length > 0 || this._currentSnapshot() !== this.state.initialSnapshot;
    }

    _reportDirty() {
        const dirty = this.isDirty;
        if (dirty !== this._dirtyReported) {
            this._dirtyReported = dirty;
            this.props.onDirtyChange?.(dirty);
        }
    }

    async loadBootstrap() {
        this.state.loading = true;
        this.state.serverError = null;
        try {
            const data = await this.orm.call("tp.request", "tp_create_bootstrap", []);
            this.state.bootstrap = data;
            if (this.props.initialTypeId) {
                const found = (data.types || []).find((t) => t.id === Number(this.props.initialTypeId));
                if (found) {
                    await this.selectType(found);
                }
            }
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "tải biểu mẫu đề nghị", write: false });
        } finally {
            this.state.loading = false;
        }
    }

    get filteredTypes() {
        const all = this.state.bootstrap?.types || [];
        const q = (this.state.typeQuery || "").trim().toLowerCase();
        const cat = this.state.categoryFilter || "all";
        return all.filter((t) => {
            if (cat !== "all" && t.category !== cat) {
                return false;
            }
            if (!q) {
                return true;
            }
            const hay = `${t.name} ${t.code} ${t.description || ""} ${t.category_label || ""}`.toLowerCase();
            return hay.includes(q);
        });
    }

    get favoriteTypes() {
        return this.filteredTypes.filter((t) => t.is_favorite);
    }

    get categorizedTypeGroups() {
        const cats = this.state.bootstrap?.categories || [];
        const items = this.filteredTypes;
        const groups = [];
        for (const c of cats) {
            const matched = items.filter((t) => t.category === c.key);
            if (matched.length) {
                groups.push({ key: c.key, label: c.label, types: matched });
            }
        }
        const knownKeys = new Set(cats.map((c) => c.key));
        const extra = items.filter((t) => !knownKeys.has(t.category));
        if (extra.length) {
            groups.push({ key: "other", label: "Khác", types: extra });
        }
        return groups;
    }

    get filteredFollowers() {
        const list = this.state.bootstrap?.followers || [];
        const q = (this.state.followerQuery || "").trim().toLowerCase();
        if (!q) return list;
        return list.filter((fl) => `${fl.name} ${fl.department || ""}`.toLowerCase().includes(q));
    }

    async toggleFavorite(typeCard, ev) {
        ev?.stopPropagation?.();
        ev?.preventDefault?.();
        const prev = Boolean(typeCard.is_favorite);
        typeCard.is_favorite = !prev;
        try {
            const res = await this.orm.call("tp.request", "tp_toggle_favorite_type", [typeCard.id]);
            typeCard.is_favorite = Boolean(res?.favorite);
        } catch (err) {
            typeCard.is_favorite = prev;
            this.state.serverError = saveError(err, { verb: "ghim mẫu yêu thích" });
        }
    }

    get requesterSchema() {
        return (this.state.selectedType?.schema || []).filter(
            (f) => (f.filled_by || "requester") === "requester"
        );
    }

    async selectType(typeCard) {
        this.state.selectedType = typeCard;
        this.state.step = "form";
        this.state.form = emptyFormState();
        this.state.form.priority = typeCard.default_priority || "normal";
        this.state.attachments = [];
        this.state.followerQuery = "";
        this.state.routeChoice = { admin_user_ids: [], system_admin: false };
        this.state.fieldErrors = [];
        this.state.serverError = null;
        this.state.clientSubmitKey = makeSubmitKey();
        const reqFields = (typeCard.schema || []).filter(
            (f) => (f.filled_by || "requester") === "requester"
        );
        this.state.customValues = defaultCustomValues(reqFields);

        if (typeCard.handler_kind === "attendance_correction") {
            const today = todayLocalIso();
            this.state.form.att_work_date = today;
            this.state.form.title = `Đề nghị điều chỉnh công ngày ${today.split("-").reverse().join("/")}`;
        } else if (["leave_request", "business_trip"].includes(typeCard.handler_kind)) {
            const today = todayLocalIso();
            this.state.form.leave_date_from = today;
            this.state.form.leave_date_to = today;
            this.state.form.leave_days_count = 1;
            this.state.form.leave_unit = "full_day";
        } else if (typeCard.handler_kind === "late_arrival") {
            const today = todayLocalIso();
            this.state.form.late_date = today;
            this.state.form.late_expected_time = "09:00";
            this.state.form.title = `Xin đi muộn ngày ${today.split("-").reverse().join("/")}`;
        }
        this.state.initialSnapshot = this._currentSnapshot();
        this._reportDirty();
        await this.loadPreview();
    }

    async backToPick() {
        if (this.isDirty) {
            const choice = await askUnsavedChoice(this.dialog, {
                body: "Biểu mẫu đang soạn có thay đổi chưa lưu. Bạn muốn làm gì trước khi chọn loại khác?",
                saveLabel: "Lưu nháp và quay lại",
            });
            if (choice === "stay") {
                return;
            }
            if (choice === "save") {
                const ok = await this.save(false, { stayOpen: false, skipRedirect: true });
                if (!ok) return;
            }
        }
        this.state.step = "pick";
        this.state.initialSnapshot = "";
        this.state.fieldErrors = [];
        this.state.serverError = null;
        this._reportDirty();
    }

    async loadPreview({ silent = false } = {}) {
        if (!this.state.selectedType) return;
        const seq = (this.previewSeq = (this.previewSeq || 0) + 1);
        if (!silent) {
            this.state.previewLoading = true;
        }
        try {
            const preview = await this.orm.call("tp.request", "tp_preview_route", [
                this.state.selectedType.id,
                this.state.form.project_id ? Number(this.state.form.project_id) : false,
                this.state.routeChoice,
            ]);
            if (seq === this.previewSeq) {
                this.state.preview = preview;
            }
        } catch (err) {
            if (seq === this.previewSeq) {
                this.state.preview = null;
                this.state.serverError = saveError(err, { verb: "xem trước tuyến duyệt", write: false });
            }
        } finally {
            if (seq === this.previewSeq) {
                this.state.previewLoading = false;
            }
        }
    }

    get route() {
        return this.state.preview?.route || null;
    }

    get systemAdminNames() {
        return (this.route?.system_admins || []).map((u) => u.name).join(", ");
    }

    get showAdminPicker() {
        const r = this.route;
        return Boolean(r && r.mode !== "special" && (r.needs_admin_choice || r.exception_available));
    }

    get customErrorIds() {
        return new Set(this.state.fieldErrors.map((e) => e.id));
    }

    onRouteChoice(next) {
        this.state.routeChoice = {
            admin_user_ids: [...(next?.admin_user_ids || [])],
            system_admin: Boolean(next?.system_admin),
        };
        this.state.fieldErrors = this.state.fieldErrors.filter((e) => e.id !== "req_route_admin");
        this.loadPreview({ silent: true });
    }

    onFieldInput(field, ev) {
        this.state.form[field] = ev.target.value;
        this.clearFieldError(field);
        if (field === "project_id") {
            this.loadPreview();
        } else if (field === "leave_unit") {
            if (this.state.form.leave_unit !== "full_day" && this.state.form.leave_date_from) {
                this.state.form.leave_date_to = this.state.form.leave_date_from;
                this.state.form.leave_days_count = 0.5;
            }
        } else if (field === "leave_date_from" || field === "leave_date_to") {
            if (field === "leave_date_from" && this.state.form.leave_unit !== "full_day") {
                this.state.form.leave_date_to = this.state.form.leave_date_from;
                this.state.form.leave_days_count = 0.5;
            } else {
                const lf = this.state.form.leave_date_from;
                const lt = this.state.form.leave_date_to;
                if (lf && lt && lt >= lf) {
                    const diffDays = Math.round((new Date(lt) - new Date(lf)) / 86400000) + 1;
                    if (diffDays > 0) {
                        this.state.form.leave_days_count = diffDays;
                    }
                }
            }
        }
        this._reportDirty();
    }

    onCustomFieldChange(code, val) {
        this.state.customValues = { ...this.state.customValues, [code]: val };
        this.state.fieldErrors = this.state.fieldErrors.filter((e) => e.id !== `cf_${code}`);
        this._reportDirty();
    }

    onTimeFieldChange(field, val) {
        this.state.form[field] = val;
        this.clearFieldError(field);
        this._reportDirty();
    }

    clearFieldError(fieldKey) {
        const idMap = {
            title: "req_title",
            description: "req_description",
            needed_date: "req_needed_date",
            att_work_date: "req_att_work_date",
            att_requested_in: "req_att_in",
            att_requested_out: "req_att_out",
            equipment_id: "req_equipment_id",
            equipment_category_id: "req_equip_category",
            equipment_desired_spec: "req_equip_category",
            equipment_issue_detail: "req_equip_issue",
            equipment_quantity: "req_equip_qty",
            it_category: "req_it_category",
            leave_unit: "req_leave_unit",
            leave_date_from: "req_leave_from",
            leave_date_to: "req_leave_to",
            leave_days_count: "req_leave_days",
            late_date: "req_late_date",
            late_expected_time: "req_late_expected",
            trip_destination: "req_trip_dest",
            requested_amount: "req_expense_amount",
        };
        const targetId = idMap[fieldKey];
        if (targetId && this.state.fieldErrors.length) {
            this.state.fieldErrors = this.state.fieldErrors.filter((e) => e.id !== targetId);
        }
    }

    hasError(fieldId) {
        return this.state.fieldErrors.some((e) => e.id === fieldId);
    }

    errorMessage(fieldId) {
        return this.state.fieldErrors.find((e) => e.id === fieldId)?.message || "";
    }

    toggleFollower(uid) {
        const list = [...this.state.form.follower_user_ids];
        const idx = list.indexOf(uid);
        if (idx >= 0) {
            list.splice(idx, 1);
        } else {
            list.push(uid);
        }
        this.state.form.follower_user_ids = list;
        this._reportDirty();
    }

    isFollowerSelected(uid) {
        return this.state.form.follower_user_ids.includes(uid);
    }

    async onFileSelected(ev) {
        const files = [...(ev.target.files || [])];
        ev.target.value = "";
        if (!files.length) return;
        const limit = this.state.selectedType?.max_attachments || 10;
        if (this.state.attachments.length + files.length > limit) {
            this.state.serverError = {
                kind: "validation",
                title: "Vượt giới hạn tệp đính kèm",
                message: `Loại đề nghị này chỉ cho phép tối đa ${limit} tệp đính kèm.`,
            };
            return;
        }
        this.state.uploading = true;
        this.state.serverError = null;
        try {
            const csrf = odoo?.csrf_token || "";
            for (const file of files) {
                const fd = new FormData();
                fd.append("file", file);
                fd.append("csrf_token", csrf);
                const resp = await fetch("/tp_request/attachment/upload", { method: "POST", body: fd });
                const json = await resp.json();
                if (!resp.ok || !json.ok) {
                    this.state.serverError = {
                        kind: "validation",
                        title: "Không tải lên được tệp đính kèm",
                        message: json.error || "Định dạng hoặc dung lượng tệp không hợp lệ.",
                    };
                    break;
                }
                this.state.attachments.push(json.attachment);
                this.state.fieldErrors = this.state.fieldErrors.filter((e) => e.id !== "req_attachments");
                this._reportDirty();
            }
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "tải tệp đính kèm" });
        } finally {
            this.state.uploading = false;
        }
    }

    async removeAttachment(att) {
        try {
            const fd = new FormData();
            fd.append("csrf_token", odoo?.csrf_token || "");
            await fetch(`/tp_request/attachment/${att.id}/delete`, { method: "POST", body: fd });
        } catch {
            // ignore network error on draft cleanup
        }
        this.state.attachments = this.state.attachments.filter((a) => a.id !== att.id);
        this._reportDirty();
    }

    focusFirstError(errors) {
        if (!errors?.length) return;
        const firstId = errors[0].id;
        setTimeout(() => {
            const el = document.getElementById(firstId);
            if (el) {
                el.scrollIntoView({ block: "center", behavior: "smooth" });
                el.focus({ preventScroll: true });
            }
        }, 30);
    }

    routeChoiceErrors() {
        const r = this.route;
        if (!r || r.mode === "special" || this.state.preview?.can_submit) {
            return [];
        }
        const choice = this.state.routeChoice;
        const hasChoice = choice.system_admin || choice.admin_user_ids.length;
        if (r.needs_admin_choice && !hasChoice) {
            return [{
                id: "req_route_admin",
                label: "Admin nhận xử lý",
                location: "Tuyến phê duyệt",
                message: "Chọn Admin ủy quyền nhận xử lý hoặc chọn “Gửi admin hệ thống xử lý”.",
            }];
        }
        if (r.exception_available && !choice.system_admin) {
            return [{
                id: "req_route_admin",
                label: "Người duyệt",
                location: "Tuyến phê duyệt",
                message: `${r.head_message || "Phòng ban chưa có Trưởng phòng hợp lệ."} Chọn “Gửi admin hệ thống xử lý” nếu muốn gửi ngoại lệ.`,
            }];
        }
        return [];
    }

    _recipientSummaryText() {
        const steps = this.state.preview?.steps || [];
        const first = steps[0];
        if (!first) return "";
        if (first.approvers?.length) {
            return first.approvers.map((a) => a.name).join(", ");
        }
        return first.approver_rule_label || "";
    }

    async save(submit = false, { skipRedirect = false } = {}) {
        if (this._saveSyncLock || this.state.submitting || !this.state.selectedType) return false;
        this._saveSyncLock = true;
        try {
            this.state.attempt += 1;
            this.state.fieldErrors = [];
            this.state.serverError = null;
            if (submit) {
                const routeErrors = this.routeChoiceErrors();
                const customErrors = collectCustomFieldErrors(
                    this.requesterSchema,
                    this.state.customValues
                );
                const preErrors = [...routeErrors, ...customErrors];
                if (preErrors.length) {
                    this.state.fieldErrors = preErrors;
                    this.focusFirstError(preErrors);
                    return false;
                }
            }
            this.state.submitting = true;
            const payload = {
                ...this.state.form,
                type_id: this.state.selectedType.id,
                custom_values: this.state.customValues,
                client_submit_key: this.state.clientSubmitKey,
                attachment_ids: this.state.attachments.map((a) => a.id),
            };
            if (submit) {
                payload.route_choice = this.state.routeChoice;
            }
            const res = await this.orm.call("tp.request", "tp_save_request", [payload, submit]);
            if (!res?.ok) {
                this.state.fieldErrors = res?.field_errors || [];
                this.focusFirstError(this.state.fieldErrors);
                return false;
            }
            this.state.initialSnapshot = this._currentSnapshot();
            this.state.attachments = [];
            this._reportDirty();

            const targetNames = submit ? this._recipientSummaryText() : "";
            this.notification.add(
                submit
                    ? `Đã gửi đề nghị ${res.code}${targetNames ? ` đến ${targetNames}` : ""} thành công.`
                    : `Đã lưu nháp đề nghị ${res.code}.`,
                { type: "success" }
            );
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
            if (!skipRedirect && this.props.onCreated) {
                this.props.onCreated(res);
            }
            return true;
        } catch (err) {
            this.state.serverError = saveError(err, { verb: submit ? "gửi đề nghị" : "lưu nháp" });
            return false;
        } finally {
            this.state.submitting = false;
            this._saveSyncLock = false;
        }
    }

    async guardLeave() {
        if (!this.isDirty) {
            return true;
        }
        const choice = await askUnsavedChoice(this.dialog, {
            body: "Đề nghị đang soạn có thay đổi chưa lưu. Bạn muốn làm gì trước khi rời khỏi?",
            saveLabel: "Lưu nháp và rời trang",
        });
        if (choice === "stay") {
            return false;
        }
        if (choice === "save") {
            return await this.save(false, { skipRedirect: true });
        }
        this.state.initialSnapshot = this._currentSnapshot();
        this.state.attachments = [];
        this._reportDirty();
        return true;
    }

    async close() {
        if (this.state.submitting) return;
        const ok = await this.guardLeave();
        if (!ok) return;
        if (this.props.onClose) {
            this.props.onClose();
        }
    }
}
