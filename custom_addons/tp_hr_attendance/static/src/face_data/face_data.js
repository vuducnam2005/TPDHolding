import { Component, onMounted, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { Dialog } from "@web/core/dialog/dialog";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
const ALLOWED_MIME_TYPES = new Set(["image/jpeg", "image/jpg", "image/png", "image/webp"]);
const ALLOWED_EXT_RE = /\.(jpe?g|png|webp)$/i;
const ACTIVE_SYNC_STATES = new Set(["pending_send", "processing", "pending_suspend", "pending_delete"]);

const UI_SYNC_TONE = {
    synced: "synced",
    pending: "pending",
    updating: "pending",
    no_data: "empty",
    deleted: "deleted",
    error: "error",
};

const UI_FACE_TONE = {
    registered: "synced",
    updating: "pending",
    deleted: "empty",
    no_data: "empty",
};

function readFileAsDataUrl(file) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(new Error("Không thể đọc tệp ảnh từ máy tính. Vui lòng thử lại."));
        reader.readAsDataURL(file);
    });
}

function normalizeMatch(value) {
    return String(value || "")
        .trim()
        .replace(/\s+/g, " ")
        .toLowerCase();
}

function validateImageFileClient(file, inputId = "tpFaceAddFileInput") {
    if (!file) {
        return [{ id: inputId, label: "Ảnh khuôn mặt", message: "Vui lòng chọn một tệp ảnh chân dung." }];
    }
    const mime = String(file.type || "").toLowerCase();
    const okType = mime ? ALLOWED_MIME_TYPES.has(mime) : ALLOWED_EXT_RE.test(file.name || "");
    if (!okType) {
        return [{
            id: inputId,
            label: "Định dạng ảnh",
            message: "Định dạng ảnh chưa được hỗ trợ. Vui lòng chọn ảnh JPG, PNG hoặc WEBP.",
        }];
    }
    if (file.size > MAX_UPLOAD_BYTES) {
        const mb = (file.size / (1024 * 1024)).toFixed(1);
        return [{
            id: inputId,
            label: "Dung lượng ảnh",
            message: `Dung lượng ảnh quá lớn (${mb} MB). Vui lòng chọn ảnh không vượt quá 5 MB.`,
        }];
    }
    if (file.size < 1024) {
        return [{
            id: inputId,
            label: "Tệp ảnh",
            message: "Tệp ảnh quá nhỏ hoặc bị hỏng. Vui lòng chọn ảnh chân dung rõ nét hơn.",
        }];
    }
    return [];
}

function isAccessDeniedError(error) {
    const cls = String(error?.data?.name || error?.exceptionName || "");
    const msg = String(error?.data?.message || error?.message || "").toLowerCase();
    return cls.includes("AccessError") || msg.includes("không có quyền") || msg.includes("truy cập bị từ chối");
}

/**
 * Lightbox popup to view an employee's photo enlarged without ever exposing technical file URLs.
 */
export class FacePhotoLightboxDialog extends Component {
    static template = "tp_hr_attendance.FacePhotoLightboxDialog";
    static components = { Dialog };
    props = useProps();

    setup() {
        this.state = proxy({
            imgFailed: false,
        });
    }

    get hasPhoto() {
        return Boolean(this.props.photoUrl && !this.state.imgFailed);
    }

    onImgError() {
        this.state.imgFailed = true;
    }
}

/**
 * 3-step Add Face Data wizard:
 *   1. Chọn nhân viên (search, avatar/code/dept, blocks employees who already have active face data)
 *   2. Tải ảnh (drag & drop + file picker + instant preview + client/server InlineErrors)
 *   3. Xác nhận (employee + photo + device + exact notice -> Thêm và đồng bộ)
 */
