/** @odoo-module */
import { onMounted, onWillDestroy, proxy } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useBus, useService } from "@web/core/utils/hooks";

/**
 * ANN-NAV-004 — "Văn phòng số › Thông báo" in the grouped sidebar.
 *
 * The four page leaves (Thông báo nhận / Thông báo đã tạo / Toàn bộ thông báo / Quản trị thông
 * báo) all open `tp_digital_office.action_announcements` with `context.tp_ann_page`. This adapter
 * hides the pages the server says the user may not open (same flags as the workspace:
 * `tp_announcement_nav_data`), and shows real counts. Hiding is presentation only: every list,
 * grant and audit RPC re-checks the permission on the server.
 */
export const ANN_APP_XMLID = "tp_digital_office.menu_digital_office_root";
export const ANN_ACTION_XMLID = "tp_digital_office.action_announcements";
export const ANN_ACTION_TAG = "tp_digital_office.announcements";

/** Page → is it allowed with these nav flags? (mirrors TpAnnouncementCenter.pageAllowed) */
export function annPageAllowed(page, nav) {
    switch (page) {
        case "inbox":
            return true;
        case "created":
            return Boolean(nav.show_publish_group);
        case "all":
            return Boolean(nav.is_announcement_admin);
        case "admin":
            return Boolean(nav.can_manage_grants || nav.can_view_audit);
    }
    return false;
}

function annPageOf(leaf) {
    return leaf?.actionXmlid === ANN_ACTION_XMLID ? leaf.context?.tp_ann_page || "" : "";
}

registry.category("tp_nav_adapters").add("tp_digital_office", {
    appXmlid: ANN_APP_XMLID,
    ownsAction(action) {
        return action?.tag === ANN_ACTION_TAG;
    },
    setup(sidebar) {
        const orm = useService("orm");
        const busService = useService("bus_service");
        // Until the flags are known only "Thông báo nhận" (open to every internal user) shows.
        const nav = proxy({
            loaded: false,
            unread_count: 0,
            need_ack_count: 0,
            overdue_count: 0,
            takeover_count: 0,
            show_publish_group: false,
            is_announcement_admin: false,
            can_manage_grants: false,
            can_view_audit: false,
        });
        const apply = (data) => {
            if (data && typeof data === "object") {
                Object.assign(nav, data, { loaded: true });
            }
        };
        let pending = null;
        const refresh = () => {
            if (!pending) {
                pending = orm.silent
                    .call("tp.announcement", "tp_announcement_nav_data", [])
                    .then((res) => apply(res?.nav))
                    .catch(() => {
                        // keep the last known flags; the workspace re-checks on the server
                    })
                    .finally(() => {
                        pending = null;
                    });
            }
            return pending;
        };
        const inOffice = () => sidebar.navState?.groupKey === "office";
        const onNav = () => {
            if (inOffice()) {
                refresh();
            }
        };
        useBus(sidebar.env.bus, "ACTION_MANAGER:UI-UPDATED", onNav);
        useBus(sidebar.env.bus, "MENUS:APP-CHANGED", onNav);
        // The workspace already loaded the same payload: reuse it (no second RPC).
        useBus(sidebar.env.bus, "TP_ANN:NAV_DATA", (ev) => apply(ev.detail));
        const unsubAnn = busService.subscribe("tp_digital_office/announcement_updated", onNav);
        onWillDestroy(() => {
            if (typeof unsubAnn === "function") {
                unsubAnn();
            }
        });
        onMounted(onNav);
        return {
            hidden(leaf) {
                const page = annPageOf(leaf);
                return Boolean(page) && !annPageAllowed(page, nav);
            },
            badge(leaf) {
                const page = annPageOf(leaf);
                if (page === "inbox") {
                    return Number(nav.unread_count || 0);
                }
                if (page === "all") {
                    return Number(nav.takeover_count || 0);
                }
                return 0;
            },
            badgeTone(leaf) {
                const page = annPageOf(leaf);
                if (page === "inbox" && nav.overdue_count) {
                    return "is-warn";
                }
                return page === "all" && nav.takeover_count ? "is-warn" : "";
            },
        };
    },
});
