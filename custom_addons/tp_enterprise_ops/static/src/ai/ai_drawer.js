/** @odoo-module */
import {
    Component,
    onMounted,
    onPatched,
    onWillPatch,
    onWillUnmount,
    onWillUpdateProps,
    proxy,
    signal,
    useEffect,
    useProps,
} from "@odoo/owl";
import { registry } from "@web/core/registry";
import { user } from "@web/core/user";
import { useService } from "@web/core/utils/hooks";
import { Dialog } from "@web/core/dialog/dialog";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { parseSafeMarkdownBlocks } from "./ai_markdown";
import { clampPosition, dockGap, exceedsDragThreshold, fabSize, tipSide } from "./ai_launcher_geometry";

export const TP_LOGO_MARK = "/tp_web_home/static/img/brand/tp_logo_mark.png";
export const TP_ASSISTANT_MASCOT_VER = "20261219a";
export const TP_ASSISTANT_MASCOT = {
    webp128: `/tp_enterprise_ops/static/img/tpd_assistant_mascot_128.webp?v=${TP_ASSISTANT_MASCOT_VER}`,
    webp256: `/tp_enterprise_ops/static/img/tpd_assistant_mascot_256.webp?v=${TP_ASSISTANT_MASCOT_VER}`,
    png128: `/tp_enterprise_ops/static/img/tpd_assistant_mascot_128.png?v=${TP_ASSISTANT_MASCOT_VER}`,
    png256: `/tp_enterprise_ops/static/img/tpd_assistant_mascot_256.png?v=${TP_ASSISTANT_MASCOT_VER}`,
};
const MASCOT_PX = { fab: 58, head: 38, hero: 64, msg: 24 };
const RETURN_MS = 220;
const POPUP_GAP_PX = 12;
const TOP_RESERVE_PX = 64;

export class TpAiMascot extends Component {
    static template = "tp_enterprise_ops.AiMascot";
    props = useProps();

    setup() {
        this.state = proxy({ failed: false });
    }

    get sizeKey() {
        return this.props.size || "fab";
    }

    get px() {
        return MASCOT_PX[this.sizeKey] || 58;
    }

    get preferHiRes() {
        return this.sizeKey === "hero" || this.sizeKey === "fab";
    }

    get webpSrcset() {
        return `${TP_ASSISTANT_MASCOT.webp128} 1x, ${TP_ASSISTANT_MASCOT.webp256} 2x`;
    }

    get pngSrc() {
        return this.preferHiRes ? TP_ASSISTANT_MASCOT.png256 : TP_ASSISTANT_MASCOT.png128;
    }

    get pngSrcset() {
        return `${TP_ASSISTANT_MASCOT.png128} 1x, ${TP_ASSISTANT_MASCOT.png256} 2x`;
    }

    onImgError() {
        this.state.failed = true;
    }
}

