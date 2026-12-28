/** @odoo-module */
import { signal } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { registry } from "@web/core/registry";
import { patch } from "@web/core/utils/patch";
import { session } from "@web/session";
import { MessagingMenu as MailMessagingMenuModel } from "@mail/core/public_web/messaging_menu/messaging_menu_model";
import { MessagingMenu as MailMessagingMenuComponent } from "@mail/core/public_web/messaging_menu/messaging_menu";

const PRESET_STORAGE_KEY = "tp_do_ann_preset_v1";

function isDiscussReleased() {
    const rel = session?.tp_release;
    if (!rel || !rel.is_production) {
        return Boolean(rel?.features?.["personal_tools.discuss"] ?? false);
    }
    return Boolean(rel.features?.["personal_tools.discuss"]);
}

export const tpAnnouncementBellState = signal({
    loaded: false,
    loading: false,
    unreadCount: 0,
    needAckCount: 0,
    items: [],
    reqUnreadCount: 0,
    reqItems: [],
});

let _bellServiceRef = null;

const tpAnnouncementBellService = {
    dependencies: ["orm", "bus_service", "action", "notification"],
    start(env, { orm, bus_service, action, notification }) {
        let inflight = null;

        const refresh = async () => {
            if (inflight) return inflight;
            const prev = tpAnnouncementBellState();
            tpAnnouncementBellState.set({ ...prev, loading: !prev.loaded });
            inflight = (async () => {
                try {
                    const [annRes, reqRes] = await Promise.all([
                        orm.call("tp.announcement", "tp_announcement_bell_data", [8]).catch(() => null),
                        orm.call("tp.request", "tp_request_bell_data", [8]).catch(() => null),
                    ]);
                    const next = {
                        loaded: true,
                        loading: false,
                        unreadCount: annRes ? Number(annRes.unread_count || 0) : prev.unreadCount,
                        needAckCount: annRes ? Number(annRes.need_ack_count || 0) : prev.needAckCount,
                        items: annRes && Array.isArray(annRes.items) ? annRes.items : prev.items,
                        reqUnreadCount: reqRes ? Number(reqRes.unread_count || 0) : prev.reqUnreadCount,
                        reqItems: reqRes && Array.isArray(reqRes.items) ? reqRes.items : prev.reqItems,
                    };
                    tpAnnouncementBellState.set(next);
                    return next;
                } catch {
                    tpAnnouncementBellState.set({ ...tpAnnouncementBellState(), loading: false });
                    return tpAnnouncementBellState();
                } finally {
                    inflight = null;
                }
            })();
            return inflight;
        };

        const openAllAnnouncements = async (preset = null) => {
            try {
                if (preset) {
                    browser.sessionStorage.setItem(PRESET_STORAGE_KEY, JSON.stringify(preset));
                } else {
                    browser.sessionStorage.setItem(PRESET_STORAGE_KEY, JSON.stringify({ subtab: "my", read_state: "all" }));
                }
            } catch {
                // ignore storage failure
            }
            await action.doAction("tp_digital_office.action_announcements", {
                clearBreadcrumbs: true,
                additionalContext: preset ? { tp_preset_filter: preset } : {},
            });
        };

        const openAnnouncement = async (announcementId) => {
            const id = Number(announcementId || 0);
            if (!id) {
                return openAllAnnouncements();
            }
            try {
                browser.sessionStorage.setItem(PRESET_STORAGE_KEY, JSON.stringify({ subtab: "my", open_id: id }));
            } catch {
                // ignore
            }
            await action.doAction("tp_digital_office.action_announcements", {
                clearBreadcrumbs: true,
                additionalContext: { tp_announcement_id: id },
            });
        };

        const openAllRequests = async () => {
            await action.doAction("tp_request.action_overview", {
                clearBreadcrumbs: true,
            });
        };

        const openRequest = async (item) => {
            const reqId = Number(item?.request_id || 0);
            if (!reqId) {
                return openAllRequests();
            }
            orm.call("tp.request", "tp_mark_request_bell_read", [reqId]).then(() => refresh()).catch(() => {});
            if (item?.is_attendance) {
                await action.doAction("tp_request.action_att_requests_hub", {
                    clearBreadcrumbs: true,
                    additionalContext: { tp_request_id: reqId },
                });
                return;
            }
            await action.doAction(
                {
                    type: "ir.actions.client",
                    tag: "tp_request.detail",
                    name: item?.code || "Hồ sơ đề nghị",
                    context: { tp_request_id: reqId },
                    params: { request_id: reqId, resId: reqId },
                },
                { clearBreadcrumbs: true },
            );
        };

        const onBusEvent = async (ev) => {
            const payload = ev?.detail || ev;
            if (!payload || !payload.type) return;
            const latest = await refresh();
            if (payload.type === "announcement_published" || payload.type === "announcement_revised") {
                const match = (latest?.items || []).find((i) => i.id === payload.announcement_id && i.is_unread);
                if (match) {
                    notification.add(
                        `${payload.type === "announcement_revised" ? "Cập nhật thông báo" : "Thông báo mới"}: ${match.name}`,
                        {
                            type: match.priority === "important" ? "warning" : "info",
                            buttons: [
                                {
                                    name: "Xem ngay",
                                    primary: true,
                                    onClick: () => openAnnouncement(match.id),
                                },
                            ],
                        },
                    );
                }
            }
        };

        const onRequestBusEvent = () => {
            refresh();
        };

        if (bus_service && typeof bus_service.subscribe === "function") {
            bus_service.subscribe("tp_digital_office/announcement_updated", onBusEvent);
            bus_service.subscribe("tp_request/updated", onRequestBusEvent);
        }

        const api = {
            state: tpAnnouncementBellState,
            refresh,
            openAllAnnouncements,
            openAnnouncement,
            openAllRequests,
            openRequest,
        };
        _bellServiceRef = api;

        // Prime initial unread counter cleanly after boot
        browser.setTimeout(() => refresh(), 120);
        return api;
    },
};