export class FaceAddDialog extends Component {
    static template = "tp_hr_attendance.FaceAddDialog";
    static components = { Dialog, InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this._destroyed = false;

        const preRow = this.props.preselectedRow || null;
        const employees = this.props.employees || [];
        const preEmp = preRow?.employee_id
            ? employees.find((e) => e.id === preRow.employee_id && !e.has_active_face) || null
            : null;
        const defaultDeviceId = preRow?.source_id || this.props.devices?.[0]?.id || "";

        this.state = proxy({
            step: preEmp ? 2 : 1,
            search: "",
            selectedEmployeeId: preEmp ? preEmp.id : 0,
            sourceId: defaultDeviceId ? String(defaultDeviceId) : "",
            quickPreviewEmp: null,
            dragging: false,
            rawPhotoDataUrl: "",
            previewDataUrl: "",
            fileName: "",
            validating: false,
            submitting: false,
            errors: [],
            serverError: null,
            attempt: 0,
            brokenEmpPhotos: {},
        });

        onWillUnmount(() => {
            this._destroyed = true;
        });
    }

    get filteredEmployees() {
        const list = this.props.employees || [];
        const q = normalizeMatch(this.state.search);
        if (!q) {
            return list;
        }
        return list.filter((e) => {
            const hay = normalizeMatch(`${e.name || ""} ${e.code || ""} ${e.department_name || ""}`);
            return hay.includes(q);
        });
    }

    get selectedEmployee() {
        return (this.props.employees || []).find((e) => e.id === this.state.selectedEmployeeId) || null;
    }

    get selectedDevice() {
        const id = Number(this.state.sourceId);
        return (this.props.devices || []).find((d) => d.id === id) || (this.props.devices || [])[0] || null;
    }

    empFacePhoto(emp) {
        const url = emp?.face_photo_url || "";
        if (!url || !emp.has_face_photo || this.state.brokenEmpPhotos[url]) {
            return "";
        }
        return url;
    }

    onEmpFacePhotoError(emp) {
        const url = emp?.face_photo_url || "";
        if (url) {
            this.state.brokenEmpPhotos[url] = true;
        }
    }

    selectEmployee(emp) {
        if (!emp || emp.has_active_face) {
            return;
        }
        this.state.selectedEmployeeId = emp.id;
        this.state.quickPreviewEmp = null;
        this.state.errors = [];
        this.state.serverError = null;
    }

    toggleQuickPreview(emp, ev) {
        ev?.stopPropagation();
        if (this.state.quickPreviewEmp?.id === emp.id) {
            this.state.quickPreviewEmp = null;
        } else {
            this.state.quickPreviewEmp = emp;
        }
    }

    goToStep(nextStep) {
        this.state.errors = [];
        this.state.serverError = null;
        if (nextStep === 2) {
            if (!this.selectedEmployee) {
                this.state.errors = [{ id: "tpFaceEmpSearch", label: "Nhân viên", message: "Vui lòng chọn một nhân viên chưa có dữ liệu khuôn mặt." }];
                this.state.attempt++;
                return;
            }
            if (this.selectedEmployee.has_active_face) {
                this.state.errors = [{ id: "tpFaceEmpSearch", label: "Nhân viên", message: "Nhân viên này đã có dữ liệu khuôn mặt. Vui lòng dùng nút Sửa để thay ảnh mới." }];
                this.state.attempt++;
                return;
            }
        }
        if (nextStep === 3) {
            if (!this.state.previewDataUrl || !this.state.rawPhotoDataUrl) {
                this.state.errors = [{ id: "tpFaceAddFileInput", label: "Ảnh khuôn mặt", message: "Vui lòng tải lên ảnh khuôn mặt hợp lệ trước khi chuyển sang bước xác nhận." }];
                this.state.attempt++;
                return;
            }
        }
        this.state.step = nextStep;
    }

    triggerFilePicker() {
        document.getElementById("tpFaceAddFileInput")?.click();
    }

    onDragOver(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        if (!this.state.dragging) {
            this.state.dragging = true;
        }
    }

    onDragLeave(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        this.state.dragging = false;
    }

