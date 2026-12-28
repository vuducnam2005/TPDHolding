/** @odoo-module */
import {
    Component,
    markup,
    onMounted,
    onPatched,
    onWillStart,
    onWillUnmount,
    proxy,
    signal,
    usePlugin,
    useProps,
} from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { router } from "@web/core/browser/router";
import { ConfirmationDialog } from "@web/core/confirmation_dialog/confirmation_dialog";
import { registry } from "@web/core/registry";
import { session } from "@web/session";
import { UIPlugin } from "@web/core/ui/ui_plugin";
import { useService } from "@web/core/utils/hooks";
import { uuid } from "@web/core/utils/strings";
import { useSetupAction } from "@web/search/action_hook";
import { TpUserAccountMenu } from "@tp_web_home/identity/user_account_menu";
import { isGroupedApp } from "@tp_web_home/navigation/nav_catalog";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { TpAnnRichEditor } from "./announcement_editor";
import {
    AnnUploadQueue,
    formatBytes,
    KIND_BADGES,
    KIND_LABELS,
    TpAnnAttachmentGrid,
    TpAnnFileBox,
} from "./announcement_files";

// ANN-ADMIN-003 — Thông báo workspace: one sidebar (like KH-KD / Nhân sự / Request), one scroll root.
const MEMO_STORAGE_KEY = "tp_do_ann_sections_v2";
const PRESET_STORAGE_KEY = "tp_do_ann_preset_v1";
const COMPOSE_STORAGE_KEY = "tp_do_ann_compose_draft_v1";
const PREFS_STORAGE_KEY = "tp_do_ann.prefs.v1";
const ROUTE_ACTION_KEYS = ["thong-bao-noi-bo", "tp_digital_office.action_announcements", "tp_digital_office.announcements"];
const BASE_URL = "/app/van-phong-so/thong-bao";
const MODAL_FOCUSABLE = "a[href], button:not([disabled]), input:not([disabled]):not([type=hidden]), select:not([disabled]), textarea:not([disabled])";

/** Every sidebar item has a URL key (?muc=...) so F5, Back/Forward and new tabs reopen it. */
export const ANN_SECTIONS = {
    inbox: {
        slug: "nhan",
        title: "Thông báo nhận",
        icon: "inbox",
        desc: "Thông báo gửi tới bạn. Mở thông báo để ghi nhận “Đã xem”.",
        tabs: [["all", "Tất cả"], ["unread", "Chưa đọc"], ["read", "Đã xem"]],
    },
    ack: {
        slug: "can-xac-nhan",
        title: "Cần xác nhận",
        icon: "task_alt",
        desc: "Thông báo yêu cầu bạn bấm “Xác nhận đã đọc”. Đã xem chưa phải là đã xác nhận.",
        tabs: [["pending", "Chờ xác nhận"], ["overdue", "Quá hạn"], ["acked", "Đã xác nhận"]],
    },
    drafts: {
        slug: "ban-nhap",
        title: "Bản nháp",
        icon: "drafts",
        desc: "Thông báo bạn đang soạn. Người nhận chưa thấy bản nháp.",
        tabs: [],
    },
    sent: {
        slug: "da-phat",
        title: "Đã phát",
        icon: "send",
        desc: "Thông báo bạn đã phát và tình hình tiếp nhận.",
        tabs: [["all", "Tất cả"], ["active", "Đang hiệu lực"], ["revoked", "Đã thu hồi"], ["superseded", "Đã thay thế"]],
    },
    all: {
        slug: "toan-bo",
        title: "Toàn bộ thông báo",
        icon: "stacks",
        desc: "Quản trị mọi thông báo của công ty. Mọi can thiệp bắt buộc lý do và được ghi Nhật ký quản trị.",
        tabs: [["all", "Tất cả"], ["published", "Đang hiệu lực"], ["draft", "Bản nháp"], ["revoked", "Đã thu hồi"], ["takeover", "Cần tiếp quản"]],
    },
    grants: {
        slug: "quyen-phat",
        title: "Quyền phát thông báo",
        icon: "key",
        desc: "Sổ cấp quyền phát thông báo. Chỉ Admin hệ thống được cấp, sửa phạm vi, gia hạn hoặc thu hồi.",
        tabs: [],
    },
    log: {
        slug: "nhat-ky",
        title: "Nhật ký quản trị",
        icon: "manage_history",
        desc: "Chỉ đọc. Ghi lại cấp quyền, tiếp quản, can thiệp, phát hành, phiên bản và thu hồi.",
        tabs: [],
    },
};
const LIST_SECTIONS = ["inbox", "ack", "drafts", "sent", "all"];
const SLUG_TO_SECTION = Object.fromEntries(Object.entries(ANN_SECTIONS).map(([k, v]) => [v.slug, k]));
const DEFAULT_TAB = { inbox: "all", ack: "pending", drafts: "all", sent: "all", all: "all", grants: "all", log: "all" };

/**
 * ANN-NAV-004 — the four pages of "Văn phòng số › Thông báo" (grouped sidebar leaves). A page
 * groups backend sections as in-page tabs; every tab keeps its own ?muc= URL, so old links,
 * bookmarks, bell links, F5 and Back/Forward keep working unchanged.
 */
export const ANN_PAGES = {
    inbox: {
        title: "Thông báo nhận",
        icon: "inbox",
        desc: "Thông báo gửi tới bạn. Mở thông báo để ghi nhận “Đã xem”; thông báo cần xác nhận phải bấm “Xác nhận đã đọc”.",
        tabs: [
            { section: "inbox", tab: "all", label: "Tất cả thông báo của tôi" },
            { section: "inbox", tab: "unread", label: "Chưa đọc" },
            { section: "ack", tab: "pending", label: "Cần xác nhận" },
            { section: "ack", tab: "overdue", label: "Quá hạn xác nhận" },
            { section: "ack", tab: "acked", label: "Đã xác nhận" },
            { section: "inbox", tab: "read", label: "Đã xem" },
        ],
    },
    created: {
        title: "Thông báo đã tạo",
        icon: "edit_note",
        desc: "Bản nháp bạn đang soạn và thông báo bạn đã phát, kèm tình hình tiếp nhận.",
        tabs: [
            { section: "drafts", tab: "all", label: "Bản nháp" },
            { section: "sent", tab: "all", label: "Đã phát" },
            { section: "sent", tab: "active", label: "Đang hiệu lực" },
            { section: "sent", tab: "revoked", label: "Đã thu hồi" },
            { section: "sent", tab: "superseded", label: "Đã thay thế" },
        ],
    },
    all: {
        title: "Toàn bộ thông báo",
        icon: "stacks",
        desc: ANN_SECTIONS.all.desc,
        tabs: ANN_SECTIONS.all.tabs.map(([tab, label]) => ({ section: "all", tab, label })),
    },
    admin: {
        title: "Quản trị thông báo",
        icon: "admin_panel_settings",
        desc: "Chỉ Admin hệ thống. Cấp, gia hạn, thu hồi quyền phát thông báo và xem Nhật ký quản trị (chỉ đọc).",
        tabs: [
            { section: "grants", tab: "all", label: "Quyền phát thông báo" },
            { section: "log", tab: "all", label: "Nhật ký quản trị" },
        ],
    },
};
export const ANN_PAGE_OF = { inbox: "inbox", ack: "inbox", drafts: "created", sent: "created", all: "all", grants: "admin", log: "admin" };

const annPrefs = proxy({ collapsed: false });
try {
    const raw = browser.localStorage.getItem(PREFS_STORAGE_KEY);
    if (raw) {
        Object.assign(annPrefs, { collapsed: Boolean(JSON.parse(raw).collapsed) });
    }
} catch {
    // storage unavailable
}

function nowLocalIsoMinutes() {
    const d = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

function fmtIsoDate(iso) {
    const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso || "");
    return m ? `${m[3]}/${m[2]}/${m[1]}` : iso || "";
}

function isModifiedClick(ev) {
    return Boolean(ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.altKey || (ev.button !== undefined && ev.button !== 0));
}

function emptyFilters() {
    return {
        search: "",
        category: "all",
        priority: "all",
        scope: "all",
        issuer_id: "0",
        department_id: "0",
        date_from: "",
        date_to: "",
    };
}

function emptyMemo(section) {
    return { tab: DEFAULT_TAB[section] || "all", filters: emptyFilters(), page: 1, pageSize: 15, filtersOpen: false, scrollY: 0 };
}

function emptyGrantFilters() {
    return { search: "", status: "all", scope: "all", department_id: "0" };
}

function emptyLogFilters() {
    return { search: "", actor_id: "0", action: "all", date_from: "", date_to: "" };
}

function emptyTrackingFilters() {
    return { search: "", department: "all", seen_status: "all", ack_status: "all" };
}

function emptyAnnForm() {
    return {
        id: 0,
        name: "",
        category: "general",
        priority: "normal",
        audience_scope: "users",
        target_user_ids: [],
        selected_users: [],
        target_department_ids: [],
        include_child_depts: false,
        body: "",
        body_html: "",
        require_ack: false,
        ack_deadline_iso: "",
    };
}

function emptyGrantForm() {
    return {
        id: 0,
        user_id: "0",
        allow_users: true,
        allow_departments: true,
        allow_company: false,
        limit_by_department: true,
        department_ids: [],
        date_start_iso: nowLocalIsoMinutes(),
        date_end_iso: "",
        grant_reason: "",
        original_reason: "",
        change_reason: "",
    };
}

function emptyReviseForm() {
    return {
        name: "",
        category: "general",
        priority: "normal",
        body: "",
        body_html: "",
        require_ack: false,
        ack_deadline_iso: "",
        major_reack: false,
        reason: "",
        attachment_remove_ids: [],
    };
}

export class TpAnnouncementCenter extends Component {
    static template = "tp_digital_office.AnnouncementCenter";
    static components = { InlineErrors, TpAnnRichEditor, TpAnnFileBox, TpAnnAttachmentGrid, TpUserAccountMenu };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.busService = useService("bus_service");
        this.dialog = useService("dialog");
        this.menuService = useService("menu");
        this.ui = usePlugin(UIPlugin);
        this.rootRef = signal.ref();
        this.mainRef = signal.ref();
        this.sbRef = signal.ref();
        this.menuBtnRef = signal.ref();
        this.prefs = annPrefs;
        this.SECTIONS = ANN_SECTIONS;

        this.KIND_BADGES = KIND_BADGES;
        this.KIND_LABELS = KIND_LABELS;
        this.composeQueue = new AnnUploadQueue({ orm: this.orm });
        this.reviseQueue = new AnnUploadQueue({ orm: this.orm, stage: true });

        this._memo = this._readMemo();
        this._busHandler = null;
        this._seenPendingId = null;
        this._searchTimer = null;
        this._recipTimer = null;
        this._recipSeq = 0;
        this._autoSaveTimer = null;
        this._leaveDialogOpen = false;
        this._listSeq = 0;
        this._presetOpenId = null;

        this.state = proxy({
            drawer: false,
            loading: true,
            busy: false,
            loadError: null,
            forbidden: false,

            viewMode: "list", // list | compose | detail
            section: "inbox",
            tab: "all",

            nav: {
                unread_count: 0,
                need_ack_count: 0,
                overdue_count: 0,
                draft_count: 0,
                sent_count: 0,
                can_publish: false,
                show_publish_group: false,
                is_announcement_admin: false,
                can_manage_grants: false,
                can_view_audit: false,
                has_grant: false,
                takeover_count: 0,
            },
            navLoaded: false,
            authority: {
                can_publish: false,
                can_manage_all: false,
                can_manage_grants: false,
                is_admin: false,
                publish_unrestricted: false,
                has_grant: false,
                allow_users: false,
                allow_departments: false,
                allow_company: false,
            },
            myGrants: null,

            items: [],
            total: 0,
            tabCounts: {},
            page: 1,
            pageSize: 15,
            filters: emptyFilters(),
            filtersOpen: false,
            filterOptions: { categories: [], priorities: [], scopes: [], issuers: [], departments: [] },

            grantItems: [],
            grantTotal: 0,
            grantPage: 1,
            grantPageSize: 20,
            grantCounts: { all: 0, active: 0, scheduled: 0, expired: 0, revoked: 0 },
            grantFilters: emptyGrantFilters(),
            grantCompany: null,
            grantUserOptions: [],
            grantDeptOptions: [],
            grantModalOpen: false,
            grantForm: emptyGrantForm(),
            grantUserQuery: "",
            grantDeptQuery: "",
            grantErrors: [],
            grantServerError: null,
            grantAttempt: 0,
            revokeGrantModalOpen: false,
            revokeGrantTarget: null,
            revokeGrantReason: "",
            revokeGrantErrors: [],
            revokeGrantServerError: null,
            revokeGrantAttempt: 0,
            extendModal: null,
            grantHistory: null,

            logItems: [],
            logTotal: 0,
            logPage: 1,
            logPageSize: 30,
            logFilters: emptyLogFilters(),
            logOptions: { actors: [], actions: [] },

            takeoverModal: null,

            // Compose
            composeCtx: null,
            composeKey: 0,
            annForm: emptyAnnForm(),
            savedSignature: "",
            lastSavedAt: "",
            draftToken: "",
            publishToken: "",
            saving: false,
            publishing: false,
            publishStep: "",
            formErrors: [],
            formServerError: null,
            formAttempt: 0,
            userSearchQuery: "",
            userCandidates: [],
            userSearching: false,
            deptQuery: "",
            recipientInfo: null,
            recipientInfoLoading: false,
            recipientInfoError: "",
            recipientListOpen: false,
            previewOpen: false,
            previewLoading: false,
            previewData: null,
            publishConfirm: null,

            // Detail
            detail: null,
            detailTab: "content",
            detailStaleBanner: false,
            tracking: null,
            trackingFilters: emptyTrackingFilters(),
            trackingPage: 1,
            trackingPageSize: 20,
            trackingLoading: false,

            reviseBoxOpen: false,
            reviseKey: 0,
            reviseForm: emptyReviseForm(),
            reviseErrors: [],
            reviseServerError: null,
            reviseAttempt: 0,

            revokeBoxOpen: false,
            revokeReason: "",
            revokeErrors: [],
            revokeServerError: null,
            revokeAttempt: 0,
        });

