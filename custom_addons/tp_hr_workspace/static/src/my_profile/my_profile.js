import { Component, onMounted, onPatched, onWillStart, onWillUnmount, proxy, signal, t, useProps } from "@odoo/owl";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { DateTimeInput } from "@web/core/datetime/datetime_input";
import { deserializeDate, serializeDate } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { navigateBack } from "@tp_web_home/back/back_navigation";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";

const MAX_AVATAR_BYTES = 5 * 1024 * 1024;
const EMAIL_RE = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;
const GCAL_BLOCKED_DOMAINS = new Set([
    "example.com",
    "example.org",
    "example.net",
    "localhost",
    "localhost.localdomain",
    "tanphat.local",
    "tanphat.test",
    "dev-review.invalid",
]);
const GCAL_BLOCKED_SUFFIXES = [
    ".local",
    ".internal",
    ".invalid",
    ".localhost",
    ".test",
    ".lan",
    ".home",
    ".corp",
    ".localdomain",
    ".arpa",
    ".example",
];
const GCAL_GMAIL_DOMAINS = new Set(["gmail.com", "googlemail.com"]);

function normalizeCalendarEmail(raw) {
    const text = String(raw || "").trim().toLowerCase();
    if (!text || text.length > 254 || text.includes("..") || !EMAIL_RE.test(text)) {
        return "";
    }
    const parts = text.split("@");
    if (parts.length !== 2) {
        return "";
    }
    const [localPart, domain] = parts;
    if (!localPart || localPart.startsWith(".") || localPart.endsWith(".")) {
        return "";
    }
    const tld = domain.split(".").pop() || "";
    if (tld.length < 2 || !/^[a-z]+$/.test(tld)) {
        return "";
    }
    if (GCAL_BLOCKED_DOMAINS.has(domain) || GCAL_BLOCKED_SUFFIXES.some((s) => domain.endsWith(s))) {
        return "";
    }
    return text;
}
const PHONE_ALLOWED_RE = /^\+?[0-9][0-9\s\-().]{6,22}$/;

const EMAIL_FIELD_META = {
    work_email: { id: "tp_mp_work_email", label: "Email công việc", location: "Tổng quan / Liên hệ công việc", tab: "overview" },
    private_email: { id: "tp_mp_private_email", label: "Email cá nhân", location: "Thông tin cá nhân / Định danh & Liên hệ riêng", tab: "personal" },
};
const PHONE_FIELD_META = {
    work_phone: { id: "tp_mp_work_phone", label: "Điện thoại công ty", location: "Tổng quan / Liên hệ công việc", tab: "overview" },
    mobile_phone: { id: "tp_mp_mobile_phone", label: "Di động", location: "Tổng quan / Liên hệ công việc", tab: "overview" },
    private_phone: { id: "tp_mp_private_phone", label: "Điện thoại cá nhân", location: "Thông tin cá nhân / Định danh & Liên hệ riêng", tab: "personal" },
    emergency_phone: { id: "tp_mp_emergency_phone", label: "SĐT khẩn cấp", location: "Thông tin cá nhân / Quốc tịch, Giấy tờ & Liên hệ khẩn cấp", tab: "personal" },
};

const TABS = [
    { id: "overview", label: "Tổng quan", icon: "grid_view" },
    { id: "personal", label: "Thông tin cá nhân", icon: "person" },
    { id: "resume", label: "Hồ sơ và năng lực", icon: "work" },
    { id: "contract", label: "Hợp đồng lao động", icon: "description" },
    { id: "account", label: "Tài khoản và phân quyền", icon: "verified_user" },
    { id: "history", label: "Lịch sử hoạt động", icon: "history" },
];

const HISTORY_FILTERS = [
    { id: "all", label: "Tất cả" },
    { id: "profile", label: "Hồ sơ & Cá nhân" },
    { id: "role", label: "Vai trò & Phòng ban" },
    { id: "account", label: "Tài khoản" },
];

const EDITABLE_KEYS = [
    "work_email",
    "work_phone",
    "mobile_phone",
    "private_email",
    "private_phone",
    "private_street",
    "private_street2",
    "private_city",
    "private_zip",
    "private_country_id",
    "private_state_id",
    "birthday",
    "birthday_public_display",
    "sex",
    "place_of_birth",
    "country_of_birth",
    "country_id",
    "identification_id",
    "passport_id",
    "passport_expiration_date",
    "emergency_contact",
    "emergency_phone",
    "tp_personal_defaults_confirmed",
    "marital",
    "spouse_complete_name",
    "spouse_birthdate",
    "children",
    "distance_home_work",
    "certificate",
    "study_field",
    "additional_note",
];