export class TpAiAdminConfigDialog extends Component {
    static template = "tp_enterprise_ops.AiAdminConfigDialog";
    static components = { Dialog, InlineErrors };
    props = useProps();

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.state = proxy({
            loading: true,
            saving: false,
            testing: false,
            loadingModels: false,
            attempt: 0,
            serverError: null,
            testResult: null,
            availableModels: [],
            form: {
                enabled: false,
                base_url: "",
                api_key: "",
                clear_api_key: false,
                model_primary: "",
                model_fallback: "",
                timeout_seconds: 18,
                max_turns_per_min: 20,
                retention_days: 30,
            },
            meta: null,
            modelTarget: "primary",
        });
        onMounted(() => this.load());
    }

    get sourceSummaryText() {
        const s = this.state.meta?.sources || {};
        const label = (v) =>
            v === "env" ? "ENV" : v === "secret_file" ? "Tệp bí mật" : v === "param" ? "CSDL" : "Mặc định";
        return `Key: ${label(s.api_key)} · URL: ${label(s.base_url)} · Model: ${label(s.model_primary)}`;
    }

    checkBadgeText(val, label) {
        if (val === true) {
            return `${label}: Đạt`;
        }
        if (val === false) {
            return `${label}: Lỗi`;
        }
        return `${label}: —`;
    }

    checkBadgeClass(val) {
        if (val === true) {
            return "tp-ai-diag-pill is-ok";
        }
        if (val === false) {
            return "tp-ai-diag-pill is-err";
        }
        return "tp-ai-diag-pill";
    }

    async load() {
        this.state.loading = true;
        this.state.serverError = null;
        try {
            const data = await this.orm.call("tp.ai.assistant", "tp_get_ai_admin_config", []);
            this.state.meta = data;
            this.state.form.enabled = !!data.enabled;
            this.state.form.base_url = data.base_url || "";
            this.state.form.model_primary = data.model_primary || "";
            this.state.form.model_fallback = data.model_fallback || "";
            this.state.form.timeout_seconds = data.timeout_seconds || 18;
            this.state.form.max_turns_per_min = data.max_turns_per_min || 20;
            this.state.form.retention_days = data.retention_days || 30;
            this.state.form.api_key = "";
            this.state.form.clear_api_key = false;
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "tải cấu hình kỹ thuật AI" });
        } finally {
            this.state.loading = false;
        }
    }

    get fieldErrors() {
        if (!this.state.attempt) {
            return [];
        }
        const errs = [];
        if (this.state.form.enabled && !this.state.form.base_url.trim()) {
            errs.push({ id: "tp_ai_cfg_url", label: "Base URL", message: "Nhập địa chỉ kết nối hợp lệ khi bật AI." });
        }
        if (this.state.form.enabled && !this.state.form.model_primary.trim()) {
            errs.push({ id: "tp_ai_cfg_primary", label: "Model ưu tiên", message: "Nhập mã model ưu tiên." });
        }
        return errs;
    }

    async saveConfig() {
        if (this.state.saving) {
            return;
        }
        this.state.attempt++;
        this.state.serverError = null;
        if (this.fieldErrors.length) {
            return;
        }
        this.state.saving = true;
        try {
            const payload = {
                enabled: !!this.state.form.enabled,
                base_url: this.state.form.base_url.trim(),
                model_primary: this.state.form.model_primary.trim(),
                model_fallback: this.state.form.model_fallback.trim(),
                timeout_seconds: Number(this.state.form.timeout_seconds) || 18,
                max_turns_per_min: Number(this.state.form.max_turns_per_min) || 20,
                retention_days: Number(this.state.form.retention_days) || 30,
                clear_api_key: !!this.state.form.clear_api_key,
            };
            if (this.state.form.api_key.trim()) {
                payload.api_key = this.state.form.api_key.trim();
            }
            const data = await this.orm.call("tp.ai.assistant", "tp_save_ai_admin_config", [payload]);
            this.state.meta = data;
            this.state.form.api_key = "";
            this.state.form.clear_api_key = false;
            this.notification.add("Đã lưu cấu hình kỹ thuật Trợ lý AI.", { type: "success" });
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "lưu cấu hình kỹ thuật AI" });
        } finally {
            this.state.saving = false;
        }
    }

    async fetchModels() {
        if (this.state.loadingModels) {
            return;
        }
        this.state.loadingModels = true;
        this.state.serverError = null;
        try {
            const res = await this.orm.call("tp.ai.assistant", "tp_list_gateway_models", []);
            if (res.ok) {
                this.state.availableModels = res.models || [];
            } else {
                this.state.testResult = res;
            }
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "tải danh sách model" });
        } finally {
            this.state.loadingModels = false;
        }
    }

    async testConnection() {
        if (this.state.testing) {
            return;
        }
        this.state.testing = true;
        this.state.serverError = null;
        try {
            this.state.testResult = await this.orm.call("tp.ai.assistant", "tp_test_ai_gateway", []);
            await this.load();
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "kiểm tra kết nối AI" });
        } finally {
            this.state.testing = false;
        }
    }

    pickModel(id) {
        if (this.state.modelTarget === "fallback") {
            this.state.form.model_fallback = id;
        } else {
            this.state.form.model_primary = id;
        }
    }

    pickPrimaryModel(id) {
        this.state.form.model_primary = id;
    }

    pickFallbackModel(id) {
        this.state.form.model_fallback = id;
    }

    async openKnowledgeAdmin() {
        this.state.serverError = null;
        try {
            const act = await this.orm.call("tp.ai.assistant", "tp_open_citation", ["tp_enterprise_ops.action_knowledge_docs"]);
            this.props.close();
            if (act) {
                await this.action.doAction(act);
            }
        } catch (err) {
            this.state.serverError = saveError(err, { verb: "mở kho nguồn kiến thức (Nội quy)" });
        }
    }
}