        useSetupAction({
            beforeLeave: async ({ forceLeave } = {}) => {
                if (forceLeave) {
                    return true;
                }
                if (this.state.viewMode === "compose") {
                    const ok = await this._confirmLeaveCompose();
                    if (ok) {
                        this._leaveCompose();
                    } else {
                        router.pushState({ resId: "new", muc: this._slug() }); // Back was pressed: stay on compose
                    }
                    return ok;
                }
                if (this._reviseUnsaved()) {
                    const ok = await this._confirmLeave(this._reviseLeaveMessage());
                    if (ok) {
                        this._closeRevise();
                    } else if (this.state.detail) {
                        router.pushState({ resId: this.state.detail.id, muc: this._slug() });
                    }
                    return ok;
                }
                return true;
            },
            beforeUnload: (ev) => {
                if (this._composeUnsaved() || this._reviseUnsaved()) {
                    ev.preventDefault();
                    ev.returnValue = "";
                }
            },
        });

        onWillStart(async () => {
            const explicit = this._resolveEntry();
            this._syncNavPage();
            await this._loadNav();
            this._guardSection(explicit);
            this._syncNavPage();
            const target = this._extractRouteTarget();
            if (target.mode === "compose") {
                if (!this.state.nav.can_publish) {
                    this.state.forbidden = true;
                    this.state.loading = false;
                } else {
                    await this.openCompose(this._rememberedComposeDraft(), { skipRoute: true });
                }
            } else if (target.mode === "detail" && target.resId) {
                await this.openDetail(target.resId, { skipRoute: true });
            } else {
                await this._refreshCurrent();
                this._setRoute(false);
                if (this._presetOpenId) {
                    const openId = this._presetOpenId;
                    this._presetOpenId = null;
                    await this.openDetail(openId);
                }
            }
        });

        // Dialog focus: move focus into a dialog when it opens, give it back to the opener when it closes.
        this._modalEl = null;
        this._modalReturn = null;
        onPatched(() => this._syncModalFocus());

        onMounted(() => {
            this._navMounted = true;
            this._busHandler = (ev) => this._onBusEvent(ev.detail || ev);
            this.busService.subscribe("tp_digital_office/announcement_updated", this._busHandler);
            this._navLeafClickHandler = (ev) => {
                const leaf = ev?.detail?.leaf;
                const page = leaf?.actionXmlid === "tp_digital_office.action_announcements" ? leaf.context?.tp_ann_page || "" : "";
                if (!page || !ANN_PAGES[page]) {
                    return;
                }
                if (page === this.pageKey() && this.state.viewMode !== "list") {
                    const targetSection = ANN_PAGE_OF[this.state.section] === page ? this.state.section : ANN_PAGES[page].tabs[0].section;
                    this.navigate(targetSection);
                }
            };
            this.env.bus.addEventListener("TP_NAV:LEAF_CLICKED", this._navLeafClickHandler);
            if (this.state.viewMode === "list") {
                this._setRoute(false);
                this._scrollTo(this._memoFor(this.state.section).scrollY || 0);
            }
        });