function cloneEditableValues(values) {
    const out = {};
    for (const key of EDITABLE_KEYS) {
        out[key] = values?.[key] ?? "";
    }
    return out;
}

/** Lower case without Vietnamese diacritics, for accent-free search: "Hà Nội" → "ha noi". */
export function foldSearchText(text) {
    return String(text || "")
        .normalize("NFD")
        .replace(/[̀-ͯ]/g, "")
        .replace(/đ/g, "d")
        .replace(/Đ/g, "D")
        .toLowerCase();
}

/** Server dates arrive as ISO "2026-11-20"; people read "20/11/2026". */
export function formatDate(iso, fallback = "Chưa khai báo") {
    if (!iso) {
        return fallback;
    }
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(iso));
    return match ? `${match[3]}/${match[2]}/${match[1]}` : String(iso);
}

const EMPTY_VALUE_LABELS = new Set(["", "Chưa khai báo", "Chưa xác nhận", "Chưa có ghi chú"]);

/** One read-only value: real data in strong ink, "Chưa khai báo"-style placeholders muted. */
export class TpProfileValue extends Component {
    static template = "tp_hr_workspace.ProfileValue";
    props = useProps({ text: t.any().optional() });

    get empty() {
        const text = this.props.text;
        return text === null || text === undefined || text === false || EMPTY_VALUE_LABELS.has(String(text).trim());
    }
}

let nextSearchSelectId = 0;

/**
 * Searchable single choice (combobox + listbox) for long lists such as countries and provinces.
 * Matching ignores accents and case; names that start with the query come first.
 */
export class TpSearchSelect extends Component {
    static template = "tp_hr_workspace.SearchSelect";
    props = useProps({
        options: t.array(),
        value: t.any().optional(),
        onSelect: t.function(),
        id: t.string().optional(),
        noun: t.string().optional(),
        placeholder: t.string().optional(),
        disabled: t.boolean().optional(),
    });

    setup() {
        nextSearchSelectId += 1;
        this.uid = `o_tp_search_select_${nextSearchSelectId}`;
        this.list = signal.ref();
        this.state = proxy({ open: false, query: "", active: 0 });
        onPatched(() => {
            const active = this.list()?.querySelector(".is-active");
            if (active) {
                active.scrollIntoView({ block: "nearest" });
            }
        });
    }

    get noun() {
        return this.props.noun || "mục";
    }

    get selected() {
        const id = Number(this.props.value || 0);
        return id ? (this.props.options || []).find((option) => option.id === id) || null : null;
    }

    get placeholderText() {
        if (this.state.open) {
            return `Gõ để tìm ${this.noun}…`;
        }
        return this.props.placeholder || `Chọn ${this.noun}`;
    }

    get inputValue() {
        if (this.state.open) {
            return this.state.query;
        }
        return this.selected?.name || "";
    }

    get filtered() {
        const options = this.props.options || [];
        const query = foldSearchText(this.state.query).replace(/\s+/g, " ").trim();
        if (!query) {
            return options;
        }
        const starts = [];
        const contains = [];
        for (const option of options) {
            const name = foldSearchText(option.name);
            if (name.startsWith(query) || name.split(/[\s(,-]+/).some((word) => word.startsWith(query))) {
                starts.push(option);
            } else if (name.includes(query)) {
                contains.push(option);
            }
        }
        return [...starts, ...contains];
    }

    get countLabel() {
        const total = (this.props.options || []).length;
        const found = this.filtered.length;
        if (!this.state.query.trim()) {
            return `${total} ${this.noun}`;
        }
        return found ? `Tìm thấy ${found} ${this.noun}` : `Không có ${this.noun} phù hợp`;
    }

    optionId(option) {
        return `${this.uid}_opt_${option.id}`;
    }

    get activeOptionId() {
        const option = this.state.open ? this.filtered[this.state.active] : null;
        return option ? this.optionId(option) : "";
    }

    open() {
        if (this.props.disabled || this.state.open) {
            return;
        }
        const index = this.selected ? this.filtered.findIndex((option) => option.id === this.selected.id) : 0;
        Object.assign(this.state, { open: true, query: "", active: Math.max(index, 0) });
    }

    close() {
        Object.assign(this.state, { open: false, query: "" });
    }

    toggle() {
        if (this.state.open) {
            this.close();
        } else {
            this.open();
        }
    }

    choose(option) {
        this.close();
        this.props.onSelect(option);
    }

    clear() {
        this.close();
        this.props.onSelect(null);
    }

    onInput(ev) {
        Object.assign(this.state, { open: true, query: ev.target.value, active: 0 });
    }

    onKeydown(ev) {
        const options = this.filtered;
        switch (ev.key) {
            case "ArrowDown":
            case "ArrowUp": {
                ev.preventDefault();
                if (!this.state.open) {
                    this.open();
                    return;
                }
                const step = ev.key === "ArrowDown" ? 1 : -1;
                const last = Math.max(options.length - 1, 0);
                this.state.active = Math.min(Math.max(this.state.active + step, 0), last);
                return;
            }
            case "Home":
            case "End":
                if (this.state.open && options.length) {
                    ev.preventDefault();
                    this.state.active = ev.key === "Home" ? 0 : options.length - 1;
                }
                return;
            case "Enter":
                if (this.state.open) {
                    ev.preventDefault();
                    const option = options[this.state.active];
                    if (option) {
                        this.choose(option);
                    }
                }
                return;
            case "Escape":
                if (this.state.open) {
                    ev.preventDefault();
                    ev.stopPropagation();
                    this.close();
                }
                return;
            case "Tab":
                this.close();
                return;
        }
    }
}

export class TpHrMyProfile extends Component {
    static template = "tp_hr_workspace.MyProfile";
    static components = { DateTimeInput, InlineErrors, TpProfileValue, TpSearchSelect };

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.dialog = useService("dialog");
        this.tpIdentity = useService("tp_identity");
        this.tpAvatarCrop = this.env.services?.tp_avatar_crop || null;
        this.tpAvatarPreview = this.env.services?.tp_avatar_preview || null;