export class TpAiChatPanel extends Component {
    static template = "tp_enterprise_ops.AiChatPanel";
    static components = { InlineErrors, TpAiMascot };
    props = useProps();

    composerRef = signal.ref();
    threadRef = signal.ref();

    setup() {
        this.ai = useService("tp_ai_assistant");
        this.dialog = useService("dialog");
        this.lastScrolledCount = 0;
        this.lastTailId = null;
        this.preserveScrollAnchor = null;

        onMounted(() => {
            if (this.props.embedded && this.props.surface) {
                this.ai.setPageContext({ surface: this.props.surface, view: "embedded" });
                this.ai.loadBootstrap(false);
            }
            if (this.props.autoFocus !== false) {
                setTimeout(() => this.composerRef()?.focus(), 40);
            }
        });

        onWillUpdateProps((nextProps) => {
            if (nextProps.surface && nextProps.surface !== this.ai.state.surface) {
                this.ai.setPageContext({ surface: nextProps.surface });
            }
        });

        useEffect(
            () => {
                const msgs = this.ai.state.messages || [];
                const count = msgs.length;
                const tailId = count ? msgs[count - 1]?.id : null;
                const threadEl = this.threadRef();
                if (!threadEl) {
                    return;
                }
                if (this.preserveScrollAnchor) {
                    const { prevScrollHeight, prevScrollTop } = this.preserveScrollAnchor;
                    this.preserveScrollAnchor = null;
                    const delta = threadEl.scrollHeight - prevScrollHeight;
                    threadEl.scrollTop = Math.max(0, prevScrollTop + delta);
                    this.lastScrolledCount = count;
                    this.lastTailId = tailId;
                    return;
                }
                if (count !== this.lastScrolledCount || tailId !== this.lastTailId) {
                    this.lastScrolledCount = count;
                    this.lastTailId = tailId;
                    threadEl.scrollTop = threadEl.scrollHeight;
                }
            },
            () => [this.ai.state.messages.length, this.ai.state.messages[this.ai.state.messages.length - 1]?.id, this.ai.state.sending]
        );
    }

    get s() {
        return this.ai.state;
    }

    get canTechConfig() {
        return !!this.s.bootstrap?.capabilities?.can_technical_config;
    }

    get canManageKnowledge() {
        return !!this.s.bootstrap?.capabilities?.can_manage_knowledge;
    }

    get subtitleText() {
        return this.s.bootstrap?.product_subtitle || "Thông tin cá nhân & thông tin chung được phép xem";
    }

    get roleBadge() {
        return this.s.bootstrap?.role_label || "";
    }

    get greetingSubtitle() {
        if (this.s.bootstrap?.greeting_subtitle) {
            return this.s.bootstrap.greeting_subtitle;
        }
        const caps = this.s.bootstrap?.capabilities || {};
        if (caps.is_admin || caps.can_enterprise_wide_lookup) {
            return "Hỗ trợ tra cứu dữ liệu vận hành trên toàn hệ thống theo phân quyền, phân tích, soạn thảo và hỏi đáp kiến thức chung.";
        }
        if (caps.can_attendance_all || caps.can_hr_all || caps.can_manage_dept) {
            return "Hỗ trợ tra cứu nhân sự, chấm công trong phạm vi được giao, thông tin công khai của công ty và soạn sẵn bản xem trước điều chỉnh công.";
        }
        return "Hỗ trợ tra cứu thông tin cá nhân, thông tin chung công khai được phép xem và hỏi đáp kiến thức chung trên TPD Holding.";
    }

