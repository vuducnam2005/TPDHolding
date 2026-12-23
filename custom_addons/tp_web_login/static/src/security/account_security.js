import { Component, onWillStart, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { deserializeDateTime, formatDateTime } from "@web/core/l10n/dates";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

function initialsOf(name) {
    const parts = String(name || "").trim().split(/[\s·/,-]+/).filter(Boolean);
    if (!parts.length) {
        return "?";
    }
    if (parts.length === 1) {
        return parts[0].slice(0, 1).toUpperCase();
    }
    return (parts[0].slice(0, 1) + parts[parts.length - 1].slice(0, 1)).toUpperCase();
}

export class AccountSecurity extends Component {
    static template = "tp_web_login.AccountSecurity";
    static components = { InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.dialog = useService("dialog");
        this.tpIdentity = this.env.services?.tp_identity || null;
        this.tpAvatarCrop = this.env.services?.tp_avatar_crop || null;
        this.tpAvatarPreview = this.env.services?.tp_avatar_preview || null;
        this.state = proxy({
            data: null,
            error: "",
            fieldErrors: [],
            serverError: null,
            errorAttempt: 0,
            notice: "",
            busy: false,
            status: "all",
            limit: 100,
            offset: 0,
            lang: "",
            tz: "",
            saved: false,
            avatarVersion: 0,
            avatarFailed: false,
            pwOpen: false,
            pwBusy: false,
            pwSuccess: "",
            pwServerError: "",
            pwServerObj: null,
            pwAttempt: 0,
            pwCurrent: "",
            pwNew: "",
            pwConfirm: "",
            pwShowCurrent: false,
            pwShowNew: false,
            pwShowConfirm: false,
            pwErrors: { current: "", next: "", confirm: "" },
        });
        onWillStart(() => this.load());
    }

    get initials() {
        return initialsOf(this.state.data?.name || this.state.data?.login);
    }

    get avatarSrc() {
        const uid = this.state.data?.user_id;
        if (!uid) {
            return "";
        }
        if (this.tpIdentity) {
            const partnerId = this.tpIdentity.partnerId || this.state.data?.partner_id;
            if (partnerId && this.tpIdentity.partnerId === partnerId) {
                return this.tpIdentity.avatarUrl;
            }
            return this.tpIdentity.versionedUrl("res.users", uid, "avatar_128");
        }
        return `/web/image/res.users/${uid}/avatar_128?v=${this.state.avatarVersion}`;
    }

    get isAvatarFailed() {
        if (this.tpIdentity && this.state.data?.user_id) {
            return this.tpIdentity.avatarFailed || !this.avatarSrc;
        }
        return this.state.avatarFailed || !this.avatarSrc;
    }

    get totalPages() {
        const count = this.state.data?.session_count || 0;
        return Math.max(1, Math.ceil(count / this.state.limit));
    }

    get currentPage() {
        return Math.floor(this.state.offset / this.state.limit) + 1;
    }

    get pwFieldErrors() {
        const list = [];
        if (this.state.pwErrors.current) {
            list.push({
                id: "tp-pw-current",
                label: "Mật khẩu hiện tại",
                location: "Mật khẩu",
                message: this.state.pwErrors.current,
            });
        }
        if (this.state.pwErrors.next) {
            list.push({
                id: "tp-pw-new",
                label: "Mật khẩu mới",
                location: "Mật khẩu",
                message: this.state.pwErrors.next,
            });
        }
        if (this.state.pwErrors.confirm) {
            list.push({
                id: "tp-pw-confirm",
                label: "Xác nhận mật khẩu mới",
                location: "Mật khẩu",
                message: this.state.pwErrors.confirm,
            });
        }
        return list;
    }

    roleChipClass(roleCode) {
        if (roleCode === "original_admin") {
            return "tp-security-chip is-role-original";
        }
        if (roleCode === "granted_admin" || roleCode === "system_admin") {
            return "tp-security-chip is-role-admin";
        }
        if (roleCode === "hr_manager") {
            return "tp-security-chip is-role-hr";
        }
        return "tp-security-chip is-role-employee";
    }

    sessionChipClass(row) {
        if (row.state === "current") {
            return "tp-security-chip is-enabled";
        }
        if (row.state === "ended_uncleaned") {
            return "tp-security-chip is-warning";
        }
        return "tp-security-chip";
    }

    date(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "Không giới hạn";
    }

    dateOrDash(value) {
        return value ? formatDateTime(deserializeDateTime(value)) : "Chưa có dữ liệu";
    }

    onAvatarError(ev) {
        if (this.tpIdentity) {
            this.tpIdentity.markAvatarFailed(ev);
        }
        this.state.avatarFailed = true;
    }

    openAvatarPreview() {
        const src = this.avatarSrc;
        if (!src || this.isAvatarFailed || !this.tpAvatarPreview) {
            return;
        }
        this.tpAvatarPreview.open({
            url: src,
            fallbackUrl: src,
            title: this.state.data?.name || this.state.data?.login || "",
            subtitle: this.state.data?.login || "",
        });
    }

    onAvatarKeydown(ev) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            ev.stopPropagation();
            this.openAvatarPreview();
        }
    }

    _clearScreenErrors() {
        this.state.error = "";
        this.state.fieldErrors = [];
        this.state.serverError = null;
    }

    async load() {
        this._clearScreenErrors();
        try {
            this.state.data = await this.orm.call("res.users", "tp_my_security", [], {
                status: this.state.status,
                limit: this.state.limit,
                offset: this.state.offset,
            });
            this.state.lang = this.state.data.lang;
            this.state.tz = this.state.data.tz;
        } catch (error) {
            this.state.serverError = saveError(error, {
                verb: "tải thông tin bảo mật",
                write: false,
                note: "Kiểm tra kết nối rồi bấm Thử tải lại.",
            });
            this.state.error =
                error?.data?.message || "Không tải được thông tin bảo mật. Vui lòng thử lại.";
            this.state.errorAttempt++;
        }
    }

    togglePasswordForm() {
        this.state.pwOpen = !this.state.pwOpen;
        this.state.pwServerError = "";
        this.state.pwServerObj = null;
        this.state.pwErrors = { current: "", next: "", confirm: "" };
        if (!this.state.pwOpen) {
            this.resetPasswordInputs();
        } else {
            this.state.pwSuccess = "";
        }
    }

    resetPasswordInputs() {
        this.state.pwCurrent = "";
        this.state.pwNew = "";
        this.state.pwConfirm = "";
        this.state.pwShowCurrent = false;
        this.state.pwShowNew = false;
        this.state.pwShowConfirm = false;
        this.state.pwErrors = { current: "", next: "", confirm: "" };
        this.state.pwServerError = "";
        this.state.pwServerObj = null;
    }

    onPasswordInput(field, event) {
        const value = event.target.value;
        if (field === "current") {
            this.state.pwCurrent = value;
            if (this.state.pwErrors.current) {
                this.state.pwErrors.current = "";
            }
        } else if (field === "next") {
            this.state.pwNew = value;
            if (this.state.pwErrors.next) {
                this.state.pwErrors.next = "";
            }
            if (this.state.pwConfirm && this.state.pwErrors.confirm) {
                this.state.pwErrors.confirm =
                    value === this.state.pwConfirm ? "" : "Xác nhận mật khẩu mới chưa khớp.";
            }
        } else if (field === "confirm") {
            this.state.pwConfirm = value;
            if (this.state.pwErrors.confirm) {
                this.state.pwErrors.confirm = "";
            }
        }
        this.state.pwServerError = "";
        this.state.pwServerObj = null;
    }

    togglePasswordVisibility(field) {
        if (field === "current") {
            this.state.pwShowCurrent = !this.state.pwShowCurrent;
        } else if (field === "next") {
            this.state.pwShowNew = !this.state.pwShowNew;
        } else if (field === "confirm") {
            this.state.pwShowConfirm = !this.state.pwShowConfirm;
        }
    }

    trimPasswordField(field) {
        if (field === "current" && typeof this.state.pwCurrent === "string") {
            this.state.pwCurrent = this.state.pwCurrent.trim();
        } else if (field === "next" && typeof this.state.pwNew === "string") {
            this.state.pwNew = this.state.pwNew.trim();
        } else if (field === "confirm" && typeof this.state.pwConfirm === "string") {
            this.state.pwConfirm = this.state.pwConfirm.trim();
        }
    }

    validatePasswordForm() {
        this.trimPasswordField("current");
        this.trimPasswordField("next");
        this.trimPasswordField("confirm");
        const errors = { current: "", next: "", confirm: "" };
        if (!this.state.pwCurrent) {
            errors.current = "Vui lòng nhập mật khẩu hiện tại.";
        }
        if (!this.state.pwNew || !this.state.pwNew.trim()) {
            errors.next = "Vui lòng nhập mật khẩu mới.";
        }
        if (!this.state.pwConfirm) {
            errors.confirm = "Vui lòng nhập lại mật khẩu mới để xác nhận.";
        } else if (this.state.pwNew !== this.state.pwConfirm) {
            errors.confirm = "Xác nhận mật khẩu mới chưa khớp.";
        }
        this.state.pwErrors = errors;
        return !errors.current && !errors.next && !errors.confirm;
    }

    async submitPasswordChange(event) {
        event.preventDefault();
        if (this.state.pwBusy) {
            return;
        }
        this.state.pwSuccess = "";
        this.state.pwServerError = "";
        this.state.pwServerObj = null;
        if (!this.validatePasswordForm()) {
            this.state.pwAttempt++;
            return;
        }
        this.state.pwBusy = true;
        try {
            await this.orm.call("res.users", "tp_change_my_password", [
                this.state.pwCurrent,
                this.state.pwNew,
                this.state.pwConfirm,
            ]);
            this.resetPasswordInputs();
            this.state.pwOpen = false;
            this.state.pwSuccess =
                "Đã đổi mật khẩu thành công. Phiên hiện tại vẫn được giữ; các thiết bị tin cậy cũ đã được hủy.";
            await this.load();
        } catch (error) {
            const msg =
                error?.data?.message || "Chưa đổi được mật khẩu. Vui lòng kiểm tra lại và thử lại.";
            if (msg.includes("Mật khẩu hiện tại")) {
                this.state.pwErrors = { ...this.state.pwErrors, current: msg };
            } else if (msg.includes("Xác nhận mật khẩu")) {
                this.state.pwErrors = { ...this.state.pwErrors, confirm: msg };
            } else if (msg.includes("mật khẩu mới")) {
                this.state.pwErrors = { ...this.state.pwErrors, next: msg };
            } else {
                this.state.pwServerError = msg;
                this.state.pwServerObj = saveError(error, { verb: "đổi mật khẩu" });
            }
            this.state.pwAttempt++;
        } finally {
            this.state.pwBusy = false;
        }
    }

    async filter(event) {
        this.state[event.target.name] =
            event.target.name === "limit" ? Number(event.target.value) : event.target.value;
        this.state.offset = 0;
        await this.load();
    }

    preference(event) {
        this.state[event.target.name] = event.target.value;
    }

    async page(direction) {
        this.state.offset = Math.max(0, this.state.offset + direction * this.state.limit);
        await this.load();
    }

    passkeySnapshot() {
        return new Map((this.state.data?.passkeys || []).map((key) => [key.id, key.name]));
    }

    /** Passkey success is reported only when the reloaded server list shows the change. */
    passkeyNotice(operation, recordId, before) {
        const after = this.state.data?.passkeys || [];
        if (operation === "passkey_create") {
            const added = after.find((key) => !before.has(key.id));
            return added
                ? `Đã thêm khóa truy cập “${added.name}”. Để dùng: đăng xuất, trên trang đăng nhập chọn “Đăng nhập bằng khóa truy cập” rồi xác thực trên thiết bị đã lưu khóa.`
                : "";
        }
        if (operation === "passkey_remove") {
            const removed = before.has(recordId) && !after.some((key) => key.id === recordId);
            return removed
                ? `Đã thu hồi khóa truy cập “${before.get(recordId)}”. Khóa này không còn dùng để đăng nhập được.`
                : "";
        }
        if (operation === "passkey_rename") {
            const renamed = after.find((key) => key.id === recordId);
            return renamed && before.has(recordId) && renamed.name !== before.get(recordId)
                ? `Đã đổi tên khóa truy cập thành “${renamed.name}”.`
                : "";
        }
        return "";
    }

    async run(operation, recordId = null, successMessage = "") {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this._clearScreenErrors();
        this.state.notice = "";
        const isPasskey = operation.startsWith("passkey_");
        const before = this.passkeySnapshot();
        const confirmPasskey = async () => {
            await this.load();
            const notice = this.passkeyNotice(operation, recordId, before);
            if (notice) {
                this.state.notice = notice;
            }
        };
        try {
            const result = await this.orm.call("res.users", "tp_security_action", [
                operation,
                recordId,
            ]);
            if (result && typeof result === "object" && result.type) {
                await this.action.doAction(result, {
                    onClose: () => (isPasskey ? confirmPasskey() : this.load()),
                });
                await this.load();
            } else if (isPasskey) {
                await confirmPasskey();
            } else {
                if (successMessage) {
                    this.state.notice = successMessage;
                }
                await this.load();
            }
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "thực hiện thao tác bảo mật" });
            this.state.error = error?.data?.message || "Thao tác chưa hoàn tất. Vui lòng thử lại.";
            this.state.errorAttempt++;
        } finally {
            this.state.busy = false;
        }
    }

    confirm(operation, recordId, body, successMessage = "") {
        this.dialog.add(ConfirmationDialog, {
            title: "Xác nhận thay đổi bảo mật",
            body,
            confirmLabel: "Tiếp tục",
            cancelLabel: "Hủy",
            confirm: () => this.run(operation, recordId, successMessage),
        });
    }

    async savePreferences(values = null) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.saved = false;
        this._clearScreenErrors();
        try {
            await this.orm.call("res.users", "tp_save_my_preferences", [
                values || { lang: this.state.lang, tz: this.state.tz },
            ]);
            this.state.saved = true;
            if (values && "image_1920" in values) {
                this.state.avatarFailed = false;
                this.state.avatarVersion++;
                if (this.tpIdentity) {
                    this.tpIdentity.resetAvatarFailure();
                    await this.tpIdentity.refreshCurrent();
                }
            }
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "lưu tùy chọn cá nhân" });
            this.state.error = error?.data?.message || "Chưa lưu được tùy chọn cá nhân.";
            this.state.errorAttempt++;
        } finally {
            this.state.busy = false;
        }
    }

    async _commitAvatar(croppedB64) {
        const res = await this.orm.call("res.users", "tp_update_my_avatar", [croppedB64]);
        this.state.avatarFailed = false;
        this.state.avatarVersion++;
        this.state.notice = "Đã cập nhật ảnh đại diện thành công.";
        if (this.tpIdentity) {
            this.tpIdentity.resetAvatarFailure();
            if (res?.version) {
                this.tpIdentity.notifyLocalAvatarUpdate(res);
            } else {
                await this.tpIdentity.refreshCurrent();
            }
        }
        return res;
    }

    async avatar(event) {
        const file = event.target.files?.[0];
        event.target.value = "";
        if (!file) {
            return;
        }
        this._clearScreenErrors();
        if (this.tpAvatarCrop) {
            this.tpAvatarCrop.open({
                source: file,
                onSave: async (croppedB64) => {
                    await this._commitAvatar(croppedB64);
                },
            });
            return;
        }
        if (!file.type.startsWith("image/") || file.size > 5 * 1024 * 1024) {
            this.state.fieldErrors = [
                {
                    id: "tp-security-avatar",
                    label: "Ảnh đại diện",
                    location: "Tùy chọn cá nhân",
                    message: "Vui lòng chọn ảnh PNG/JPG tối đa 5 MB.",
                },
            ];
            this.state.error = "Vui lòng chọn ảnh tối đa 5 MB.";
            this.state.errorAttempt++;
            return;
        }
        const reader = new FileReader();
        reader.onload = () =>
            this.savePreferences({ image_1920: String(reader.result).split(",")[1] });
        reader.onerror = () => {
            this.state.fieldErrors = [
                {
                    id: "tp-security-avatar",
                    label: "Ảnh đại diện",
                    location: "Tùy chọn cá nhân",
                    message: "Không đọc được ảnh. Vui lòng chọn lại tệp khác.",
                },
            ];
            this.state.error = "Không đọc được ảnh. Vui lòng chọn lại.";
            this.state.errorAttempt++;
        };
        reader.readAsDataURL(file);
    }

    back() {
        const previous = this.env.config?.breadcrumbs?.at(-2);
        return previous
            ? this.action.restore(previous.jsId)
            : this.action.doAction("tp_web_home.action_home");
    }
}

registry.category("actions").add("tp_web_login.account_security", AccountSecurity);