registry.category("services").add("tp_announcement_bell", tpAnnouncementBellService);

patch(MailMessagingMenuModel.prototype, {
    _computeGlobalCounter() {
        const st = tpAnnouncementBellState();
        const annUnread = Number(st?.unreadCount || 0);
        const reqUnread = Number(st?.reqUnreadCount || 0);
        if (!isDiscussReleased()) {
            return annUnread + reqUnread;
        }
        const baseCount = super._computeGlobalCounter(...arguments);
        return baseCount + annUnread + reqUnread;
    },
});

patch(MailMessagingMenuComponent.prototype, {
    setup() {
        super.setup(...arguments);
        _bellServiceRef?.refresh();
    },

    get threads() {
        const base = super.threads || [];
        if (!isDiscussReleased()) {
            return base.filter((th) => th?.model !== "discuss.channel" && th?.model !== "tp.request");
        }
        return base.filter((th) => th?.model !== "tp.request");
    },

    get showTpAnnouncementsSection() {
        if (this.env?.inDiscussApp) return false;
        const term = (this.state?.().searchTerm || "").trim().toLowerCase();
        if (term) {
            return this.tpAnnouncementItems.length > 0;
        }
        return true;
    },

    get showTpRequestsSection() {
        if (this.env?.inDiscussApp) return false;
        const term = (this.state?.().searchTerm || "").trim().toLowerCase();
        if (term) {
            return this.tpRequestItems.length > 0;
        }
        return true;
    },

    get tpAnnouncementState() {
        return tpAnnouncementBellState();
    },

    get tpAnnouncementItems() {
        const items = tpAnnouncementBellState()?.items || [];
        const term = (this.state?.().searchTerm || "").trim().toLowerCase();
        if (!term) return items;
        return items.filter(
            (it) =>
                (it.name || "").toLowerCase().includes(term) ||
                (it.issuer_name || "").toLowerCase().includes(term) ||
                (it.code || "").toLowerCase().includes(term)
        );
    },

    get tpRequestItems() {
        const items = tpAnnouncementBellState()?.reqItems || [];
        const term = (this.state?.().searchTerm || "").trim().toLowerCase();
        if (!term) return items;
        return items.filter(
            (it) =>
                (it.title || "").toLowerCase().includes(term) ||
                (it.subject || "").toLowerCase().includes(term) ||
                (it.code || "").toLowerCase().includes(term)
        );
    },

    get isEmpty() {
        if (!this.env?.inDiscussApp && (this.tpAnnouncementItems.length > 0 || this.tpRequestItems.length > 0)) {
            return false;
        }
        if (!isDiscussReleased()) {
            return this.threads.length === 0;
        }
        return super.isEmpty;
    },

    onClickTpAnnouncement(item) {
        this.close?.();
        _bellServiceRef?.openAnnouncement(item.id);
    },

    onClickTpViewAllAnnouncements() {
        this.close?.();
        _bellServiceRef?.openAllAnnouncements({ subtab: "my", read_state: "all" });
    },

    onClickTpRequest(item) {
        this.close?.();
        _bellServiceRef?.openRequest(item);
    },

    onClickTpViewAllRequests() {
        this.close?.();
        _bellServiceRef?.openAllRequests();
    },
});