    get scopeBadges() {
        return this.s.bootstrap?.scope_badges || [
            "Hồ sơ, công & việc của bạn",
            "Cơ cấu & thông báo chung",
            "Soạn thảo & hỏi đáp chung",
        ];
    }

    get composerPlaceholder() {
        if (this.props.floating && !this.s.expanded) {
            return "Nhập câu hỏi…";
        }
        return this.s.bootstrap?.composer_placeholder || "Hỏi thông tin của bạn, cơ cấu phòng ban, thông báo hoặc kiến thức chung...";
    }

    async loadOlder() {
        const threadEl = this.threadRef();
        if (threadEl) {
            this.preserveScrollAnchor = {
                prevScrollHeight: threadEl.scrollHeight,
                prevScrollTop: threadEl.scrollTop,
            };
        }
        const res = await this.ai.loadOlderMessages();
        if (!res?.prependedCount) {
            this.preserveScrollAnchor = null;
        }
    }

    retryForAssistantMsg(msgIndex) {
        const msgs = this.s.messages || [];
        for (let i = msgIndex - 1; i >= 0; i--) {
            if (msgs[i]?.role === "user" && msgs[i].content) {
                this.ai.sendMessage(msgs[i].content);
                return;
            }
        }
        this.ai.retryLast();
    }

    blocksFor(content) {
        return parseSafeMarkdownBlocks(content);
    }

    onDraftInput(ev) {
        this.s.draftText = ev.target.value;
        const el = ev.target;
        el.style.height = "auto";
        el.style.height = `${Math.min(el.scrollHeight, 148)}px`;
    }

    onComposerKeydown(ev) {
        if (ev.key === "Enter" && !ev.shiftKey && !ev.isComposing && ev.keyCode !== 229) {
            ev.preventDefault();
            this.submitDraft();
        }
    }

    submitDraft() {
        const el = this.composerRef();
        if (el) {
            el.style.height = "auto";
        }
        this.ai.sendMessage();
    }

    onConversationChange(ev) {
        const val = ev.target.value;
        if (val) {
            this.ai.selectConversation(val);
        }
    }

    requestDeleteCurrent() {
        this.s.confirmDeleteId = this.s.conversationId || "all";
    }

    cancelDelete() {
        this.s.confirmDeleteId = null;
    }

    confirmDelete() {
        const id = this.s.confirmDeleteId === "all" ? false : this.s.confirmDeleteId;
        this.ai.deleteHistory(id);
    }

    openTechConfig() {
        if (!this.canTechConfig) {
            return;
        }
        this.dialog.add(TpAiAdminConfigDialog, {});
    }

    openKnowledgeDocs() {
        if (!this.canManageKnowledge) {
            return;
        }
        this.ai.openCitation({
            action_xmlid: "tp_enterprise_ops.action_knowledge_docs",
            label: "Nguồn kiến thức (Nội quy)",
        });
    }
}

/**
 * AI-FLOATING-001 — one floating launcher (company logo) + one chat popup for the whole
 * logged-in workspace. Drag the icon anywhere while collapsed; a click brings it back to the
 * bottom-right dock first, then opens the popup right above it. All state lives in the
 * tp_ai_assistant service (conversation, draft, pending turn, launcher position).
 */
export class TpAiAssistantDrawer extends Component {
    static template = "tp_enterprise_ops.AiAssistantDrawer";
    static components = { TpAiChatPanel, TpAiMascot };

    rootRef = signal.ref();
    fabRef = signal.ref();
    popupRef = signal.ref();

