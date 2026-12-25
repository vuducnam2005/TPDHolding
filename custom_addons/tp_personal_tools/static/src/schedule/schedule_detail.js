/** @odoo-module */
import { Component, proxy, useProps, useScope } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { withRpcTimeout } from "../shared/rpc_timeout";
import { confirmDialog } from "./schedule_form";
import { ScheduleBadges, useScheduleData } from "./schedule_shared";

export class ScheduleDetail extends Component {
    static template = "tp_personal_tools.ScheduleDetail";
    static components = { InlineErrors, ScheduleBadges };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = withRpcTimeout(useService("orm"));
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.action = useService("action");
        this.state = proxy({ busy: false, error: null, attempt: 0, everyone: false });
        this.source = useScheduleData({
            api: this.props.api, method: "tp_schedule_detail", params: () => this.props.eventId,
        });
    }

    members(item) {
        return this.state.everyone ? item.members : item.members.slice(0, 8);
    }

    openCalendar() {
        this.action.doAction("calendar.action_calendar_event");
    }

    async run(method, args, verb, done) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.error = null;
        try {
            await this.orm.silent.call("calendar.event", method, args);
            if (this.tpScope.isDestroyed()) { return; }
            this.notification.add(done, { type: "success" });
            this.props.api.refresh();
        } catch (err) {
            if (this.tpScope.isDestroyed()) { return; }
            this.state.error = saveError(err, { verb });
            this.state.attempt++;
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.busy = false;
            }
        }
    }

    async cancel(item) {
        const ok = await confirmDialog(
            this.dialog,
            `Hủy lịch “${item.title}” (${item.range_label})? ${item.room_id ? "Phòng họp được giải phóng ngay, " : ""}các thành viên nhận thông báo hủy và việc cá nhân liên quan được lưu trữ. Lịch vẫn nằm trong mục Đã hủy.`,
            { title: "Hủy lịch", confirmLabel: "Hủy lịch", cancelLabel: "Không hủy" },
        );
        if (ok && !this.tpScope.isDestroyed()) {
            await this.run("tp_schedule_cancel", [item.id, item.write_date], "hủy lịch", "Đã hủy lịch.");
        }
    }

    complete(item) {
        return this.run("tp_schedule_set_completed", [item.id, true, item.write_date], "kết thúc lịch", "Đã ghi nhận hoàn thành.");
    }
}
