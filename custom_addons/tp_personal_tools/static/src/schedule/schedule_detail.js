/** @odoo-module */
import { Component, proxy, useProps, useScope } from "@odoo/owl";
import { useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { withRpcTimeout } from "../shared/rpc_timeout";
import { ScheduleAttachmentDropzone, ScheduleAttachmentList } from "./schedule_attachments";
import { confirmDialog } from "./schedule_form";
import { ScheduleBadges, useScheduleData } from "./schedule_shared";

export class ScheduleDetail extends Component {
    static template = "tp_personal_tools.ScheduleDetail";
    static components = {
        InlineErrors,
        ScheduleAttachmentDropzone,
        ScheduleAttachmentList,
        ScheduleBadges,
    };
    props = useProps();

    setup() {
        this.tpScope = useScope();
        this.orm = withRpcTimeout(useService("orm"));
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.action = useService("action");
        this.state = proxy({
            busy: false,
            uploadingStage: "",
            deletingAtt: false,
            showPreUploader: false,
            showPostUploader: false,
            error: null,
            validationErrors: [],
            attempt: 0,
            everyone: false,
        });
        this.source = useScheduleData({
            api: this.props.api,
            method: "tp_schedule_detail",
            params: () => this.props.eventId,
        });
    }

    members(item) {
        return this.state.everyone ? item.members : item.members.slice(0, 8);
    }

    openCalendar() {
        this.action.doAction("calendar.action_calendar_event");
    }

    isPostProminent(item) {
        return item && (item.status === "ongoing" || item.status === "completed");
    }

    onFileErrors(stage, messages) {
        const loc = stage === "post_meeting" ? "Tài liệu sau cuộc họp" : "Tài liệu chuẩn bị";
        const anchor = stage === "post_meeting" ? "tp_sg_detail_post_docs" : "tp_sg_detail_pre_docs";
        this.state.error = null;
        this.state.validationErrors = (messages || []).map((message, idx) => ({
            id: anchor,
            label: `Tệp đính kèm (${idx + 1})`,
            location: loc,
            message,
        }));
        this.state.attempt++;
    }

    async uploadFiles(item, stage, encodedFiles) {
        if (!item || this.state.uploadingStage || !encodedFiles?.length) {
            return;
        }
        this.state.uploadingStage = stage;
        this.state.error = null;
        this.state.validationErrors = [];
        try {
            const payload = encodedFiles.map((f) => ({
                name: f.name,
                mimetype: f.mimetype,
                base64: f.base64,
            }));
            const res = await this.orm.silent.call("calendar.event", "tp_schedule_upload_attachments", [
                item.id,
                stage,
                payload,
            ]);
            if (this.tpScope.isDestroyed()) {
                return;
            }
            if (this.source.state.data) {
                Object.assign(this.source.state.data, {
                    pre_attachments: res.pre_attachments || [],
                    post_attachments: res.post_attachments || [],
                    pre_attachment_count: res.pre_attachment_count || 0,
                    post_attachment_count: res.post_attachment_count || 0,
                    attachment_count: res.attachment_count || 0,
                });
            }
            if (stage === "pre_meeting") {
                this.state.showPreUploader = false;
            } else {
                this.state.showPostUploader = false;
            }
            this.notification.add(
                stage === "post_meeting"
                    ? `Đã đính kèm ${encodedFiles.length} tài liệu sau cuộc họp và gửi thông báo tới thành viên.`
                    : `Đã đính kèm ${encodedFiles.length} tài liệu chuẩn bị cuộc họp.`,
                { type: "success" },
            );
            this.props.api.refresh();
        } catch (err) {
            if (this.tpScope.isDestroyed()) {
                return;
            }
            this.state.error = saveError(err, { verb: "tải tệp đính kèm" });
            this.state.attempt++;
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.uploadingStage = "";
            }
        }
    }

    async deleteAttachment(item, att) {
        if (!item || this.state.deletingAtt) {
            return;
        }
        const ok = await confirmDialog(this.dialog, `Xóa tài liệu “${att.name}” khỏi lịch này?`, {
            title: "Xóa tài liệu đính kèm",
            confirmLabel: "Xóa tệp",
            cancelLabel: "Giữ lại",
        });
        if (!ok || this.tpScope.isDestroyed()) {
            return;
        }
        this.state.deletingAtt = true;
        this.state.error = null;
        this.state.validationErrors = [];
        try {
            const res = await this.orm.silent.call("calendar.event", "tp_schedule_delete_attachment", [
                item.id,
                att.id,
            ]);
            if (this.tpScope.isDestroyed()) {
                return;
            }
            if (this.source.state.data) {
                Object.assign(this.source.state.data, {
                    pre_attachments: res.pre_attachments || [],
                    post_attachments: res.post_attachments || [],
                    pre_attachment_count: res.pre_attachment_count || 0,
                    post_attachment_count: res.post_attachment_count || 0,
                    attachment_count: res.attachment_count || 0,
                });
            }
            this.notification.add("Đã xóa tài liệu đính kèm.", { type: "success" });
            this.props.api.refresh();
        } catch (err) {
            if (this.tpScope.isDestroyed()) {
                return;
            }
            this.state.error = saveError(err, { verb: "xóa tài liệu" });
            this.state.attempt++;
        } finally {
            if (!this.tpScope.isDestroyed()) {
                this.state.deletingAtt = false;
            }
        }
    }

    async run(method, args, verb, done) {
        if (this.state.busy) {
            return;
        }
        this.state.busy = true;
        this.state.error = null;
        this.state.validationErrors = [];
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