    setup() {
        this.ai = useService("tp_ai_assistant");
        this.dialog = useService("dialog");
        this.visible = Boolean(user.isInternalUser);
        this.ui = proxy({ dragging: false, vw: window.innerWidth });
        this.drag = null;
        this.suppressClick = false;
        this.preRect = null;
        this.focusFabAfterClose = false;
        this.animation = null;
        this.lastPhase = this.ai.state.phase;
        this.onViewportChange = () => this.syncViewport();

        onMounted(() => {
            if (!this.visible) {
                return;
            }
            this.onOpenTechConfigBus = () => {
                if (this.s.bootstrap?.capabilities?.can_technical_config) {
                    this.dialog.add(TpAiAdminConfigDialog, {});
                }
            };
            this.env.bus.addEventListener("TP_AI:OPEN_TECH_CONFIG", this.onOpenTechConfigBus);
            this.detachLauncher = this.ai.attachLauncher();
            window.addEventListener("resize", this.onViewportChange);
            window.visualViewport?.addEventListener("resize", this.onViewportChange);
            window.visualViewport?.addEventListener("scroll", this.onViewportChange);
            this.syncViewport();
        });
        onWillUnmount(() => {
            if (this.onOpenTechConfigBus) {
                this.env.bus.removeEventListener("TP_AI:OPEN_TECH_CONFIG", this.onOpenTechConfigBus);
            }
            window.removeEventListener("resize", this.onViewportChange);
            window.visualViewport?.removeEventListener("resize", this.onViewportChange);
            window.visualViewport?.removeEventListener("scroll", this.onViewportChange);
            const anim = this.animation;
            this.animation = null;
            anim?.cancel();
            this.detachLauncher?.();
        });
        onWillPatch(() => {
            const phase = this.ai.state.phase;
            if (phase === "returning" && this.lastPhase !== "returning") {
                // FLIP: remember where the icon is before it jumps to the dock.
                this.preRect = this.fabRef()?.getBoundingClientRect() || null;
            }
            if (this.lastPhase === "open" && phase !== "open") {
                const popup = this.popupRef();
                this.focusFabAfterClose = Boolean(popup && popup.contains(document.activeElement));
            }
        });
        onPatched(() => this.afterRender());
    }

    get s() {
        return this.ai.state;
    }

    get docked() {
        return this.s.launcher.docked || this.s.phase === "open" || this.s.phase === "returning";
    }

    get tipSide() {
        return this.docked ? "left" : tipSide(this.s.launcher.x, this.ui.vw);
    }

    get fabLabel() {
        return this.s.phase === "open" ? "Thu gọn Trợ lý TPD" : "Mở Trợ lý TPD";
    }

    viewportBox() {
        const vv = window.visualViewport;
        return {
            left: vv ? vv.offsetLeft : 0,
            top: vv ? vv.offsetTop : 0,
            width: vv ? vv.width : window.innerWidth,
            height: vv ? vv.height : window.innerHeight,
        };
    }

    /** Keyboard inset / visible height as CSS variables; the popup and dock read them. */
    syncViewport() {
        const root = this.rootRef();
        const box = this.viewportBox();
        this.ui.vw = window.innerWidth;
        if (root) {
            const keyboard = Math.max(0, Math.round(window.innerHeight - (box.height + box.top)));
            const gap = dockGap(window.innerWidth);
            const size = fabSize(window.innerWidth);
            const available = Math.round(box.height - (2 * gap + size + POPUP_GAP_PX) - TOP_RESERVE_PX);
            root.style.setProperty("--tp-ai-kb", `${keyboard}px`);
            root.style.setProperty("--tp-ai-popup-max-h", `${Math.max(220, available)}px`);
        }
        this.syncPosition();
    }

    /** The only place that writes the icon position to the DOM (outside an active drag). */
    syncPosition() {
        const btn = this.fabRef();
        if (!btn || this.drag?.moved) {
            return;
        }
        if (this.docked) {
            btn.style.left = "";
            btn.style.top = "";
            return;
        }
        const { x, y } = clampPosition(this.s.launcher.x, this.s.launcher.y, this.viewportBox(), btn.offsetWidth || fabSize(window.innerWidth));
        btn.style.left = `${x}px`;
        btn.style.top = `${y}px`;
    }

    afterRender() {
        const phase = this.s.phase;
        this.syncPosition();
        if (phase === "returning" && this.lastPhase !== "returning") {
            this.runReturn();
        }
        if (this.lastPhase === "open" && phase === "collapsed" && this.focusFabAfterClose) {
            this.focusFabAfterClose = false;
            this.fabRef()?.focus();
        }
        this.lastPhase = phase;
    }