    async onDropFile(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        this.state.dragging = false;
        const file = ev.dataTransfer?.files?.[0];
        if (file) {
            await this.processFile(file);
        }
    }

    async onFileSelected(ev) {
        const file = ev.target?.files?.[0];
        if (ev.target) {
            ev.target.value = "";
        }
        if (file) {
            await this.processFile(file);
        }
    }

    async processFile(file) {
        this.state.errors = [];
        this.state.serverError = null;
        const clientErrors = validateImageFileClient(file);
        if (clientErrors.length) {
            this.state.rawPhotoDataUrl = "";
            this.state.previewDataUrl = "";
            this.state.fileName = "";
            this.state.errors = clientErrors;
            this.state.attempt++;
            return;
        }

        this.state.validating = true;
        try {
            const dataUrl = await readFileAsDataUrl(file);
            if (this._destroyed) {
                return;
            }
            // Instant local preview while server verifies resolution & lighting quality
            this.state.previewDataUrl = dataUrl;
            this.state.fileName = file.name || "anh-khuon-mat.jpg";
            const res = await this.orm.call("tp.hr.attendance.face.profile", "tp_face_validate_preview", [dataUrl]);
            if (this._destroyed) {
                return;
            }
            this.state.rawPhotoDataUrl = dataUrl;
            this.state.previewDataUrl = res.preview_data_url || dataUrl;
            this.state.errors = [];
        } catch (error) {
            if (this._destroyed) {
                return;
            }
            this.state.rawPhotoDataUrl = "";
            this.state.previewDataUrl = "";
            this.state.fileName = "";
            this.state.serverError = saveError(error, { verb: "kiểm tra ảnh khuôn mặt" });
            this.state.attempt++;
        } finally {
            if (!this._destroyed) {
                this.state.validating = false;
            }
        }
    }

    clearPhoto() {
        this.state.rawPhotoDataUrl = "";
        this.state.previewDataUrl = "";
        this.state.fileName = "";
        this.state.errors = [];
        this.state.serverError = null;
    }

    async submit() {
        if (this.state.submitting || this.state.validating) {
            return;
        }
        const emp = this.selectedEmployee;
        if (!emp || !this.state.rawPhotoDataUrl) {
            this.state.errors = [{ id: "tpFaceAddFileInput", label: "Dữ liệu khuôn mặt", message: "Vui lòng hoàn tất chọn nhân viên và tải ảnh hợp lệ." }];
            this.state.attempt++;
            return;
        }
        this.state.submitting = true;
        this.state.errors = [];
        this.state.serverError = null;
        try {
            const res = await this.orm.call("tp.hr.attendance.face.profile", "tp_face_register_photo", [
                emp.id,
                this.state.rawPhotoDataUrl,
                Number(this.state.sourceId) || false,
                null,
                emp.profile_id ? emp.data_version : null,
                "add",
            ]);
            if (this._destroyed) {
                return;
            }
            this.props.onSubmitted?.(res);
            this.props.close();
        } catch (error) {
            if (this._destroyed) {
                return;
            }
            this.state.serverError = saveError(error, { verb: "thêm dữ liệu khuôn mặt" });
            this.state.attempt++;
        } finally {
            if (!this._destroyed) {
                this.state.submitting = false;
            }
        }
    }
}

/**
 * Side-by-side Edit Face Data modal:
 *   Left: current active photo (kept active on device until the new photo is confirmed)
 *   Right: new photo dropzone + instant preview + validation
 */
export class FaceEditDialog extends Component {
    static template = "tp_hr_attendance.FaceEditDialog";
    static components = { Dialog, InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this._destroyed = false;

        this.state = proxy({
            dragging: false,
            rawPhotoDataUrl: "",
            previewDataUrl: "",
            fileName: "",
            validating: false,
            submitting: false,
            currentImgFailed: false,
            errors: [],
            serverError: null,
            attempt: 0,
        });

        onWillUnmount(() => {
            this._destroyed = true;
        });
    }

    get row() {
        return this.props.row || {};
    }