        onWillUnmount(() => {
            if (this._navLeafClickHandler) {
                this.env.bus.removeEventListener("TP_NAV:LEAF_CLICKED", this._navLeafClickHandler);
            }
            if (this.state.viewMode === "list") {
                this._saveMemo(this._currentScroll());
            }
            browser.clearTimeout(this._searchTimer);
            browser.clearTimeout(this._recipTimer);
            browser.clearTimeout(this._autoSaveTimer);
            this.composeQueue.abortAll();
            this.reviseQueue.abortAll();
            if (this._busHandler) {
                this.busService.unsubscribe("tp_digital_office/announcement_updated", this._busHandler);
            }
        });
    }

    // ------------------------------------------------------------------
    // Helpers
    // ------------------------------------------------------------------
    formatSize(bytes) {
        return formatBytes(bytes);
    }

    safeMarkup(htmlStr) {
        return markup(String(htmlStr || ""));
    }

    pct(part, total) {
        return total ? Math.min(100, Math.round(((part || 0) * 100) / total)) : 0;
    }

    initials(name) {
        // Letters only: "Nguyễn Văn A (thử nghiệm)" → "VA"; brackets and digits never become initials.
        const words = String(name || "")
            .replace(/\([^)]*\)/g, " ")
            .trim()
            .split(/\s+/)
            .map((w) => w.replace(/[^\p{L}]/gu, ""))
            .filter(Boolean);
        if (!words.length) {
            return "?";
        }
        const last = words[words.length - 1][0] || "";
        const prev = words.length > 1 ? words[words.length - 2][0] || "" : "";
        return (prev + last).toUpperCase();
    }

    stateTone(state) {
        return { published: "green", draft: "muted", revoked: "red" }[state] || "muted";
    }

    grantTone(state) {
        return { active: "green", scheduled: "blue", expired: "muted", revoked: "red" }[state] || "muted";
    }

    logTone(action) {
        if (action === "revoke" || action === "grant_revoke") {
            return "red";
        }
        if (action === "admin_intervene" || action === "takeover") {
            return "orange";
        }
        if (action === "publish" || action === "grant_create") {
            return "green";
        }
        return "blue";
    }

    grantStatusTabs() {
        const c = this.state.grantCounts || {};
        return [
            { key: "all", label: "Tất cả", count: c.all || 0 },
            { key: "active", label: "Còn hiệu lực", count: c.active || 0 },
            { key: "scheduled", label: "Chưa đến hiệu lực", count: c.scheduled || 0 },
            { key: "expired", label: "Hết hạn", count: c.expired || 0 },
            { key: "revoked", label: "Đã thu hồi", count: c.revoked || 0 },
        ];
    }

    totalPages(total, size) {
        return Math.max(1, Math.ceil((total || 0) / (size || 15)));
    }

    labelOf(options, key) {
        const hit = (options || []).find((o) => String(o.key) === String(key));
        return hit ? hit.label : key;
    }

    sectionInfo(key = null) {
        return ANN_SECTIONS[key || this.state.section] || ANN_SECTIONS.inbox;
    }

    _isAccessError(err) {
        const name = err?.data?.name || err?.exceptionName || "";
        return name === "odoo.exceptions.AccessError";
    }

    isListSection() {
        return LIST_SECTIONS.includes(this.state.section);
    }

    /** The one vertical scroll container of the workspace (no window/body scrolling, no wheel hacks). */
    _scroller() {
        return this.mainRef();
    }

    _currentScroll() {
        const el = this._scroller();
        return el ? el.scrollTop || 0 : 0;
    }

    _scrollTo(y) {
        browser.requestAnimationFrame(() => {
            const el = this._scroller();
            if (el) {
                el.scrollTop = y || 0;
            }
        });
    }

    _confirmLeave(body, { title = "Rời trang?", confirmLabel = "Rời trang", cancelLabel = "Ở lại" } = {}) {
        if (this._leaveDialogOpen) {
            return Promise.resolve(false);
        }
        this._leaveDialogOpen = true;
        return new Promise((resolve) => {
            const done = (value) => {
                this._leaveDialogOpen = false;
                resolve(value);
            };
            this.dialog.add(
                ConfirmationDialog,
                {
                    title,
                    body,
                    confirmLabel,
                    confirmClass: "btn-danger",
                    cancelLabel,
                    confirm: () => done(true),
                    cancel: () => done(false),
                },
                { onClose: () => done(false) }
            );
        });
    }

    // ------------------------------------------------------------------
    // Sidebar (same pattern as KH-KD / Nhân sự / Request: full, rail, mobile drawer)
    // ------------------------------------------------------------------
    mode() {
        const size = this.ui.size();
        return size <= 1 ? "mobile" : size <= 3 ? "tablet" : "desktop";
    }

    rail() {
        return !this.state.drawer && this.railLayout();
    }

    /** Grid column width: stays at rail width while the tablet drawer overlays it. */
    railLayout() {
        if (this.groupedShell()) {
            return false;
        }
        return this.mode() === "tablet" || (this.mode() === "desktop" && annPrefs.collapsed);
    }

    /**
     * NAV-GROUPS-001: inside "Văn phòng số" the grouped sidebar is the only left navigation, so
     * the mailbox folders become a tab bar above the content (no sidebar inside a sidebar).
     * Opened outside the group (legacy link without an app), the own sidebar stays.
     */
    groupedShell() {
        return isGroupedApp(this.menuService.getCurrentApp()?.xmlid || "");
    }

    toggleCollapse() {
        annPrefs.collapsed = !annPrefs.collapsed;
        try {
            browser.localStorage.setItem(PREFS_STORAGE_KEY, JSON.stringify({ collapsed: annPrefs.collapsed }));
        } catch {
            // storage unavailable
        }
    }

    openDrawer() {
        this.state.drawer = true;
        browser.setTimeout(() => {
            const first = this.sbRef()?.querySelector(".tp-ann-sb-leaf.is-active, .tp-ann-sb-leaf, button");
            first?.focus();
        }, 40);
    }

    closeDrawer({ restoreFocus = true } = {}) {
        if (!this.state.drawer) {
            return;
        }
        this.state.drawer = false;
        if (restoreFocus) {
            browser.setTimeout(() => this.menuBtnRef()?.focus(), 20);
        }
    }

    onSidebarKeydown(ev) {
        if (!this.state.drawer) {
            return;
        }
        if (ev.key === "Escape") {
            ev.preventDefault();
            this.closeDrawer();
            return;
        }
        if (ev.key === "Tab") {
            const nodes = [...(this.sbRef()?.querySelectorAll("a[href], button:not([disabled])") || [])].filter(
                (n) => n.offsetParent !== null
            );
            if (!nodes.length) {
                return;
            }
            const first = nodes[0];
            const last = nodes[nodes.length - 1];
            if (ev.shiftKey && document.activeElement === first) {
                ev.preventDefault();
                last.focus();
            } else if (!ev.shiftKey && document.activeElement === last) {
                ev.preventDefault();
                first.focus();
            }
        }
    }

    sectionAllowed(section) {
        const n = this.state.nav;
        switch (section) {
            case "inbox":
            case "ack":
                return true;
            case "drafts":
            case "sent":
                return Boolean(n.show_publish_group);
            case "all":
                return Boolean(n.is_announcement_admin);
            case "grants":
                return Boolean(n.can_manage_grants);
            case "log":
                return Boolean(n.can_view_audit);
        }
        return false;
    }

    // ------------------------------------------------------------------
    // ANN-NAV-004: pages (grouped sidebar leaves) and their in-page tabs
    // ------------------------------------------------------------------
    pageKey(section = null) {
        return ANN_PAGE_OF[section || this.state.section] || "inbox";
    }

    pageInfo() {
        return ANN_PAGES[this.pageKey()];
    }

    pageTabs() {
        if (this.state.forbidden) {
            return [];
        }
        return this.pageInfo().tabs.filter((t) => this.sectionAllowed(t.section));
    }

    isPageTabActive(t) {
        if (t.section !== this.state.section) {
            return false;
        }
        return !ANN_SECTIONS[t.section].tabs.length || t.tab === this.state.tab;
    }

    /** Real counts only: the open section's own tab counts, else the nav badges, else none. */
    pageTabCount(t) {
        if (t.section === this.state.section && this.isListSection()) {
            const counts = this.state.tabCounts || {};
            if (t.tab in counts) {
                return counts[t.tab] || 0;
            }
        }
        const n = this.state.nav;
        const fromNav = {
            "inbox:unread": n.unread_count,
            "ack:pending": n.need_ack_count,
            "ack:overdue": n.overdue_count,
            "drafts:all": n.draft_count,
            "sent:all": n.sent_count,
            "all:takeover": n.takeover_count,
        }[`${t.section}:${t.tab}`];
        return fromNav === undefined || !this.state.navLoaded ? null : fromNav || 0;
    }

    async selectPageTab(t) {
        if (t.section === this.state.section && this.state.viewMode === "list" && !this.state.forbidden) {
            await this.setTab(t.tab);
            return;
        }
        await this.navigate(t.section, { tab: ANN_SECTIONS[t.section].tabs.length ? t.tab : null });
    }

    /** Arrow keys move between tabs (WAI-ARIA tabs pattern, manual activation). */
    onPageTabKeydown(ev) {
        if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(ev.key)) {
            return;
        }
        const tabs = [...ev.currentTarget.querySelectorAll("[role=tab]")];
        const idx = tabs.indexOf(document.activeElement);
        if (idx < 0) {
            return;
        }
        ev.preventDefault();
        const next =
            ev.key === "Home" ? 0 : ev.key === "End" ? tabs.length - 1 : (idx + (ev.key === "ArrowRight" ? 1 : -1) + tabs.length) % tabs.length;
        tabs[next].focus();
    }

    /**
     * Tell the grouped sidebar which page is on screen: the page travels in the action context
     * (the sidebar matches leaves by it) and a sync is requested for in-place page changes.
     */
    _syncNavPage() {
        const ctx = this.props?.action?.context;
        const page = this.pageKey();
        if (ctx && typeof ctx === "object" && ctx.tp_ann_page !== page) {
            ctx.tp_ann_page = page;
            if (this._navMounted) {
                this.env.bus.trigger("TP_NAV:SYNC");
            }
        }
    }

    sidebarGroups() {
        const n = this.state.nav;
        const leaf = (key, badge = 0, tone = "is-primary") => ({
            key,
            name: ANN_SECTIONS[key].title,
            icon: ANN_SECTIONS[key].icon,
            href: this.sectionHref(key),
            badge,
            tone,
        });
        const groups = [
            {
                key: "box",
                label: "Hộp thư",
                items: [
                    leaf("inbox", n.unread_count, "is-primary"),
                    leaf("ack", n.need_ack_count, n.overdue_count ? "is-danger" : "is-warn"),
                ],
            },
        ];
        if (this.sectionAllowed("drafts")) {
            groups.push({
                key: "publish",
                label: "Phát thông báo",
                items: [leaf("drafts", n.draft_count, "is-neutral"), leaf("sent")],
            });
        }
        if (n.is_announcement_admin) {
            const admin = [leaf("all", n.takeover_count, "is-warn")];
            if (n.can_manage_grants) {
                admin.push(leaf("grants"));
            }
            if (n.can_view_audit) {
                admin.push(leaf("log"));
            }
            groups.push({ key: "admin", label: "Quản trị", items: admin });
        }
        const relItems = [];
        const release = session?.tp_release;
        const minutesReleased =
            !release?.is_production || Boolean(release.features?.["digital_office.meeting_minutes"]);
        if (minutesReleased) {
            relItems.push({
                key: "minutes",
                name: "Biên bản họp",
                icon: "description",
                href: "/app/van-phong-so/bien-ban-hop",
                external: true,
            });
        }
        relItems.push({
            key: "home",
            name: "Về trang chủ",
            icon: "home",
            href: "/app/trang-chu",
            external: true,
        });
        groups.push({
            key: "related",
            label: "Liên quan",
            items: relItems,
        });
        return groups;
    }

    isLeafActive(leaf) {
        return !leaf.external && leaf.key === this.state.section && this.state.viewMode !== "compose";
    }

    badgeText(n) {
        return n > 99 ? "99+" : String(n);
    }

    sectionHref(section) {
        return `${BASE_URL}?muc=${ANN_SECTIONS[section].slug}`;
    }

    async onLeafClick(ev, leaf) {
        if (isModifiedClick(ev)) {
            return; // the browser opens the URL in a new tab
        }
        ev.preventDefault();
        if (leaf.key === "minutes") {
            this.closeDrawer({ restoreFocus: false });
            this.action.doAction("tp_digital_office.action_meeting_minutes", { clearBreadcrumbs: true });
            return;
        }
        if (leaf.key === "home") {
            this.closeDrawer({ restoreFocus: false });
            this.action.doAction("tp_web_home.action_home", { clearBreadcrumbs: true });
            return;
        }
        this.closeDrawer({ restoreFocus: false });
        await this.navigate(leaf.key);
    }

    async onComposeClick() {
        this.closeDrawer({ restoreFocus: false });
        await this.openNewCompose();
    }

    // ------------------------------------------------------------------
    // Section memo (filters, tab, page, scroll) — kept per section in sessionStorage
    // ------------------------------------------------------------------
    _readMemo() {
        try {
            const raw = browser.sessionStorage.getItem(MEMO_STORAGE_KEY);
            const parsed = raw ? JSON.parse(raw) : {};
            return parsed && typeof parsed === "object" ? parsed : {};
        } catch {
            return {};
        }
    }

    _memoFor(section) {
        const saved = (this._memo.sections || {})[section];
        const base = emptyMemo(section);
        if (!saved) {
            return base;
        }
        return { ...base, ...saved, filters: { ...base.filters, ...(saved.filters || {}) } };
    }

    _applyMemo(section) {
        const m = this._memoFor(section);
        this.state.section = section;
        this.state.tab = m.tab;
        this.state.filters = m.filters;
        this.state.page = m.page || 1;
        this.state.pageSize = m.pageSize || 15;
        this.state.filtersOpen = Boolean(m.filtersOpen);
        if (section === "grants" && m.grantFilters) {
            this.state.grantFilters = { ...emptyGrantFilters(), ...m.grantFilters };
            this.state.grantPage = m.page || 1;
        }
        if (section === "log" && m.logFilters) {
            this.state.logFilters = { ...emptyLogFilters(), ...m.logFilters };
            this.state.logPage = m.page || 1;
        }
    }

    _saveMemo(scroll = null) {
        const section = this.state.section;
        const prev = this._memoFor(section);
        const entry = {
            tab: this.state.tab,
            filters: { ...this.state.filters },
            page: this.state.page,
            pageSize: this.state.pageSize,
            filtersOpen: this.state.filtersOpen,
            scrollY: scroll === null ? prev.scrollY || 0 : scroll,
        };
        if (section === "grants") {
            entry.grantFilters = { ...this.state.grantFilters };
            entry.page = this.state.grantPage;
        }
        if (section === "log") {
            entry.logFilters = { ...this.state.logFilters };
            entry.page = this.state.logPage;
        }
        this._memo = { ...this._memo, current: section, sections: { ...(this._memo.sections || {}), [section]: entry } };
        try {
            browser.sessionStorage.setItem(MEMO_STORAGE_KEY, JSON.stringify(this._memo));
        } catch {
            // ignore storage errors
        }
    }

    // ------------------------------------------------------------------
    // Entry: URL (?muc=), presets from home/bell/KPI, remembered section
    // ------------------------------------------------------------------
    _routeState() {
        const cur = router.current || {};
        const act = this.props?.action || {};
        const keys = [...ROUTE_ACTION_KEYS, act.path, act.id, act.xml_id].filter(Boolean).map(String);
        return keys.includes(String(cur.action || "")) ? cur : {};
    }

    _presetToSection(p) {
        if (!p || typeof p !== "object") {
            return null;
        }
        if (p.section && ANN_SECTIONS[p.section]) {
            return { section: p.section, tab: p.tab || DEFAULT_TAB[p.section] };
        }
        if (p.ack_state === "need_ack") {
            return { section: "ack", tab: "pending" };
        }
        const legacy = { my: "inbox", sent: "sent", all: "all", grants: "grants" }[p.subtab] || "inbox";
        if (legacy === "inbox") {
            const tab = { unread: "unread", read: "read" }[p.read_state] || "all";
            return { section: "inbox", tab };
        }
        return { section: legacy, tab: DEFAULT_TAB[legacy] };
    }

    /** Returns true when the section was asked for explicitly (URL or preset), false when remembered. */
    _resolveEntry() {
        let preset = null;
        try {
            const raw = browser.sessionStorage.getItem(PRESET_STORAGE_KEY);
            if (raw) {
                browser.sessionStorage.removeItem(PRESET_STORAGE_KEY);
                preset = JSON.parse(raw);
            }
        } catch {
            preset = null;
        }
        const ctxPreset = this.props?.action?.context?.tp_preset_filter;
        const usePreset = preset || (ctxPreset && typeof ctxPreset === "object" ? ctxPreset : null);
        if (usePreset) {
            const target = this._presetToSection(usePreset);
            this._applyMemo(target.section);
            this.state.tab = target.tab;
            this.state.page = 1;
            if (usePreset.open_id) {
                this._presetOpenId = Number(usePreset.open_id) || null;
            }
            this._saveMemo(0);
            return true;
        }
        const slug = this._routeState().muc;
        const ctxPage = this.props?.action?.context?.tp_ann_page;
        if (ctxPage && ANN_PAGES[ctxPage]) {
            // Opened from a sidebar leaf: the page decides; inside it the URL tab, else the
            // tab the user last used on that page, else the page's first tab.
            const candidates = [SLUG_TO_SECTION[slug], this._memo.current];
            const section =
                candidates.find((c) => c && ANN_PAGE_OF[c] === ctxPage) || ANN_PAGES[ctxPage].tabs[0].section;
            this._applyMemo(section);
            return true;
        }
        if (slug && SLUG_TO_SECTION[slug]) {
            this._applyMemo(SLUG_TO_SECTION[slug]);
            return true;
        }
        const remembered = this._memo.current;
        this._applyMemo(remembered && ANN_SECTIONS[remembered] ? remembered : "inbox");
        return false;
    }

    _guardSection(explicit) {
        if (!this.state.navLoaded || this.sectionAllowed(this.state.section)) {
            this.state.forbidden = false;
            return;
        }
        if (explicit) {
            this.state.forbidden = true; // honest "no permission" page for a direct URL
        } else {
            this._applyMemo("inbox");
            this.state.forbidden = false;
        }
    }

    _extractRouteTarget() {
        if (this._presetOpenId) {
            return { mode: "list", resId: null };
        }
        const route = this._routeState();
        const candidates = [
            this.props?.resId,
            this.props?.action?.params?.resId,
            this.props?.action?.context?.tp_announcement_id,
            this.props?.action?.params?.announcement_id,
            route.resId,
        ];
        for (const c of candidates) {
            if (c === "new" || c === "tao-moi") {
                return { mode: "compose", resId: null };
            }
            const n = Number(c);
            if (n > 0) {
                return { mode: "detail", resId: n };
            }
        }
        const path = (browser.location?.pathname || "").replace(/\/+$/, "");
        if (path.endsWith("/thong-bao/tao-moi") || path.endsWith("/thong-bao/new")) {
            return { mode: "compose", resId: null };
        }
        const m = path.match(/\/thong-bao\/(\d+)$/);
        if (m) {
            return { mode: "detail", resId: Number(m[1]) };
        }
        return { mode: "list", resId: null };
    }

    _slug() {
        return this.sectionInfo().slug;
    }

    /**
     * URL = /thong-bao?muc=<mục>, /thong-bao/tao-moi, /thong-bao/<id>?muc=<mục>; written through the
     * action state so the action service pushes it (also on first load) and Back/Forward/F5 reopen it.
     */
    _setRoute(resId) {
        this._syncNavPage();
        try {
            if (this.props.updateActionState) {
                this.props.updateActionState({ resId: resId || false, muc: this._slug() });
            } else {
                router.pushState({ resId: resId || undefined, muc: this._slug() });
            }
        } catch {
            // URL sync is best effort; the screen state stays correct.
        }
    }

    _rememberComposeDraft(id) {
        try {
            if (id) {
                browser.sessionStorage.setItem(COMPOSE_STORAGE_KEY, String(id));
            } else {
                browser.sessionStorage.removeItem(COMPOSE_STORAGE_KEY);
            }
        } catch {
            // ignore storage errors
        }
    }

    _rememberedComposeDraft() {
        try {
            return Number(browser.sessionStorage.getItem(COMPOSE_STORAGE_KEY) || 0) || null;
        } catch {
            return null;
        }
    }

    // ------------------------------------------------------------------
    // Navigation between sections
    // ------------------------------------------------------------------
    async _confirmLeaveCurrent() {
        if (this.state.viewMode === "compose") {
            if (!(await this._confirmLeaveCompose())) {
                return false;
            }
            this._leaveCompose();
        }
        if (this.state.viewMode === "detail" && this._reviseUnsaved() && !(await this._confirmLeave(this._reviseLeaveMessage()))) {
            return false;
        }
        this._closeRevise();
        return true;
    }

    async navigate(section, { tab = null } = {}) {
        if (!(await this._confirmLeaveCurrent())) {
            return;
        }
        if (this.state.viewMode === "list") {
            this._saveMemo(this._currentScroll());
        }
        const same = section === this.state.section && this.state.viewMode === "list" && !tab;
        this._applyMemo(section);
        if (tab) {
            this.state.tab = tab;
            this.state.page = 1;
        }
        this.state.viewMode = "list";
        this.state.detail = null;
        this.state.forbidden = !this.sectionAllowed(section);
        this._saveMemo();
        this._setRoute(false);
        await this._refreshCurrent();
        this._scrollTo(same ? 0 : this._memoFor(section).scrollY || 0);
    }

    async setTab(tab) {
        if (tab === this.state.tab) {
            return;
        }
        this.state.tab = tab;
        this.state.page = 1;
        this._saveMemo(0);
        await this._loadList();
        this._scrollTo(0);
    }

    tabCount(tab) {
        return (this.state.tabCounts || {})[tab] || 0;
    }

    tabTone(tab, section = null) {
        section = section || this.state.section;
        if (section === "inbox" && tab === "unread") {
            return "is-blue";
        }
        if (section === "ack" && tab === "overdue") {
            return "is-red";
        }
        if (section === "ack" && tab === "pending") {
            return "is-orange";
        }
        if (section === "all" && tab === "takeover") {
            return "is-orange";
        }
        return "";
    }

    async retryLoad() {
        if (this.state.viewMode === "detail" && this.state.detail?.id) {
            return this.reloadDetailNow();
        }
        return this._refreshCurrent();
    }

    // ------------------------------------------------------------------
    // Filters (list sections)
    // ------------------------------------------------------------------
    hasActiveFilters() {
        return this.activeFilterChips().length > 0;
    }

    advancedFilterCount() {
        const f = this.state.filters;
        let n = 0;
        for (const key of ["category", "priority", "scope"]) {
            if (f[key] !== "all") {
                n += 1;
            }
        }
        for (const key of ["issuer_id", "department_id"]) {
            if (f[key] !== "0") {
                n += 1;
            }
        }
        if (f.date_from) {
            n += 1;
        }
        if (f.date_to) {
            n += 1;
        }
        return n;
    }

    activeFilterChips() {
        const f = this.state.filters;
        const o = this.state.filterOptions;
        const chips = [];
        if ((f.search || "").trim()) {
            chips.push({ key: "search", label: `Từ khóa: “${f.search.trim()}”` });
        }
        if (f.category !== "all") {
            chips.push({ key: "category", label: `Nhóm: ${this.labelOf(o.categories, f.category)}` });
        }
        if (f.priority !== "all") {
            chips.push({ key: "priority", label: `Mức độ: ${this.labelOf(o.priorities, f.priority)}` });
        }
        if (f.scope !== "all") {
            chips.push({ key: "scope", label: `Phạm vi: ${this.labelOf(o.scopes, f.scope)}` });
        }
        if (f.issuer_id !== "0") {
            const iu = (o.issuers || []).find((i) => String(i.id) === String(f.issuer_id));
            chips.push({ key: "issuer_id", label: `Người phát: ${iu ? iu.name : f.issuer_id}` });
        }
        if (f.department_id !== "0") {
            const dp = (o.departments || []).find((i) => String(i.id) === String(f.department_id));
            chips.push({ key: "department_id", label: `Đơn vị phát: ${dp ? dp.name : f.department_id}` });
        }
        if (f.date_from) {
            chips.push({ key: "date_from", label: `Từ ${fmtIsoDate(f.date_from)}` });
        }
        if (f.date_to) {
            chips.push({ key: "date_to", label: `Đến ${fmtIsoDate(f.date_to)}` });
        }
        return chips;
    }

    dateRangeError() {
        const f = this.state.filters;
        if (f.date_from && f.date_to && f.date_from > f.date_to) {
            return "“Từ ngày” phải trước hoặc bằng “Đến ngày”.";
        }
        return "";
    }

    toggleAdvancedFilters() {
        this.state.filtersOpen = !this.state.filtersOpen;
        this._saveMemo();
    }

    clearFilter(key) {
        this.state.filters[key] = emptyFilters()[key];
        this.onFilterChange();
    }

    onFilterChange(key = null, ev = null) {
        if (key && ev) {
            this.state.filters[key] = ev.target.value;
        }
        this.state.page = 1;
        this._saveMemo(0);
        if (this.dateRangeError()) {
            return;
        }
        this._loadList();
    }

    onSearchInput(ev) {
        this.state.filters.search = ev.target.value || "";
        browser.clearTimeout(this._searchTimer);
        this._searchTimer = browser.setTimeout(() => {
            this.state.page = 1;
            this._saveMemo(0);
            this._loadList({ silent: true });
        }, 300);
    }

    onSearchKeyup(ev) {
        if (ev.key === "Enter") {
            browser.clearTimeout(this._searchTimer);
            this.onFilterChange();
        }
    }

    resetFilters() {
        this.state.filters = emptyFilters();
        this.state.page = 1;
        this._saveMemo(0);
        this._loadList();
    }

    changePage(delta) {
        const maxP = this.totalPages(this.state.total, this.state.pageSize);
        const next = Math.min(maxP, Math.max(1, this.state.page + delta));
        if (next === this.state.page) {
            return;
        }
        this.state.page = next;
        this._saveMemo(0);
        this._loadList();
        this._scrollTo(0);
    }

    onPageSizeChange(ev) {
        this.state.pageSize = Number(ev.target.value || 15);
        this.state.page = 1;
        this._saveMemo(0);
        this._loadList();
    }

    /** Which empty state applies (distinct: none / all read / no filter match / no permission / error). */
    emptyKind() {
        if (this.hasActiveFilters()) {
            return "filtered";
        }
        const s = this.state.section;
        if (s === "inbox" && this.state.tab === "unread" && (this.state.tabCounts.all || 0) > 0) {
            return "all_read";
        }
        if (s === "ack" && this.state.tab !== "acked" && (this.state.tabCounts.acked || 0) > 0) {
            return "all_acked";
        }
        return "none";
    }

    emptyTitle(section) {
        return {
            inbox: "Chưa có thông báo nào gửi tới bạn",
            ack: "Không có thông báo cần xác nhận",
            drafts: "Chưa có bản nháp",
            sent: "Bạn chưa phát thông báo nào",
            all: "Chưa có thông báo nào",
        }[section] || "Chưa có dữ liệu";
    }

    emptyText(section) {
        return {
            inbox: "Thông báo mới sẽ hiện ở đây kèm chấm xanh “Chưa đọc”.",
            ack: "Khi người phát yêu cầu xác nhận, thông báo sẽ hiện ở đây.",
            drafts: "Bản nháp xuất hiện khi bạn bấm Lưu nháp trong trang soạn.",
            sent: "Thông báo đã phát và tình hình tiếp nhận sẽ hiện ở đây.",
            all: "Không có thông báo nào ở trạng thái này.",
        }[section] || "";
    }

    // ------------------------------------------------------------------
    // Realtime bus (signals + ids only)
    // ------------------------------------------------------------------
    async _onBusEvent(payload) {
        if (!payload || !payload.type) {
            return;
        }
        const kind = payload.type;
        if (kind.startsWith("grant_") && this.state.viewMode === "compose") {
            try {
                await this._loadComposeContext();
            } catch {
                // authority refresh failure: the server re-checks on save/publish
            }
        }
        if (this.state.viewMode === "list") {
            await this._refreshCurrent({ silent: true });
        } else {
            await this._loadNav();
            if (this.state.viewMode === "detail" && this.state.detail?.id === payload.announcement_id) {
                if (kind === "announcement_revised" || kind === "announcement_revoked" || kind === "announcement_takeover") {
                    this.state.detailStaleBanner = true;
                    if (kind === "announcement_revoked" && !this.state.reviseBoxOpen) {
                        await this.openDetail(this.state.detail.id, { skipRoute: true, skipMarkSeen: true, keepScroll: true });
                    }
                } else if (kind === "announcement_acked" && this.state.detail.can_view_tracking) {
                    await this._loadTracking({ silent: true });
                }
            }
        }
    }

    // ------------------------------------------------------------------
    // Loading
    // ------------------------------------------------------------------
    _applyNav(nav, authority) {
        if (nav) {
            Object.assign(this.state.nav, nav);
            this.state.navLoaded = true;
            this.env.bus.trigger("TP_ANN:NAV_DATA", { ...nav });
        }
        if (authority) {
            this.state.authority = authority;
        }
    }

    async _loadNav() {
        try {
            const res = await this.orm.silent.call("tp.announcement", "tp_announcement_nav_data", []);
            this._applyNav(res.nav, res.authority);
        } catch {
            // keep last known badges; the lists still load with their own nav payload
        }
    }

    async _refreshCurrent(opts = {}) {
        if (this.state.forbidden) {
            this.state.loading = false;
            return;
        }
        const s = this.state.section;
        if (s === "grants") {
            await Promise.all([this._loadGrants(opts), this._loadNav()]);
        } else if (s === "log") {
            await Promise.all([this._loadLog(opts), this._loadNav()]);
        } else {
            await this._loadList(opts);
        }
        if ((s === "drafts" || s === "sent") && this.state.nav.has_grant && !this.state.authority.publish_unrestricted) {
            this._loadMyGrants();
        }
    }

    async _loadMyGrants() {
        if (this.state.myGrants) {
            return;
        }
        try {
            const res = await this.orm.silent.call("tp.announcement.grant", "tp_my_announcement_grants", []);
            this.state.myGrants = res.items || [];
        } catch {
            this.state.myGrants = [];
        }
    }

    async _loadList(opts = {}) {
        if (!this.isListSection()) {
            return;
        }
        const seq = ++this._listSeq;
        if (!opts.silent) {
            this.state.loading = true;
        }
        this.state.loadError = null;
        const section = this.state.section;
        try {
            const f = this.state.filters;
            const res = await this.orm.call("tp.announcement", "tp_announcement_list_data", [{
                mode: section,
                tab: this.state.tab,
                search: f.search,
                category: f.category,
                priority: f.priority,
                scope: f.scope,
                issuer_id: Number(f.issuer_id || 0),
                department_id: Number(f.department_id || 0),
                date_from: this.dateRangeError() ? "" : f.date_from,
                date_to: this.dateRangeError() ? "" : f.date_to,
                page: this.state.page,
                page_size: this.state.pageSize,
            }]);
            if (seq !== this._listSeq || section !== this.state.section) {
                return; // a newer request (or another section) won
            }
            this.state.items = res.items || [];
            this.state.total = res.total || 0;
            this.state.page = res.page || 1;
            this.state.tab = res.tab || this.state.tab;
            this.state.tabCounts = res.tab_counts || {};
            this._applyNav(res.nav, res.authority);
            if (res.filter_options) {
                this.state.filterOptions = { ...this.state.filterOptions, ...res.filter_options };
            }
        } catch (err) {
            if (seq !== this._listSeq) {
                return;
            }
            const e = saveError(err, { verb: "tải danh sách thông báo", write: false });
            if (this._isAccessError(err)) {
                this.state.forbidden = true;
            } else {
                this.state.loadError = e;
            }
        } finally {
            if (seq === this._listSeq) {
                this.state.loading = false;
            }
        }
    }

    onRowClick(ev, item) {
        if (isModifiedClick(ev)) {
            return; // let the browser open the detail URL in a new tab
        }
        ev.preventDefault();
        this.openDetail(item.id);
    }

    rowHref(item) {
        return `${BASE_URL}/${item.id}?muc=${this._slug()}`;
    }

    // ------------------------------------------------------------------
    // Compose: context, recipients, editor, honest save state
    // ------------------------------------------------------------------
    async _loadComposeContext() {
        const ctx = await this.orm.call("tp.announcement", "tp_announcement_compose_context", []);
        this.state.composeCtx = ctx;
        if (ctx?.authority) {
            this.state.authority = ctx.authority;
        }
        return ctx;
    }

    openNewCompose() {
        return this.openCompose(null);
    }

    editDraftFromDetail() {
        if (this.state.detail?.id) {
            return this.openCompose(this.state.detail.id);
        }
    }

    async openCompose(draftId = null, opts = {}) {
        const id = Number(draftId) > 0 ? Number(draftId) : 0;
        if (this.state.viewMode === "compose" && !opts.force) {
            if (!(await this._confirmLeaveCompose())) {
                return;
            }
            this._leaveCompose();
        }
        if (this.state.viewMode === "list") {
            this._saveMemo(this._currentScroll());
        }
        this.state.loading = true;
        this.state.loadError = null;
        this.state.formErrors = [];
        this.state.formServerError = null;
        this.state.formAttempt = 0;
        this.state.previewOpen = false;
        this.state.previewData = null;
        this.state.publishConfirm = null;
        this.state.recipientInfo = null;
        this.state.recipientInfoError = "";
        this.state.recipientListOpen = false;
        this.state.userSearchQuery = "";
        this.state.userCandidates = [];
        this.state.deptQuery = "";
        this.state.publishToken = uuid();
        this.state.draftToken = uuid();
        this.state.lastSavedAt = "";

        let ctx;
        try {
            ctx = await this._loadComposeContext();
        } catch (err) {
            this.state.loadError = saveError(err, { verb: "mở trang soạn thông báo", write: false });
            this.state.loading = false;
            return;
        }
        const auth = ctx?.authority || this.state.authority;
        let attachments = [];
        let form = emptyAnnForm();
        if (id) {
            try {
                const d = await this.orm.call("tp.announcement", "tp_announcement_detail_data", [id]);
                if (d.state !== "draft" || !d.can_edit_draft) {
                    this.state.loading = false;
                    this._rememberComposeDraft(0);
                    await this.openDetail(d.id, { skipRoute: opts.skipRoute });
                    return;
                }
                form = {
                    id: d.id,
                    name: d.name || "",
                    category: d.category || "general",
                    priority: d.priority || "normal",
                    audience_scope: d.audience_scope || "users",
                    target_user_ids: [...(d.target_user_ids || [])],
                    selected_users: [...(d.target_users || [])],
                    target_department_ids: [...(d.target_department_ids || [])],
                    include_child_depts: Boolean(d.include_child_depts),
                    body: d.body || "",
                    body_html: d.body_html || "",
                    require_ack: Boolean(d.require_ack),
                    ack_deadline_iso: d.ack_deadline_iso || "",
                };
                attachments = d.attachments || [];
                this.state.lastSavedAt = d.last_revised_at || "";
            } catch (err) {
                this.state.formServerError = saveError(err, { verb: "mở bản nháp", write: false });
            }
        } else if (!auth.allow_users) {
            form.audience_scope = auth.allow_departments ? "departments" : auth.allow_company ? "company" : "users";
        }
        if (!id && this.sectionAllowed("drafts") && !["drafts", "sent"].includes(this.state.section)) {
            this._applyMemo("drafts"); // compose belongs to "Phát thông báo"
        }
        this.state.annForm = form;
        this.composeQueue.reset({ limits: ctx?.limits, attachments, targetId: form.id });
        this.state.savedSignature = this._formSignature();
        this.state.composeKey += 1;
        this.state.viewMode = "compose";
        this.state.detail = null;
        this.state.loading = false;
        this._rememberComposeDraft(form.id);
        this._setRoute("new");
        this._scrollTo(0);
        if (auth.allow_users) {
            this.searchRecipientCandidates("");
        }
        this._scheduleRecipientInfo(0);
        if (auth.has_grant && !auth.publish_unrestricted) {
            this._loadMyGrants();
        }
    }

    _formSignature() {
        const f = this.state.annForm;
        return JSON.stringify([
            (f.name || "").trim(),
            f.category,
            f.priority,
            f.audience_scope,
            [...f.target_user_ids].sort((a, b) => a - b),
            [...f.target_department_ids].sort((a, b) => a - b),
            Boolean(f.include_child_depts),
            f.body_html || "",
            Boolean(f.require_ack),
            f.require_ack ? f.ack_deadline_iso || "" : "",
        ]);
    }

    isComposeDirty() {
        return this._formSignature() !== this.state.savedSignature;
    }

    _composeUnsaved() {
        return this.state.viewMode === "compose" && (this.isComposeDirty() || this.composeQueue.hasUnsaved());
    }

    _composeLeaveMessage() {
        const c = this.composeQueue.counts();
        const parts = [];
        if (this.isComposeDirty()) {
            parts.push("nội dung chưa lưu");
        }
        if (c.queued + c.uploading) {
            parts.push(`${c.queued + c.uploading} tệp chưa tải lên máy chủ`);
        }
        if (c.failed) {
            parts.push(`${c.failed} tệp tải thất bại`);
        }
        const kept = c.done ? ` ${c.done} tệp đã tải lên vẫn nằm trong bản nháp.` : "";
        return `Bạn còn ${parts.join(", ")}. Nếu rời trang, phần này sẽ mất.${kept}`;
    }

    async _confirmLeaveCompose() {
        if (!this._composeUnsaved()) {
            return true;
        }
        return this._confirmLeave(this._composeLeaveMessage(), {
            title: "Rời trang soạn thông báo?",
            confirmLabel: "Rời trang, bỏ thay đổi",
            cancelLabel: "Ở lại soạn tiếp",
        });
    }

    _leaveCompose() {
        browser.clearTimeout(this._autoSaveTimer);
        browser.clearTimeout(this._recipTimer);
        this.composeQueue.reset();
        this.state.savedSignature = this._formSignature();
        this.state.publishConfirm = null;
        this.state.previewOpen = false;
        this._rememberComposeDraft(0);
    }

    saveStatus() {
        const c = this.composeQueue.counts();
        if (this.state.publishing && this.state.publishStep) {
            return { tone: "busy", text: this.state.publishStep };
        }
        if (this.state.saving) {
            return { tone: "busy", text: "Đang lưu bản nháp…" };
        }
        if (c.uploading) {
            return { tone: "busy", text: `Đang tải ${c.uploading} tệp lên máy chủ…` };
        }
        if (c.failed) {
            return { tone: "error", text: `${c.failed} tệp tải thất bại: bấm Thử lại hoặc Bỏ tệp` };
        }
        if (c.queued && !this.state.annForm.id) {
            return { tone: "warn", text: `${c.queued} tệp chỉ có trong trình duyệt, chưa lưu` };
        }
        if (c.queued) {
            return { tone: "warn", text: `${c.queued} tệp chờ tải` };
        }
        if (this.isComposeDirty()) {
            return { tone: "warn", text: this.state.annForm.id ? "Có thay đổi chưa lưu" : "Chưa lưu" };
        }
        if (this.state.annForm.id) {
            return { tone: "ok", text: this.state.lastSavedAt ? `Đã lưu bản nháp lúc ${this.state.lastSavedAt}` : "Đã lưu bản nháp" };
        }
        return { tone: "muted", text: "Chưa có nội dung" };
    }

    composeWaitingHint() {
        const c = this.composeQueue.counts();
        if (!c.queued || this.state.annForm.id) {
            return "";
        }
        return `${c.queued} tệp đang chờ trong trình duyệt. Tệp sẽ tự tải lên ngay khi có tiêu đề và nội dung (hoặc khi bạn bấm Lưu nháp).`;
    }

    /** Publishing stays blocked while any file is waiting, uploading or failed. */
    publishBlockedReason() {
        const c = this.composeQueue.counts();
        if (c.uploading || (c.queued && this.state.annForm.id)) {
            return `Đang tải ${c.uploading + c.queued} tệp — chờ tải xong rồi mới phát.`;
        }
        if (c.failed) {
            return `${c.failed} tệp tải thất bại — Thử lại hoặc Bỏ tệp trước khi phát.`;
        }
        return "";
    }

    setAnnField(key, value) {
        this.state.annForm[key] = value;
        if (["audience_scope", "include_child_depts"].includes(key)) {
            this._scheduleRecipientInfo();
        }
        if (key === "name") {
            this._maybeAutoSaveForFiles();
        }
    }

    onBodyChange(html, text) {
        this.state.annForm.body_html = html;
        this.state.annForm.body = text;
        this._maybeAutoSaveForFiles();
    }

    onReviseBodyChange(html, text) {
        this.state.reviseForm.body_html = html;
        this.state.reviseForm.body = text;
    }

    _draftReady() {
        const f = this.state.annForm;
        return Boolean((f.name || "").trim() && (f.body || "").trim() && this.state.authority.can_publish);
    }

    /** Files chosen before the draft existed: create the draft as soon as it can be saved. */
    _maybeAutoSaveForFiles() {
        browser.clearTimeout(this._autoSaveTimer);
        if (this.state.annForm.id || !this.composeQueue.counts().queued || !this._draftReady()) {
            return;
        }
        this._autoSaveTimer = browser.setTimeout(() => this.saveDraft({ auto: true }), 1200);
    }

    onComposeFilesAdded() {
        if (!this.state.annForm.id && this._draftReady()) {
            this.saveDraft({ auto: true });
        }
    }

    selectComposeScope(scope) {
        this.setAnnField("audience_scope", scope);
        if (scope !== "departments") {
            this.state.annForm.include_child_depts = false;
        }
        this.state.recipientListOpen = false;
    }

    async onUserSearchInput(ev) {
        const q = ev.target.value || "";
        this.state.userSearchQuery = q;
        browser.clearTimeout(this._userSearchTimer);
        this._userSearchTimer = browser.setTimeout(() => this.searchRecipientCandidates(q), 250);
    }

    async searchRecipientCandidates(query) {
        this.state.userSearching = true;
        try {
            const res = await this.orm.call("tp.announcement", "tp_search_recipient_candidates", [query || "", false, 30]);
            if ((this.state.userSearchQuery || "") === (query || "")) {
                this.state.userCandidates = res.items || [];
            }
        } catch {
            this.state.userCandidates = [];
        } finally {
            this.state.userSearching = false;
        }
    }

    addRecipientUser(cand) {
        const f = this.state.annForm;
        if (f.target_user_ids.includes(cand.user_id)) {
            this.removeRecipientUser(cand.user_id);
            return;
        }
        f.target_user_ids.push(cand.user_id);
        f.selected_users.push({ ...cand });
        this._scheduleRecipientInfo();
    }

    removeRecipientUser(uid) {
        const f = this.state.annForm;
        f.target_user_ids = f.target_user_ids.filter((id) => id !== uid);
        f.selected_users = f.selected_users.filter((u) => u.user_id !== uid);
        this._scheduleRecipientInfo();
    }

    filteredDepartments() {
        const q = (this.state.deptQuery || "").trim().toLowerCase();
        const all = this.state.composeCtx?.departments || [];
        return q ? all.filter((d) => (d.name || "").toLowerCase().includes(q)) : all;
    }

    selectedDepartments() {
        const ids = new Set(this.state.annForm.target_department_ids);
        return (this.state.composeCtx?.departments || []).filter((d) => ids.has(d.id));
    }

    toggleTargetDept(deptId) {
        const ids = this.state.annForm.target_department_ids;
        const idx = ids.indexOf(deptId);
        if (idx >= 0) {
            ids.splice(idx, 1);
        } else {
            ids.push(deptId);
        }
        if (!this.selectedDeptsHaveChildren()) {
            this.state.annForm.include_child_depts = false;
        }
        this._scheduleRecipientInfo();
    }

    selectedDeptsHaveChildren() {
        return this.selectedDepartments().some((d) => d.has_children);
    }

    selectedChildDeptNames() {
        const names = [];
        for (const d of this.selectedDepartments()) {
            for (const c of d.child_names || []) {
                names.push(c);
            }
        }
        return names;
    }

    _scopePayload() {
        const f = this.state.annForm;
        return {
            audience_scope: f.audience_scope,
            target_user_ids: [...f.target_user_ids],
            target_department_ids: [...f.target_department_ids],
            include_child_depts: Boolean(f.include_child_depts),
        };
    }

    _scheduleRecipientInfo(delay = 450) {
        browser.clearTimeout(this._recipTimer);
        this._recipTimer = browser.setTimeout(() => this._loadRecipientInfo(), delay);
    }

    async _loadRecipientInfo() {
        const f = this.state.annForm;
        if (this.state.viewMode !== "compose") {
            return;
        }
        if ((f.audience_scope === "users" && !f.target_user_ids.length)
            || (f.audience_scope === "departments" && !f.target_department_ids.length)) {
            this._recipSeq += 1;
            this.state.recipientInfo = null;
            this.state.recipientInfoError = "";
            this.state.recipientInfoLoading = false;
            return;
        }
        const seq = ++this._recipSeq;
        this.state.recipientInfoLoading = true;
        try {
            const res = await this.orm.call("tp.announcement", "tp_preview_recipients", [this._scopePayload()]);
            if (seq === this._recipSeq) {
                this.state.recipientInfo = res;
                this.state.recipientInfoError = "";
            }
        } catch (err) {
            if (seq === this._recipSeq) {
                this.state.recipientInfo = null;
                this.state.recipientInfoError = saveError(err, { verb: "tính danh sách người nhận", write: false }).message;
            }
        } finally {
            if (seq === this._recipSeq) {
                this.state.recipientInfoLoading = false;
            }
        }
    }

    toggleRecipientList() {
        this.state.recipientListOpen = !this.state.recipientListOpen;
    }

    _validateAnnForm(forPublish = false) {
        const f = this.state.annForm;
        const errors = [];
        if (!(f.name || "").trim()) {
            errors.push({ id: "tp_ann_title", label: "Tiêu đề thông báo", location: "Nội dung", message: "Vui lòng nhập tiêu đề thông báo." });
        } else if (f.name.trim().length > 250) {
            errors.push({ id: "tp_ann_title", label: "Tiêu đề thông báo", location: "Nội dung", message: "Tiêu đề tối đa 250 ký tự." });
        }
        if (!(f.body || "").trim()) {
            errors.push({ id: "tp_ann_rich_editor", label: "Nội dung thông báo", location: "Nội dung", message: "Vui lòng nhập nội dung thông báo." });
        }
        if (forPublish) {
            if (f.audience_scope === "users" && !f.target_user_ids.length) {
                errors.push({ id: "tp_ann_user_search", label: "Người nhận", location: "Người nhận", message: "Chọn ít nhất 1 người nhận khi gửi theo Cá nhân." });
            }
            if (f.audience_scope === "departments" && !f.target_department_ids.length) {
                errors.push({ id: "tp_ann_dept_search", label: "Phòng ban nhận", location: "Người nhận", message: "Chọn ít nhất 1 phòng ban khi gửi theo Phòng ban." });
            }
            if (f.require_ack && f.ack_deadline_iso) {
                const dt = new Date(f.ack_deadline_iso);
                if (Number.isNaN(dt.getTime()) || dt.getTime() <= Date.now()) {
                    errors.push({ id: "tp_ann_ack_deadline", label: "Hạn xác nhận", location: "Xác nhận đã đọc", message: "Hạn xác nhận phải là thời điểm trong tương lai." });
                }
            }
        }
        return errors;
    }

    fieldError(id) {
        const hit = (this.state.formErrors || []).find((e) => e.id === id);
        return hit ? hit.message : "";
    }

    _payload() {
        const f = this.state.annForm;
        return {
            id: f.id || 0,
            draft_token: f.id ? undefined : this.state.draftToken,
            name: (f.name || "").trim(),
            category: f.category,
            priority: f.priority,
            ...this._scopePayload(),
            body: f.body,
            body_html: f.body_html,
            require_ack: Boolean(f.require_ack),
            ack_deadline: f.require_ack && f.ack_deadline_iso ? f.ack_deadline_iso : false,
        };
    }

    /** Save the draft (idempotent by draft_token); starts uploads of files waiting in the browser. */
    async saveDraft({ auto = false, silent = false } = {}) {
        // `auto` = background save for queued files (never while publishing);
        // `silent` = step of the publish flow (no toast, errors still shown).
        if (this.state.saving || (auto && this.state.publishing)) {
            return false;
        }
        browser.clearTimeout(this._autoSaveTimer);
        const errors = this._validateAnnForm(false);
        if (errors.length) {
            if (!auto) {
                this.state.formErrors = errors;
                this.state.formServerError = null;
                this.state.formAttempt += 1;
            }
            return false;
        }
        if (!auto) {
            this.state.formErrors = [];
            this.state.formServerError = null;
        }
        this.state.saving = true;
        const signature = this._formSignature();
        try {
            const res = await this.orm.call("tp.announcement", "tp_save_announcement", [this._payload(), false]);
            this.state.annForm.id = res.id;
            this.state.savedSignature = signature;
            this.state.lastSavedAt = res.saved_at || "";
            this._rememberComposeDraft(res.id);
            this.composeQueue.setTarget(res.id);
            if (!auto && !silent) {
                const c = this.composeQueue.counts();
                const pending = c.queued + c.uploading;
                this.notification.add(
                    pending ? `Đã lưu nội dung bản nháp. Còn ${pending} tệp đang tải lên.` : "Đã lưu bản nháp.",
                    { type: pending ? "info" : "success" }
                );
            }
            this._loadNav();
            return true;
        } catch (err) {
            this.state.formServerError = saveError(err, { verb: "lưu bản nháp" });
            this.state.formAttempt += 1;
            return false;
        } finally {
            this.state.saving = false;
        }
    }

    async openPreview() {
        this.state.previewOpen = true;
        this.state.previewLoading = true;
        this.state.previewData = null;
        const f = this.state.annForm;
        try {
            this.state.previewData = await this.orm.call("tp.announcement", "tp_announcement_render_preview", [{
                ...this._scopePayload(),
                body: f.body,
                body_html: f.body_html,
            }]);
        } catch (err) {
            this.state.previewData = { error: saveError(err, { verb: "tạo bản xem trước", write: false }).message };
        } finally {
            this.state.previewLoading = false;
        }
    }

    closePreview() {
        this.state.previewOpen = false;
    }

    previewPendingFiles() {
        return this.composeQueue.state.items.filter((i) => i.status !== "done" && i.status !== "canceled");
    }

    categoryLabel(key) {
        return this.labelOf(this.state.composeCtx?.categories || this.state.filterOptions.categories, key);
    }

    /** Validate → save draft → upload all → server check → confirmation dialog. */
    async publishAnnouncement() {
        if (this.state.publishing || this.state.saving) {
            return;
        }
        const errors = this._validateAnnForm(true);
        const c = this.composeQueue.counts();
        if (c.failed) {
            errors.push({ id: "tp_ann_files", label: "Tài liệu đính kèm", location: "Tài liệu đính kèm", message: `Còn ${c.failed} tệp tải thất bại. Bấm Thử lại hoặc Bỏ tệp trước khi phát.` });
        }
        this.state.formErrors = errors;
        this.state.formServerError = null;
        this.state.formAttempt += 1;
        if (errors.length) {
            return;
        }
        this.state.publishing = true;
        try {
            this.state.publishStep = "Đang lưu bản nháp…";
            if (!this.state.annForm.id || this.isComposeDirty()) {
                if (!(await this.saveDraft({ silent: true }))) {
                    if (!this.state.formServerError) {
                        this.state.formServerError = { title: "Chưa lưu được bản nháp", message: "Kiểm tra lại thông tin rồi thử phát lại." };
                        this.state.formAttempt += 1;
                    }
                    return;
                }
            }
            this.composeQueue.setTarget(this.state.annForm.id);
            this.state.publishStep = "Đang tải tệp đính kèm…";
            await this.composeQueue.whenIdle();
            const after = this.composeQueue.counts();
            if (after.failed || after.queued || after.uploading) {
                this.state.formErrors = [{ id: "tp_ann_files", label: "Tài liệu đính kèm", location: "Tài liệu đính kèm", message: `Chưa phát: ${after.failed || after.queued + after.uploading} tệp chưa tải lên được. Thử lại hoặc bỏ tệp đó.` }];
                this.state.formAttempt += 1;
                return;
            }
            this.state.publishStep = "Máy chủ đang kiểm tra tệp và người nhận…";
            const ids = this.composeQueue.doneIds();
            const check = await this.orm.call("tp.announcement", "tp_announcement_publish_check", [this.state.annForm.id, ids]);
            this.state.publishConfirm = { ...check, expectedIds: ids, drift: false, error: null };
        } catch (err) {
            this.state.formServerError = saveError(err, { verb: "kiểm tra trước khi phát" });
            this.state.formAttempt += 1;
        } finally {
            this.state.publishing = false;
            this.state.publishStep = "";
        }
    }

    closePublishConfirm() {
        if (!this.state.publishing) {
            this.state.publishConfirm = null;
        }
    }

    async confirmPublish() {
        const pc = this.state.publishConfirm;
        if (!pc || this.state.publishing) {
            return;
        }
        this.state.publishing = true;
        this.state.publishStep = "Đang phát thông báo…";
        pc.error = null;
        try {
            const res = await this.orm.call("tp.announcement", "tp_save_announcement", [{
                ...this._payload(),
                publish_token: this.state.publishToken,
                expected_signature: pc.preview.signature,
                confirm_drift: Boolean(pc.drift),
                expected_attachment_ids: pc.expectedIds,
            }, true]);
            if (res.drift_detected) {
                pc.preview = res.preview;
                pc.drift = true;
                return;
            }
            const count = res.recipient_count ?? pc.preview.recipient_count;
            const files = res.attachment_count ?? pc.attachment_count;
            this.state.publishConfirm = null;
            this.composeQueue.reset();
            this.state.savedSignature = this._formSignature();
            this._rememberComposeDraft(0);
            // No nested template literal: the asset minifier mangles them.
            const filePart = files ? " kèm " + files + " tệp" : "";
            this.notification.add(`Đã phát thông báo tới ${count} người${filePart}.`, {
                type: "success",
            });
            if (this.sectionAllowed("sent") || this.state.authority.can_publish) {
                this._applyMemo("sent");
                this.state.tab = "all";
                this.state.page = 1;
                this._saveMemo(0);
            }
            await this.openDetail(res.id);
        } catch (err) {
            pc.error = saveError(err, { verb: "phát thông báo" });
        } finally {
            this.state.publishing = false;
            this.state.publishStep = "";
        }
    }

    // ------------------------------------------------------------------
    // Detail, seen vs ack
    // ------------------------------------------------------------------
    async openDetail(annId, opts = {}) {
        if (this.state.viewMode === "list") {
            this._saveMemo(this._currentScroll());
        }
        const keepY = opts.keepScroll ? this._currentScroll() : 0;
        this.state.loading = !opts.silent;
        this.state.loadError = null;
        this.state.detailStaleBanner = false;
        this.state.revokeBoxOpen = false;
        this._closeRevise();
        this.state.trackingFilters = emptyTrackingFilters();
        this.state.trackingPage = 1;
        if (!opts.keepTab) {
            this.state.detailTab = "content";
        }
        try {
            const detail = await this.orm.call("tp.announcement", "tp_announcement_detail_data", [Number(annId)]);
            this.state.detail = detail;
            this.state.viewMode = "detail";
            this.state.forbidden = false;
            this._setRoute(detail.id);
            if (detail.can_view_tracking && detail.state !== "draft") {
                await this._loadTracking({ silent: true });
            } else {
                this.state.tracking = null;
            }
            this._scrollTo(keepY);
            // "Đã xem" is recorded only after the content was fetched and rendered for a recipient.
            if (!opts.skipMarkSeen && detail.is_recipient && detail.state === "published" && detail.is_unread) {
                browser.setTimeout(() => this._markSeenAfterRender(detail.id, detail.version), 60);
            }
        } catch (err) {
            this.state.loadError = saveError(err, { verb: "mở chi tiết thông báo", write: false });
            if (this.state.viewMode !== "detail") {
                this.state.viewMode = "list";
                if (!this.state.items.length && this.isListSection()) {
                    this._loadList({ silent: true });
                }
            }
        } finally {
            this.state.loading = false;
        }
    }

    async _markSeenAfterRender(annId, expectedVersion) {
        if (this.state.viewMode !== "detail" || this.state.detail?.id !== annId) {
            return;
        }
        const key = `${annId}:${expectedVersion}`;
        if (this._seenPendingId === key) {
            return;
        }
        this._seenPendingId = key;
        try {
            const res = await this.orm.call("tp.announcement", "tp_mark_announcement_seen", [annId]);
            if (res.ok && res.recipient && this.state.detail?.id === annId) {
                this.state.detail.is_unread = false;
                this.state.detail.is_seen = true;
                this.state.detail.seen_at = res.last_seen_at || res.first_seen_at;
                await this._loadNav();
            }
        } catch {
            // never fake the seen state on failure
        } finally {
            this._seenPendingId = null;
        }
    }

    setDetailTab(tab) {
        this.state.detailTab = tab;
        if (tab === "recipients" && !this.state.tracking) {
            this._loadTracking();
        }
    }

    async reloadDetailNow() {
        if (this.state.detail?.id) {
            await this.openDetail(this.state.detail.id, { skipRoute: true, keepTab: true });
        }
    }

    async backToList() {
        if (!(await this._confirmLeaveCurrent())) {
            return;
        }
        this.state.viewMode = "list";
        this.state.detail = null;
        this.state.revokeBoxOpen = false;
        this.state.loadError = null;
        this.state.forbidden = !this.sectionAllowed(this.state.section);
        this._setRoute(false);
        await this._refreshCurrent();
        this._scrollTo(this._memoFor(this.state.section).scrollY || 0);
    }

    async acknowledgeDetail() {
        const d = this.state.detail;
        if (!d || this.state.busy) {
            return;
        }
        this.state.busy = true;
        try {
            const res = await this.orm.call("tp.announcement", "tp_acknowledge_announcement", [d.id, uuid()]);
            if (res.ok) {
                d.is_acked = true;
                d.need_ack = false;
                d.is_unread = false;
                d.is_seen = true;
                d.acked_at = res.acked_at;
                this.notification.add("Đã xác nhận đọc thông báo.", { type: "success" });
                await this._loadNav();
            }
        } catch (err) {
            this.notification.add(saveError(err, { verb: "xác nhận đã đọc" }).message, { type: "warning" });
        } finally {
            this.state.busy = false;
        }
    }

    publishFromDetail() {
        // Same safe flow as the composer (file + recipient check and confirmation).
        return this.openCompose(this.state.detail?.id);
    }

    async deleteDraftItem(item) {
        if (!item || item.state !== "draft" || this.state.busy) {
            return false;
        }
        const files = item.attachment_count ?? (item.attachments || []).length;
        const ok = await this._confirmLeave(`Xóa bản nháp "${item.name}" và ${files} tệp đính kèm? Thao tác này không thể hoàn tác.`, {
            title: "Xóa bản nháp?",
            confirmLabel: "Xóa bản nháp",
            cancelLabel: "Giữ lại",
        });
        if (!ok) {
            return false;
        }
        this.state.busy = true;
        try {
            await this.orm.call("tp.announcement", "tp_delete_draft", [item.id]);
            this.notification.add("Đã xóa bản nháp thông báo.", { type: "success" });
            return true;
        } catch (err) {
            this.notification.add(saveError(err, { verb: "xóa bản nháp" }).message, { type: "warning" });
            return false;
        } finally {
            this.state.busy = false;
        }
    }

    async deleteDraft() {
        if (await this.deleteDraftItem(this.state.detail)) {
            await this.backToList();
        }
    }

    async deleteDraftRow(item) {
        if (await this.deleteDraftItem(item)) {
            await this._refreshCurrent({ silent: true });
        }
    }

    // ------------------------------------------------------------------
    // Takeover (system admin only; draft of a publisher who lost rights)
    // ------------------------------------------------------------------
    openTakeover(item) {
        this.state.takeoverModal = {
            id: item.id,
            name: item.name,
            issuer_name: item.issuer_name,
            reason: "",
            errors: [],
            serverError: null,
            attempt: 0,
        };
    }

    closeTakeover() {
        if (!this.state.busy) {
            this.state.takeoverModal = null;
        }
    }

    async submitTakeover() {
        const tm = this.state.takeoverModal;
        if (!tm || this.state.busy) {
            return;
        }
        tm.errors = (tm.reason || "").trim()
            ? []
            : [{ id: "tp_ann_takeover_reason", label: "Lý do tiếp quản", location: "Tiếp quản bản nháp", message: "Bắt buộc nhập lý do tiếp quản." }];
        tm.serverError = null;
        tm.attempt += 1;
        if (tm.errors.length) {
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call("tp.announcement", "tp_takeover_announcement", [tm.id, tm.reason.trim()]);
            this.state.takeoverModal = null;
            this.notification.add("Đã tiếp quản bản nháp. Bạn là người phát mới; thao tác đã ghi Nhật ký quản trị.", { type: "success" });
            this.state.busy = false;
            await this._loadNav();
            await this.openCompose(tm.id, { force: true });
        } catch (err) {
            tm.serverError = saveError(err, { verb: "tiếp quản bản nháp" });
            tm.attempt += 1;
        } finally {
            this.state.busy = false;
        }
    }

    // ------------------------------------------------------------------
    // Revise (new version: keep/remove old files, staged new files)
    // ------------------------------------------------------------------
    _reviseUnsaved() {
        return Boolean(this.state.reviseBoxOpen && (this.reviseQueue.state.items.length || this.state.reviseForm.reason.trim()));
    }

    _reviseLeaveMessage() {
        return "Phiên bản mới chưa được phát hành. Nếu rời trang, nội dung đang sửa và tệp mới tải lên cho phiên bản này sẽ bị bỏ.";
    }

    _closeRevise() {
        if (this.state.reviseBoxOpen) {
            this._discardReviseStaged();
        }
        this.state.reviseBoxOpen = false;
    }

    _discardReviseStaged() {
        const q = this.reviseQueue;
        const keys = q.state.items.map((i) => i.key);
        q.abortAll();
        for (const key of keys) {
            q.remove(key).catch(() => {}); // staged rows are also garbage-collected server side
        }
    }

    async toggleReviseBox() {
        const d = this.state.detail;
        if (!d) {
            return;
        }
        if (this.state.reviseBoxOpen) {
            if (this._reviseUnsaved() && !(await this._confirmLeave(this._reviseLeaveMessage(), { title: "Hủy cập nhật phiên bản?", confirmLabel: "Hủy cập nhật", cancelLabel: "Tiếp tục sửa" }))) {
                return;
            }
            this._closeRevise();
            return;
        }
        this.state.revokeBoxOpen = false;
        this.state.detailTab = "content";
        this.state.reviseErrors = [];
        this.state.reviseServerError = null;
        this.state.reviseAttempt = 0;
        this.state.reviseForm = {
            ...emptyReviseForm(),
            name: d.name || "",
            category: d.category || "general",
            priority: d.priority || "normal",
            body: d.body || "",
            body_html: d.body_html || "",
            require_ack: Boolean(d.require_ack),
            ack_deadline_iso: d.ack_deadline_iso || "",
        };
        this.reviseQueue.reset({ limits: d.limits, targetId: d.id });
        this.state.reviseKey += 1;
        this.state.reviseBoxOpen = true;
        this._scrollTo(0);
    }

    setReviseField(key, value) {
        this.state.reviseForm[key] = value;
    }

    isReviseKept(attId) {
        return !this.state.reviseForm.attachment_remove_ids.includes(attId);
    }

    setReviseKeep(attId, keep) {
        const rem = this.state.reviseForm.attachment_remove_ids;
        const idx = rem.indexOf(attId);
        if (keep && idx >= 0) {
            rem.splice(idx, 1);
        } else if (!keep && idx < 0) {
            rem.push(attId);
        }
    }

    reviseFileSummary() {
        const d = this.state.detail;
        const kept = (d?.attachments || []).filter((a) => this.isReviseKept(a.id));
        const added = this.reviseQueue.doneAttachments();
        const limits = this.reviseQueue.limits;
        const count = kept.length + added.length;
        const bytes = kept.reduce((s, a) => s + (a.file_size || 0), 0) + added.reduce((s, a) => s + (a.file_size || 0), 0);
        let error = "";
        if (count > limits.max_files) {
            error = `Phiên bản mới có ${count} tệp, vượt giới hạn ${limits.max_files} tệp.`;
        } else if (bytes > limits.max_total_bytes) {
            error = `Tổng dung lượng ${formatBytes(bytes)} vượt giới hạn ${formatBytes(limits.max_total_bytes)}.`;
        }
        return { kept: kept.length, added: added.length, removed: (d?.attachments || []).length - kept.length, count, bytes, error };
    }

    async submitRevision() {
        const d = this.state.detail;
        const rf = this.state.reviseForm;
        if (!d || this.state.busy) {
            return;
        }
        const errors = [];
        if (!(rf.name || "").trim()) {
            errors.push({ id: "tp_ann_revise_name", label: "Tiêu đề", location: "Phiên bản mới", message: "Tiêu đề không được để trống." });
        }
        if (!(rf.body || "").trim()) {
            errors.push({ id: "tp_ann_revise_body", label: "Nội dung", location: "Phiên bản mới", message: "Nội dung không được để trống." });
        }
        if (!(rf.reason || "").trim()) {
            errors.push({ id: "tp_ann_revise_reason", label: "Lý do cập nhật", location: "Phiên bản mới", message: d.is_intervention ? "Bắt buộc nhập lý do can thiệp của Admin hệ thống." : "Vui lòng nhập lý do cập nhật phiên bản." });
        }
        const q = this.reviseQueue.counts();
        if (q.failed) {
            errors.push({ id: "tp_ann_revise_files", label: "Tệp mới", location: "Phiên bản mới", message: `Còn ${q.failed} tệp tải thất bại. Thử lại hoặc bỏ tệp trước khi phát hành.` });
        }
        const summary = this.reviseFileSummary();
        if (summary.error) {
            errors.push({ id: "tp_ann_revise_files", label: "Tệp đính kèm", location: "Phiên bản mới", message: summary.error });
        }
        this.state.reviseErrors = errors;
        this.state.reviseServerError = null;
        this.state.reviseAttempt += 1;
        if (errors.length) {
            return;
        }
        this.state.busy = true;
        try {
            await this.reviseQueue.whenIdle();
            const after = this.reviseQueue.counts();
            if (after.failed || after.queued || after.uploading) {
                this.state.reviseErrors = [{ id: "tp_ann_revise_files", label: "Tệp mới", location: "Phiên bản mới", message: "Có tệp chưa tải lên được. Thử lại hoặc bỏ tệp đó." }];
                this.state.reviseAttempt += 1;
                return;
            }
            await this.orm.call("tp.announcement", "action_revise_published", [[d.id]], {
                vals: {
                    name: rf.name.trim(),
                    category: rf.category,
                    priority: rf.priority,
                    body: rf.body,
                    body_html: rf.body_html,
                    require_ack: Boolean(rf.require_ack),
                    ack_deadline: rf.require_ack && rf.ack_deadline_iso ? rf.ack_deadline_iso : false,
                    attachment_add_ids: this.reviseQueue.doneIds(),
                    attachment_remove_ids: [...rf.attachment_remove_ids],
                },
                major_reack: Boolean(rf.major_reack),
                reason: rf.reason.trim(),
            });
            this.reviseQueue.reset(); // staged files are now part of the new version
            this.state.reviseBoxOpen = false;
            this.notification.add(`Đã phát hành phiên bản v${d.version + 1}.`, { type: "success" });
            await this.openDetail(d.id, { skipRoute: true, skipMarkSeen: true });
        } catch (err) {
            this.state.reviseServerError = saveError(err, { verb: "cập nhật phiên bản" });
            this.state.reviseAttempt += 1;
        } finally {
            this.state.busy = false;
        }
    }

    toggleRevokeBox() {
        this.state.revokeBoxOpen = !this.state.revokeBoxOpen;
        if (this.state.revokeBoxOpen) {
            this._closeRevise();
            this.state.detailTab = "content";
        }
        this.state.revokeReason = "";
        this.state.revokeErrors = [];
        this.state.revokeServerError = null;
    }

    async submitRevoke() {
        const d = this.state.detail;
        if (!d || this.state.busy) {
            return;
        }
        const errors = [];
        if (!(this.state.revokeReason || "").trim()) {
            errors.push({ id: "tp_ann_revoke_reason", label: "Lý do thu hồi", location: "Thu hồi thông báo", message: "Bắt buộc nhập lý do khi thu hồi thông báo đã phát hành." });
        }
        this.state.revokeErrors = errors;
        this.state.revokeServerError = null;
        this.state.revokeAttempt += 1;
        if (errors.length) {
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call("tp.announcement", "action_revoke", [[d.id]], { reason: this.state.revokeReason });
            this.notification.add("Đã thu hồi thông báo. Người nhận chỉ còn thấy thông tin thu hồi.", { type: "success" });
            this.state.revokeBoxOpen = false;
            await this.openDetail(d.id, { skipRoute: true });
        } catch (err) {
            this.state.revokeServerError = saveError(err, { verb: "thu hồi thông báo" });
        } finally {
            this.state.busy = false;
        }
    }

    // ------------------------------------------------------------------
    // Recipient tracking (issuer/admin only — enforced by the server)
    // ------------------------------------------------------------------
    async _loadTracking(opts = {}) {
        const d = this.state.detail;
        if (!d || !d.can_view_tracking || d.state === "draft") {
            return;
        }
        if (!opts.silent) {
            this.state.trackingLoading = true;
        }
        try {
            this.state.tracking = await this.orm.call("tp.announcement", "tp_get_recipient_tracking", [
                d.id,
                { ...this.state.trackingFilters, page: this.state.trackingPage, page_size: this.state.trackingPageSize },
            ]);
        } catch {
            this.state.tracking = null;
        } finally {
            this.state.trackingLoading = false;
        }
    }

    onTrackingFilterField(key, value) {
        this.state.trackingFilters[key] = value;
        this.state.trackingPage = 1;
        browser.clearTimeout(this._trackingTimer);
        this._trackingTimer = browser.setTimeout(() => this._loadTracking(), key === "search" ? 300 : 0);
    }

    trackingQuick() {
        const tf = this.state.trackingFilters;
        if (tf.seen_status !== "all") {
            return tf.seen_status;
        }
        if (tf.ack_status !== "all") {
            return tf.ack_status;
        }
        return "all";
    }

    setTrackingQuick(kind) {
        const tf = this.state.trackingFilters;
        const next = this.trackingQuick() === kind ? "all" : kind;
        tf.seen_status = next === "seen" || next === "unseen" ? next : "all";
        tf.ack_status = next === "acked" || next === "unacked" ? next : "all";
        this.state.trackingPage = 1;
        this._loadTracking();
    }

    changeTrackingPage(delta) {
        if (!this.state.tracking) {
            return;
        }
        const maxP = this.totalPages(this.state.tracking.total, this.state.trackingPageSize);
        const next = Math.min(maxP, Math.max(1, this.state.trackingPage + delta));
        if (next !== this.state.trackingPage) {
            this.state.trackingPage = next;
            this._loadTracking();
        }
    }

    // ------------------------------------------------------------------
    // Administration log (system admin only — enforced by the server)
    // ------------------------------------------------------------------
    async _loadLog(opts = {}) {
        if (!opts.silent) {
            this.state.loading = true;
        }
        this.state.loadError = null;
        const lf = this.state.logFilters;
        try {
            const res = await this.orm.call("tp.announcement", "tp_announcement_admin_log", [{
                search: lf.search,
                actor_id: Number(lf.actor_id || 0),
                action: lf.action,
                date_from: lf.date_from,
                date_to: lf.date_to,
                page: this.state.logPage,
                page_size: this.state.logPageSize,
            }]);
            this.state.logItems = res.items || [];
            this.state.logTotal = res.total || 0;
            this.state.logPage = res.page || 1;
            this.state.logOptions = res.filter_options || this.state.logOptions;
        } catch (err) {
            if (this._isAccessError(err)) {
                this.state.forbidden = true;
            } else {
                this.state.loadError = saveError(err, { verb: "tải Nhật ký quản trị", write: false });
            }
        } finally {
            this.state.loading = false;
        }
    }

    onLogFilterField(key, value) {
        this.state.logFilters[key] = value;
        this.state.logPage = 1;
        this._saveMemo(0);
        browser.clearTimeout(this._logTimer);
        this._logTimer = browser.setTimeout(() => this._loadLog({ silent: key === "search" }), key === "search" ? 300 : 0);
    }

    logFiltersActive() {
        const lf = this.state.logFilters;
        return Boolean((lf.search || "").trim() || lf.actor_id !== "0" || lf.action !== "all" || lf.date_from || lf.date_to);
    }

    resetLogFilters() {
        this.state.logFilters = emptyLogFilters();
        this.state.logPage = 1;
        this._saveMemo(0);
        this._loadLog();
    }

    changeLogPage(delta) {
        const maxP = this.totalPages(this.state.logTotal, this.state.logPageSize);
        const next = Math.min(maxP, Math.max(1, this.state.logPage + delta));
        if (next !== this.state.logPage) {
            this.state.logPage = next;
            this._saveMemo(0);
            this._loadLog();
            this._scrollTo(0);
        }
    }

    openLogObject(h) {
        if (h.announcement_id) {
            this.openDetail(h.announcement_id);
        }
    }

    // ------------------------------------------------------------------
    // Publish grants (system admin only — enforced by the server)
    // ------------------------------------------------------------------
    async _loadGrants(opts = {}) {
        if (!opts.silent) {
            this.state.loading = true;
        }
        this.state.loadError = null;
        try {
            const res = await this.orm.call("tp.announcement.grant", "tp_announcement_grant_list_data", [{
                ...this.state.grantFilters,
                department_id: Number(this.state.grantFilters.department_id || 0),
                page: this.state.grantPage,
                page_size: this.state.grantPageSize,
            }]);
            this.state.grantItems = res.items || [];
            this.state.grantTotal = res.total || 0;
            this.state.grantPage = res.page || 1;
            this.state.grantCounts = res.counts || this.state.grantCounts;
            this.state.grantCompany = res.company || null;
            this.state.grantUserOptions = res.user_options || [];
            this.state.grantDeptOptions = res.department_options || [];
        } catch (err) {
            if (this._isAccessError(err)) {
                this.state.forbidden = true;
            } else {
                this.state.loadError = saveError(err, { verb: "tải danh sách quyền phát thông báo", write: false });
            }
        } finally {
            this.state.loading = false;
        }
    }

    onGrantFilterField(key, value) {
        this.state.grantFilters[key] = value;
        this.state.grantPage = 1;
        this._saveMemo(0);
        browser.clearTimeout(this._grantTimer);
        this._grantTimer = browser.setTimeout(() => this._loadGrants({ silent: key === "search" }), key === "search" ? 300 : 0);
    }

    resetGrantFilters() {
        this.state.grantFilters = emptyGrantFilters();
        this.state.grantPage = 1;
        this._saveMemo(0);
        this._loadGrants();
    }

    grantFiltersActive() {
        const g = this.state.grantFilters;
        return Boolean((g.search || "").trim() || g.status !== "all" || g.scope !== "all" || g.department_id !== "0");
    }

    changeGrantPage(delta) {
        const maxP = this.totalPages(this.state.grantTotal, this.state.grantPageSize);
        const next = Math.min(maxP, Math.max(1, this.state.grantPage + delta));
        if (next !== this.state.grantPage) {
            this.state.grantPage = next;
            this._saveMemo(0);
            this._loadGrants();
        }
    }

    grantScopeChips(g) {
        const chips = [];
        if (g.allow_users) {
            chips.push("Cá nhân");
        }
        if (g.allow_departments) {
            chips.push("Phòng ban");
        }
        if (g.allow_company) {
            chips.push("Toàn công ty");
        }
        return chips;
    }

    filteredGrantUsers() {
        const q = (this.state.grantUserQuery || "").trim().toLowerCase();
        const all = this.state.grantUserOptions || [];
        const hits = q
            ? all.filter((u) => `${u.name} ${u.employee_code || ""} ${u.department_name || ""} ${u.login || ""}`.toLowerCase().includes(q))
            : all;
        return hits.slice(0, 50);
    }

    pickGrantUser(user) {
        this.state.grantForm.user_id = String(user.id);
        this.state.grantUserQuery = "";
    }

    grantSelectedUser() {
        const id = Number(this.state.grantForm.user_id || 0);
        return (this.state.grantUserOptions || []).find((u) => u.id === id) || null;
    }

    filteredGrantDepts() {
        const q = (this.state.grantDeptQuery || "").trim().toLowerCase();
        const all = this.state.grantDeptOptions || [];
        return q ? all.filter((d) => (d.name || "").toLowerCase().includes(q)) : all;
    }

    openGrantModal(grant = null) {
        this.state.grantErrors = [];
        this.state.grantServerError = null;
        this.state.grantAttempt = 0;
        this.state.grantUserQuery = "";
        this.state.grantDeptQuery = "";
        if (grant) {
            this.state.grantForm = {
                ...emptyGrantForm(),
                id: grant.id,
                user_id: String(grant.user_id),
                allow_users: Boolean(grant.allow_users),
                allow_departments: Boolean(grant.allow_departments),
                allow_company: Boolean(grant.allow_company),
                limit_by_department: Boolean(grant.limit_by_department),
                department_ids: [...(grant.department_ids || [])],
                date_start_iso: grant.date_start_iso || nowLocalIsoMinutes(),
                date_end_iso: grant.date_end_iso || "",
                original_reason: grant.grant_reason || "",
            };
        } else {
            this.state.grantForm = emptyGrantForm();
        }
        this.state.grantModalOpen = true;
    }

    closeGrantModal() {
        if (!this.state.busy) {
            this.state.grantModalOpen = false;
        }
    }

    setGrantField(key, value) {
        this.state.grantForm[key] = value;
    }

    toggleGrantDept(deptId) {
        const ids = this.state.grantForm.department_ids;
        const idx = ids.indexOf(deptId);
        if (idx >= 0) {
            ids.splice(idx, 1);
        } else {
            ids.push(deptId);
        }
    }

    async submitGrantModal() {
        if (this.state.busy) {
            return;
        }
        const gf = this.state.grantForm;
        const errors = [];
        if (!Number(gf.user_id)) {
            errors.push({ id: "tp_grant_user_search", label: "Người được cấp", location: "Cấp quyền", message: "Vui lòng chọn tài khoản được cấp quyền." });
        }
        if (!(gf.allow_users || gf.allow_departments || gf.allow_company)) {
            errors.push({ id: "tp_grant_scope_box", label: "Phạm vi cho phép", location: "Cấp quyền", message: "Chọn ít nhất 1 phạm vi: Cá nhân, Phòng ban hoặc Toàn công ty." });
        }
        if (gf.limit_by_department && (gf.allow_users || gf.allow_departments) && !gf.department_ids.length) {
            errors.push({ id: "tp_grant_dept_box", label: "Phòng ban được phép gửi", location: "Cấp quyền", message: "Chọn ít nhất 1 phòng ban khi giới hạn theo phòng ban." });
        }
        if (gf.date_end_iso && gf.date_start_iso && gf.date_end_iso <= gf.date_start_iso) {
            errors.push({ id: "tp_grant_end", label: "Hết hạn lúc", location: "Cấp quyền", message: "Thời điểm hết hạn phải sau thời điểm bắt đầu." });
        }
        if (gf.id && !(gf.change_reason || "").trim()) {
            errors.push({ id: "tp_grant_change_reason", label: "Lý do thay đổi", location: "Sửa quyền", message: "Vui lòng nhập lý do thay đổi quyền phát." });
        }
        if (!gf.id && !(gf.grant_reason || "").trim()) {
            errors.push({ id: "tp_grant_reason", label: "Lý do cấp quyền", location: "Cấp quyền", message: "Vui lòng nhập lý do cấp quyền." });
        }
        this.state.grantErrors = errors;
        this.state.grantServerError = null;
        this.state.grantAttempt += 1;
        if (errors.length) {
            return;
        }
        this.state.busy = true;
        try {
            const payload = {
                id: gf.id || 0,
                user_id: Number(gf.user_id),
                allow_users: Boolean(gf.allow_users),
                allow_departments: Boolean(gf.allow_departments),
                allow_company: Boolean(gf.allow_company),
                limit_by_department: Boolean(gf.limit_by_department),
                department_ids: [...gf.department_ids],
                date_start: gf.date_start_iso || false,
                date_end: gf.date_end_iso || false,
            };
            if (gf.id) {
                payload.change_reason = gf.change_reason.trim();
            } else {
                payload.grant_reason = gf.grant_reason.trim();
            }
            const res = await this.orm.call("tp.announcement.grant", "tp_save_announcement_grant", [payload]);
            let msg = "Đã cấp quyền phát thông báo.";
            if (gf.id) {
                msg = res?.unchanged ? "Không có thay đổi nào để lưu." : "Đã cập nhật quyền phát thông báo.";
            }
            this.notification.add(msg, { type: res?.unchanged ? "info" : "success" });
            this.state.grantModalOpen = false;
            await this._loadGrants();
        } catch (err) {
            this.state.grantServerError = saveError(err, { verb: "lưu quyền phát thông báo" });
        } finally {
            this.state.busy = false;
        }
    }

    openExtendModal(grant) {
        this.state.extendModal = {
            grant,
            date_end_iso: grant.date_end_iso || "",
            unlimited: false,
            reason: "",
            errors: [],
            serverError: null,
            attempt: 0,
        };
    }

    closeExtendModal() {
        if (!this.state.busy) {
            this.state.extendModal = null;
        }
    }

    async submitExtend() {
        const em = this.state.extendModal;
        if (!em || this.state.busy) {
            return;
        }
        const errors = [];
        if (!em.unlimited && !em.date_end_iso) {
            errors.push({ id: "tp_grant_extend_end", label: "Hết hạn mới", location: "Gia hạn", message: "Chọn thời điểm hết hạn mới hoặc chọn Không thời hạn." });
        } else if (!em.unlimited && em.grant.date_end_iso && em.date_end_iso <= em.grant.date_end_iso) {
            errors.push({ id: "tp_grant_extend_end", label: "Hết hạn mới", location: "Gia hạn", message: "Hạn mới phải sau hạn hiện tại." });
        }
        if (!(em.reason || "").trim()) {
            errors.push({ id: "tp_grant_extend_reason", label: "Lý do gia hạn", location: "Gia hạn", message: "Vui lòng nhập lý do gia hạn." });
        }
        em.errors = errors;
        em.serverError = null;
        em.attempt += 1;
        if (errors.length) {
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call("tp.announcement.grant", "tp_extend_announcement_grant", [
                em.grant.id,
                em.unlimited ? false : em.date_end_iso,
                em.reason.trim(),
            ]);
            this.notification.add("Đã gia hạn quyền phát thông báo.", { type: "success" });
            this.state.extendModal = null;
            await this._loadGrants();
        } catch (err) {
            em.serverError = saveError(err, { verb: "gia hạn quyền phát" });
            em.attempt += 1;
        } finally {
            this.state.busy = false;
        }
    }

    async openGrantHistory(grant) {
        this.state.grantHistory = { loading: true, grant, items: [], error: "" };
        try {
            const res = await this.orm.call("tp.announcement.grant", "tp_announcement_grant_history", [grant.id]);
            if (this.state.grantHistory) {
                this.state.grantHistory.grant = res.grant || grant;
                this.state.grantHistory.items = res.items || [];
            }
        } catch (err) {
            if (this.state.grantHistory) {
                this.state.grantHistory.error = saveError(err, { verb: "tải lịch sử cấp quyền", write: false }).message;
            }
        } finally {
            if (this.state.grantHistory) {
                this.state.grantHistory.loading = false;
            }
        }
    }

    closeGrantHistory() {
        this.state.grantHistory = null;
    }

    openRevokeGrantModal(grant) {
        this.state.revokeGrantTarget = grant;
        this.state.revokeGrantReason = "";
        this.state.revokeGrantErrors = [];
        this.state.revokeGrantServerError = null;
        this.state.revokeGrantAttempt = 0;
        this.state.revokeGrantModalOpen = true;
    }

    closeRevokeGrantModal() {
        if (!this.state.busy) {
            this.state.revokeGrantModalOpen = false;
        }
    }

    async submitRevokeGrant() {
        if (this.state.busy || !this.state.revokeGrantTarget) {
            return;
        }
        const errors = [];
        if (!(this.state.revokeGrantReason || "").trim()) {
            errors.push({ id: "tp_revoke_grant_reason", label: "Lý do thu hồi", location: "Thu hồi quyền", message: "Bắt buộc nhập lý do thu hồi quyền phát thông báo." });
        }
        this.state.revokeGrantErrors = errors;
        this.state.revokeGrantServerError = null;
        this.state.revokeGrantAttempt += 1;
        if (errors.length) {
            return;
        }
        this.state.busy = true;
        try {
            await this.orm.call("tp.announcement.grant", "tp_revoke_announcement_grant", [
                this.state.revokeGrantTarget.id,
                this.state.revokeGrantReason.trim(),
            ]);
            this.notification.add("Đã thu hồi quyền phát thông báo. Người này không thể phát mới từ bây giờ.", { type: "success" });
            this.state.revokeGrantModalOpen = false;
            await this._loadGrants();
        } catch (err) {
            this.state.revokeGrantServerError = saveError(err, { verb: "thu hồi quyền phát thông báo" });
        } finally {
            this.state.busy = false;
        }
    }

    /** Esc closes the top-most dialog of this workspace; Tab stays inside it. */
    onModalKeydown(ev, close) {
        if (ev.key === "Escape") {
            ev.stopPropagation();
            close();
            return;
        }
        if (ev.key !== "Tab") {
            return;
        }
        const modal = ev.currentTarget.querySelector(".tp-ann-modal");
        const nodes = [...(modal?.querySelectorAll(MODAL_FOCUSABLE) || [])].filter((n) => n.offsetParent !== null);
        if (!nodes.length) {
            return;
        }
        const first = nodes[0];
        const last = nodes[nodes.length - 1];
        if (ev.shiftKey && document.activeElement === first) {
            ev.preventDefault();
            last.focus();
        } else if (!ev.shiftKey && document.activeElement === last) {
            ev.preventDefault();
            first.focus();
        }
    }

    _syncModalFocus() {
        const modals = this.rootRef()?.querySelectorAll(".tp-ann-modal") || [];
        const top = modals.length ? modals[modals.length - 1] : null;
        if (top === this._modalEl) {
            return;
        }
        const prev = this._modalEl;
        this._modalEl = top;
        if (top) {
            if (!prev) {
                const active = document.activeElement;
                this._modalReturn = active && active !== document.body ? active : null;
            }
            const field = top.querySelector(
                "textarea:not([disabled]), input:not([disabled]):not([type=hidden]):not([type=checkbox]):not([type=radio]), select:not([disabled])"
            );
            (field || top.querySelector("button:not([disabled])"))?.focus();
        } else if (this._modalReturn) {
            const back = this._modalReturn;
            this._modalReturn = null;
            if (back.isConnected) {
                back.focus();
            }
        }
    }
}

registry.category("actions").add("tp_digital_office.announcements", TpAnnouncementCenter);