        this.tabs = TABS;
        this.historyFilters = HISTORY_FILTERS;
        this.state = proxy({
            loading: true,
            saving: false,
            savingAvatar: false,
            editing: false,
            activeTab: "overview",
            historyFilter: "all",
            historyQuery: "",
            docKindFilter: "all",
            docQuery: "",
            data: null,
            form: {},
            initialForm: {},
            states: [],
            pendingImageB64: undefined,
            previewImageUrl: "",
            resumeDraft: null,
            skillDraft: null,
            error: "",
            profileClientErrors: [],
            profileSaveError: null,
            profileAttempt: 0,
            draftAttempted: false,
            draftAttempt: 0,
            draftSaveError: null,
            actionError: null,
            actionAttempt: 0,
        });

        const busService = this.env.services?.bus_service;
        let unsubWorkBus = null;
        const onBeforeUnload = (ev) => {
            if (this.isDirty) {
                ev.preventDefault();
                ev.returnValue = "";
            }
        };
        onWillStart(() => this.loadProfile());
        onMounted(() => {
            window.addEventListener("beforeunload", onBeforeUnload);
            if (busService) {
                unsubWorkBus = busService.subscribe("tp_organization/work_info_updated", async () => {
                    try {
                        const payload = await this.orm.call("res.users", "tp_get_my_profile", []);
                        if (!this.isDirty && !this.state.editing) {
                            this.applyProfilePayload(payload);
                        } else if (payload?.header && this.state.data) {
                            this.state.data = { ...this.state.data, header: payload.header };
                        }
                    } catch {
                        // Keep current view state on transient errors.
                    }
                });
                busService.start?.();
            }
        });
        onWillUnmount(() => {
            window.removeEventListener("beforeunload", onBeforeUnload);
            if (typeof unsubWorkBus === "function") {
                unsubWorkBus();
            }
        });
    }

    get isDirty() {
        if (!this.state.editing || !this.state.data?.has_employee) {
            return false;
        }
        if (this.state.pendingImageB64 !== undefined) {
            return true;
        }
        return EDITABLE_KEYS.some(
            (key) => String(this.state.form[key] ?? "") !== String(this.state.initialForm[key] ?? "")
        );
    }

    get gcalSyncHint() {
        const priv = normalizeCalendarEmail(this.state.form?.private_email);
        const work = normalizeCalendarEmail(this.state.form?.work_email);
        let resolved = "";
        let source = "";
        if (priv && work) {
            const pDom = priv.split("@")[1];
            const wDom = work.split("@")[1];
            if (GCAL_GMAIL_DOMAINS.has(pDom)) {
                resolved = priv;
                source = "private_email";
            } else if (GCAL_GMAIL_DOMAINS.has(wDom)) {
                resolved = work;
                source = "work_email";
            } else {
                resolved = priv;
                source = "private_email";
            }
        } else if (priv) {
            resolved = priv;
            source = "private_email";
        } else if (work) {
            resolved = work;
            source = "work_email";
        }
        if (resolved && source === "private_email") {
            return {
                connected: true,
                text: "✓ Đã kết nối tự động: Lịch họp và công tác bạn tham gia sẽ tự gửi và gắn vào Google Calendar của email này.",
            };
        }
        if (resolved && source === "work_email") {
            return {
                connected: true,
                text: `✓ Đã kết nối tự động qua Email công việc (${resolved}): Lịch họp và công tác bạn tham gia sẽ tự gửi và gắn vào Google Calendar của email này.`,
            };
        }
        return {
            connected: false,
            text: "Điền địa chỉ Gmail của bạn để hệ thống tự động gắn lịch họp & công tác vào Google Calendar trên điện thoại.",
        };
    }