    get facePhotoUrl() {
        const url = this.row.face_photo_url || "";
        if (!url || !this.row.has_face_photo || this.state.avatarFailed) {
            return "";
        }
        return url;
    }

    get currentPhotoUrl() {
        const url = this.row.face_photo_url || "";
        if (!url || !this.row.has_face_photo || this.state.currentImgFailed) {
            return "";
        }
        return url;
    }

    onCurrentImgError() {
        this.state.currentImgFailed = true;
    }

    triggerFilePicker() {
        document.getElementById("tpFaceEditFileInput")?.click();
    }

    onDragOver(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        this.state.dragging = true;
    }

    onDragLeave(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        this.state.dragging = false;
    }

    async onDropFile(ev) {
        ev.preventDefault();
        ev.stopPropagation();
        this.state.dragging = false;
        const file = ev.dataTransfer?.files?.[0];
        if (file) {
            await this.processFile(file);
        }
    }

    async onFileSelected(ev) {
        const file = ev.target?.files?.[0];
        if (ev.target) {
            ev.target.value = "";
        }
        if (file) {
            await this.processFile(file);
        }
    }

    async processFile(file) {
        this.state.errors = [];
        this.state.serverError = null;
        const clientErrors = validateImageFileClient(file, "tpFaceEditFileInput");
        if (clientErrors.length) {
            this.state.rawPhotoDataUrl = "";
            this.state.previewDataUrl = "";
            this.state.fileName = "";
            this.state.errors = clientErrors;
            this.state.attempt++;
            return;
        }
        this.state.validating = true;
        try {
            const dataUrl = await readFileAsDataUrl(file);
            if (this._destroyed) {
                return;
            }
            this.state.previewDataUrl = dataUrl;
            this.state.fileName = file.name || "anh-moi.jpg";
            const res = await this.orm.call("tp.hr.attendance.face.profile", "tp_face_validate_preview", [dataUrl]);
            if (this._destroyed) {
                return;
            }
            this.state.rawPhotoDataUrl = dataUrl;
            this.state.previewDataUrl = res.preview_data_url || dataUrl;
            this.state.errors = [];
        } catch (error) {
            if (this._destroyed) {
                return;
            }
            this.state.rawPhotoDataUrl = "";
            this.state.previewDataUrl = "";
            this.state.fileName = "";
            this.state.serverError = saveError(error, { verb: "kiểm tra ảnh mới" });
            this.state.attempt++;
        } finally {
            if (!this._destroyed) {
                this.state.validating = false;
            }
        }
    }

    clearPhoto() {
        this.state.rawPhotoDataUrl = "";
        this.state.previewDataUrl = "";
        this.state.fileName = "";
        this.state.errors = [];
        this.state.serverError = null;
    }

    async submit() {
        if (this.state.submitting || this.state.validating) {
            return;
        }
        if (!this.state.rawPhotoDataUrl) {
            this.state.errors = [{ id: "tpFaceEditFileInput", label: "Ảnh mới", message: "Vui lòng tải lên ảnh khuôn mặt mới trước khi lưu." }];
            this.state.attempt++;
            return;
        }
        this.state.submitting = true;
        this.state.errors = [];
        this.state.serverError = null;
        try {
            const res = await this.orm.call("tp.hr.attendance.face.profile", "tp_face_register_photo", [
                this.row.employee_id,
                this.state.rawPhotoDataUrl,
                this.row.source_id || false,
                null,
                this.row.id ? this.row.data_version : null,
                "edit",
            ]);
            if (this._destroyed) {
                return;
            }
            this.props.onSubmitted?.(res);
            this.props.close();
        } catch (error) {
            if (this._destroyed) {
                return;
            }
            this.state.serverError = saveError(error, { verb: "cập nhật ảnh khuôn mặt" });
            this.state.attempt++;
        } finally {
            if (!this._destroyed) {
                this.state.submitting = false;
            }
        }
    }
}

