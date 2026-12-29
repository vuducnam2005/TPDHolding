/** @odoo-module **/
import { Component, markup, onMounted, onPatched, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { askUnsavedChoice } from "@tp_web_home/back/back_navigation";
import { TpTime24Field } from "@tp_web_home/inputs/time24";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { TpRequestCustomFields, collectCustomFieldErrors, defaultCustomValues } from "../custom_fields/custom_fields";
import {
    APPROVAL_BADGE,
    EXEC_BADGE,
    MODE_TO_ACTION,
    PRIORITY_BADGE,
    extractErrorMessage,
    formatFileSize,
    openRequestDetail,
    readLastListMode,
} from "../prefs";
import { TpRequestAdminPicker } from "../route/admin_picker";

function resolveRequestId(props) {
    const candidates = [
        props?.resId,
        props?.action?.context?.tp_request_id,
        props?.action?.params?.request_id,
        props?.action?.params?.resId,
        router.current?.resId,
    ];
    for (const c of candidates) {
        const n = Number(c);
        if (Number.isInteger(n) && n > 0) {
            return n;
        }
    }
    const match = (browser.location?.pathname || "").match(/\/app\/de-nghi\/(?:ho-so|[^/]+)\/(\d+)/);
    if (match) {
        return Number(match[1]);
    }
    return 0;
}

export class TpRequestDetail extends Component {
    static template = "tp_request.Detail";
    static components = { InlineErrors, TpTime24Field, TpRequestAdminPicker, TpRequestCustomFields };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.ui = useService("ui");
        this.APPROVAL_BADGE = APPROVAL_BADGE;
        this.EXEC_BADGE = EXEC_BADGE;
        this.PRIORITY_BADGE = PRIORITY_BADGE;
        this.formatFileSize = formatFileSize;

        const requestId = resolveRequestId(this.props);

        this.state = proxy({
            requestId,
            loading: true,
            error: "",
            data: null,
            busy: false,
            bannerMessage: "",
            // Inline edit mode (owner on draft / returned)
            editing: false,
            bootstrap: null,
            editForm: null,
            editCustomValues: {},
            editInitialSnapshot: "",
            editAttempt: 0,
            editFieldErrors: [],
            editServerError: null,
            // Attachment inline preview
            previewAtt: null,
            // Immutable history filters
            historyActionFilter: "all",
            historyGroupFilter: "all",
            historyQuery: "",
            // Version comparison & snapshot viewer
            compareLeftKey: "",
            compareRightKey: "live",
            compareResult: null,
            compareBusy: false,
            compareError: "",
            compareOnlyChanges: false,
            snapshotPreview: null,
            // Approval panel
            decisionNote: "",
            decisionError: "",
            decisionServerError: null,
            // AUTH-RESET-REQUEST-001: Admin password reset & rejection panel
            showPwdReject: false,
            pwdRejectErrors: [],
            pwdRejectAttempt: 0,
            pwdResetServerError: null,
            pwdResetAttempt: 0,
            // Withdraw panel
            showWithdraw: false,
            withdrawReason: "",
            withdrawErrors: [],
            withdrawAttempt: 0,
            // Recall to draft, Duplicate, Invalidate, Archive panels
            showRecall: false,
            recallReason: "",
            showDuplicate: false,
            duplicateCopyAtts: false,
            showInvalidate: false,
            invalidateReason: "",
            // REQ-ROUTE-001: admin choice when the requester is a head (draft / returned)
            draftChoice: { admin_user_ids: [], system_admin: false },
            draftPreview: null,
            // "Chuyển lên admin" / approve-to-admin / intervention dialog
            routeDialog: null,
            // Peer Forward dialog (REQ-BASE-PARITY-001)
            forwardDialog: null,
            // Approver SLA Progress popup
            showProgressModal: false,
            // Inline follower editor (REQ-BASE-PARITY-001)
            showFollowerEditor: false,
            followerIds: [],
            followerQuery: "",
            followerServerError: null,
            interveneNote: "",
            interveneError: "",
            // Transfer approver panel (Admin hệ thống)
            showTransfer: false,
            transferUserIds: [],
            transferReason: "",
            transferError: "",
            // Execution panel
            execProgressNote: "",
            execResultNote: "",
            execCancelReason: "",
            showExecCancel: false,
            execFulfilledEquipId: "",
            execOldCondition: "",
            execError: "",
            execErrors: [],
            execAttempt: 0,
            assignExecutorUserId: "",
            assignExecutorNote: "",
            assignExecutorError: "",
            stepValues: {},
            stepFieldErrors: [],
            execStepValues: {},
            execStepFieldErrors: [],
            approvedAmountInput: "",
            approvedAmountNote: "",
            // Financial settlement verification panel
            voucherRef: "",
            settlementNote: "",
            settlementError: "",
            // Upload & comments
            uploading: false,
            attachmentServerError: null,
            commentBody: "",
            commentBusy: false,
            commentError: "",
            activeBottomTab: "comments", // 'comments' | 'history'
        });

        this._onKeyDown = (ev) => {
            if (ev.key === "Escape") {
                if (this.state.snapshotPreview) {
                    ev.preventDefault();
                    this.state.snapshotPreview = null;
                } else if (this.state.previewAtt) {
                    ev.preventDefault();
                    this.closeAttachmentPreview();
                } else if (this.state.showProgressModal) {
                    ev.preventDefault();
                    this.state.showProgressModal = false;
                } else if (this.state.forwardDialog && !this.state.busy) {
                    ev.preventDefault();
                    this.closeForwardDialog();
                }
            }
        };

        useSetupAction({
            beforeUnload: (ev) => {
                if (this.isEditDirty) {
                    ev.preventDefault();
                    ev.returnValue = "";
                }
            },
            beforeLeave: async () => await this.guardUnsavedEdit(),
        });

        useBus(this.env.bus, "TP_REQUEST:LIVE_UPDATED", (ev) => {
            if (this.isEditDirty) {
                return;
            }
            const rid = ev?.detail?.request_id;
            if (!rid || Number(rid) === this.state.requestId) {
                this.load(true);
            }
        });

        onWillStart(() => this.load());
        onMounted(() => window.addEventListener("keydown", this._onKeyDown));
        onPatched(() => {
            const error = this.state.decisionError || this.state.interveneError || this.state.execError;
            if (error && error !== this._shownActionError) {
                this.revealActionError();
            }
            this._shownActionError = error;
        });
        onWillUnmount(() => window.removeEventListener("keydown", this._onKeyDown));
    }

    avatarUrl(url) {
        return this.tpIdentity && url ? this.tpIdentity.versionedUrl(url) : (url || "");
    }

    _editSnapshot() {
        return JSON.stringify({ form: this.state.editForm, custom: this.state.editCustomValues });
    }

    get isEditDirty() {
        if (!this.state.editing || !this.state.editForm) return false;
        return this._editSnapshot() !== this.state.editInitialSnapshot;
    }

    async guardUnsavedEdit() {
        if (!this.isEditDirty) return true;
        const choice = await askUnsavedChoice(this.dialog, {
            body: "Hồ sơ đang chỉnh sửa có thay đổi chưa lưu. Bạn muốn làm gì trước khi rời trang?",
            saveLabel: "Lưu nháp và tiếp tục",
        });
        if (choice === "stay") return false;
        if (choice === "save") return await this.saveEdit(false);
        this.state.editing = false;
        this.state.editInitialSnapshot = "";
        return true;
    }

    syncCanonicalUrl() {
        if (this.state.requestId && Number(router.current?.resId) !== this.state.requestId) {
            try {
                router.replaceState({ resId: this.state.requestId });
            } catch {
                // ignore router sync failure
            }
        }
    }

    async load(silent = false) {
        if (!this.state.requestId) {
            this.state.loading = false;
            this.state.error = "Không xác định được mã hồ sơ đề nghị từ đường dẫn.";
            return;
        }
        if (!silent) {
            this.state.loading = true;
            this.state.error = "";
        }
        try {
            const data = await (silent ? this.orm.silent : this.orm).call("tp.request", "tp_detail_data", [
                this.state.requestId,
            ]);
            this.state.data = data;
            this.state.error = "";
            const vers = data.versions || [];
            if (vers.length) {
                if (!this.state.compareLeftKey || !vers.some((v) => v.key === this.state.compareLeftKey)) {
                    this.state.compareLeftKey = vers.length >= 2 ? vers[1].key : vers[0].key;
                }
                if (!this.state.compareRightKey || (this.state.compareRightKey !== "live" && !vers.some((v) => v.key === this.state.compareRightKey))) {
                    this.state.compareRightKey = vers.length >= 2 ? vers[0].key : "live";
                }
            }
            if (!data.permissions?.can_edit) {
                this.state.draftPreview = null;
                this.state.draftChoice = { admin_user_ids: [], system_admin: false };
            }
            this.syncCanonicalUrl();
            // Pre-select first eligible stock machine if only 1 matches or none selected
            if (!this.state.execFulfilledEquipId && data.equipment?.eligible_stock?.length === 1) {
                this.state.execFulfilledEquipId = String(data.equipment.eligible_stock[0].id);
            }
            if (!silent) {
                this.state.stepValues = defaultCustomValues(data.active_step_fields_schema || []);
                this.state.stepFieldErrors = [];
                this.state.execStepValues = defaultCustomValues(data.exec_fields_schema || []);
                this.state.execStepFieldErrors = [];
                this.state.approvedAmountInput = data.expense?.approved_amount_set
                    ? String(data.expense.approved_amount)
                    : "";
                this.state.approvedAmountNote = data.expense?.approved_amount_note || "";
                this.state.assignExecutorUserId = data.assigned_executor_id
                    ? String(data.assigned_executor_id)
                    : "";
                this.state.assignExecutorNote = "";
                this.state.assignExecutorError = "";
            }
        } catch (err) {
            if (!silent) {
                this.state.error = extractErrorMessage(
                    err,
                    "Không tìm thấy hồ sơ đề nghị hoặc bạn không có quyền xem."
                );
            }
        } finally {
            this.state.loading = false;
        }
    }

    async goBack() {
        if (!(await this.guardUnsavedEdit())) return;
        const fromMode = this.props.action?.context?.tp_from_mode || readLastListMode();
        if (browser.history.length > 1 && document.referrer?.includes(browser.location.origin)) {
            browser.history.back();
            return;
        }
        const targetAction = MODE_TO_ACTION[fromMode] || "tp_request.action_mine";
        const isOverrideMode = ["submitted_scope", "my_overdue", "my_work"].includes(fromMode);
        this.action.doAction(
            targetAction,
            isOverrideMode ? { additionalContext: { tp_mode: fromMode } } : undefined
        );
    }

    async toggleBookmark() {
        const d = this.state.data;
        if (!d) return;
        const prev = Boolean(d.is_bookmarked);
        d.is_bookmarked = !prev;
        try {
            const res = await this.orm.call("tp.request", "tp_toggle_bookmark", [d.id]);
            d.is_bookmarked = Boolean(res?.bookmarked);
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            d.is_bookmarked = prev;
            this.state.bannerMessage = "";
            this.state.decisionError = extractErrorMessage(err, "Không thể cập nhật đánh dấu.");
        }
    }

    openAttachmentPreview(att) {
        if (att && (att.is_image || att.is_pdf)) {
            this.state.previewAtt = att;
        }
    }

    closeAttachmentPreview() {
        this.state.previewAtt = null;
    }

    get editCustomErrorIds() {
        return new Set((this.state.editFieldErrors || []).map((e) => e.id));
    }

    get mergedEditRelationOptions() {
        const d = this.state.data || {};
        const rel = d.relation_options || {};
        const boot = this.state.bootstrap || {};
        return {
            departments: rel["hr.department"] || boot.departments || [],
            colleagues: rel.tp_safe_colleagues || boot.colleagues || [],
            projects: rel["project.project"] || boot.projects || [],
            my_equipment: rel.own_equipment || boot.my_equipment || [],
        };
    }

    get filteredHistory() {
        const list = this.state.data?.history || [];
        const af = this.state.historyActionFilter || "all";
        const gf = this.state.historyGroupFilter || "all";
        const q = (this.state.historyQuery || "").trim().toLowerCase();
        const groups = {
            edits: new Set(["create", "update", "reopen_draft", "recall_to_draft", "duplicate"]),
            approvals: new Set([
                "submit", "resubmit", "approve_step", "approve_final", "return", "reject",
                "withdraw", "transfer_approver", "escalate", "forward", "approve_forward",
                "admin_intervene", "reroute", "invalidate", "nudge",
            ]),
            attachments: new Set(["attachment_add", "attachment_remove", "follower_update"]),
            execution: new Set([
                "assign_executor", "start_execution", "update_progress",
                "complete_execution", "cancel_execution", "confirm_settlement", "link_result",
                "archive", "unarchive",
            ]),
        };
        return list.filter((h) => {
            if (gf !== "all" && groups[gf] && !groups[gf].has(h.action)) return false;
            if (af !== "all" && h.action !== af) return false;
            if (!q) return true;
            const changesTxt = (h.changes || [])
                .map((c) => `${c.field_label} ${c.old_display || ""} ${c.new_display || ""}`)
                .join(" ");
            return `${h.action_label} ${h.actor_name} ${h.actor_role_context || ""} ${h.step_name || ""} ${h.note || ""} ${h.result_ref || ""} ${h.changes_summary || ""} ${changesTxt}`
                .toLowerCase()
                .includes(q);
        });
    }

    get compareOptions() {
        const vers = this.state.data?.versions || [];
        const opts = vers.map((v) => ({
            key: v.key,
            label: `${v.label}${v.created_at ? " · " + v.created_at : ""}`,
        }));
        opts.unshift({
            key: "live",
            label: `Bản hiện tại trên hệ thống (v${this.state.data?.content_version || 1})`,
        });
        return opts;
    }

    /** Phones: the action buttons are pinned to the bottom, so bring the message into view. */
    revealActionError() {
        if (this.ui.isSmall) {
            document.querySelector(".tp_req_page .tp_req_alert.is-danger")?.scrollIntoView({ block: "center" });
        }
    }

    get visibleCompareDiffs() {
        const list = this.state.compareResult?.diffs || [];
        if (!this.state.compareOnlyChanges) return list;
        return list.filter((d) => d.status !== "unchanged");
    }

    async openVersionsTab() {
        this.state.activeBottomTab = "versions";
        if (!this.state.compareResult && this.state.compareLeftKey) {
            await this.runVersionCompare();
        }
    }

    async runVersionCompare() {
        const d = this.state.data;
        if (!d || !this.state.compareLeftKey || this.state.compareBusy) return;
        this.state.compareBusy = true;
        this.state.compareError = "";
        try {
            this.state.compareResult = await this.orm.call("tp.request", "tp_compare_versions", [
                d.id,
                this.state.compareLeftKey,
                this.state.compareRightKey || "live",
            ]);
        } catch (err) {
            this.state.compareError = extractErrorMessage(err, "Không thể so sánh phiên bản.");
        } finally {
            this.state.compareBusy = false;
        }
    }

    async openVersionSnapshot(verKey) {
        const d = this.state.data;
        if (!d || this.state.compareBusy) return;
        this.state.compareBusy = true;
        try {
            const cmp = await this.orm.call("tp.request", "tp_compare_versions", [d.id, verKey, verKey]);
            this.state.snapshotPreview = cmp?.left || null;
        } catch (err) {
            this.notification.add(extractErrorMessage(err, "Không thể tải bản chụp phiên bản."), { type: "danger" });
        } finally {
            this.state.compareBusy = false;
        }
    }

    get historyActionOptions() {
        const seen = new Map();
        for (const h of this.state.data?.history || []) {
            if (h.action && !seen.has(h.action)) {
                seen.set(h.action, h.action_label || h.action);
            }
        }
        return Array.from(seen.entries()).map(([key, label]) => ({ key, label }));
    }

    openRelatedRequest(reqId) {
        if (reqId) {
            openRequestDetail(this.action, reqId);
        }
    }

    openInternalUrl(url) {
        if (!url) return;
        browser.location.assign(url);
    }

    // --------------------------------------------------------- Inline Edit (Draft / Returned)
    async startEdit() {
        const d = this.state.data;
        if (!d || !d.permissions?.can_edit) return;
        this.state.editFieldErrors = [];
        this.state.editServerError = null;
        if (!this.state.bootstrap) {
            try {
                this.state.bootstrap = await this.orm.call("tp.request", "tp_create_bootstrap", []);
            } catch (err) {
                this.state.editServerError = saveError(err, { verb: "tải dữ liệu biểu mẫu", write: false });
                return;
            }
        }
        this.state.editForm = {
            id: d.id,
            type_id: d.type_id,
            title: d.title || "",
            description: d.description || "",
            priority: d.priority || "normal",
            needed_date: d.needed_date || "",
            project_id: d.project_id ? String(d.project_id) : "",
            follower_user_ids: (d.followers || []).map((f) => f.id),
            equipment_id: d.equipment?.equipment_id ? String(d.equipment.equipment_id) : "",
            equipment_category_id: d.equipment?.category_id ? String(d.equipment.category_id) : "",
            equipment_quantity: d.equipment?.quantity || 1,
            equipment_desired_spec: d.equipment?.desired_spec || "",
            equipment_issue_detail: d.equipment?.issue_detail || "",
            it_category: d.it_support?.category || "",
            it_device_id: d.it_support?.device_id ? String(d.it_support.device_id) : "",
            it_urgency_impact: d.it_support?.impact || "self",
            att_work_date: d.attendance?.work_date || "",
            att_requested_in: d.attendance?.requested_in || "08:30",
            att_requested_out: d.attendance?.requested_out || "17:00",
            leave_kind: d.leave_trip?.leave_kind || "annual",
            leave_unit: d.leave_trip?.leave_unit || "full_day",
            leave_date_from: d.leave_trip?.date_from || "",
            leave_date_to: d.leave_trip?.date_to || "",
            leave_days_count: d.leave_trip?.days_count || 1,
            leave_handover_employee_id: d.leave_trip?.handover_employee_id ? String(d.leave_trip.handover_employee_id) : "",
            leave_handover_note: d.leave_trip?.handover_note || "",
            late_date: d.late_arrival?.date || "",
            late_expected_time: d.late_arrival?.expected_time || "",
            trip_destination: d.leave_trip?.trip_destination || "",
            trip_transport: d.leave_trip?.trip_transport || "",
            expense_kind: d.expense?.expense_kind || "advance",
            requested_amount: d.expense?.requested_amount || "",
            beneficiary_note: d.expense?.beneficiary_note || "",
        };
        this.state.editCustomValues = { ...(d.custom_values || {}) };
        this.state.editInitialSnapshot = this._editSnapshot();
        this.state.editing = true;
    }

    async cancelEdit() {
        if (this.isEditDirty) {
            const choice = await askUnsavedChoice(this.dialog, {
                body: "Nội dung vừa chỉnh sửa chưa được lưu. Bạn muốn làm gì?",
                saveLabel: "Lưu nháp và đóng sửa",
            });
            if (choice === "stay") return;
            if (choice === "save") {
                await this.saveEdit(false);
                return;
            }
        }
        this.state.editing = false;
        this.state.editInitialSnapshot = "";
        this.state.editFieldErrors = [];
        this.state.editServerError = null;
    }

    onEditCustomFieldChange(code, val) {
        this.state.editCustomValues = { ...this.state.editCustomValues, [code]: val };
        if (this.state.editFieldErrors?.length) {
            this.state.editFieldErrors = this.state.editFieldErrors.filter((e) => e.id !== `cf_${code}`);
        }
    }

    onEditField(field, ev) {
        if (!this.state.editForm) return;
        this.state.editForm[field] = ev.target.value;
        if (field === "leave_unit" && ev.target.value !== "full_day" && this.state.editForm.leave_date_from) {
            this.state.editForm.leave_date_to = this.state.editForm.leave_date_from;
        }
        if (field === "leave_date_from" && this.state.editForm.leave_unit !== "full_day") {
            this.state.editForm.leave_date_to = ev.target.value;
        }
    }

    onEditTimeField(field, val) {
        if (!this.state.editForm) return;
        this.state.editForm[field] = val;
        if (this.state.editFieldErrors?.length) {
            const targetId = field === "att_requested_in"
                ? "req_att_in"
                : field === "att_requested_out"
                    ? "req_att_out"
                    : field === "late_expected_time"
                        ? "req_late_expected"
                        : "";
            if (targetId) {
                this.state.editFieldErrors = this.state.editFieldErrors.filter((e) => e.id !== targetId);
            }
        }
    }

    hasEditError(fieldId) {
        return (this.state.editFieldErrors || []).some((e) => e.id === fieldId);
    }

    onEditFollowerToggle(uid, ev) {
        if (!this.state.editForm) return;
        const set = new Set(this.state.editForm.follower_user_ids || []);
        if (ev.target.checked) set.add(uid);
        else set.delete(uid);
        this.state.editForm.follower_user_ids = [...set];
    }

    async saveEdit(submitAfter = false) {
        if (!this.state.editForm || this.state.busy) return false;
        const d = this.state.data;
        if (submitAfter) {
            const routeError = this.draftRouteError();
            const customErrors = collectCustomFieldErrors(
                d?.custom_fields_schema || [],
                this.state.editCustomValues
            );
            const preErrs = [
                ...(routeError ? [{ id: "req_route_admin", label: "Admin nhận xử lý", location: "Tuyến phê duyệt", message: routeError }] : []),
                ...customErrors,
            ];
            if (preErrs.length) {
                this.state.editAttempt += 1;
                this.state.editFieldErrors = preErrs;
                return false;
            }
        }
        this.state.busy = true;
        this.state.editAttempt += 1;
        this.state.editFieldErrors = [];
        this.state.editServerError = null;
        try {
            const res = await this.orm.call("tp.request", "tp_save_request", [
                {
                    ...this.state.editForm,
                    custom_values: this.state.editCustomValues,
                    project_id: this.state.editForm.project_id ? Number(this.state.editForm.project_id) : false,
                    equipment_id: this.state.editForm.equipment_id ? Number(this.state.editForm.equipment_id) : false,
                    equipment_category_id: this.state.editForm.equipment_category_id
                        ? Number(this.state.editForm.equipment_category_id)
                        : false,
                    equipment_quantity: Number(this.state.editForm.equipment_quantity) || 1,
                    it_device_id: this.state.editForm.it_device_id ? Number(this.state.editForm.it_device_id) : false,
                    leave_handover_employee_id: this.state.editForm.leave_handover_employee_id
                        ? Number(this.state.editForm.leave_handover_employee_id)
                        : false,
                    leave_days_count: Number(this.state.editForm.leave_days_count) || 0,
                    requested_amount: Number(this.state.editForm.requested_amount) || 0,
                    ...(submitAfter ? { route_choice: this.state.draftChoice } : {}),
                },
                submitAfter,
            ]);
            if (res && res.ok === false && res.field_errors) {
                this.state.editFieldErrors = res.field_errors;
                return false;
            }
            this.state.editing = false;
            this.state.editInitialSnapshot = "";
            this.state.bannerMessage = submitAfter
                ? "Đã lưu cập nhật và gửi đề nghị phê duyệt thành công."
                : "Đã lưu thay đổi bản nháp.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            return true;
        } catch (err) {
            this.state.editServerError = saveError(err, { verb: submitAfter ? "gửi đề nghị" : "lưu thay đổi" });
            return false;
        } finally {
            this.state.busy = false;
        }
    }

    async submitDirectly() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const routeError = this.draftRouteError();
        if (routeError) {
            this.state.decisionError = routeError;
            return;
        }
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            await this.orm.call("tp.request", "action_submit", [[d.id]], {
                expected_version: d.version,
                route_choice: this.state.draftChoice,
            });
            this.state.bannerMessage = "Đã gửi hồ sơ đề nghị thành công và thông báo đến người duyệt bước đầu tiên.";
            this.notification.add("Đã gửi đề nghị phê duyệt.", { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Chưa thể gửi đề nghị.");
        } finally {
            this.state.busy = false;
        }
    }

    async confirmWithdraw() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.withdrawErrors = [];
        if (d.approval_state !== "draft" && !(this.state.withdrawReason || "").trim()) {
            this.state.withdrawErrors = [
                {
                    id: "req_withdraw_reason",
                    label: "Lý do rút / hủy đề nghị",
                    location: "Rút / hủy đề nghị",
                    message: "Bắt buộc nhập lý do rút / hủy đề nghị khi hồ sơ đã được gửi đi.",
                },
            ];
            this.state.withdrawAttempt += 1;
            return;
        }
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            await this.orm.call("tp.request", "action_withdraw", [[d.id]], {
                reason: this.state.withdrawReason,
                expected_version: d.version,
            });
            this.state.showWithdraw = false;
            this.state.withdrawReason = "";
            this.state.withdrawErrors = [];
            this.state.bannerMessage = "Hồ sơ đã được rút / hủy.";
            this.notification.add("Đã rút đề nghị.", { type: "info" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể rút hồ sơ.");
        } finally {
            this.state.busy = false;
        }
    }

    async cloneFromRejected() {
        return this.confirmDuplicate(false);
    }

    async confirmDuplicate(copyAtts = null) {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const copyFiles = copyAtts === null ? Boolean(this.state.duplicateCopyAtts) : Boolean(copyAtts);
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            const newId = await this.orm.call("tp.request", "action_duplicate_request", [[d.id]], {
                copy_attachments: copyFiles,
            });
            this.state.showDuplicate = false;
            this.notification.add("Đã nhân bản thành bản nháp mới.", { type: "success" });
            if (newId) {
                openRequestDetail(this.action, newId);
            }
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể nhân bản đề nghị.");
        } finally {
            this.state.busy = false;
        }
    }

    async confirmRecall() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            await this.orm.call("tp.request", "action_recall_to_draft", [[d.id]], {
                reason: this.state.recallReason,
                expected_version: d.version,
            });
            this.state.showRecall = false;
            this.state.recallReason = "";
            this.state.bannerMessage = "Đã rút hồ sơ về Nháp; bạn có thể chỉnh sửa và gửi lại.";
            this.notification.add(this.state.bannerMessage, { type: "info" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể rút hồ sơ về sửa.");
        } finally {
            this.state.busy = false;
        }
    }

    async confirmInvalidate() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (!(this.state.invalidateReason || "").trim()) {
            this.state.decisionError = "Bắt buộc nhập lý do vô hiệu lực hồ sơ đã duyệt.";
            return;
        }
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            await this.orm.call("tp.request", "action_invalidate", [[d.id]], {
                reason: this.state.invalidateReason,
                expected_version: d.version,
            });
            this.state.showInvalidate = false;
            this.state.invalidateReason = "";
            this.state.bannerMessage = "Đã vô hiệu lực hồ sơ sau phê duyệt.";
            this.notification.add(this.state.bannerMessage, { type: "warning" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể vô hiệu lực hồ sơ.");
        } finally {
            this.state.busy = false;
        }
    }

    async toggleArchive(archive) {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            const method = archive ? "action_archive_request" : "action_unarchive_request";
            await this.orm.call("tp.request", method, [[d.id]], {});
            this.state.bannerMessage = archive ? "Đã chuyển hồ sơ vào Lưu trữ." : "Đã khôi phục hồ sơ khỏi Lưu trữ.";
            this.notification.add(this.state.bannerMessage, { type: "info" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể cập nhật trạng thái lưu trữ.");
        } finally {
            this.state.busy = false;
        }
    }

    async nudgeApprover() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            const res = await this.orm.call("tp.request", "action_nudge_approver", [[d.id]], {
                note: "",
                expected_version: d.version,
            });
            this.state.bannerMessage = `Đã gửi thông báo nhắc phê duyệt lúc ${res?.last_nudged_at || "vừa xong"}.`;
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể gửi nhắc duyệt lúc này.");
        } finally {
            this.state.busy = false;
        }
    }

    get stepErrorIds() {
        return new Set((this.state.stepFieldErrors || []).map((e) => e.id));
    }

    get execStepErrorIds() {
        return new Set((this.state.execStepFieldErrors || []).map((e) => e.id));
    }

    onStepFieldChange(code, val) {
        this.state.stepValues[code] = val;
        this.state.stepFieldErrors = [];
        this.state.decisionError = "";
    }

    onExecStepFieldChange(code, val) {
        this.state.execStepValues[code] = val;
        this.state.execStepFieldErrors = [];
        this.state.execError = "";
    }

    _collectApproverPayload({ skipRequiredStepFields = false } = {}) {
        const d = this.state.data;
        const stepSchema = d?.active_step_fields_schema || [];
        this.state.stepFieldErrors = [];
        if (stepSchema.length && !skipRequiredStepFields) {
            const stepErrs = collectCustomFieldErrors(stepSchema, this.state.stepValues || {});
            if (stepErrs.length) {
                this.state.stepFieldErrors = stepErrs;
                this.state.decisionError = stepErrs[0].message;
                return null;
            }
        }
        const out = {};
        if (stepSchema.length) {
            out.step_values = this.state.stepValues || {};
        }
        if (d?.expense?.allow_approved_amount && this.state.approvedAmountInput !== "") {
            const num = Number(this.state.approvedAmountInput);
            if (Number.isNaN(num) || !Number.isFinite(num) || num < 0) {
                this.state.decisionError = "Số tiền được duyệt phải là số không âm hợp lệ.";
                return null;
            }
            out.approved_amount = num;
            out.approved_amount_note = this.state.approvedAmountNote || "";
        }
        return out;
    }

    // --------------------------------------------------------- Approval Actions
    async doApprove() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (d.permissions?.require_note_on_approve && !this.state.decisionNote.trim()) {
            this.state.decisionError = "Loại đề nghị này bắt buộc nhập ý kiến phê duyệt khi chấp thuận.";
            return;
        }
        const extraArgs = this._collectApproverPayload();
        if (extraArgs === null) return;
        if (d.permissions?.approve_needs_admin_choice) {
            this.openRouteDialog("approve");
            return;
        }
        this.state.busy = true;
        this.state.decisionError = "";
        this.state.decisionServerError = null;
        try {
            const res = await this.orm.call("tp.request", "action_approve_step", [[d.id]], {
                note: this.state.decisionNote,
                expected_version: d.version,
                ...extraArgs,
            });
            this.state.decisionNote = "";
            this.state.bannerMessage = res?.next_label || "Đã phê duyệt bước hiện tại thành công.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            this.state.decisionServerError = saveError(err, { verb: "phê duyệt hồ sơ" });
            this.state.decisionError = extractErrorMessage(err, "Không thể phê duyệt hồ sơ.");
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    async doReturn() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (!this.state.decisionNote.trim()) {
            this.state.decisionError = "Bắt buộc nhập lý do trả lại bổ sung trước khi xác nhận.";
            return;
        }
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            await this.orm.call("tp.request", "action_return", [[d.id]], {
                reason: this.state.decisionNote,
                expected_version: d.version,
            });
            this.state.decisionNote = "";
            this.state.bannerMessage = "Đã trả lại hồ sơ để người gửi bổ sung thông tin.";
            this.notification.add(this.state.bannerMessage, { type: "warning" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể trả lại hồ sơ.");
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    async doReject() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (!this.state.decisionNote.trim()) {
            this.state.decisionError = "Bắt buộc nhập lý do từ chối đề nghị trước khi xác nhận.";
            return;
        }
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            await this.orm.call("tp.request", "action_reject", [[d.id]], {
                reason: this.state.decisionNote,
                expected_version: d.version,
            });
            this.state.decisionNote = "";
            this.state.bannerMessage = "Đã từ chối hồ sơ đề nghị.";
            this.notification.add(this.state.bannerMessage, { type: "warning" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể từ chối hồ sơ.");
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    async approveDesiredPasswordReset() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.pwdResetServerError = null;
        this.state.pwdRejectErrors = [];
        this.state.decisionError = "";
        try {
            const action = await this.orm.call(
                "tp.request",
                "action_approve_desired_password_reset",
                [[d.id]],
                { expected_version: d.version }
            );
            if (action && action.type) {
                await this.action.doAction(action);
            } else {
                await this.load();
                this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
            }
        } catch (err) {
            this.state.pwdResetServerError = saveError(err, { verb: "duyệt đổi mật khẩu" });
            this.state.pwdResetAttempt += 1;
        } finally {
            this.state.busy = false;
        }
    }

    async openPasswordResetDialog() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.pwdResetServerError = null;
        this.state.decisionError = "";
        try {
            const action = await this.orm.call("tp.request", "action_prepare_password_reset", [[d.id]]);
            if (action) {
                await this.action.doAction(action);
            }
        } catch (err) {
            this.state.pwdResetServerError = saveError(err, { verb: "mở hộp thoại đặt lại mật khẩu" });
            this.state.pwdResetAttempt += 1;
        } finally {
            this.state.busy = false;
        }
    }

    async doRejectPasswordReset() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const reason = (this.state.decisionNote || "").trim();
        if (!reason) {
            this.state.pwdRejectErrors = [{
                id: "tp_req_pwd_reject_reason",
                label: "Lý do từ chối yêu cầu",
                location: "Xử lý cấp lại mật khẩu",
                message: "Bắt buộc nhập lý do từ chối yêu cầu cấp lại mật khẩu.",
            }];
            this.state.pwdRejectAttempt += 1;
            return;
        }
        this.state.busy = true;
        this.state.pwdRejectErrors = [];
        this.state.pwdResetServerError = null;
        try {
            await this.orm.call("tp.request", "action_reject", [[d.id]], {
                reason,
                expected_version: d.version,
            });
            this.state.decisionNote = "";
            this.state.showPwdReject = false;
            this.state.bannerMessage = "Đã từ chối yêu cầu cấp lại mật khẩu và ghi nhận lịch sử.";
            this.notification.add(this.state.bannerMessage, { type: "warning" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            this.state.pwdResetServerError = saveError(err, { verb: "từ chối yêu cầu" });
            this.state.pwdResetAttempt += 1;
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    // --------------------------------------------------------- Manager Transfer Approver
    toggleTransferUser(uid, ev) {
        const set = new Set(this.state.transferUserIds);
        if (ev.target.checked) set.add(uid);
        else set.delete(uid);
        this.state.transferUserIds = [...set];
    }

    async submitTransfer() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (!this.state.transferUserIds.length) {
            this.state.transferError = "Vui lòng chọn ít nhất một người duyệt thay thế.";
            return;
        }
        if (!this.state.transferReason.trim()) {
            this.state.transferError = "Bắt buộc nhập lý do chuyển giao người duyệt.";
            return;
        }
        this.state.busy = true;
        this.state.transferError = "";
        try {
            await this.orm.call("tp.request", "action_transfer_approver", [[d.id]], {
                new_user_ids: this.state.transferUserIds,
                reason: this.state.transferReason,
                expected_version: d.version,
            });
            this.state.showTransfer = false;
            this.state.transferUserIds = [];
            this.state.transferReason = "";
            this.state.bannerMessage = "Đã chuyển giao bước duyệt hiện tại và ghi nhận lịch sử.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.transferError = extractErrorMessage(err, "Không thể chuyển giao người duyệt.");
        } finally {
            this.state.busy = false;
        }
    }

    // --------------------------------------------------------- Execution Actions
    async startExecution() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.execError = "";
        try {
            await this.orm.call("tp.request", "action_start_execution", [[d.id]], {
                note: this.state.execProgressNote,
                expected_version: d.version,
            });
            this.state.execProgressNote = "";
            this.state.bannerMessage = "Đã tiếp nhận và bắt đầu thực hiện hồ sơ.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.execError = extractErrorMessage(err, "Không thể nhận việc.");
        } finally {
            this.state.busy = false;
        }
    }

    async updateProgress() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (!this.state.execProgressNote.trim()) {
            this.state.execError = "Nhập ghi chú cập nhật tiến độ trước khi lưu.";
            return;
        }
        this.state.busy = true;
        this.state.execError = "";
        try {
            await this.orm.call("tp.request", "action_update_execution_progress", [[d.id]], {
                note: this.state.execProgressNote,
                expected_version: d.version,
            });
            this.state.execProgressNote = "";
            this.notification.add("Đã cập nhật tiến độ thực hiện.", { type: "success" });
            await this.load();
        } catch (err) {
            this.state.execError = extractErrorMessage(err, "Không thể cập nhật tiến độ.");
        } finally {
            this.state.busy = false;
        }
    }

    async createRepairRecord() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.execError = "";
        try {
            const res = await this.orm.call("tp.request", "action_create_equipment_repair", [[d.id]], {
                expected_version: d.version,
            });
            this.state.bannerMessage = `Đã tạo phiếu sửa chữa thực tế ${res?.repair_code || ""} trong Kho thiết bị.`;
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
        } catch (err) {
            this.state.execError = extractErrorMessage(err, "Không thể tạo phiếu sửa chữa.");
        } finally {
            this.state.busy = false;
        }
    }

    async createPurchaseProposal() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.execError = "";
        try {
            const res = await this.orm.call("tp.request", "action_create_equipment_proposal", [[d.id]], {
                expected_version: d.version,
            });
            this.state.bannerMessage = `Đã lập đề xuất mua sắm ${res?.proposal_code || ""} trong Kho thiết bị.`;
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
        } catch (err) {
            this.state.execError = extractErrorMessage(err, "Không thể lập đề xuất mua sắm.");
        } finally {
            this.state.busy = false;
        }
    }

    async assignExecutor() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const targetUid = Number(this.state.assignExecutorUserId || 0);
        if (!targetUid) {
            this.state.assignExecutorError = "Vui lòng chọn người phụ trách thực hiện.";
            return;
        }
        this.state.busy = true;
        this.state.assignExecutorError = "";
        try {
            const res = await this.orm.call("tp.request", "action_assign_executor", [[d.id]], {
                executor_user_id: targetUid,
                note: this.state.assignExecutorNote || "",
                expected_version: d.version,
            });
            this.state.assignExecutorNote = "";
            this.state.bannerMessage = `Đã phân công ${res?.assigned_executor_name || "người thực hiện"} xử lý hồ sơ.`;
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.assignExecutorError = extractErrorMessage(err, "Không thể phân công người thực hiện.");
        } finally {
            this.state.busy = false;
        }
    }

    async completeExecution() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const collectedErrors = [];
        const extra = {};
        if (d.handler_kind === "equipment_assign") {
            if (!this.state.execFulfilledEquipId) {
                collectedErrors.push({
                    id: "req_exec_equip",
                    label: "Thiết bị trong kho để cấp phát",
                    location: "Thực hiện sau duyệt",
                    message: "Vui lòng chọn thiết bị đủ điều kiện trong kho để cấp phát.",
                });
            } else {
                extra.fulfilled_equipment_id = Number(this.state.execFulfilledEquipId);
            }
        } else if (d.handler_kind === "equipment_swap") {
            if (!this.state.execFulfilledEquipId) {
                collectedErrors.push({
                    id: "req_exec_equip",
                    label: "Thiết bị mới trong kho để đổi",
                    location: "Thực hiện sau duyệt",
                    message: "Vui lòng chọn thiết bị mới đủ điều kiện trong kho để đổi.",
                });
            } else {
                extra.fulfilled_equipment_id = Number(this.state.execFulfilledEquipId);
            }
            if (!this.state.execOldCondition) {
                collectedErrors.push({
                    id: "req_exec_old_cond",
                    label: "Tình trạng thiết bị cũ khi thu hồi",
                    location: "Thực hiện sau duyệt",
                    message: "Bắt buộc xác nhận tình trạng thực tế của thiết bị cũ khi thu hồi.",
                });
            } else {
                extra.old_equipment_condition = this.state.execOldCondition;
            }
        }

        this.state.execStepFieldErrors = [];
        const execSchema = d.exec_fields_schema || [];
        if (execSchema.length) {
            const execErrs = collectCustomFieldErrors(execSchema, this.state.execStepValues || {});
            if (execErrs.length) {
                this.state.execStepFieldErrors = execErrs;
                collectedErrors.push(...execErrs);
            }
        }
        if (!this.state.execResultNote.trim()) {
            collectedErrors.push({
                id: "req_exec_result",
                label: "Kết quả thực hiện / biên bản xử lý",
                location: "Thực hiện sau duyệt",
                message: "Bắt buộc nhập kết quả thực hiện trước khi xác nhận hoàn thành.",
            });
        }
        if (collectedErrors.length) {
            this.state.execError = "";
            this.state.execErrors = collectedErrors;
            this.state.execAttempt += 1;
            return;
        }

        this.state.busy = true;
        this.state.execError = "";
        this.state.execErrors = [];
        try {
            const res = await this.orm.call("tp.request", "action_complete_execution", [[d.id]], {
                result_note: this.state.execResultNote,
                expected_version: d.version,
                extra_payload: extra,
                step_values: execSchema.length ? (this.state.execStepValues || {}) : null,
            });
            this.state.execResultNote = "";
            this.state.bannerMessage = res?.result_ref
                ? `Đã hoàn thành thực hiện và ghi nhận kết quả (${res.result_ref}).`
                : "Đã hoàn thành thực hiện đề nghị.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.execError = extractErrorMessage(err, "Không thể hoàn thành thực hiện.");
        } finally {
            this.state.busy = false;
        }
    }

    async cancelExecution() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        if (!this.state.execCancelReason.trim()) {
            this.state.execError = "Bắt buộc nhập lý do không thể thực hiện.";
            return;
        }
        this.state.busy = true;
        this.state.execError = "";
        try {
            await this.orm.call("tp.request", "action_cancel_execution", [[d.id]], {
                reason: this.state.execCancelReason,
                expected_version: d.version,
            });
            this.state.showExecCancel = false;
            this.state.execCancelReason = "";
            this.state.bannerMessage = "Đã ghi nhận hủy thực hiện đề nghị.";
            this.notification.add(this.state.bannerMessage, { type: "warning" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.execError = extractErrorMessage(err, "Không thể hủy thực hiện.");
        } finally {
            this.state.busy = false;
        }
    }

    formatMoneyVnd(amount) {
        const n = Number(amount);
        if (!Number.isFinite(n)) return "—";
        return `${new Intl.NumberFormat("vi-VN").format(n)} ₫`;
    }

    onVoucherInput(ev) {
        this.state.voucherRef = ev.target.value;
        this.state.settlementError = "";
    }

    onSettlementNoteInput(ev) {
        this.state.settlementNote = ev.target.value;
    }

    async confirmSettlement() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const ref = (this.state.voucherRef || "").trim();
        if (!ref) {
            this.state.settlementError = "Bắt buộc nhập Số phiếu chi / Mã chứng từ thực tế trước khi đối chiếu.";
            return;
        }
        this.state.busy = true;
        this.state.settlementError = "";
        try {
            await this.orm.call("tp.request", "action_confirm_financial_settlement", [[d.id]], {
                voucher_ref: ref,
                note: this.state.settlementNote,
                expected_version: d.version,
            });
            this.state.voucherRef = "";
            this.state.settlementNote = "";
            this.state.bannerMessage = `Đã đối chiếu chứng từ thực chi (${ref}) thành công.`;
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
        } catch (err) {
            this.state.settlementError = extractErrorMessage(err, "Không thể đối chiếu chứng từ thực chi.");
        } finally {
            this.state.busy = false;
        }
    }

    async createLinkedTask() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.decisionError = "";
        try {
            const res = await this.orm.call("tp.request", "action_create_linked_task", [[d.id]]);
            this.state.bannerMessage = res?.already_existed
                ? `Hồ sơ đã liên kết công việc #${res.id}.`
                : `Đã tạo công việc triển khai "${res?.name || ""}" trong Công việc của tôi.`;
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
        } catch (err) {
            this.state.decisionError = extractErrorMessage(err, "Không thể tạo công việc triển khai.");
        } finally {
            this.state.busy = false;
        }
    }

    // --------------------------------------------------------- Attachments & Comments
    async onUploadAttachment(ev) {
        const files = [...(ev.target.files || [])];
        ev.target.value = "";
        if (!files.length || !this.state.requestId) return;
        this.state.uploading = true;
        this.state.attachmentServerError = null;
        try {
            for (const file of files) {
                const fd = new FormData();
                fd.append("file", file);
                fd.append("request_id", String(this.state.requestId));
                fd.append("csrf_token", odoo.csrf_token);
                const resp = await fetch("/tp_request/attachment/upload", {
                    method: "POST",
                    body: fd,
                    credentials: "same-origin",
                });
                const payload = await resp.json();
                if (!resp.ok || !payload.ok) {
                    throw new Error(payload.error || "Tải tệp thất bại.");
                }
            }
            this.notification.add("Đã tải tệp đính kèm thành công.", { type: "success" });
            await this.load(true);
        } catch (err) {
            this.state.attachmentServerError = saveError(err, { verb: "tải tệp đính kèm" });
        } finally {
            this.state.uploading = false;
        }
    }

    async deleteAttachment(att) {
        if (!att?.id || this.state.busy) return;
        this.state.busy = true;
        this.state.attachmentServerError = null;
        try {
            const fd = new FormData();
            fd.append("csrf_token", odoo.csrf_token);
            const resp = await fetch(`/tp_request/attachment/${att.id}/delete`, {
                method: "POST",
                body: fd,
                credentials: "same-origin",
            });
            const payload = await resp.json();
            if (!resp.ok || !payload.ok) {
                throw new Error(payload.error || "Không xóa được tệp đính kèm.");
            }
            this.notification.add("Đã xóa tệp đính kèm.", { type: "info" });
            await this.load(true);
        } catch (err) {
            this.state.attachmentServerError = saveError(err, { verb: "xóa tệp đính kèm" });
        } finally {
            this.state.busy = false;
        }
    }

    async postComment() {
        const body = this.state.commentBody.trim();
        if (!body || this.state.commentBusy) return;
        this.state.commentBusy = true;
        this.state.commentError = "";
        try {
            await this.orm.call("tp.request", "tp_post_comment", [this.state.requestId, body]);
            this.state.commentBody = "";
            await this.load(true);
        } catch (err) {
            this.state.commentError = extractErrorMessage(err, "Không gửi được trao đổi.");
        } finally {
            this.state.commentBusy = false;
        }
    }

    renderComment(body) {
        return markup(String(body || ""));
    }

    // --------------------------------------------------------- REQ-ROUTE-001 route choice / escalation
    get draftRoute() {
        return (this.state.draftPreview || this.state.data?.route_preview)?.route || null;
    }

    get showDraftPicker() {
        const r = this.draftRoute;
        return Boolean(r && r.mode !== "special" && (r.needs_admin_choice || r.exception_available));
    }

    names(list) {
        return (list || []).map((u) => u.name).join(", ");
    }

    draftRouteError() {
        const r = this.draftRoute;
        const preview = this.state.draftPreview || this.state.data?.route_preview;
        if (!r || r.mode === "special" || (this.state.draftPreview && preview?.can_submit)) {
            return "";
        }
        const c = this.state.draftChoice;
        if (r.needs_admin_choice && !(c.system_admin || c.admin_user_ids.length)) {
            return "Chọn Admin ủy quyền nhận xử lý hoặc chọn “Gửi admin hệ thống xử lý” trước khi gửi.";
        }
        if (r.exception_available && !c.system_admin) {
            return `${r.head_message || "Phòng ban chưa có Trưởng phòng hợp lệ."} Chọn “Gửi admin hệ thống xử lý” nếu muốn gửi ngoại lệ.`;
        }
        return "";
    }

    async onDraftChoice(next) {
        const d = this.state.data;
        this.state.draftChoice = {
            admin_user_ids: [...(next?.admin_user_ids || [])],
            system_admin: Boolean(next?.system_admin),
        };
        this.state.decisionError = "";
        this.state.editFieldErrors = (this.state.editFieldErrors || []).filter((e) => e.id !== "req_route_admin");
        if (!d) return;
        try {
            this.state.draftPreview = await this.orm.silent.call("tp.request", "tp_preview_route", [
                d.type_id,
                d.project_id || false,
                this.state.draftChoice,
            ]);
        } catch {
            this.state.draftPreview = null;
        }
    }

    openRouteDialog(mode) {
        const d = this.state.data;
        if (!d) return;
        this.state.routeDialog = {
            mode,
            choice: { admin_user_ids: [], system_admin: false },
            note: mode === "intervene_approve" ? this.state.interveneNote : this.state.decisionNote,
            error: "",
        };
    }

    closeRouteDialog() {
        if (this.state.busy) return;
        this.state.routeDialog = null;
    }

    onDialogKeydown(ev) {
        if (ev.key === "Escape") {
            ev.stopPropagation();
            this.closeRouteDialog();
        }
    }

    onDialogChoice(next) {
        if (!this.state.routeDialog) return;
        this.state.routeDialog.choice = {
            admin_user_ids: [...(next?.admin_user_ids || [])],
            system_admin: Boolean(next?.system_admin),
        };
        this.state.routeDialog.error = "";
    }

    get routeDialogTitle() {
        const mode = this.state.routeDialog?.mode;
        if (mode === "escalate") return "Chuyển lên admin";
        if (mode === "intervene_approve") return "Admin hệ thống phê duyệt (can thiệp)";
        return "Phê duyệt và chuyển Admin xử lý bước tiếp theo";
    }

    get routeDialogConfirmLabel() {
        const mode = this.state.routeDialog?.mode;
        if (mode === "escalate") return "Chuyển yêu cầu";
        return "Phê duyệt";
    }

    async confirmRouteDialog() {
        const d = this.state.data;
        const dlg = this.state.routeDialog;
        if (!d || !dlg || this.state.busy) return;
        const c = dlg.choice;
        if (!(c.system_admin || c.admin_user_ids.length)) {
            dlg.error = "Chọn ít nhất một Admin nhận xử lý, hoặc chọn “Gửi admin hệ thống xử lý”.";
            return;
        }
        if (dlg.mode === "intervene_approve" && !(dlg.note || "").trim()) {
            dlg.error = "Admin hệ thống can thiệp ngoài tuyến phải nhập lý do rõ ràng.";
            return;
        }
        this.state.busy = true;
        dlg.error = "";
        try {
            let res;
            if (dlg.mode === "escalate") {
                res = await this.orm.call("tp.request", "action_escalate_to_admin", [[d.id]], {
                    admin_user_ids: c.admin_user_ids,
                    system_admin: c.system_admin,
                    note: dlg.note,
                    expected_version: d.version,
                });
            } else {
                const extraArgs = this._collectApproverPayload({ skipRequiredStepFields: dlg.mode === "intervene_approve" });
                if (extraArgs === null) {
                    dlg.error = this.state.decisionError || "Kiểm tra lại thông tin trường tại bước duyệt.";
                    return;
                }
                res = await this.orm.call("tp.request", "action_approve_step", [[d.id]], {
                    note: dlg.note,
                    expected_version: d.version,
                    admin_user_ids: c.admin_user_ids,
                    system_admin: c.system_admin,
                    intervene: dlg.mode === "intervene_approve",
                    ...extraArgs,
                });
            }
            this.state.routeDialog = null;
            this.state.decisionNote = "";
            this.state.interveneNote = "";
            this.state.bannerMessage = res?.next_label || "Đã cập nhật tuyến xử lý.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            dlg.error = extractErrorMessage(err, "Không thể cập nhật tuyến xử lý.");
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    async doIntervene(kind) {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        const reason = (this.state.interveneNote || "").trim();
        if (!reason) {
            this.state.interveneError = "Admin hệ thống can thiệp ngoài tuyến phải nhập lý do rõ ràng.";
            return;
        }
        if (kind === "approve" && d.permissions?.approve_needs_admin_choice) {
            this.openRouteDialog("intervene_approve");
            return;
        }
        const method = { approve: "action_approve_step", return: "action_return", reject: "action_reject" }[kind];
        const kwargs = kind === "approve"
            ? { note: reason, expected_version: d.version, intervene: true }
            : { reason, expected_version: d.version, intervene: true };
        this.state.busy = true;
        this.state.interveneError = "";
        try {
            const res = await this.orm.call("tp.request", method, [[d.id]], kwargs);
            this.state.interveneNote = "";
            this.state.bannerMessage = res?.next_label || "Admin hệ thống đã xử lý hồ sơ và ghi lịch sử can thiệp.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            this.state.interveneError = extractErrorMessage(err, "Không thể xử lý can thiệp.");
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    get latestSteps() {
        const steps = this.state.data?.steps || [];
        if (!steps.length) return [];
        const maxVer = Math.max(...steps.map((s) => s.request_version || 1));
        return steps.filter((s) => (s.request_version || 1) === maxVer);
    }

    get archivedSteps() {
        const steps = this.state.data?.steps || [];
        if (!steps.length) return [];
        const maxVer = Math.max(...steps.map((s) => s.request_version || 1));
        return steps.filter((s) => (s.request_version || 1) < maxVer);
    }

    // --------------------------------------------------------- Forward & Followers & Progress (REQ-BASE-PARITY-001)
    openForwardDialog(approveFirst = false) {
        const d = this.state.data;
        if (!d || !d.permissions?.can_forward) return;
        this.state.forwardDialog = {
            approve: Boolean(approveFirst),
            user_ids: [],
            note: this.state.decisionNote || "",
            query: "",
            attempt: 0,
            fieldErrors: [],
            serverError: null,
        };
    }

    closeForwardDialog() {
        if (!this.state.busy) {
            this.state.forwardDialog = null;
        }
    }

    get filteredForwardCandidates() {
        const list = this.state.data?.forward_candidates || [];
        const q = (this.state.forwardDialog?.query || "").trim().toLowerCase();
        if (!q) return list;
        return list.filter((u) => `${u.name} ${u.login || ""} ${u.department || ""}`.toLowerCase().includes(q));
    }

    toggleForwardUser(uid, ev) {
        const dlg = this.state.forwardDialog;
        if (!dlg) return;
        const set = new Set(dlg.user_ids || []);
        if (ev.target.checked) set.add(uid);
        else set.delete(uid);
        dlg.user_ids = [...set];
        dlg.fieldErrors = [];
    }

    async confirmForwardDialog() {
        const d = this.state.data;
        const dlg = this.state.forwardDialog;
        if (!d || !dlg || this.state.busy) return;
        dlg.attempt += 1;
        dlg.fieldErrors = [];
        dlg.serverError = null;
        const errs = [];
        if (!(dlg.user_ids || []).length) {
            errs.push({
                id: "req_forward_users",
                label: "Người nhận chuyển tiếp",
                location: "Chuyển tiếp xử lý",
                message: "Vui lòng chọn ít nhất một người nhận chuyển tiếp.",
            });
        }
        const needNote = d.permissions?.require_note_on_forward || (dlg.approve && d.permissions?.require_note_on_approve);
        if (needNote && !(dlg.note || "").trim()) {
            errs.push({
                id: "req_forward_note",
                label: "Ý kiến chuyển tiếp",
                location: "Chuyển tiếp xử lý",
                message: "Loại đề nghị này bắt buộc nhập ý kiến khi chuyển tiếp.",
            });
        }
        if (errs.length) {
            dlg.fieldErrors = errs;
            return;
        }
        this.state.busy = true;
        try {
            const res = await this.orm.call("tp.request", "action_forward", [[d.id], dlg.user_ids], {
                note: dlg.note,
                approve: Boolean(dlg.approve),
                expected_version: d.version,
            });
            this.state.forwardDialog = null;
            this.state.decisionNote = "";
            this.state.bannerMessage = res?.next_label || "Đã chuyển tiếp đề nghị thành công.";
            this.notification.add(this.state.bannerMessage, { type: "success" });
            await this.load();
            this.env.bus.trigger("TP_REQUEST:LIVE_UPDATED", { request_id: this.state.requestId });
            this.env.bus.trigger("TP_REQUEST:REFRESH_COUNTS");
        } catch (err) {
            dlg.serverError = saveError(err, { verb: "chuyển tiếp đề nghị" });
            await this.load(true);
        } finally {
            this.state.busy = false;
        }
    }

    openFollowerEditor() {
        const d = this.state.data;
        if (!d || !d.permissions?.can_edit_followers) return;
        this.state.followerIds = (d.followers || []).map((f) => f.id);
        this.state.followerQuery = "";
        this.state.followerServerError = null;
        this.state.showFollowerEditor = true;
    }

    get filteredFollowerCandidates() {
        const list = this.state.data?.follower_candidates || [];
        const q = (this.state.followerQuery || "").trim().toLowerCase();
        if (!q) return list;
        return list.filter((u) => `${u.name} ${u.login || ""} ${u.department || ""}`.toLowerCase().includes(q));
    }

    toggleDetailFollower(uid) {
        const set = new Set(this.state.followerIds || []);
        if (set.has(uid)) set.delete(uid);
        else set.add(uid);
        this.state.followerIds = [...set];
    }

    async saveFollowers() {
        const d = this.state.data;
        if (!d || this.state.busy) return;
        this.state.busy = true;
        this.state.followerServerError = null;
        try {
            await this.orm.call("tp.request", "action_update_followers", [[d.id], this.state.followerIds]);
            this.state.showFollowerEditor = false;
            this.notification.add("Đã cập nhật danh sách người theo dõi.", { type: "success" });
            await this.load();
        } catch (err) {
            this.state.followerServerError = saveError(err, { verb: "cập nhật người theo dõi" });
        } finally {
            this.state.busy = false;
        }
    }
}

registry.category("actions").add("tp_request.detail", TpRequestDetail);