    get avatarSrc() {
        if (this.state.pendingImageB64 === false) {
            return "";
        }
        if (this.state.previewImageUrl) {
            return this.state.previewImageUrl;
        }
        if (this.state.data?.has_employee) {
            const empId = this.state.data.header?.id;
            const liveEmpHas = empId ? this.tpIdentity.hasImage("hr.employee", empId) : null;
            if (liveEmpHas === false || (liveEmpHas === null && !this.state.data.values?.has_image)) {
                return "";
            }
            return (
                this.tpIdentity.avatarUrl ||
                (this.state.data.header?.avatar_url ? this.tpIdentity.versionedUrl(this.state.data.header.avatar_url) : "")
            );
        }
        const rawUserAvatar = this.state.data?.user?.avatar_url || "";
        const partnerId = this.tpIdentity.partnerId || this.state.data?.user?.partner_id;
        const livePartnerHas = partnerId ? this.tpIdentity.hasImage("res.partner", partnerId) : null;
        if (livePartnerHas === false || (livePartnerHas === null && !this.state.data?.user?.has_image)) {
            return "";
        }
        return this.tpIdentity.avatarUrl || (rawUserAvatar ? this.tpIdentity.versionedUrl(rawUserAvatar) : "");
    }

    onAvatarImgError(ev) {
        this.tpIdentity.markAvatarFailed(ev);
    }

    openAvatarPreview() {
        const src = this.avatarSrc;
        if (!src || !this.tpAvatarPreview) {
            return;
        }
        const header = this.state.data?.header;
        const userInfo = this.state.data?.user;
        const title = String(header?.name || userInfo?.name || this.tpIdentity?.name || "").trim();
        const subtitle = header
            ? [header.code, header.department_name, header.job_name]
                  .filter((v) => v && v !== "Chưa khai báo")
                  .join(" · ")
            : String(userInfo?.company_name || userInfo?.login || "").trim();
        this.tpAvatarPreview.open({
            url: src,
            fallbackUrl: src,
            title,
            subtitle,
        });
    }

    onAvatarKeydown(ev) {
        if (ev.key === "Enter" || ev.key === " ") {
            ev.preventDefault();
            ev.stopPropagation();
            this.openAvatarPreview();
        }
    }

    async loadProfile() {
        this.state.loading = true;
        this.state.error = "";
        try {
            const payload = await this.orm.call("res.users", "tp_get_my_profile", []);
            this.applyProfilePayload(payload);
        } catch (err) {
            this.state.error = err?.data?.message || _t("Không thể tải thông tin cá nhân.");
        } finally {
            this.state.loading = false;
        }
    }

    applyProfilePayload(payload) {
        this.state.data = payload;
        if (payload?.has_employee) {
            const snap = cloneEditableValues(payload.values);
            this.state.form = { ...snap };
            this.state.initialForm = { ...snap };
            this.state.states = payload.options?.states || [];
            this.state.pendingImageB64 = undefined;
            this.state.previewImageUrl = "";
        }
    }

    formatDate(iso, fallback) {
        return formatDate(iso, fallback);
    }

    /** Value for the Odoo date picker (shown in the account language format, e.g. 20/11/2026). */
    dateValue(iso) {
        return iso ? deserializeDate(iso) : false;
    }

    onFormDate(field, value) {
        this.state.form[field] = value ? serializeDate(value) : "";
    }

    onDraftDate(draftKey, field, value) {
        if (this.state[draftKey]) {
            this.state[draftKey][field] = value ? serializeDate(value) : "";
        }
    }

    optionLabel(group, value) {
        if (!value) {
            return "Chưa khai báo";
        }
        const list = this.state.data?.options?.[group] || [];
        return list.find((item) => item.value === value)?.label || value;
    }

    countryName(id, fallbackName) {
        if (!id) {
            return "Chưa khai báo";
        }
        const found = (this.state.data?.options?.countries || []).find((c) => c.id === Number(id));
        return found?.name || fallbackName || "Chưa khai báo";
    }

    stateName(id, fallbackName) {
        if (!id) {
            return "Chưa khai báo";
        }
        const found = (this.state.states || []).find((s) => s.id === Number(id));
        return found?.name || fallbackName || "Chưa khai báo";
    }

    setTab(tabId) {
        this.state.activeTab = tabId;
        this.state.actionError = null;
    }

    setHistoryFilter(filterId) {
        this.state.historyFilter = filterId;
    }

