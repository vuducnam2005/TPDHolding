import { Component, onMounted, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { browser } from "@web/core/browser/browser";
import { Dialog } from "@web/core/dialog/dialog";
import { useService } from "@web/core/utils/hooks";
import { InlineErrors } from "@tp_web_home/validation/inline_errors";
import { saveError } from "@tp_web_home/validation/validation";
import { AdminDeleteDayDialog, AdminEditDayDialog } from "./admin_edit";
import { PAGE_SIZES, cellNote, formatDate, lateText, pagerText } from "./common";

// ATT-ENTI-NOTES-001: the sync source strip ("Đồng bộ tự động… / Cập nhật… / Dữ liệu đến… / máy chấm công…") was removed
// from every attendance screen at the user's request; sync health stays on the admin pages.

export class AttPager extends Component {
    static template = "tp_hr_attendance.Pager";
    props = useProps();
    /** Page sizes offered: ``props.sizes`` when a screen allows fewer (the group dialog: 10/20/50). */
    get sizes() {
        return this.props.sizes || PAGE_SIZES;
    }
    get text() {
        return pagerText(this.props.data, this.props.unit || "dòng");
    }
    onSize(value) {
        return this.props.onSize(Number(value));
    }
}

/** Period rows: one line per person with the machine late total for exactly the viewed period. */
export class PeriodTable extends Component {
    static template = "tp_hr_attendance.PeriodTable";
    props = useProps();
    setup() {
        this.lateText = lateText;
    }
}

/** Header, two late metrics for the exact source period, then only Thứ/ngày · Giờ vào · Giờ ra. */
export class PersonDetail extends Component {
    static template = "tp_hr_attendance.PersonDetail";
    props = useProps();
    setup() {
        this.cellNote = cellNote;
        this.formatDate = formatDate;
    }
    get late() {
        return this.props.data.late;
    }
    /** Day sums from the attendance device carry no note. */
    get lateNote() {
        const late = this.late;
        if (late.state !== "exact") {
            return late.text;
        }
        if (late.note) {
            return late.note;
        }
        return "";
    }
    /** "Sửa" column: Original Admin only (server flag ``can_admin_edit``) and a handler from the dialog. */
    get canEdit() {
        return Boolean(this.props.onEdit && this.props.data.can_admin_edit);
    }
}

export class PersonDialog extends Component {
    static template = "tp_hr_attendance.PersonDialog";
    static components = { Dialog, InlineErrors, PersonDetail };
    props = useProps();
    setup() {
        this.orm = useService("orm");
        this.dialog = useService("dialog");
        this.notification = useService("notification");
        this.state = proxy({ data: null, serverError: null, attempt: 0 });
        onWillStart(() => this.load());
    }
    editDay(row) {
        const employee = this.state.data?.employee;
        if (!employee || row.future) {
            return;
        }
        const refresh = () => {
            this.load();
            this.props.onChanged?.();
        };
        this.dialog.add(AdminEditDayDialog, {
            employee,
            workDate: row.date,
            currentIn: row.in || "",
            currentOut: row.out || "",
            onSaved: refresh,
            onDeleted: refresh,
        });
    }
    deleteDay(row) {
        const employee = this.state.data?.employee;
        if (!employee || row.future || !row.can_delete) {
            return;
        }
        this.dialog.add(AdminDeleteDayDialog, {
            employee,
            workDate: row.date,
            onDeleted: () => {
                this.load();
                this.props.onChanged?.();
            },
        });
    }
    async clearDayNote(row) {
        const employee = this.state.data?.employee;
        if (!employee || row.future) {
            return;
        }
        try {
            await this.orm.call("tp.hr.attendance.sheet.override", "tp_admin_clear_day_note", [employee.id, row.date]);
            this.notification.add(`Đã xóa ghi chú ngày ${formatDate(row.date)}.`, { type: "success" });
            await this.load();
            this.props.onChanged?.();
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "xóa ghi chú ngày" });
            this.state.attempt++;
        }
    }
    async load() {
        try {
            this.state.data = await this.orm.call("tp.hr.attendance.day", "tp_person", [this.props.params]);
            this.state.serverError = null;
        } catch (error) {
            this.state.serverError = saveError(error, { verb: "tải giờ theo ngày" });
            this.state.attempt++;
        }
    }
}