/**
 * Safe Delete Confirmation modal with employee avatar/identity + typed code/name confirmation gate.
 */
export class FaceDeleteDialog extends Component {
    static template = "tp_hr_attendance.FaceDeleteDialog";
    static components = { Dialog, InlineErrors };
    props = useProps();

    setup() {
        this._destroyed = false;
        this.state = proxy({
            confirmText: "",
            busy: false,
            avatarFailed: false,
            serverError: null,
            attempt: 0,
        });
        onWillUnmount(() => {
            this._destroyed = true;
        });
    }

    get row() {
        return this.props.row || {};
    }

    get facePhotoUrl() {
        const url = this.row.face_photo_url || "";
        if (!url || !this.row.has_face_photo || this.state.avatarFailed) {
            return "";
        }
        return url;
    }

    get expectedHint() {
        return this.row.employee_code || this.row.employee_name || "";
    }

    get isConfirmedMatch() {
        const typed = normalizeMatch(this.state.confirmText);
        if (!typed) {
            return false;
        }
        const code = normalizeMatch(this.row.employee_code);
        const name = normalizeMatch(this.row.employee_name);
        return Boolean((code && typed === code) || (name && typed === name));
    }

    onKeydown(ev) {
        if (ev.key === "Enter" && this.isConfirmedMatch && !this.state.busy) {
            ev.preventDefault();
            this.confirm();
        }
    }

    async confirm() {
        if (this.state.busy || !this.isConfirmedMatch) {
            return;
        }
        this.state.busy = true;
        this.state.serverError = null;
        try {
            await this.props.onConfirm();
            if (!this._destroyed) {
                this.props.close();
            }
        } catch (error) {
            if (!this._destroyed) {
                this.state.serverError = saveError(error, { verb: "xóa dữ liệu khuôn mặt" });
                this.state.attempt++;
            }
        } finally {
            if (!this._destroyed) {
                this.state.busy = false;
            }
        }
    }
}

/**
 * Redesigned TPD Holding "Dữ liệu khuôn mặt" main view.
 * Clean 8-column department-grouped table (desktop/tablet) + mobile card list + 3 core actions
 * (Thêm, Sửa, Xóa) + Odoo Bus realtime updates preserving scroll & filters.
 */
export class AttendanceFaceData extends Component {
    static template = "tp_hr_attendance.FaceData";
    static components = { InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.action = useService("action");
        this.busService = null;
        try {
            this.busService = useService("bus_service");
        } catch {
            this.busService = null;
        }
        this.tpIdentity = null;
        try {
            this.tpIdentity = useService("tp_identity");
        } catch {
            this.tpIdentity = null;
        }

        this.state = proxy({
            loading: true,
            refreshing: false,
            busyAction: "",
            accessDenied: false,
            data: null,
            serverError: null,
            notice: "",
            noticeTone: "success",
            attempt: 0,
            search: "",
            departmentId: "",
            uiSyncState: "",
            page: 1,
            pageSize: 100,
            collapsedGroups: {},
            brokenPhotoUrls: {},
        });

        this._destroyed = false;
        this._reqId = 0;
        this._searchTimer = null;
        this._busDebounce = null;
        this._pollTimer = null;
        this._unsubBus = null;

        onWillStart(() => this.load());
        onMounted(() => {
            if (this.busService && typeof this.busService.subscribe === "function") {
                try {
                    this._unsubBus = this.busService.subscribe("tp_hr_attendance/face_updated", () => {
                        if (this._destroyed) {
                            return;
                        }
                        browser.clearTimeout(this._busDebounce);
                        this._busDebounce = browser.setTimeout(() => {
                            if (!this._destroyed) {
                                this.load({ silent: true });
                            }
                        }, 220);
                    });
                    this.busService.start?.();
                } catch {
                    this._unsubBus = null;
                }
            }
            this._schedulePoll();
        });
        onWillUnmount(() => {
            this._destroyed = true;
            this._reqId++;
            browser.clearTimeout(this._searchTimer);
            browser.clearTimeout(this._busDebounce);
            browser.clearInterval(this._pollTimer);
            if (typeof this._unsubBus === "function") {
                this._unsubBus();
            }
        });
    }