    onHistoryQueryInput(ev) {
        this.state.historyQuery = ev.target.value;
    }

    clearHistoryFilters() {
        this.state.historyFilter = "all";
        this.state.historyQuery = "";
    }

    onDocKindChange(ev) {
        this.state.docKindFilter = ev.target.value;
    }

    onDocQueryInput(ev) {
        this.state.docQuery = ev.target.value;
    }

    clearContractDocFilters() {
        this.state.docKindFilter = "all";
        this.state.docQuery = "";
    }

    get filteredContractDocuments() {
        const docs = this.state.data?.contracts?.documents || [];
        const kind = this.state.docKindFilter;
        const q = (this.state.docQuery || "").trim().toLowerCase();
        return docs.filter((doc) => {
            if (kind !== "all" && doc.kind !== kind) {
                return false;
            }
            if (!q) return true;
            const hay = foldSearchText(
                `${doc.number || ""} ${doc.name || ""} ${doc.note || ""} ${doc.signed_date || ""} ${formatDate(doc.signed_date, "")}`
            );
            return hay.includes(foldSearchText(q));
        });
    }

    get filteredHistory() {
        const items = this.state.data?.history || [];
        const q = (this.state.historyQuery || "").trim().toLowerCase();
        return items.filter((item) => {
            if (this.state.historyFilter !== "all" && item.filter_group !== this.state.historyFilter) {
                return false;
            }
            if (!q) return true;
            const summaryText = Array.isArray(item.summary_lines) ? item.summary_lines.join(" ") : (item.summary || "");
            const hay = `${item.category_label || ""} ${item.title || ""} ${summaryText} ${item.author || ""} ${item.date || ""} ${item.effective_date || ""}`.toLowerCase();
            return hay.includes(q);
        });
    }

    startEdit() {
        if (!this.state.data?.has_employee) {
            return;
        }
        this.state.editing = true;
    }

    onFormInput(field, ev) {
        this.state.form[field] = ev.target.value;
    }

    /** TpSearchSelect callback: the chosen record id, or false when the choice is cleared. */
    onFormSelect(field, option) {
        this.state.form[field] = option ? option.id : false;
    }

    onDraftInput(draftKey, field, ev) {
        if (this.state[draftKey]) {
            this.state[draftKey][field] = ev.target.value;
        }
    }

    confirmDiscard(title, body, confirmLabel) {
        return new Promise((resolve) => {
            this.dialog.add(ConfirmationDialog, {
                title,
                body,
                confirmLabel,
                cancelLabel: _t("Tiếp tục chỉnh sửa"),
                confirm: () => resolve(true),
                cancel: () => resolve(false),
                dismiss: () => resolve(false),
            });
        });
    }

    async cancelEdit() {
        if (
            this.isDirty &&
            !(await this.confirmDiscard(
                _t("Bỏ thay đổi chưa lưu?"),
                _t("Các thay đổi của bạn chưa được lưu."),
                _t("Bỏ thay đổi")
            ))
        ) {
            return;
        }
        this.state.form = { ...this.state.initialForm };
        this.state.pendingImageB64 = undefined;
        this.state.previewImageUrl = "";
        this.state.profileClientErrors = [];
        this.state.profileSaveError = null;
        this.state.editing = false;
    }

    async onPrivateCountryChange(option) {
        const countryId = option ? option.id : false;
        if (Number(this.state.form.private_country_id || 0) === Number(countryId || 0)) {
            return;
        }
        this.state.form.private_country_id = countryId;
        this.state.form.private_state_id = false;
        if (!countryId) {
            this.state.states = [];
            return;
        }
        try {
            const rows = await this.orm.searchRead(
                "res.country.state",
                [["country_id", "=", countryId]],
                ["id", "name", "country_id"],
                { order: "name, id" }
            );
            this.state.states = rows.map((r) => ({
                id: r.id,
                name: r.name,
                country_id: Array.isArray(r.country_id) ? r.country_id[0] : r.country_id,
            }));
        } catch {
            this.state.states = [];
        }
    }

    async _commitAvatar(imageB64) {
        const res = await this.orm.call("res.users", "tp_update_my_avatar", [imageB64]);
        this.state.pendingImageB64 = undefined;
        this.state.previewImageUrl = "";
        if (this.state.data?.has_employee) {
            if (this.state.data.header) {
                this.state.data.header.avatar_url = res?.avatar_url || this.state.data.header.avatar_url;
                this.state.data.header.avatar_version = res?.version || this.state.data.header.avatar_version;
            }
            if (this.state.data.values) {
                this.state.data.values.has_image = Boolean(res?.has_image);
            }
        } else if (this.state.data?.user) {
            this.state.data.user.avatar_url = res?.avatar_url || this.state.data.user.avatar_url;
            this.state.data.user.avatar_version = res?.version || this.state.data.user.avatar_version;
            this.state.data.user.has_image = Boolean(res?.has_image);
        }
        this.tpIdentity.resetAvatarFailure();
        if (res?.version) {
            this.tpIdentity.notifyLocalAvatarUpdate(res);
        } else {
            await this.tpIdentity.refreshCurrent();
        }
        this.notification.add(
            imageB64 ? _t("Đã cập nhật ảnh đại diện thành công.") : _t("Đã gỡ ảnh đại diện."),
            { type: "success" }
        );
        return res;
    }

