"""Raw daily aggregated attendance data from ENTI and canonical projection (ENTI-LIVE-001).

Records each employee-day returned by ENTI, preserving raw values, and projects the records of
identified employees into the canonical day summary and sessions per business rules:
1) Approved corrections (including a deleted day) win over the sync.
2) Incomplete days (in-only, out-only) update day status without creating invalid sessions.
ENTI-ATTENDANCE-002: a record is rewritten only when ENTI values changed (``raw_hash``) and the canonical day
is written only when its values differ, so an unchanged poll never bumps versions or wakes browsers.
"""
import logging

from odoo import api, fields, models

from .attendance_common import (
    ADVISORY_KEY,
    DEFAULT_TZ,
    deny_direct,
    internal,
    is_internal,
    local_to_utc,
)
from .attendance_correction import float_clock
from .attendance_sync_base import parse_time_str as _parse_time_str  # noqa: F401

_logger = logging.getLogger(__name__)

ENTI_DAY_STATES = [
    ("applied", "Đã áp dụng vào bảng công"),
    ("pending_map", "Chưa xác định nhân viên"),
    ("superseded_correction", "Giữ điều chỉnh đã duyệt"),
    ("ignored", "Bỏ qua"),
]


class AttendanceEntiDay(models.Model):
    _name = "tp.hr.attendance.enti.day"
    _table = "tp_du_lieu_may_cham_cong_ngay"
    _description = "Dữ liệu chấm công theo ngày từ máy chấm công"
    _order = "work_date desc, id desc"
    _check_company_auto = True

    source_id = fields.Many2one(
        "tp.hr.attendance.source",
        "Nguồn dữ liệu",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(
        related="source_id.company_id",
        store=True,
        string="Công ty",
        index=True,
    )
    key_nv = fields.Char("Khóa nhân viên trên máy chấm công", required=True, index=True)
    work_date = fields.Date("Ngày công", required=True, index=True)
    employee_id = fields.Many2one(
        "hr.employee",
        "Nhân viên Odoo",
        check_company=True,
        index=True,
        ondelete="set null",
    )

    ca_lv = fields.Char("Ca làm việc")
    vao_dau = fields.Char("Giờ vào")
    ra_cuoi = fields.Char("Giờ ra")
    check_in_dt = fields.Datetime("Thời điểm vào (UTC)")
    check_out_dt = fields.Datetime("Thời điểm ra (UTC)")

    day_of_week = fields.Integer("Thứ số")
    thu_trong_tuan = fields.Char("Ký hiệu thứ")
    di_muon = fields.Integer("Đi muộn (phút)")
    ve_som = fields.Integer("Về sớm (phút)")
    lam_chinh = fields.Float("Làm chính (phút)")
    lam_them = fields.Float("Làm thêm (phút)")
    cong_lam = fields.Float("Công làm máy chấm công ghi nhận")
    ky_hieu = fields.Char("Ký hiệu")

    state = fields.Selection(
        ENTI_DAY_STATES,
        "Trạng thái áp dụng",
        default="pending_map",
        required=True,
        index=True,
    )
    raw_json = fields.Text("Dữ liệu thô JSON", groups="base.group_no_one")
    received_at = fields.Datetime("Thời điểm nhận", default=fields.Datetime.now)
    raw_hash = fields.Char("Dấu dữ liệu máy chấm công", readonly=True,
                           help="Dấu của các giá trị máy chấm công đã lưu; lượt đồng bộ chỉ ghi lại khi dấu thay đổi.")
    changed_at = fields.Datetime("Thay đổi lần cuối", readonly=True, index=True,
                                 help="Lúc Odoo phát hiện giá trị máy chấm công của ngày này thay đổi.")

    _day_unique = models.Constraint(
        "UNIQUE(source_id, key_nv, work_date)",
        "Bản ghi ngày công máy chấm công đã tồn tại cho nhân viên và ngày này.",
    )

    def _check_direct_guard(self):
        if not self.env.su and not is_internal(self):
            deny_direct(self)

    @api.model_create_multi
    def create(self, vals_list):
        self._check_direct_guard()
        return super().create(vals_list)

    def write(self, vals):
        self._check_direct_guard()
        return super().write(vals)

    def unlink(self):
        self._check_direct_guard()
        return super().unlink()

    @api.model
    def _tp_project_for_code(self, source, external_code, employee):
        """Attach every stored day of one source identity to ``employee`` and project them (a new code line)."""
        days = self.sudo().search([("source_id", "=", source.id), ("key_nv", "=", external_code)])
        changed = self.browse()
        for day in days:
            if day.employee_id != employee:
                internal(day).write({"employee_id": employee.id})
            if day._tp_project_to_canonical():
                changed |= day
        return changed

    def _tp_project_to_canonical(self, forced_data_state=None):
        """Project this ENTI / direct-device day record into canonical tp.hr.attendance.day and session.

        Enforces rules:
        1. Approved correction exists -> Do NOT overwrite. Keep correction!
        2. Valid employee -> Update canonical tp.hr.attendance.day.
           If both in and out valid (and not flagged review) -> create/update active session, data_state = 'ok'.
           If only in or only out -> data_state = 'missing', NO invalid session created.
           If forced_data_state == 'review' -> data_state = 'review', NO invalid session created.
        3. Disable any other non-correction session of the employee & day (no double counting).

        Returns True when the canonical day or its session actually changed.
        """
        self.ensure_one()
        if not self.employee_id:
            self._tp_set_state("pending_map")
            return False

        company = self.company_id
        employee = self.employee_id
        work_date = self.work_date

        # Serialize with concurrent Admin edit/delete and correction approvals.
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [ADVISORY_KEY, company.id])

        # Check rule 1: Approved correction / Admin delete protection
        Correction = self.env["tp.hr.attendance.correction"].sudo()
        approved_corr = Correction.search([
            ("company_id", "=", company.id),
            ("employee_id", "=", employee.id),
            ("work_date", "=", work_date),
            ("state", "=", "approved"),
        ], order="reviewed_at desc, id desc", limit=1)

        if approved_corr:
            # Explicit day deletion tombstone (DEC-078): NEVER restore attendance and NEVER treat as open in-only edit.
            if approved_corr.operation_kind == "clear_day":
                self._tp_set_state("superseded_correction")
                return False
            # An admin edit that set the in only (DEC-068) takes its out from ENTI; every time it set stays.
            if not approved_corr.requested_out:
                filled = self._tp_fill_open_correction(approved_corr)
                if filled is not None:
                    return filled
            self._tp_set_state("superseded_correction")
            return False

        Day = internal(self.env["tp.hr.attendance.day"].sudo())
        Session = internal(self.env["tp.hr.attendance.session"].sudo())
        changed = False

        day = Day.search([
            ("employee_id", "=", employee.id),
            ("work_date", "=", work_date),
        ], limit=1)

        is_device = self.source_id.kind == "device_gateway"
        target_source = "device" if is_device else "enti"

        has_in = bool(self.check_in_dt and self.vao_dau)
        has_out = bool(self.check_out_dt and self.ra_cuoi)
        full_pair = has_in and has_out and (self.check_out_dt > self.check_in_dt)

        # Active non-correction sessions of the day; they never stay active beside the synced pair.
        old_sessions = Session.search([
            ("employee_id", "=", employee.id),
            ("work_date", "=", work_date),
            ("source", "!=", "correction"),
        ])

        recorded_hours = 0.0
        active_session = Session.browse()

        if forced_data_state == "review":
            # Ambiguous/invalid machine direction: mark for review and NEVER fabricate a session.
            if old_sessions:
                internal(old_sessions).write({
                    "active": False,
                    "superseded_reason": "Dữ liệu máy chấm công cần kiểm tra lại trạng thái vào/ra",
                })
                changed = True
            data_state = "review"
        elif full_pair:
            delta = self.check_out_dt - self.check_in_dt
            recorded_hours = round(delta.total_seconds() / 3600, 2)
            # Reuse the day's machine/ENTI session (including inactive or matching exact pair) to avoid duplicates.
            enti_session = Session.with_context(active_test=False).search([
                ("employee_id", "=", employee.id),
                ("check_in", "=", self.check_in_dt),
                ("check_out", "=", self.check_out_dt),
            ], limit=1) or Session.with_context(active_test=False).search([
                ("employee_id", "=", employee.id),
                ("work_date", "=", work_date),
                ("source", "in", ("enti", "device")),
            ], order="active desc, id", limit=1)
            session_vals = {
                "check_in": self.check_in_dt,
                "check_out": self.check_out_dt,
                "active": True,
                "source": target_source,
            }
            if enti_session:
                diff = _diff(enti_session, session_vals)
                if diff:
                    internal(enti_session).write(diff)
                    changed = True
                active_session = enti_session
            else:
                active_session = Session.create(dict(
                    session_vals, employee_id=employee.id, company_id=company.id, work_date=work_date,
                ))
                changed = True
            stale = old_sessions - active_session
            if stale:
                internal(stale).write({
                    "active": False,
                    "superseded_reason": "Thay thế bằng dữ liệu máy chấm công trực tiếp" if is_device else "Thay thế bằng dữ liệu đồng bộ máy chấm công",
                })
                changed = True
            data_state = "ok"
        else:
            # Half-punch or no punches: DO NOT create a dummy session
            if old_sessions:
                internal(old_sessions).write({
                    "active": False,
                    "superseded_reason": "Thay thế bằng dữ liệu máy chấm công (thiếu giờ)",
                })
                changed = True
            data_state = "missing"

        # Calculate standard units based on rules
        rule = Day._tp_rule_for(company, work_date, employee.department_id)
        units_state, scheduled, units = "unconfirmed", 0.0, False
        if rule and active_session:
            units_state, scheduled, units = Day._tp_units(rule, work_date, active_session)
        elif not active_session:
            units_state = "pending"
            units = 0.0

        day_vals = {
            "employee_id": employee.id,
            "company_id": company.id,
            "work_date": work_date,
            "employee_code": employee.tp_employee_code or "",
            "employee_name": employee.name,
            "department_id": employee.department_id.id,
            "first_in": self.check_in_dt if has_in else False,
            "last_out": self.check_out_dt if has_out else False,
            "in_time": self.vao_dau or "",
            "out_time": self.ra_cuoi or "",
            "session_count": 1 if active_session else 0,
            "recorded_hours": recorded_hours,
            "scheduled_hours": scheduled,
            "units": units or 0.0,
            "units_state": units_state,
            "rule_id": rule.id if rule else False,
            "data_state": data_state,
            "source_kind": target_source,
        }
        if not day or not day.location_override:
            day_vals["location_name"] = self.source_id.location_name or False

        if day:
            diff = _diff(day, day_vals)
            if diff:
                internal(day).write(dict(diff, version=day.version + 1, source_updated_at=fields.Datetime.now()))
                changed = True
        else:
            day = Day.create(dict(day_vals, version=1, source_updated_at=fields.Datetime.now()))
            changed = True

        if active_session and active_session.day_id != day:
            internal(active_session).write({"day_id": day.id})

        self._tp_set_state("applied")
        return changed

    def _tp_fill_open_correction(self, correction):
        """Complete an approved in-only correction (admin edit without out) with ENTI's out, keeping the admin's in.

        Returns ``None`` when ENTI has no out after the corrected in (the correction stays as it is), else whether a
        session changed. The pair is one ``correction`` session linked to that correction, updated when ENTI's last
        out moves.
        """
        company, employee, work_date = self.company_id, self.employee_id, self.work_date
        check_in = local_to_utc(work_date, float_clock(correction.requested_in), DEFAULT_TZ)
        check_out = self.check_out_dt
        if not (check_out and self.ra_cuoi) or check_out <= check_in:
            return None
        Session = internal(self.env["tp.hr.attendance.session"].sudo()).with_context(active_test=False)
        # An identical punch is reused (one session per employee/in/out), else the one this correction completed before.
        session = Session.search([
            ("employee_id", "=", employee.id), ("check_in", "=", check_in), ("check_out", "=", check_out),
        ], limit=1) or Session.search([
            ("correction_id", "=", correction.id), ("work_date", "=", work_date),
        ], order="active desc, id desc", limit=1)
        changed = False
        if session:
            diff = _diff(session, {"check_in": check_in, "check_out": check_out, "active": True})
            if diff:
                session.write(dict(diff, superseded_by_id=False))
                changed = True
        else:
            session = Session.create({
                "employee_id": employee.id, "company_id": company.id, "work_date": work_date,
                "check_in": check_in, "check_out": check_out, "source": "correction", "correction_id": correction.id,
            })
            changed = True
        others = Session.search([
            ("employee_id", "=", employee.id), ("work_date", "=", work_date), ("active", "=", True), ("id", "!=", session.id),
        ])
        if others:
            others.write({"active": False, "superseded_by_id": correction.id})
            changed = True
        self.env["tp.hr.attendance.day"].sudo()._tp_refresh(company, {(employee.id, work_date)})
        self._tp_set_state("applied")
        return changed

    def _tp_set_state(self, state):
        if self.state != state:
            internal(self).write({"state": state})


def _plain(record, name):
    value = record[name]
    if isinstance(value, models.BaseModel):
        return value.id or False
    return value or False


def _diff(record, vals):
    """Values of ``vals`` that differ from ``record`` (empty values compare equal: "", 0, False, None)."""
    out = {}
    for name, value in vals.items():
        current = _plain(record, name)
        new = value or False
        if isinstance(current, float) or isinstance(new, float):
            if abs(float(current or 0) - float(new or 0)) > 1e-6:
                out[name] = value
        elif current != new:
            out[name] = value
    return out