    _schedulePoll() {
        browser.clearInterval(this._pollTimer);
        this._pollTimer = browser.setInterval(() => {
            if (this._destroyed || document.hidden || this.state.loading || this.state.refreshing) {
                return;
            }
            const hasPending = (this.state.data?.rows || []).some((r) => ACTIVE_SYNC_STATES.has(r.sync_state));
            if (hasPending) {
                this.load({ silent: true });
            }
        }, 4000);
    }

    get data() {
        return this.state.data;
    }

    get uiCounts() {
        return this.data?.ui_counts || {};
    }

    get pendingTotal() {
        return (this.uiCounts.pending || 0) + (this.uiCounts.updating || 0);
    }

    get devices() {
        return this.data?.devices || [];
    }

    get primaryDevice() {
        return this.devices[0] || null;
    }

    get hasOnlineDevice() {
        return this.devices.some((d) => d.device_online);
    }

    get hasOfflineDevice() {
        return this.devices.length > 0 && this.devices.some((d) => !d.device_online);
    }

    get hasActiveFilters() {
        return Boolean((this.state.search || "").trim() || this.state.departmentId || this.state.uiSyncState);
    }

    syncTone(uiState) {
        return UI_SYNC_TONE[uiState] || "empty";
    }

    faceTone(uiState) {
        return UI_FACE_TONE[uiState] || "empty";
    }

    isSyncingRow(row) {
        return row?.ui_sync_state === "pending" || row?.ui_sync_state === "updating";
    }

    canEditRow(row) {
        if (!row?.can_mutate || row.is_employee_deleted || row.is_employee_archived) {
            return false;
        }
        return Boolean(row.has_active_face || (row.id && row.ui_sync_state !== "no_data" && row.ui_sync_state !== "deleted"));
    }

    canDeleteRow(row) {
        if (!row?.can_mutate || !row.id) {
            return false;
        }
        return Boolean(row.ui_sync_state !== "no_data" && row.ui_sync_state !== "deleted");
    }

    /** Group rows by department in exact Danh sách nhân viên (tp_sequence, sequence) order. */
    get groupedRows() {
        const rows = this.data?.rows || [];
        const groups = [];
        const byKey = new Map();
        for (const row of rows) {
            let key;
            let label;
            let isDeletedBucket = false;
            if (row.is_employee_deleted) {
                key = "__deleted__";
                label = "Tài khoản đã xóa (chờ gỡ khuôn mặt)";
                isDeletedBucket = true;
            } else if (row.department_id) {
                key = `dept_${row.department_id}`;
                label = row.department_name || `Phòng ban #${row.department_id}`;
            } else {
                key = "__unassigned__";
                label = "Chưa phân phòng ban";
            }
            let grp = byKey.get(key);
            if (!grp) {
                grp = {
                    key,
                    label,
                    isDeletedBucket,
                    rows: [],
                    syncedCount: 0,
                    collapsed: Boolean(this.state.collapsedGroups[key]),
                };
                byKey.set(key, grp);
                groups.push(grp);
            }
            grp.rows.push(row);
            if (row.ui_sync_state === "synced") {
                grp.syncedCount += 1;
            }
        }
        return groups;
    }

    toggleGroup(groupKey) {
        this.state.collapsedGroups[groupKey] = !this.state.collapsedGroups[groupKey];
    }

    rowFacePhotoUrl(row) {
        const url = row?.face_photo_url || "";
        if (!url || !row.has_face_photo || this.state.brokenPhotoUrls[url]) {
            return "";
        }
        return url;
    }

    onFacePhotoError(row) {
        const url = row?.face_photo_url || "";
        if (url) {
            this.state.brokenPhotoUrls[url] = true;
        }
    }