    onAvatarFileChange(ev) {
        const file = ev.target.files?.[0];
        ev.target.value = "";
        if (!file || this.state.savingAvatar) {
            return;
        }
        if (this.tpAvatarCrop) {
            this.tpAvatarCrop.open({
                source: file,
                onSave: async (croppedB64) => {
                    this.state.savingAvatar = true;
                    try {
                        await this._commitAvatar(croppedB64);
                    } finally {
                        this.state.savingAvatar = false;
                    }
                },
            });
            return;
        }
        if (!["image/png", "image/jpeg", "image/gif", "image/webp"].includes(file.type)) {
            this.notification.add(_t("Chỉ hỗ trợ tệp ảnh PNG, JPG, GIF hoặc WebP."), { type: "warning" });
            return;
        }
        if (file.size > MAX_AVATAR_BYTES) {
            this.notification.add(_t("Dung lượng ảnh tối đa là 5 MB."), { type: "warning" });
            return;
        }
        const reader = new FileReader();
        reader.onload = () => {
            const dataUrl = String(reader.result || "");
            const idx = dataUrl.indexOf(",");
            if (idx === -1) {
                return;
            }
            this.state.pendingImageB64 = dataUrl.slice(idx + 1);
            this.state.previewImageUrl = dataUrl;
        };
        reader.readAsDataURL(file);
    }

    async clearAvatarSelection() {
        if (this.state.savingAvatar || this.state.saving) {
            return;
        }
        this.state.savingAvatar = true;
        this.state.profileSaveError = null;
        try {
            await this._commitAvatar(false);
        } catch (err) {
            this.state.profileSaveError = saveError(err, { verb: _t("gỡ ảnh đại diện") });
            this.state.profileAttempt++;
        } finally {
            this.state.savingAvatar = false;
        }
    }

    async saveProfile() {
        if (this.state.saving || !this.state.data?.has_employee) {
            return;
        }
        const diff = {};
        if (this.state.pendingImageB64 !== undefined) {
            diff.image_1920 = this.state.pendingImageB64;
        }
        for (const key of EDITABLE_KEYS) {
            const cur = this.state.form[key];
            const prev = this.state.initialForm[key];
            if (String(cur ?? "") !== String(prev ?? "")) {
                if (
                    ["private_country_id", "private_state_id", "country_of_birth", "country_id"].includes(key)
                ) {
                    diff[key] = cur ? Number(cur) : false;
                } else if (["children", "distance_home_work"].includes(key)) {
                    diff[key] = cur === "" || cur === false ? 0 : Number(cur);
                } else if (["birthday_public_display", "tp_personal_defaults_confirmed"].includes(key)) {
                    diff[key] = Boolean(cur);
                } else {
                    diff[key] = cur === "" ? false : cur;
                }
            }
        }
        if (!Object.keys(diff).length) {
            this.state.profileClientErrors = [];
            this.state.editing = false;
            return;
        }
        const clientErrors = [];
        for (const [key, meta] of Object.entries(EMAIL_FIELD_META)) {
            if (key in diff && diff[key]) {
                const val = String(diff[key]).trim();
                if (val && !EMAIL_RE.test(val)) {
                    clientErrors.push({
                        id: meta.id,
                        label: meta.label,
                        location: meta.location,
                        tab: meta.tab,
                        message: `${meta.label} không đúng định dạng email (ví dụ: ten@congty.vn).`,
                    });
                }
            }
        }
        for (const [key, meta] of Object.entries(PHONE_FIELD_META)) {
            if (key in diff && diff[key]) {
                const val = String(diff[key]).trim();
                const digits = val.replace(/\D/g, "");
                if (val && (!PHONE_ALLOWED_RE.test(val) || digits.length < 8 || digits.length > 15)) {
                    clientErrors.push({
                        id: meta.id,
                        label: meta.label,
                        location: meta.location,
                        tab: meta.tab,
                        message: `${meta.label} không đúng định dạng số điện thoại (cần từ 8 đến 15 chữ số).`,
                    });
                }
            }
        }
        if (clientErrors.length) {
            this.state.profileSaveError = null;
            this.state.profileClientErrors = clientErrors;
            if (clientErrors[0].tab && this.state.activeTab !== clientErrors[0].tab) {
                this.state.activeTab = clientErrors[0].tab;
            }
            this.state.profileAttempt++;
            return;
        }
        this.state.saving = true;
        this.state.profileClientErrors = [];
        this.state.profileSaveError = null;
        try {
            const payload = await this.orm.call("res.users", "tp_save_my_profile", [diff]);
            this.applyProfilePayload(payload);
            this.state.editing = false;
            if ("image_1920" in diff) {
                this.tpIdentity.resetAvatarFailure();
                await this.tpIdentity.refreshCurrent();
            }
            this.notification.add(_t("Đã cập nhật và đồng bộ với Hồ sơ nhân sự."), {
                title: _t("Lưu thành công"),
                type: "success",
            });
        } catch (err) {
            this.state.profileSaveError = saveError(err);
            this.state.profileAttempt++;
        } finally {
            this.state.saving = false;
        }
    }