    /** Animate the icon from where it was to the dock, then let the service open the popup. */
    runReturn() {
        const btn = this.fabRef();
        const from = this.preRect;
        this.preRect = null;
        const reduce = window.matchMedia?.("(prefers-reduced-motion: reduce)")?.matches;
        if (!btn || !from || reduce || document.visibilityState !== "visible" || typeof btn.animate !== "function") {
            this.ai.finishReturn();
            return;
        }
        const to = btn.getBoundingClientRect();
        const dx = from.left - to.left;
        const dy = from.top - to.top;
        if (Math.abs(dx) < 2 && Math.abs(dy) < 2) {
            this.ai.finishReturn();
            return;
        }
        this.animation?.cancel();
        const anim = btn.animate(
            [{ transform: `translate(${dx}px, ${dy}px)` }, { transform: "translate(0px, 0px)" }],
            { duration: RETURN_MS, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" }
        );
        this.animation = anim;
        const done = () => {
            if (this.animation === anim) {
                this.animation = null;
            }
            this.ai.finishReturn();
        };
        anim.finished.then(done, done);
    }

    // ------------------------------------------------------------ pointer gestures (icon only)
    onPointerDown(ev) {
        if (ev.pointerType === "mouse" && ev.button !== 0) {
            return;
        }
        if (this.s.phase === "returning") {
            return;
        }
        const btn = this.fabRef();
        const rect = btn.getBoundingClientRect();
        // No text selection / native image drag may start under the icon (it would cancel the
        // pointer stream). Focus is kept explicitly since the compat mousedown is suppressed.
        ev.preventDefault();
        btn.focus({ preventScroll: true });
        this.suppressClick = false;
        this.drag = { id: ev.pointerId, sx: ev.clientX, sy: ev.clientY, ox: rect.left, oy: rect.top, x: rect.left, y: rect.top, moved: false };
        try {
            btn.setPointerCapture(ev.pointerId);
        } catch {
            // pointer already released
        }
    }

    onPointerMove(ev) {
        const d = this.drag;
        if (!d || ev.pointerId !== d.id) {
            return;
        }
        const dx = ev.clientX - d.sx;
        const dy = ev.clientY - d.sy;
        if (!d.moved) {
            if (!exceedsDragThreshold(dx, dy)) {
                return;
            }
            if (!this.ai.beginDrag()) {
                this.drag = null;
                return;
            }
            d.moved = true;
            this.ui.dragging = true;
        }
        ev.preventDefault();
        const btn = this.fabRef();
        const pos = clampPosition(d.ox + dx, d.oy + dy, this.viewportBox(), btn.offsetWidth);
        d.x = pos.x;
        d.y = pos.y;
        btn.style.left = `${pos.x}px`;
        btn.style.top = `${pos.y}px`;
    }

    onDragStart(ev) {
        ev.preventDefault();
    }

    onPointerUp(ev) {
        this.finishPointer(ev);
    }

    onPointerCancel(ev) {
        this.finishPointer(ev);
    }

    finishPointer(ev) {
        const d = this.drag;
        if (!d || ev.pointerId !== d.id) {
            return;
        }
        this.drag = null;
        try {
            this.fabRef()?.releasePointerCapture(ev.pointerId);
        } catch {
            // already released
        }
        if (d.moved) {
            this.suppressClick = true; // the click generated by this drop must not open the chat
            this.ui.dragging = false;
            this.ai.endDrag({ x: d.x, y: d.y });
        }
    }

    onFabClick(ev) {
        if (this.suppressClick) {
            this.suppressClick = false;
            if (ev.detail !== 0) {
                ev.preventDefault();
                return;
            }
        }
        const phase = this.s.phase;
        if (phase === "returning" || phase === "dragging") {
            return;
        }
        if (phase === "open") {
            this.ai.closeDrawer();
            return;
        }
        this.ai.openDrawer({});
    }

    onWidgetKeydown(ev) {
        if (ev.key === "Escape" && this.s.phase === "open") {
            ev.preventDefault();
            ev.stopPropagation();
            this.focusFabAfterClose = true;
            this.ai.closeDrawer();
        }
    }
}

registry.category("main_components").add("TpAiAssistantDrawer", { Component: TpAiAssistantDrawer });