    rowPhotoTitle(row) {
        if (!row?.can_mutate) {
            return "Ảnh khuôn mặt được bảo vệ theo phân quyền quản trị";
        }
        if (this.rowFacePhotoUrl(row)) {
            return `Xem ảnh khuôn mặt của ${row.employee_name}`;
        }
        return `Chưa có ảnh khuôn mặt cho ${row.employee_name}`;
    }

    openPhotoLightbox(row) {
        const photoUrl = this.rowFacePhotoUrl(row);
        let photoCaption = "Nhân viên chưa có dữ liệu ảnh khuôn mặt";
        if (photoUrl) {
            photoCaption =
                row.face_photo_source === "device_history"
                    ? "Ảnh khuôn mặt gốc đồng bộ từ máy chấm công"
                    : "Ảnh khuôn mặt đang dùng trên máy chấm công";
        } else if (!row.can_mutate) {
            photoCaption = "Ảnh khuôn mặt được bảo vệ theo phân quyền quản trị";
        } else if (row.has_active_face) {
            photoCaption = "Đã đăng ký trực tiếp trên máy chấm công (chưa lưu bản xem trước)";
        }
        this.dialog.add(FacePhotoLightboxDialog, {
            employeeName: row.employee_name,
            employeeCode: row.employee_code,
            departmentName: row.department_name,
            initials: row.employee_initials,
            photoUrl,
            photoCaption,
            isProtected: !row.can_mutate,
        });
    }

    async load({ silent = false } = {}) {
        if (this._destroyed) {
            return;
        }
        const scrollEl = document.querySelector(".o_tp_att_face");
        const savedScrollTop = scrollEl ? scrollEl.scrollTop : 0;
        const req = ++this._reqId;
        this.state[silent ? "refreshing" : "loading"] = true;
        try {
            const orm = silent ? this.orm.silent : this.orm;
            const res = await orm.call("tp.hr.attendance.face.profile", "tp_face_overview", [
                {
                    search: (this.state.search || "").trim(),
                    department_id: Number(this.state.departmentId) || 0,
                    ui_sync_state: this.state.uiSyncState || "",
                    page: this.state.page,
                    page_size: this.state.pageSize,
                },
            ]);
            if (this._destroyed || req !== this._reqId) {
                return;
            }
            this.state.data = res;
            this.state.accessDenied = false;
            if (!silent) {
                this.state.serverError = null;
            }
            if (silent && savedScrollTop > 0) {
                browser.requestAnimationFrame(() => {
                    const el = !this._destroyed ? document.querySelector(".o_tp_att_face") : null;
                    if (el) {
                        el.scrollTop = savedScrollTop;
                    }
                });
            }
        } catch (error) {
            if (this._destroyed || req !== this._reqId) {
                return;
            }
            if (isAccessDeniedError(error)) {
                this.state.accessDenied = true;
                this.state.serverError = null;
            } else if (!silent) {
                this.state.serverError = saveError(error, { verb: "tải dữ liệu khuôn mặt", write: false });
                this.state.attempt++;
            }
        } finally {
            if (!this._destroyed && req === this._reqId) {
                this.state.loading = false;
                this.state.refreshing = false;
            }
        }
    }

    onSearchInput(ev) {
        this.state.search = ev.target.value;
        this.state.page = 1;
        browser.clearTimeout(this._searchTimer);
        this._searchTimer = browser.setTimeout(() => {
            if (!this._destroyed) {
                this.load({ silent: true });
            }
        }, 220);
    }

    applyFilter(patch) {
        Object.assign(this.state, patch, { page: 1 });
        return this.load({ silent: Boolean(this.state.data) });
    }

    resetFilters() {
        Object.assign(this.state, {
            search: "",
            departmentId: "",
            uiSyncState: "",
            page: 1,
        });
        return this.load({ silent: Boolean(this.state.data) });
    }

    async refreshNow() {
        if (this.state.refreshing || this.state.loading) {
            return;
        }
        await this.load({ silent: true });
    }