    openResumeModal(line = null) {
        this.state.draftAttempted = false; this.state.draftSaveError = null;
        const types = this.state.data?.resume?.resume_types || [];
        this.state.resumeDraft = {
            id: line?.id || null,
            name: line?.name || "",
            line_type_id: line?.line_type_id || (types[0]?.id || ""),
            date_start: line?.date_start || new Date().toISOString().slice(0, 10),
            date_end: line?.date_end || "",
            description: line?.description || "",
        };
    }

    closeResumeModal() {
        this.state.resumeDraft = null;
    }

    async saveResumeDraft() {
        const d = this.state.resumeDraft;
        if (!d) {
            return;
        }
        this.state.draftAttempted = true; this.state.draftSaveError = null;
        if (this.draftErrors.length) { this.state.draftAttempt++; return; }
        this.state.saving = true;
        try {
            const payload = await this.orm.call("res.users", "tp_save_my_resume_line", [
                d.id,
                {
                    name: d.name,
                    line_type_id: d.line_type_id ? Number(d.line_type_id) : false,
                    date_start: d.date_start,
                    date_end: d.date_end || false,
                    description: d.description,
                },
            ]);
            this.applyProfilePayload(payload);
            this.state.resumeDraft = null;
            this.notification.add(_t("Đã cập nhật mục hồ sơ năng lực."), { type: "success" });
        } catch (err) {
            this.state.draftSaveError = saveError(err);
            this.state.draftAttempt++;
        } finally {
            this.state.saving = false;
        }
    }

    async deleteResumeLine(line) {
        const ok = await this.confirmDiscard(
            _t("Xóa mục hồ sơ năng lực?"),
            _t("Mục \"%s\" sẽ bị xóa khỏi hồ sơ của bạn.", line.name),
            _t("Xóa")
        );
        if (!ok) {
            return;
        }
        this.state.actionError = null;
        try {
            const payload = await this.orm.call("res.users", "tp_delete_my_resume_line", [line.id]);
            this.applyProfilePayload(payload);
            this.notification.add(_t("Đã xóa mục hồ sơ năng lực."), { type: "success" });
        } catch (err) {
            this.showActionError("resume", err, { verb: "xóa", note: "Danh sách chưa thay đổi." });
        }
    }

    get filteredSkillsForDraft() {
        const typeId = Number(this.state.skillDraft?.skill_type_id || 0);
        return (this.state.data?.resume?.skills_catalog || []).filter((s) => s.skill_type_id === typeId);
    }

    get filteredLevelsForDraft() {
        const typeId = Number(this.state.skillDraft?.skill_type_id || 0);
        return (this.state.data?.resume?.skill_levels || []).filter((l) => l.skill_type_id === typeId);
    }

    openSkillModal() {
        this.state.draftAttempted = false; this.state.draftSaveError = null;
        const types = this.state.data?.resume?.skill_types || [];
        const firstTypeId = types[0]?.id || "";
        const firstSkill = (this.state.data?.resume?.skills_catalog || []).find(
            (s) => s.skill_type_id === Number(firstTypeId)
        );
        const firstLevel = (this.state.data?.resume?.skill_levels || []).find(
            (l) => l.skill_type_id === Number(firstTypeId)
        );
        this.state.skillDraft = {
            id: null,
            skill_type_id: firstTypeId,
            skill_id: firstSkill?.id || "",
            skill_level_id: firstLevel?.id || "",
        };
    }

    onSkillTypeChange(ev) {
        const typeId = Number(ev.target.value || 0);
        this.state.skillDraft.skill_type_id = typeId;
        const firstSkill = (this.state.data?.resume?.skills_catalog || []).find(
            (s) => s.skill_type_id === typeId
        );
        const firstLevel = (this.state.data?.resume?.skill_levels || []).find(
            (l) => l.skill_type_id === typeId
        );
        this.state.skillDraft.skill_id = firstSkill?.id || "";
        this.state.skillDraft.skill_level_id = firstLevel?.id || "";
    }

