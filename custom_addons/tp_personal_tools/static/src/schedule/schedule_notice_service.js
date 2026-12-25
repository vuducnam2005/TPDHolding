/** @odoo-module */
import { registry } from "@web/core/registry";

/** Light corner toast when someone invites me to, changes or cancels one of my schedules. */
export const tpScheduleNoticeService = {
    dependencies: ["bus_service", "notification", "action"],
    start(env, { bus_service, notification, action }) {
        bus_service.subscribe("tp_personal_tools/schedule_notice", (payload) => {
            if (!payload?.event_id) {
                return;
            }
            const close = notification.add(payload.message || "", {
                title: payload.title || "Lịch họp và công tác",
                type: payload.kind === "cancel" || payload.kind === "removed" ? "warning" : "info",
                buttons: [
                    {
                        name: "Xem lịch",
                        primary: true,
                        onClick: () => {
                            close?.();
                            action.doAction("tp_personal_tools.action_room_booking_board", {
                                additionalContext: { tp_event_id: payload.event_id },
                            });
                        },
                    },
                ],
            });
        });
        bus_service.start?.();
    },
};

registry.category("services").add("tp_schedule_notice", tpScheduleNoticeService);