    goPage(nextPage) {
        const total = this.data?.pagination?.page_count || 1;
        const clamped = Math.min(Math.max(1, Number(nextPage) || 1), total);
        if (clamped !== this.state.page) {
            this.state.page = clamped;
            this.load({ silent: true });
        }
    }

    goAttendanceOverview() {
        this.action.doAction("tp_hr_attendance.action_attendance_overview");
    }

    openAddModal(preselectedRow = null) {
        if (!this.devices.length) {
            this.state.serverError = {
                title: "Chưa kết nối máy chấm công",
                message: "Hiện chưa có máy chấm công nào được thiết lập để đồng bộ khuôn mặt.",
            };
            this.state.attempt++;
            return;
        }
        this.dialog.add(FaceAddDialog, {
            preselectedRow,
            devices: this.devices,
            employees: this.data?.employees || [],
            onSubmitted: (res) => {
                if (this._destroyed) {
                    return;
                }
                const offline = this.hasOfflineDevice;
                this.state.noticeTone = offline ? "warning" : "success";
                this.state.notice = offline
                    ? "Đã lưu ảnh khuôn mặt. Yêu cầu đang chờ máy chấm công kết nối lại để hoàn tất đồng bộ."
                    : res?.message || "Đã gửi ảnh khuôn mặt tới máy chấm công. Trạng thái sẽ tự cập nhật khi hoàn tất.";
                this.load({ silent: true });
            },
        });
    }

    openEditModal(row) {
        if (!row || !this.canEditRow(row)) {
            return;
        }
        this.dialog.add(FaceEditDialog, {
            row,
            onSubmitted: (res) => {
                if (this._destroyed) {
                    return;
                }
                const offline = this.hasOfflineDevice;
                this.state.noticeTone = offline ? "warning" : "success";
                this.state.notice = offline
                    ? "Đã lưu ảnh khuôn mặt mới. Ảnh cũ vẫn đang hoạt động cho tới khi máy kết nối lại và xác nhận ảnh mới."
                    : res?.message || "Đã gửi ảnh khuôn mặt mới tới máy chấm công.";
                this.load({ silent: true });
            },
        });
    }

    openDeleteModal(row) {
        if (!row || !this.canDeleteRow(row)) {
            return;
        }
        this.dialog.add(FaceDeleteDialog, {
            row,
            onConfirm: async () => {
                const res = await this.orm.call("tp.hr.attendance.face.profile", "tp_face_delete", [
                    row.id,
                    row.data_version,
                ]);
                if (this._destroyed) {
                    return;
                }
                const offline = !row.device_online;
                this.state.noticeTone = offline ? "warning" : "success";
                this.state.notice = offline
                    ? "Đã tạo yêu cầu xóa khuôn mặt — đang chờ máy chấm công xác nhận khi kết nối lại."
                    : res?.message || "Đã gửi yêu cầu xóa dữ liệu khuôn mặt tới máy chấm công.";
                await this.load({ silent: true });
            },
        });
    }

    async retryRow(row) {
        if (!row?.id || this.state.busyAction) {
            return;
        }
        this.state.busyAction = `retry:${row.id}`;
        this.state.serverError = null;
        this.state.notice = "";
        try {
            const res = await this.orm.call("tp.hr.attendance.face.profile", "tp_face_retry", [[row.id]]);
            if (this._destroyed) {
                return;
            }
            this.state.noticeTone = "success";
            this.state.notice = res?.message || "Đã gửi lại yêu cầu đồng bộ tới máy chấm công.";
            await this.load({ silent: true });
        } catch (error) {
            if (!this._destroyed) {
                this.state.serverError = saveError(error, { verb: "thử lại đồng bộ khuôn mặt" });
                this.state.attempt++;
            }
        } finally {
            if (!this._destroyed) {
                this.state.busyAction = "";
            }
        }
    }
}

registry.category("actions").add("tp_hr_attendance.face_data", AttendanceFaceData);