    closeSkillModal() {
        this.state.skillDraft = null;
    }

    async saveSkillDraft() {
        const d = this.state.skillDraft;
        if (!d) {
            return;
        }
        this.state.draftAttempted = true; this.state.draftSaveError = null;
        if (this.draftErrors.length) { this.state.draftAttempt++; return; }
        this.state.saving = true;
        try {
            const payload = await this.orm.call("res.users", "tp_save_my_skill", [
                d.id,
                {
                    skill_type_id: Number(d.skill_type_id),
                    skill_id: Number(d.skill_id),
                    skill_level_id: Number(d.skill_level_id),
                },
            ]);
            this.applyProfilePayload(payload);
            this.state.skillDraft = null;
            this.notification.add(_t("Đã cập nhật kỹ năng cá nhân."), { type: "success" });
        } catch (err) {
            this.state.draftSaveError = saveError(err);
            this.state.draftAttempt++;
        } finally {
            this.state.saving = false;
        }
    }

    get draftErrors() {
        if (!this.state.draftAttempted) return [];
        const errors = [], resume = this.state.resumeDraft, skill = this.state.skillDraft;
        const add = (id, label, message) => errors.push({id, label, message, location: "Hồ sơ và năng lực"});
        // These mirror tp_save_my_resume_line/tp_save_my_skill; backend remains authoritative.
        if (resume) {
            if (!resume.name.trim()) add("tp_resume_name", "Tiêu đề / Chức danh / Bằng cấp", "Vui lòng nhập tiêu đề mục hồ sơ năng lực.");
            if (!resume.date_start) add("tp_resume_start", "Từ ngày", "Vui lòng chọn ngày bắt đầu.");
            if (resume.date_start && resume.date_end && resume.date_end < resume.date_start) add("tp_resume_end", "Đến ngày", "Ngày kết thúc phải lớn hơn hoặc bằng ngày bắt đầu.");
        }
        if (skill) for (const [key, label] of [["skill_type_id", "Loại kỹ năng"], ["skill_id", "Kỹ năng"], ["skill_level_id", "Mức độ"]]) {
            if (!Number(skill[key])) add("tp_skill_" + key, label, "Vui lòng chọn " + label + ".");
        }
        return errors;
    }
    draftFieldError(id) { return this.draftErrors.find(e => e.id === id)?.message || ""; }

    async deleteSkill(skillRec) {
        const ok = await this.confirmDiscard(
            _t("Xóa kỹ năng?"),
            _t("Kỹ năng \"%s\" sẽ bị xóa khỏi hồ sơ của bạn.", skillRec.skill_name),
            _t("Xóa")
        );
        if (!ok) {
            return;
        }
        this.state.actionError = null;
        try {
            const payload = await this.orm.call("res.users", "tp_delete_my_skill", [skillRec.id]);
            this.applyProfilePayload(payload);
            this.notification.add(_t("Đã xóa kỹ năng."), { type: "success" });
        } catch (err) {
            this.showActionError("skill", err, { verb: "xóa", note: "Danh sách chưa thay đổi." });
        }
    }

    async openAccountSecurityPreferences() {
        this.state.actionError = null;
        try {
            await this.action.doAction("tp_web_login.action_account_security");
        } catch (err) {
            this.showActionError("security", err, {
                verb: "mở cài đặt bảo mật", write: false, note: "Tài khoản chưa thay đổi.",
            });
        }
    }

    /** FORM-VALIDATION-002: a failed action is explained inside the card the user acted on. */
    showActionError(area, error, options) {
        this.state.actionError = { area, ...saveError(error, options) };
        this.state.actionAttempt++;
    }
    actionErrorFor(area) {
        return this.state.actionError?.area === area ? this.state.actionError : null;
    }

    async goBack() {
        if (
            this.isDirty &&
            !(await this.confirmDiscard(
                _t("Bỏ thay đổi chưa lưu?"),
                _t("Bạn có thay đổi chưa lưu. Vẫn rời khỏi trang này?"),
                _t("Rời trang")
            ))
        ) {
            return;
        }
        this.state.editing = false;
        // UI-BACK-001: same return rule as the shared detail-screen button (previous screen, else Home).
        return navigateBack(this.env, this.action);
    }
}

registry.category("actions").add("tp_hr_workspace.my_profile", TpHrMyProfile);
registry.category("tp_personal_profile").add("handler", async (env) => {
    return await env.services.action.doAction("tp_hr_workspace.action_my_profile");
});
