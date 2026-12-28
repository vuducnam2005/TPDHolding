# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Attendance-integrated Leave & Late-Arrival workflow helpers, reconciliation & RPCs (DEC-080)."""
import json
from datetime import timedelta

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from .request_common import (
    ALL_ATTENDANCE_HANDLER_KINDS,
    ATT_SUPPLEMENT_KINDS,
    ATTENDANCE_BRIDGE_HANDLER_KINDS,
    ATTENDANCE_TYPE_GROUPS,
    DIRECT_MANAGER_SOURCES,
    HANDLER_KINDS,
    LEAVE_KINDS,
    LEAVE_UNITS,
    SWAP_KINDS,
    TRIP_KINDS,
    compute_business_trip_details,
    compute_early_leave_details,
    compute_late_arrival_details,
    compute_leave_workdays,
    compute_overtime_details,
    compute_shift_swap_details,
    fold_text,
    format_date_vn,
    format_dt_local,
    internal,
    is_live_admin_user,
    is_original_admin_user,
    original_admin_users,
    parse_hhmm_strict,
    resolve_attendance_day_schedule,
    resolve_direct_manager,
    resolve_employee_effective_day_schedule,
)
from odoo.addons.tp_hr_attendance.models.attendance_common import (
    internal as att_internal,
)

ATTENDANCE_HANDLER_KINDS = ALL_ATTENDANCE_HANDLER_KINDS

ATTENDANCE_TYPE_CODE_BY_HANDLER = {
    'leave_request': 'HR_LEAVE',
    'late_arrival': 'HR_LATE_ARRIVAL',
    'early_leave': 'HR_EARLY_LEAVE',
    'attendance_supplement': 'HR_ATT_SUPPLEMENT',
    'attendance_correction': 'ATT_CORRECTION',
    'business_trip': 'HR_BUSINESS_TRIP',
    'overtime_request': 'HR_OVERTIME',
    'shift_swap': 'HR_SHIFT_SWAP',
}

ATTENDANCE_TYPE_SHORT_DESC = {
    'leave_request': 'Nghỉ phép năm, nghỉ việc riêng, nghỉ không lương (cả ngày, nửa ngày, nhiều ngày).',
    'late_arrival': 'Báo đến muộn so với giờ bắt đầu ca theo lịch làm việc.',
    'early_leave': 'Báo về sớm so với giờ kết thúc ca theo lịch làm việc.',
    'attendance_supplement': 'Bổ sung khi quên chấm vào, quên chấm ra hoặc thiếu cả hai.',
    'attendance_correction': 'Đề nghị chỉnh lại giờ vào/ra đang bị ghi nhận sai lệch.',
    'business_trip': 'Đăng ký đi công tác, khảo sát hiện trường hoặc làm việc ngoài văn phòng.',
    'overtime_request': 'Đăng ký kế hoạch làm thêm giờ ngoài ca làm việc hành chính.',
    'shift_swap': 'Hoán đổi khung giờ ca hoặc đăng ký làm bù sang ngày thay thế.',
}


def _overlap_units(u1, u2):
    """Return True if two leave units on the same working day overlap."""
    a = u1 or 'full_day'
    b = u2 or 'full_day'
    if a == 'full_day' or b == 'full_day':
        return True
    return a == b


class TpRequestAttendanceLeaveLate(models.Model):
    _inherit = 'tp.request'

    # ------------------------------------------------------------------ Validation & Period Lock Helpers
    def _tp_record_effective_dates(self, rec):
        """Extract the set of calendar/work dates touched by an attendance request record."""
        hk = rec.handler_kind
        out = set()
        if hk in ('leave_request', 'business_trip'):
            if hk == 'leave_request' and rec.leave_workdays_detail_json:
                try:
                    info = json.loads(rec.leave_workdays_detail_json)
                    for d_iso in (info.get('working_dates') or []):
                        out.add(fields.Date.from_string(d_iso))
                except (json.JSONDecodeError, TypeError, ValueError):
                    out = set()
            if not out and rec.leave_date_from and rec.leave_date_to:
                cur = rec.leave_date_from
                while cur <= rec.leave_date_to:
                    out.add(cur)
                    cur += timedelta(days=1)
        elif hk == 'late_arrival' and rec.late_date:
            out.add(rec.late_date)
        elif hk == 'early_leave' and rec.early_date:
            out.add(rec.early_date)
        elif hk in ATTENDANCE_BRIDGE_HANDLER_KINDS and rec.att_work_date:
            out.add(rec.att_work_date)
        elif hk == 'overtime_request' and rec.ot_date:
            out.add(rec.ot_date)
        elif hk == 'shift_swap':
            if rec.swap_from_date:
                out.add(rec.swap_from_date)
            if rec.swap_to_date:
                out.add(rec.swap_to_date)
        return out

    def _tp_check_cross_attendance_conflict(
        self, employee, target_dates, handler_kind, leave_unit='full_day', expected_time=None, exclude_id=None,
    ):
        """Block contradictory cross-type attendance requests on the same employee & date (BUG-014)."""
        if not employee or not target_dates:
            return ''
        norm_dates = {
            fields.Date.from_string(d) if isinstance(d, str) else d
            for d in target_dates
            if d
        }
        if not norm_dates:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', 'in', list(ALL_ATTENDANCE_HANDLER_KINDS)),
            ('approval_state', 'in', ('pending', 'approved')),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        existing = self.env['tp.request'].sudo().search(dom, order='id asc')
        kind_labels = {
            'leave_request': 'đơn nghỉ phép',
            'late_arrival': 'đơn xin đi muộn',
            'early_leave': 'đơn xin về sớm',
            'attendance_correction': 'đơn điều chỉnh giờ công',
            'attendance_supplement': 'đơn bổ sung chấm công',
            'business_trip': 'đơn công tác / làm ngoài văn phòng',
            'overtime_request': 'đơn đăng ký tăng ca',
            'shift_swap': 'đơn đổi ca / làm bù',
        }
        unit_labels = dict(LEAVE_UNITS)

        def _half_conflicts_with_punctuality(half_unit, punct_kind, hhmm):
            hour_val, _ = parse_hhmm_strict(hhmm or '')
            if hour_val is None:
                # Without a concrete target time yet (e.g. initial modal open), only flag default-session clash
                return False
            if half_unit == 'half_morning':
                return hour_val < 12.0
            if half_unit == 'half_afternoon':
                return hour_val >= 12.0
            return True

        for other in existing:
            if other.handler_kind == handler_kind:
                continue  # Same-type overlap is checked by dedicated same-type helpers
            shared = sorted(norm_dates & self._tp_record_effective_dates(other))
            if not shared:
                continue
            conflict = False
            if handler_kind == 'leave_request':
                u = leave_unit or 'full_day'
                if u == 'full_day':
                    conflict = True
                elif other.handler_kind == 'late_arrival':
                    conflict = _half_conflicts_with_punctuality(u, 'late_arrival', other.late_expected_time)
                elif other.handler_kind == 'early_leave':
                    conflict = _half_conflicts_with_punctuality(u, 'early_leave', other.early_expected_time)
            elif other.handler_kind == 'leave_request':
                ou = other.leave_unit or 'full_day'
                if ou == 'full_day':
                    conflict = True
                elif handler_kind in ('late_arrival', 'early_leave'):
                    eff_hhmm = expected_time
                    if not eff_hhmm:
                        eff_hhmm = self.late_expected_time if handler_kind == 'late_arrival' else self.early_expected_time
                    conflict = _half_conflicts_with_punctuality(ou, handler_kind, eff_hhmm)
            elif 'business_trip' in (handler_kind, other.handler_kind) and {
                handler_kind, other.handler_kind,
            } <= {'business_trip', 'late_arrival', 'early_leave'}:
                conflict = True

            if conflict:
                d_str = format_date_vn(shared[0])
                st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
                other_lbl = kind_labels.get(other.handler_kind, 'đơn chấm công')
                if other.handler_kind == 'leave_request':
                    u_lbl = unit_labels.get(other.leave_unit or 'full_day', 'Cả ngày')
                    other_lbl = f'{other_lbl} ({u_lbl})'
                return _(
                    'Ngày %(date)s bị xung đột với %(kind)s %(code)s (%(state)s). '
                    'Không thể gửi đồng thời hai loại đơn chấm công mâu thuẫn trong cùng ngày/buổi.',
                    date=d_str,
                    kind=other_lbl,
                    code=other.code,
                    state=st_lbl,
                )
        return ''

    def _tp_check_leave_overlap(self, employee, date_from, date_to, leave_unit='full_day', working_dates=None, exclude_id=None):
        """Block overlapping pending/approved leave requests; allow non-overlapping morning+afternoon halves."""
        if not employee or not date_from or not date_to:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'leave_request'),
            ('approval_state', 'in', ('pending', 'approved')),
            ('leave_date_from', '<=', date_to),
            ('leave_date_to', '>=', date_from),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        existing = self.env['tp.request'].sudo().search(dom, order='leave_date_from asc, id asc')
        target_dates = set(working_dates or [])
        if not target_dates:
            cur = date_from
            while cur <= date_to:
                target_dates.add(cur.isoformat())
                cur += timedelta(days=1)

        unit_labels = dict(LEAVE_UNITS)
        for other in existing:
            if not _overlap_units(leave_unit, other.leave_unit):
                continue
            # Intersect actual dates (respecting working_dates snapshot when present)
            other_dates = set()
            if other.leave_workdays_detail_json:
                try:
                    info = json.loads(other.leave_workdays_detail_json)
                    other_dates = set(info.get('working_dates') or [])
                except (json.JSONDecodeError, TypeError):
                    other_dates = set()
            if not other_dates and other.leave_date_from and other.leave_date_to:
                cur = other.leave_date_from
                while cur <= other.leave_date_to:
                    other_dates.add(cur.isoformat())
                    cur += timedelta(days=1)
            hit = sorted(target_dates & other_dates)
            if hit:
                d_str = format_date_vn(fields.Date.from_string(hit[0]))
                st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
                u_lbl = unit_labels.get(other.leave_unit or 'full_day', 'Cả ngày')
                return _(
                    'Ngày %(date)s bị trùng với đơn nghỉ phép %(code)s (%(unit)s, %(state)s). '
                    'Vui lòng chọn khoảng ngày khác hoặc thu hồi đơn cũ trước khi gửi.',
                    date=d_str, code=other.code, unit=u_lbl, state=st_lbl,
                )
        return self._tp_check_cross_attendance_conflict(
            employee, target_dates, 'leave_request', leave_unit=leave_unit, exclude_id=ex_id,
        )

    def _tp_check_late_overlap(self, employee, late_date, expected_time=None, exclude_id=None):
        """Block duplicate pending/approved late-arrival requests on the same date."""
        if not employee or not late_date:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'late_arrival'),
            ('approval_state', 'in', ('pending', 'approved')),
            ('late_date', '=', late_date),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        other = self.env['tp.request'].sudo().search(dom, limit=1)
        if other:
            st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
            return _(
                'Ngày %(date)s đã có đơn xin đi muộn %(code)s (dự kiến %(time)s, %(state)s). '
                'Không thể gửi trùng đơn xin đi muộn cho cùng ngày.',
                date=format_date_vn(late_date),
                code=other.code,
                time=other.late_expected_time or '—',
                state=st_lbl,
            )
        return self._tp_check_cross_attendance_conflict(
            employee, {late_date}, 'late_arrival', expected_time=expected_time, exclude_id=ex_id,
        )

    def _tp_check_early_overlap(self, employee, early_date, expected_time=None, exclude_id=None):
        """Block duplicate pending/approved early-leave requests on the same date."""
        if not employee or not early_date:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'early_leave'),
            ('approval_state', 'in', ('pending', 'approved')),
            ('early_date', '=', early_date),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        other = self.env['tp.request'].sudo().search(dom, limit=1)
        if other:
            st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
            return _(
                'Ngày %(date)s đã có đơn xin về sớm %(code)s (dự kiến %(time)s, %(state)s). '
                'Không thể gửi trùng đơn xin về sớm cho cùng ngày.',
                date=format_date_vn(early_date),
                code=other.code,
                time=other.early_expected_time or '—',
                state=st_lbl,
            )
        return self._tp_check_cross_attendance_conflict(
            employee, {early_date}, 'early_leave', expected_time=expected_time, exclude_id=ex_id,
        )

    def _tp_check_business_trip_overlap(self, employee, date_from, date_to, exclude_id=None):
        """Block overlapping business trip / onsite work or full-day leave requests."""
        if not employee or not date_from or not date_to:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', 'in', ('business_trip', 'leave_request')),
            ('approval_state', 'in', ('pending', 'approved')),
            ('leave_date_from', '<=', date_to),
            ('leave_date_to', '>=', date_from),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        for other in self.env['tp.request'].sudo().search(dom, order='leave_date_from asc, id asc'):
            if other.handler_kind == 'leave_request' and other.leave_unit in ('half_morning', 'half_afternoon'):
                continue
            st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
            other_lbl = 'đơn nghỉ phép' if other.handler_kind == 'leave_request' else 'đơn công tác / làm ngoài VP'
            return _(
                'Khoảng thời gian bị trùng với %(kind)s %(code)s (%(d1)s–%(d2)s, %(state)s). '
                'Vui lòng kiểm tra lại hoặc thu hồi đơn cũ trước khi gửi.',
                kind=other_lbl,
                code=other.code,
                d1=format_date_vn(other.leave_date_from),
                d2=format_date_vn(other.leave_date_to),
                state=st_lbl,
            )
        trip_dates = set()
        cur = date_from
        while cur <= date_to:
            trip_dates.add(cur)
            cur += timedelta(days=1)
        return self._tp_check_cross_attendance_conflict(
            employee, trip_dates, 'business_trip', exclude_id=ex_id,
        )

    def _tp_check_overtime_overlap(self, employee, ot_date, time_from, time_to, exclude_id=None):
        """Block overlapping pending/approved overtime windows on the same date."""
        if not employee or not ot_date:
            return ''
        f1, _ = parse_hhmm_strict(time_from)
        t1, _ = parse_hhmm_strict(time_to)
        if f1 is None or t1 is None:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'overtime_request'),
            ('approval_state', 'in', ('pending', 'approved')),
            ('ot_date', '=', ot_date),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        for other in self.env['tp.request'].sudo().search(dom):
            f2, _ = parse_hhmm_strict(other.ot_time_from)
            t2, _ = parse_hhmm_strict(other.ot_time_to)
            if f2 is not None and t2 is not None and f1 < t2 and t1 > f2:
                st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
                return _(
                    'Khung giờ tăng ca ngày %(date)s bị trùng với đơn %(code)s (%(f)s–%(t)s, %(state)s).',
                    date=format_date_vn(ot_date),
                    code=other.code,
                    f=other.ot_time_from or '—',
                    t=other.ot_time_to or '—',
                    state=st_lbl,
                )
        return self._tp_check_cross_attendance_conflict(
            employee, {ot_date}, 'overtime_request', exclude_id=ex_id,
        )

    def _tp_check_shift_swap_overlap(self, employee, from_date, to_date, exclude_id=None):
        """Block overlapping pending/approved shift swap / comp work touching either date."""
        if not employee or not from_date or not to_date:
            return ''
        ex_id = exclude_id if exclude_id is not None else (self.id if self.id else 0)
        dates = list({from_date, to_date})
        dom = [
            ('company_id', '=', (self.company_id or self.env.company).id),
            ('requester_employee_id', '=', employee.id),
            ('handler_kind', '=', 'shift_swap'),
            ('approval_state', 'in', ('pending', 'approved')),
            '|', ('swap_from_date', 'in', dates), ('swap_to_date', 'in', dates),
        ]
        if ex_id:
            dom.append(('id', '!=', int(ex_id)))
        other = self.env['tp.request'].sudo().search(dom, limit=1)
        if other:
            st_lbl = 'đang chờ duyệt' if other.approval_state == 'pending' else 'đã duyệt'
            return _(
                'Ngày đổi ca / làm bù bị trùng với đơn %(code)s (%(d1)s → %(d2)s, %(state)s). '
                'Không thể đăng ký trùng ngày để tránh sai lệch lịch làm việc.',
                code=other.code,
                d1=format_date_vn(other.swap_from_date),
                d2=format_date_vn(other.swap_to_date),
                state=st_lbl,
            )
        return self._tp_check_cross_attendance_conflict(
            employee, {from_date, to_date}, 'shift_swap', exclude_id=ex_id,
        )

    @api.model
    def _tp_recorded_day_clocks(self, company, employee, work_date):
        """Return (in_str, out_str) currently recorded for (employee, work_date), respecting clear_day tombstones."""
        if not employee or not work_date or 'tp.hr.attendance.day' not in self.env:
            return '', ''
        company = company or self.env.company
        latest_corr = self.env['tp.hr.attendance.correction'].sudo().search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('work_date', '=', work_date),
            ('state', '=', 'approved'),
        ], order='reviewed_at desc, id desc', limit=1)
        if latest_corr and latest_corr.operation_kind == 'clear_day':
            return '', ''
        day = self.env['tp.hr.attendance.day'].sudo().search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('work_date', '=', work_date),
        ], limit=1)
        if day:
            return (day.in_time or '').strip(), (day.out_time or '').strip()
        return '', ''

    def _tp_affected_attendance_range(self):
        self.ensure_one()
        if self.handler_kind in ('leave_request', 'business_trip') and self.leave_date_from and self.leave_date_to:
            return self.leave_date_from, self.leave_date_to
        if self.handler_kind == 'late_arrival' and self.late_date:
            return self.late_date, self.late_date
        if self.handler_kind == 'early_leave' and self.early_date:
            return self.early_date, self.early_date
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.att_work_date:
            return self.att_work_date, self.att_work_date
        if self.handler_kind == 'overtime_request' and self.ot_date:
            return self.ot_date, self.ot_date
        if self.handler_kind == 'shift_swap' and self.swap_from_date and self.swap_to_date:
            return min(self.swap_from_date, self.swap_to_date), max(self.swap_from_date, self.swap_to_date)
        return False, False

    def _tp_sync_attendance_derived_fields(self):
        """Synchronize backend-computed fields for leave_request and late_arrival drafts cleanly."""
        self.ensure_one()
        emp = self._tp_own_employee(self.requester_user_id, self.company_id) or self.requester_employee_id
        if self.handler_kind == 'leave_request' and self.leave_date_from and self.leave_date_to and self.leave_date_to >= self.leave_date_from:
            calc = compute_leave_workdays(
                self.env, self.company_id, emp.sudo().department_id if emp else False,
                self.leave_date_from, self.leave_date_to, self.leave_unit or 'full_day',
            )
            if calc.get('ok'):
                internal(self).write({
                    'leave_days_count': calc['days_count'],
                    'leave_duration_hours': calc.get('duration_hours') or 0.0,
                    'leave_workdays_detail_json': json.dumps({
                        'working_dates': calc.get('working_dates') or [],
                        'excluded_dates': calc.get('excluded_dates') or [],
                        'session_window': calc.get('session_window') or '',
                        'schedule_source': calc.get('schedule_source') or '',
                        'schedule_label': calc.get('schedule_label') or '',
                    }, ensure_ascii=False),
                })
        elif self.handler_kind == 'late_arrival' and self.late_date:
            lcalc = compute_late_arrival_details(
                self.env, emp, self.company_id, self.late_date, self.late_expected_time,
                exclude_request_id=self.id,
            )
            if lcalc.get('ok'):
                internal(self).write({
                    'late_schedule_start': lcalc['schedule_start'],
                    'late_expected_time': lcalc['expected_time'],
                    'late_minutes': lcalc['late_minutes'],
                    'late_is_retroactive': bool(lcalc['is_retroactive']),
                    'late_schedule_note': lcalc.get('schedule_note') or False,
                })
        elif self.handler_kind == 'early_leave' and self.early_date:
            ecalc = compute_early_leave_details(
                self.env, emp, self.company_id, self.early_date, self.early_expected_time,
                exclude_request_id=self.id,
            )
            if ecalc.get('ok'):
                internal(self).write({
                    'early_schedule_end': ecalc['schedule_end'],
                    'early_expected_time': ecalc['expected_time'],
                    'early_minutes': ecalc['early_minutes'],
                    'early_is_retroactive': bool(ecalc['is_retroactive']),
                    'early_schedule_note': ecalc.get('schedule_note') or False,
                })
        elif self.handler_kind == 'business_trip' and self.leave_date_from and self.leave_date_to and self.leave_date_to >= self.leave_date_from:
            tcalc = compute_business_trip_details(
                self.env, self.company_id, emp.sudo().department_id if emp else False,
                self.leave_date_from, self.leave_date_to,
            )
            if tcalc.get('ok'):
                internal(self).write({'leave_days_count': tcalc['days_count']})
        elif self.handler_kind == 'overtime_request' and self.ot_date:
            ocalc = compute_overtime_details(
                self.env, emp, self.company_id, self.ot_date, self.ot_time_from, self.ot_time_to,
                exclude_request_id=self.id,
            )
            if ocalc.get('ok'):
                internal(self).write({
                    'ot_time_from': ocalc['time_from'],
                    'ot_time_to': ocalc['time_to'],
                    'ot_planned_minutes': ocalc['planned_minutes'],
                    'ot_planned_hours': ocalc['planned_hours'],
                })
        elif self.handler_kind == 'shift_swap' and self.swap_from_date and self.swap_to_date:
            scalc = compute_shift_swap_details(
                self.env, emp, self.company_id, self.swap_kind or 'shift_swap',
                self.swap_from_date, self.swap_to_date, self.swap_from_shift, self.swap_to_shift,
                exclude_request_id=self.id,
            )
            if scalc.get('ok'):
                internal(self).write({
                    'swap_from_shift': scalc['from_shift'] or False,
                    'swap_to_shift': scalc['to_shift'] or False,
                })

    # ------------------------------------------------------------------ Presentation & Notification Helpers
    def _tp_decided_step(self):
        self.ensure_one()
        cur_ver = self._tp_active_cycle_version()
        decided = self.step_ids.filtered(
            lambda s: s.request_version == cur_ver and s.state in ('approved', 'rejected', 'returned') and s.decided_by_id,
        ).sorted(lambda s: (s.decided_at or fields.Datetime.now(), s.id), reverse=True)[:1]
        if not decided:
            decided = self.step_ids.filtered(
                lambda s: s.state in ('approved', 'rejected', 'returned') and s.decided_by_id,
            ).sorted(lambda s: (s.decided_at or fields.Datetime.now(), s.id), reverse=True)[:1]
        return decided

    def _tp_decided_by_name(self):
        self.ensure_one()
        if self.approval_state == 'invalidated' and self.invalidated_by_id:
            return self.invalidated_by_id.sudo().name
        st = self._tp_decided_step()
        return st.decided_by_id.sudo().name if st and st.decided_by_id else ''

    def _tp_decided_summary(self):
        self.ensure_one()
        if self.approval_state == 'approved':
            st = self._tp_decided_step()
            who = st.decided_by_id.sudo().name if st and st.decided_by_id else ''
            when = format_dt_local(st.decided_at if st and st.decided_at else self.approved_at)
            if who:
                return f'Đã được {who} phê duyệt' + (f' lúc {when}' if when else '')
            return 'Đã phê duyệt' + (f' lúc {when}' if when else '')
        if self.approval_state == 'rejected':
            st = self._tp_decided_step()
            who = st.decided_by_id.sudo().name if st and st.decided_by_id else ''
            when = format_dt_local(st.decided_at if st else False)
            if who:
                return f'Đã bị {who} từ chối' + (f' lúc {when}' if when else '')
            return 'Đã từ chối'
        if self.approval_state == 'returned':
            st = self._tp_decided_step()
            who = st.decided_by_id.sudo().name if st and st.decided_by_id else ''
            if who:
                return f'{who} yêu cầu bổ sung'
            return 'Cần bổ sung'
        if self.approval_state == 'invalidated':
            who = self.invalidated_by_id.sudo().name if self.invalidated_by_id else ''
            when = format_dt_local(self.invalidated_at)
            return f'Đã vô hiệu lực bởi {who}' + (f' lúc {when}' if when else '') if who else 'Đã vô hiệu lực'
        if self.approval_state == 'withdrawn':
            return 'Người gửi đã thu hồi'
        return ''

    def _tp_already_decided_message(self):
        self.ensure_one()
        if self.approval_state == 'approved':
            summary = self._tp_decided_summary()
            return _('%s. Bạn không cần phê duyệt tiếp.', summary)
        if self.approval_state == 'rejected':
            summary = self._tp_decided_summary()
            return _('%s. Không thể phê duyệt trên phiên bản cũ.', summary)
        if self.approval_state == 'withdrawn':
            return _('Đơn đã được người gửi thu hồi trước thao tác này.')
        if self.approval_state == 'invalidated':
            return _('Đơn đã bị vô hiệu lực trước thao tác này.')
        return ''

    def _tp_attendance_time_summary(self):
        self.ensure_one()
        if self.handler_kind == 'leave_request':
            d1 = format_date_vn(self.leave_date_from)
            d2 = format_date_vn(self.leave_date_to)
            u_lbl = dict(LEAVE_UNITS).get(self.leave_unit or 'full_day', 'Cả ngày')
            days = self.leave_days_count or 0.0
            days_txt = f'{days:g} ngày'
            if d1 and d2 and d1 != d2:
                return f'{d1} – {d2} ({days_txt})'
            if d1:
                return f'{d1} · {u_lbl} ({days_txt})'
            return days_txt
        if self.handler_kind == 'late_arrival':
            d = format_date_vn(self.late_date)
            exp = self.late_expected_time or '—'
            mins = int(self.late_minutes or 0)
            parts = [p for p in (d, f'Có mặt {exp}', f'+{mins} phút' if mins else '') if p]
            return ' · '.join(parts)
        if self.handler_kind == 'early_leave':
            d = format_date_vn(self.early_date)
            exp = self.early_expected_time or '—'
            mins = int(self.early_minutes or 0)
            parts = [p for p in (d, f'Về {exp}', f'Sớm {mins} phút' if mins else '') if p]
            return ' · '.join(parts)
        if self.handler_kind == 'attendance_supplement' and self.att_work_date:
            d = format_date_vn(self.att_work_date)
            sk = dict(ATT_SUPPLEMENT_KINDS).get(self.att_supplement_kind or '', 'Bổ sung')
            return f'{d} · {sk}'
        if self.handler_kind == 'attendance_correction' and self.att_work_date:
            return format_date_vn(self.att_work_date)
        if self.handler_kind == 'business_trip':
            d1 = format_date_vn(self.leave_date_from)
            d2 = format_date_vn(self.leave_date_to)
            tk = dict(TRIP_KINDS).get(self.trip_kind or 'business_trip', 'Công tác')
            if d1 and d2 and d1 != d2:
                return f'{d1} – {d2} · {tk}'
            return f'{d1} · {tk}' if d1 else tk
        if self.handler_kind == 'overtime_request':
            d = format_date_vn(self.ot_date)
            rng = f'{self.ot_time_from}–{self.ot_time_to}' if (self.ot_time_from and self.ot_time_to) else ''
            hrs = f'{self.ot_planned_hours:g} giờ' if self.ot_planned_hours else ''
            return ' · '.join(p for p in (d, rng, hrs) if p)
        if self.handler_kind == 'shift_swap':
            d1 = format_date_vn(self.swap_from_date)
            d2 = format_date_vn(self.swap_to_date)
            sk = dict(SWAP_KINDS).get(self.swap_kind or 'shift_swap', 'Đổi ca')
            if d1 and d2 and d1 != d2:
                return f'{sk}: {d1} → {d2}'
            if d1 and self.swap_to_shift:
                return f'{sk} {d1} ({self.swap_to_shift})'
            return f'{sk} {d1}' if d1 else sk
        return ''

    def _tp_attendance_effect_summary(self):
        """Honest summary of how this request affects attendance data."""
        self.ensure_one()
        st = self.approval_state
        if st != 'approved':
            if st == 'invalidated':
                return 'Đơn đã bị vô hiệu lực; mọi hiệu lực dẫn xuất trên bảng công đã được gỡ bỏ.'
            return 'Chưa áp dụng lên dữ liệu chấm công cho đến khi được phê duyệt.'
        hk = self.handler_kind
        if hk == 'leave_request':
            return 'Đã ghi nhận căn cứ nghỉ phép trên bảng công theo đúng ngày/buổi duyệt; không tạo giờ vào/ra giả.'
        if hk == 'late_arrival':
            return 'Đã áp dụng hạn mức đi muộn cho phép để tách rõ muộn thực tế / được phép / vượt; giữ nguyên giờ chấm gốc.'
        if hk == 'early_leave':
            return 'Đã áp dụng hạn mức về sớm cho phép để tách rõ về sớm thực tế / được phép / vượt; giữ nguyên giờ chấm gốc.'
        if hk in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            code = self.attendance_correction_id.sudo().name if self.attendance_correction_id else ''
            return f'Đã cập nhật phiên giờ công được duyệt ({code}) vào bảng công; lưu vết giờ gốc và bảo vệ trước đồng bộ chấm công.'
        if hk == 'business_trip':
            lbl = dict(TRIP_KINDS).get(self.trip_kind or 'business_trip', 'Công tác')
            return f'Đã ghi nhận căn cứ {lbl.lower()} trên bảng công; không tự tạo giờ chấm máy giả.'
        if hk == 'overtime_request':
            return (
                f'Đã ghi nhận cho phép tăng ca {self.ot_planned_hours:g} giờ ({self.ot_time_from}–{self.ot_time_to}); '
                'số giờ tăng ca thực tế luôn đối chiếu với giờ chấm công thực tế, không tự áp hệ số lương.'
            )
        if hk == 'shift_swap':
            return 'Đã áp dụng điều chỉnh ca / ngày làm bù riêng cho nhân viên trên các ngày tương ứng; không sửa lịch chung công ty và không tính trùng ngày công.'
        return ''

    def _tp_concise_notification_summary(self, status_text, actor_name=''):
        """Concise, privacy-safe notification line: sender, type, time, status (never full sensitive reason/files)."""
        self.ensure_one()
        req_name = self.requester_name_snap or self.requester_user_id.sudo().name
        kind_lbl = dict(HANDLER_KINDS).get(self.handler_kind, self.type_id.sudo().name or 'Đơn chấm công')
        time_lbl = self._tp_attendance_time_summary() or '—'
        tail = f'{status_text} ({actor_name})' if actor_name else status_text
        prefix = f'[{self.code}] ' if self.code else ''
        return f'{prefix}{req_name} · {kind_lbl} · {time_lbl} · {tail}.'

    def _tp_push_decision_bus_to_peers(self, peer_users, event_type):
        """Wake active users' browsers so badges & lists update immediately without duplicate inbox alerts."""
        self.ensure_one()
        return self._tp_push_request_bus(peer_users, event_type)

    def _tp_notify_attendance_bus(self):
        """Notify Attendance views (Công của tôi, Bảng chấm công, Tổng quan) to refresh live for ALL affected dates."""
        self.ensure_one()
        if 'bus.bus' not in self.env:
            return
        dates = []
        if self.handler_kind == 'shift_swap':
            seen = set()
            for sd in (self.swap_from_date, self.swap_to_date):
                if sd and sd not in seen:
                    seen.add(sd)
                    dates.append(sd.isoformat())
        else:
            d_from, d_to = self._tp_affected_attendance_range()
            if d_from:
                end = d_to if (d_to and d_to >= d_from) else d_from
                span = min((end - d_from).days + 1, 90)
                dates = [(d_from + timedelta(days=offset)).isoformat() for offset in range(span)]
        group = self.env.ref('base.group_user', raise_if_not_found=False)
        if group:
            self.env['bus.bus'].sudo()._sendone(group, 'tp_hr_attendance/updated', {
                'source': 'tp_request',
                'request_id': self.id,
                'version': self.version,
                'handler_kind': self.handler_kind,
                'approval_state': self.approval_state,
                'dates': dates,
            })

    # ------------------------------------------------------------------ Live Reconciliation on Manager / Transfer Change
    @api.model
    def _tp_reconcile_pending_attendance_approvers(self, employee_ids, reason=''):
        """Keep ALL pending attendance requests aligned when an employee's manager or department changes."""
        emp_ids = [int(eid) for eid in (employee_ids or []) if eid]
        if not emp_ids:
            return 0
        pending = self.sudo().search([
            ('requester_employee_id', 'in', emp_ids),
            ('approval_state', '=', 'pending'),
            ('handler_kind', 'in', ALL_ATTENDANCE_HANDLER_KINDS),
        ])
        updated = 0
        Dec = internal(self.env['tp.request.step.decision'])
        for req in pending:
            step = req.current_step_id
            if not step or step.state != 'pending' or step.approver_rule != 'direct_manager_and_system_admins' or step.transferred:
                continue
            emp = req.requester_employee_id.sudo()
            mgr_info = resolve_direct_manager(self.env, emp, company=req.company_id)
            mgr_user = mgr_info['user'] if mgr_info['state'] == 'ok' else self.env['res.users']
            sys_admins = original_admin_users(self.env, company=req.company_id)
            new_pool = (mgr_user | sys_admins) - req.requester_user_id
            old_pool = step.eligible_user_ids
            if set(new_pool.ids) == set(old_pool.ids):
                continue

            removed = old_pool - new_pool
            added = new_pool - old_pool
            internal(step).write({'eligible_user_ids': [Command.set(new_pool.ids)]})
            if removed:
                rem_decs = step.decision_ids.filtered(lambda d: d.user_id in removed and d.decision == 'pending')
                if rem_decs:
                    internal(rem_decs).write({'decision': 'skipped'})
            existing_uids = set(step.decision_ids.mapped('user_id').ids)
            for u in added:
                if u.id not in existing_uids:
                    Dec.create({
                        'step_id': step.id,
                        'request_id': req.id,
                        'user_id': u.id,
                        'decision': 'pending',
                        'request_version': step.request_version,
                    })
            internal(req).write({
                'current_approver_ids': [Command.set(new_pool.ids)],
                'all_approver_ids': [Command.set(sorted(set(req.all_approver_ids.ids) | set(new_pool.ids)))],
                'direct_manager_employee_id': mgr_info['employee'].id if mgr_info['state'] == 'ok' and mgr_info['employee'] else False,
                'direct_manager_user_id': mgr_user.id if mgr_user else False,
                'direct_manager_source': mgr_info['source'],
                'direct_manager_warning': mgr_info['message'] if mgr_info['state'] != 'ok' else False,
                'route_needs_review': bool(mgr_info['state'] != 'ok'),
                'version': req.version + 1,
            })
            # Also synchronize the linked authoritative correction reviewers when present
            if req.attendance_correction_id and req.attendance_correction_id.sudo().state == 'submitted':
                corr = req.attendance_correction_id.sudo()
                all_rev = set(corr.all_reviewer_user_ids.ids) | set(new_pool.ids)
                att_internal(corr).write({
                    'direct_manager_user_id': mgr_user.id if mgr_user else False,
                    'reviewer_user_ids': [Command.set(new_pool.ids)],
                    'all_reviewer_user_ids': [Command.set(sorted(all_rev))],
                })
            old_names = ', '.join(old_pool.sudo().mapped('name')) or '—'
            new_names = ', '.join(new_pool.sudo().mapped('name')) or '—'
            note_txt = _('Cập nhật người xử lý do thay đổi quản lý/điều chuyển nhân sự: %(old)s → %(new)s.',
                         old=old_names, new=new_names)
            if reason:
                note_txt = f'{note_txt} ({reason})'
            req._tp_record_history(
                'reroute', state_before='pending', state_after='pending',
                step_name=step.name, note=note_txt,
            )
            if removed:
                req._tp_close_stale_notifications(removed)
                req._tp_push_decision_bus_to_peers(removed, 'rerouted')
            if added:
                req._tp_notify_internal(
                    added,
                    _('Đơn chấm công chuyển sang bạn xử lý'),
                    req._tp_concise_notification_summary('Chờ duyệt (chuyển người xử lý)'),
                    event_type='pending_approval',
                )
            updated += 1
        return updated

    # ------------------------------------------------------------------ Attendance Quick Form Context RPCs
    @api.model
    def _tp_ensure_attendance_type(self, code):
        """Find active HR_LEAVE or HR_LATE_ARRIVAL type in current company."""
        company = self.env.company
        return self.env['tp.request.type'].sudo().search([
            ('code', '=', code),
            ('active', '=', True),
            ('company_id', 'in', [False, company.id]),
        ], order='company_id desc, id asc', limit=1)

    @api.model
    def _tp_safe_handover_colleagues(self, company, exclude_emp_id=0):
        """Public directory list of active company colleagues for leave handover selection."""
        emps = self.env['hr.employee.public'].sudo(False).search([
            ('company_id', '=', company.id),
            ('active', '=', True),
            ('id', '!=', int(exclude_emp_id or 0)),
        ], order='name, id', limit=300)
        return [{
            'id': e.id,
            'name': e.name or '',
            'code': e.tp_employee_code or '',
            'department': e.department_id.name if e.department_id else '',
        } for e in emps]

    @api.model
    def tp_attendance_leave_context(self, date_from=None, date_to=None, leave_unit='full_day', request_id=None):
        """Return authoritative backend context + live preview for the Leave Request modal in Chấm công."""
        company = self.env.company
        user = self.env.user
        emp = self._tp_own_employee(user, company)
        rtype = self._tp_ensure_attendance_type('HR_LEAVE')
        today = fields.Date.context_today(user)
        d_from = fields.Date.from_string(date_from) if date_from else today
        d_to = fields.Date.from_string(date_to) if date_to else d_from
        unit = leave_unit or 'full_day'
        if unit != 'full_day':
            d_to = d_from

        dept = emp.sudo().department_id if emp else False
        sched = resolve_attendance_day_schedule(self.env, company, department=dept, target_date=d_from)
        calc = compute_leave_workdays(self.env, company, dept, d_from, d_to, unit)
        preview = (
            rtype._tp_resolve_route_preview(user, company=company, employee=emp)
            if rtype else {'can_submit': False, 'missing_reasons': ['Chưa cấu hình loại đơn Nghỉ phép (HR_LEAVE).'], 'route': {}}
        )
        route = preview.get('route') or {}
        overlap_error = ''
        if calc.get('ok'):
            checker = self.new({'company_id': company.id, 'requester_user_id': user.id})
            overlap_error = checker._tp_check_leave_overlap(
                emp, d_from, d_to, unit, working_dates=calc.get('working_dates'),
                exclude_id=int(request_id or 0),
            )

        return {
            'type_id': rtype.id if rtype else False,
            'type_name': rtype.name if rtype else 'Nghỉ phép / Nghỉ việc riêng',
            'employee': {
                'id': emp.id if emp else False,
                'name': emp.sudo().name if emp else user.name,
                'code': emp.sudo().tp_employee_code if emp else '',
                'department_id': dept.id if dept else False,
                'department_name': dept.sudo().name if dept else 'Chưa khai báo',
                'is_virtual_dept': bool(dept and dept.sudo().tp_department_kind == 'virtual'),
            },
            'direct_manager': route.get('direct_manager'),
            'direct_manager_source': route.get('direct_manager_source') or 'missing',
            'direct_manager_source_label': route.get('direct_manager_source_label') or dict(DIRECT_MANAGER_SOURCES).get('missing'),
            'direct_manager_warning': route.get('direct_manager_warning') or '',
            'recipients': route.get('recipients') or [],
            'policy_label': route.get('policy_label') or 'Chỉ cần 1 người duyệt là đơn có hiệu lực',
            'can_submit_route': bool(preview.get('can_submit')),
            'route_missing_reasons': preview.get('missing_reasons') or [],
            'leave_kinds': [{'key': k, 'label': v} for k, v in LEAVE_KINDS],
            'leave_units': [{'key': k, 'label': v} for k, v in LEAVE_UNITS],
            'handover_employees': self._tp_safe_handover_colleagues(company, exclude_emp_id=emp.id if emp else 0),
            'schedule': {
                'source': sched['source'],
                'source_label': sched['source_label'],
                'start_str': sched['start_str'],
                'end_str': sched['end_str'],
                'half_day_configured': bool(sched['half_day_configured']),
                'missing_half_day_reason': sched['missing_half_day_reason'],
                'morning_window': f"{sched['morning_window'][0]:g}h–{sched['morning_window'][1]:g}h" if sched['morning_window'] else '',
                'afternoon_window': f"{sched['afternoon_window'][0]:g}h–{sched['afternoon_window'][1]:g}h" if sched['afternoon_window'] else '',
            },
            'calculation': {
                'ok': bool(calc.get('ok')),
                'error': calc.get('error') or '',
                'missing_half_day_config': bool(calc.get('missing_half_day_config')),
                'days_count': calc.get('days_count') or 0.0,
                'duration_hours': calc.get('duration_hours') or 0.0,
                'session_window': calc.get('session_window') or '',
                'working_dates': calc.get('working_dates') or [],
                'excluded_dates': calc.get('excluded_dates') or [],
            },
            'overlap_error': overlap_error,
            'leave_balance_configured': False,
            'leave_balance_note': 'Hệ thống hiện chưa thiết lập quỹ số dư phép năm; đơn vẫn được duyệt và đồng bộ đầy đủ lên bảng công.',
        }

    @api.model
    def tp_attendance_late_context(self, late_date=None, expected_time=None, request_id=None):
        """Return authoritative backend context + live minute calculation for the Late-Arrival modal in Chấm công."""
        company = self.env.company
        user = self.env.user
        emp = self._tp_own_employee(user, company)
        rtype = self._tp_ensure_attendance_type('HR_LATE_ARRIVAL')
        today = fields.Date.context_today(user)
        d_late = fields.Date.from_string(late_date) if late_date else today
        dept = emp.sudo().department_id if emp else False

        calc = compute_late_arrival_details(
            self.env, emp, company, d_late, expected_time or '',
            exclude_request_id=int(request_id or 0) or None,
        )
        sched = calc.get('schedule') or resolve_attendance_day_schedule(self.env, company, department=dept, target_date=d_late)
        preview = (
            rtype._tp_resolve_route_preview(user, company=company, employee=emp)
            if rtype else {'can_submit': False, 'missing_reasons': ['Chưa cấu hình loại đơn Xin đi muộn (HR_LATE_ARRIVAL).'], 'route': {}}
        )
        route = preview.get('route') or {}
        checker = self.new({'company_id': company.id, 'requester_user_id': user.id})
        overlap_error = checker._tp_check_late_overlap(
            emp, d_late, expected_time=calc.get('expected_time') or expected_time or '', exclude_id=int(request_id or 0),
        )

        return {
            'type_id': rtype.id if rtype else False,
            'type_name': rtype.name if rtype else 'Xin đi muộn',
            'employee': {
                'id': emp.id if emp else False,
                'name': emp.sudo().name if emp else user.name,
                'code': emp.sudo().tp_employee_code if emp else '',
                'department_id': dept.id if dept else False,
                'department_name': dept.sudo().name if dept else 'Chưa khai báo',
                'is_virtual_dept': bool(dept and dept.sudo().tp_department_kind == 'virtual'),
            },
            'direct_manager': route.get('direct_manager'),
            'direct_manager_source': route.get('direct_manager_source') or 'missing',
            'direct_manager_source_label': route.get('direct_manager_source_label') or dict(DIRECT_MANAGER_SOURCES).get('missing'),
            'direct_manager_warning': route.get('direct_manager_warning') or '',
            'recipients': route.get('recipients') or [],
            'policy_label': route.get('policy_label') or 'Chỉ cần 1 người duyệt là đơn có hiệu lực',
            'can_submit_route': bool(preview.get('can_submit')),
            'route_missing_reasons': preview.get('missing_reasons') or [],
            'schedule': {
                'source': sched['source'],
                'source_label': sched['source_label'],
                'start_str': calc.get('schedule_start') or sched['start_str'],
                'end_str': calc.get('schedule_end') or sched['end_str'],
                'is_workday': bool(sched['is_workday']),
                'is_holiday': bool(sched['is_holiday']),
                'holiday_name': sched['holiday_name'],
                'is_rest_day': bool(sched['is_rest_day']),
            },
            'calculation': {
                'ok': bool(calc.get('ok')),
                'error': calc.get('error') or '',
                'field_id': calc.get('field_id') or '',
                'schedule_start': calc.get('schedule_start') or sched['start_str'],
                'expected_time': calc.get('expected_time') or (expected_time or ''),
                'late_minutes': int(calc.get('late_minutes') or 0),
                'is_retroactive': bool(calc.get('is_retroactive')),
                'schedule_note': calc.get('schedule_note') or '',
            },
            'overlap_error': overlap_error,
        }

    @api.model
    def tp_attendance_request_form_bootstrap(self, initial_date=None, handler_kind=None, request_id=None):
        """Unified bootstrap payload for the 2-step 'Tạo yêu cầu' modal inside Chấm công (all 8 types)."""
        company = self.env.company
        user = self.env.user
        emp = self._tp_own_employee(user, company)
        dept = emp.sudo().department_id if emp else False
        today = fields.Date.context_today(user)
        base_date = fields.Date.from_string(initial_date) if initial_date else today

        # Load active attendance types keyed by handler_kind
        types_by_handler = {}
        for hk, code in ATTENDANCE_TYPE_CODE_BY_HANDLER.items():
            rtype = self._tp_ensure_attendance_type(code)
            if not rtype:
                rtype = self.env['tp.request.type'].sudo().search([
                    ('handler_kind', '=', hk),
                    ('active', '=', True),
                    ('company_id', 'in', [False, company.id]),
                ], order='company_id desc, id asc', limit=1)
            if rtype and rtype._tp_user_can_submit(user, employee=emp):
                types_by_handler[hk] = rtype

        # Single canonical route preview (identical across all 8 attendance request types per DEC-081)
        sample_type = next(iter(types_by_handler.values()), None)
        route_preview = (
            sample_type._tp_resolve_route_preview(user, company=company, employee=emp)
            if sample_type else {'can_submit': False, 'missing_reasons': ['Chưa có loại yêu cầu chấm công nào đang hoạt động.'], 'route': {}}
        )
        route = route_preview.get('route') or {}

        groups = []
        for grp in ATTENDANCE_TYPE_GROUPS:
            cards = []
            for hk in grp['handlers']:
                rt = types_by_handler.get(hk)
                if not rt:
                    continue
                cards.append({
                    'id': rt.id,
                    'code': rt.code,
                    'name': rt.name,
                    'handler_kind': hk,
                    'short_desc': ATTENDANCE_TYPE_SHORT_DESC.get(hk, rt.description or ''),
                    'icon': rt.icon or 'assignment',
                    'color': rt.color or '#2563EB',
                    'require_attachment': bool(rt.require_attachment),
                    'allow_attachment': bool(rt.allow_attachment),
                })
            if cards:
                groups.append({'key': grp['key'], 'label': grp['label'], 'items': cards})

        sched = resolve_employee_effective_day_schedule(self.env, emp, company, base_date)
        projects = self.env['project.project'].search([('tp_managed', '=', True)], order='name', limit=200)
        project_opts = [{'id': p.id, 'name': f'{p.tp_code} · {p.name}' if p.tp_code else p.name} for p in projects]

        existing = None
        if request_id:
            rec = self.browse(int(request_id)).exists()
            if rec:
                rec.check_access('write')
                if rec.requester_user_id == user and rec.approval_state in ('draft', 'returned'):
                    existing = {
                        'id': rec.id,
                        'code': rec.code,
                        'version': rec.version,
                        'approval_state': rec.approval_state,
                        'return_reason': rec.return_reason or '',
                        'handler_kind': rec.handler_kind,
                        'type_id': rec.type_id.id,
                        'title': rec.title or '',
                        'description': rec.description or '',
                        'project_id': rec.project_id.id or False,
                        'leave_kind': rec.leave_kind or 'annual',
                        'leave_unit': rec.leave_unit or 'full_day',
                        'leave_date_from': rec.leave_date_from.isoformat() if rec.leave_date_from else '',
                        'leave_date_to': rec.leave_date_to.isoformat() if rec.leave_date_to else '',
                        'leave_handover_employee_id': rec.leave_handover_employee_id.id or False,
                        'leave_handover_note': rec.leave_handover_note or '',
                        'late_date': rec.late_date.isoformat() if rec.late_date else '',
                        'late_expected_time': rec.late_expected_time or '',
                        'early_date': rec.early_date.isoformat() if rec.early_date else '',
                        'early_expected_time': rec.early_expected_time or '',
                        'att_supplement_kind': rec.att_supplement_kind or 'missing_out',
                        'att_work_date': rec.att_work_date.isoformat() if rec.att_work_date else '',
                        'att_requested_in': f'{int(rec.att_requested_in):02d}:{round((rec.att_requested_in % 1) * 60):02d}' if rec.att_requested_in else '',
                        'att_requested_out': f'{int(rec.att_requested_out):02d}:{round((rec.att_requested_out % 1) * 60):02d}' if rec.att_requested_out else '',
                        'trip_kind': rec.trip_kind or 'business_trip',
                        'trip_destination': rec.trip_destination or '',
                        'trip_transport': rec.trip_transport or '',
                        'ot_date': rec.ot_date.isoformat() if rec.ot_date else '',
                        'ot_time_from': rec.ot_time_from or '',
                        'ot_time_to': rec.ot_time_to or '',
                        'ot_work_content': rec.ot_work_content or '',
                        'swap_kind': rec.swap_kind or 'shift_swap',
                        'swap_from_date': rec.swap_from_date.isoformat() if rec.swap_from_date else '',
                        'swap_to_date': rec.swap_to_date.isoformat() if rec.swap_to_date else '',
                        'swap_from_shift': rec.swap_from_shift or '',
                        'swap_to_shift': rec.swap_to_shift or '',
                        'attachments': [{
                            'id': a.id, 'name': a.name, 'file_size': a.file_size or 0,
                            'download_url': f'/tp_request/attachment/{a.id}',
                        } for a in rec.attachment_ids.sudo() if a.res_model == 'tp.request' and a.res_id == rec.id],
                    }

        return {
            'today': today.isoformat(),
            'initial_date': base_date.isoformat(),
            'initial_handler_kind': (existing['handler_kind'] if existing else (handler_kind or '')),
            'existing': existing,
            'employee': {
                'id': emp.id if emp else False,
                'name': emp.sudo().name if emp else user.name,
                'code': emp.sudo().tp_employee_code if emp else '',
                'department_id': dept.id if dept else False,
                'department_name': dept.sudo().name if dept else 'Chưa khai báo',
                'is_virtual_dept': bool(dept and getattr(dept.sudo(), 'tp_department_kind', '') == 'virtual'),
            },
            'direct_manager': route.get('direct_manager'),
            'direct_manager_state': route.get('direct_manager_state') or 'missing',
            'direct_manager_source': route.get('direct_manager_source') or 'missing',
            'direct_manager_source_label': route.get('direct_manager_source_label') or dict(DIRECT_MANAGER_SOURCES).get('missing'),
            'direct_manager_warning': route.get('direct_manager_warning') or '',
            'hr_contact_guidance': route.get('hr_contact_guidance') or '',
            'has_valid_direct_manager': bool(route.get('has_valid_direct_manager')),
            'recipients': route.get('recipients') or [],
            'policy_label': route.get('policy_label') or 'Chỉ cần 1 người duyệt là đơn có hiệu lực',
            'can_submit_route': bool(route_preview.get('can_submit')),
            'route_missing_reasons': route_preview.get('missing_reasons') or [],
            'groups': groups,
            'schedule': {
                'source': sched['source'],
                'source_label': sched['source_label'],
                'start_str': sched['start_str'],
                'end_str': sched['end_str'],
                'half_day_configured': bool(sched['half_day_configured']),
                'missing_half_day_reason': sched['missing_half_day_reason'],
                'morning_window': f"{sched['morning_window'][0]:g}h–{sched['morning_window'][1]:g}h" if sched['morning_window'] else '',
                'afternoon_window': f"{sched['afternoon_window'][0]:g}h–{sched['afternoon_window'][1]:g}h" if sched['afternoon_window'] else '',
            },
            'options': {
                'leave_kinds': [{'key': k, 'label': v} for k, v in LEAVE_KINDS],
                'leave_units': [{'key': k, 'label': v} for k, v in LEAVE_UNITS],
                'att_supplement_kinds': [{'key': k, 'label': v} for k, v in ATT_SUPPLEMENT_KINDS],
                'trip_kinds': [{'key': k, 'label': v} for k, v in TRIP_KINDS],
                'swap_kinds': [{'key': k, 'label': v} for k, v in SWAP_KINDS],
                'handover_employees': self._tp_safe_handover_colleagues(company, exclude_emp_id=emp.id if emp else 0),
                'projects': project_opts,
            },
            'policy_notes': {
                'leave_balance': 'Hệ thống hiện chưa thiết lập quỹ số dư phép năm và chính sách nghỉ theo giờ; đơn nghỉ theo ngày/buổi hoạt động đầy đủ và đồng bộ lên bảng công.',
                'overtime_pay': 'Hệ thống ghi nhận thời gian được phép tăng ca và đối chiếu giờ chấm công thực tế; chưa áp dụng hệ số hoặc đơn giá lương tăng ca.',
                'business_trip': 'Đơn công tác / làm việc ngoài văn phòng được duyệt sẽ ghi nhận căn cứ công tác trên bảng công mà không tự tạo giờ chấm máy giả.',
            },
        }

    @api.model
    def tp_attendance_request_preview(self, handler_kind, params=None):
        """Live backend calculation & validation preview for any of the 8 attendance request types."""
        params = dict(params or {})
        company = self.env.company
        user = self.env.user
        emp = self._tp_own_employee(user, company)
        dept = emp.sudo().department_id if emp else False
        req_id = int(params.get('request_id') or 0)
        checker = self.new({'company_id': company.id, 'requester_user_id': user.id})

        if handler_kind == 'leave_request':
            d_from = fields.Date.from_string(params['leave_date_from']) if params.get('leave_date_from') else None
            d_to = fields.Date.from_string(params['leave_date_to']) if params.get('leave_date_to') else d_from
            unit = params.get('leave_unit') or 'full_day'
            if unit != 'full_day' and d_from:
                d_to = d_from
            calc = compute_leave_workdays(self.env, company, dept, d_from, d_to, unit) if (d_from and d_to) else {'ok': False, 'error': ''}
            ov = checker._tp_check_leave_overlap(emp, d_from, d_to, unit, working_dates=calc.get('working_dates'), exclude_id=req_id) if calc.get('ok') else ''
            return {
                'ok': bool(calc.get('ok') and not ov),
                'calculation': {
                    'ok': bool(calc.get('ok')),
                    'error': calc.get('error') or '',
                    'days_count': calc.get('days_count') or 0.0,
                    'duration_hours': calc.get('duration_hours') or 0.0,
                    'session_window': calc.get('session_window') or '',
                    'working_dates': calc.get('working_dates') or [],
                    'excluded_dates': calc.get('excluded_dates') or [],
                },
                'overlap_error': ov,
            }

        if handler_kind == 'late_arrival':
            d_late = fields.Date.from_string(params['late_date']) if params.get('late_date') else None
            calc = compute_late_arrival_details(self.env, emp, company, d_late, params.get('late_expected_time') or '', exclude_request_id=req_id or None) if d_late else {'ok': False, 'error': ''}
            ov = checker._tp_check_late_overlap(
                emp, d_late, expected_time=calc.get('expected_time') or params.get('late_expected_time') or '', exclude_id=req_id,
            ) if d_late else ''
            return {
                'ok': bool(calc.get('ok') and not ov),
                'calculation': {
                    'ok': bool(calc.get('ok')),
                    'error': calc.get('error') or '',
                    'schedule_start': calc.get('schedule_start') or '',
                    'schedule_end': calc.get('schedule_end') or '',
                    'expected_time': calc.get('expected_time') or '',
                    'late_minutes': int(calc.get('late_minutes') or 0),
                    'is_retroactive': bool(calc.get('is_retroactive')),
                    'schedule_note': calc.get('schedule_note') or '',
                },
                'overlap_error': ov,
            }

        if handler_kind == 'early_leave':
            d_early = fields.Date.from_string(params['early_date']) if params.get('early_date') else None
            calc = compute_early_leave_details(self.env, emp, company, d_early, params.get('early_expected_time') or '', exclude_request_id=req_id or None) if d_early else {'ok': False, 'error': ''}
            ov = checker._tp_check_early_overlap(
                emp, d_early, expected_time=calc.get('expected_time') or params.get('early_expected_time') or '', exclude_id=req_id,
            ) if d_early else ''
            return {
                'ok': bool(calc.get('ok') and not ov),
                'calculation': {
                    'ok': bool(calc.get('ok')),
                    'error': calc.get('error') or '',
                    'schedule_start': calc.get('schedule_start') or '',
                    'schedule_end': calc.get('schedule_end') or '',
                    'expected_time': calc.get('expected_time') or '',
                    'early_minutes': int(calc.get('early_minutes') or 0),
                    'is_retroactive': bool(calc.get('is_retroactive')),
                    'schedule_note': calc.get('schedule_note') or '',
                },
                'overlap_error': ov,
            }

        if handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            d_work = fields.Date.from_string(params['att_work_date']) if params.get('att_work_date') else None
            cur_in, cur_out = self._tp_recorded_day_clocks(company, emp, d_work) if d_work else ('', '')
            today = fields.Date.context_today(user)
            err = ''
            if d_work and d_work > today:
                err = 'Không thể đề nghị bổ sung hoặc điều chỉnh công cho ngày chưa đến.'
            ov = ''
            if d_work and emp:
                pending_corr = self.env['tp.hr.attendance.correction'].sudo().search([
                    ('employee_id', '=', emp.id),
                    ('work_date', '=', d_work),
                    ('state', '=', 'submitted'),
                ], limit=1)
                if pending_corr and (not req_id or pending_corr.tp_request_id.id != req_id):
                    ov = f'Ngày {format_date_vn(d_work)} đã có phiếu {pending_corr.name} đang chờ duyệt.'
                if not ov:
                    ov = checker._tp_check_cross_attendance_conflict(
                        emp, {d_work}, handler_kind, exclude_id=req_id,
                    )
            return {
                'ok': not bool(err or ov),
                'calculation': {
                    'ok': not bool(err),
                    'error': err,
                    'current_in': cur_in,
                    'current_out': cur_out,
                },
                'overlap_error': ov,
            }

        if handler_kind == 'business_trip':
            d_from = fields.Date.from_string(params['leave_date_from']) if params.get('leave_date_from') else None
            d_to = fields.Date.from_string(params['leave_date_to']) if params.get('leave_date_to') else d_from
            calc = compute_business_trip_details(self.env, company, dept, d_from, d_to) if (d_from and d_to) else {'ok': False, 'error': ''}
            ov = checker._tp_check_business_trip_overlap(emp, d_from, d_to, exclude_id=req_id) if calc.get('ok') else ''
            return {
                'ok': bool(calc.get('ok') and not ov),
                'calculation': {
                    'ok': bool(calc.get('ok')),
                    'error': calc.get('error') or '',
                    'days_count': calc.get('days_count') or 0.0,
                    'working_dates': calc.get('working_dates') or [],
                },
                'overlap_error': ov,
            }

        if handler_kind == 'overtime_request':
            d_ot = fields.Date.from_string(params['ot_date']) if params.get('ot_date') else None
            calc = compute_overtime_details(
                self.env, emp, company, d_ot, params.get('ot_time_from') or '', params.get('ot_time_to') or '',
                exclude_request_id=req_id or None,
            ) if d_ot else {'ok': False, 'error': ''}
            ov = checker._tp_check_overtime_overlap(emp, d_ot, calc.get('time_from'), calc.get('time_to'), exclude_id=req_id) if calc.get('ok') else ''
            return {
                'ok': bool(calc.get('ok') and not ov),
                'calculation': {
                    'ok': bool(calc.get('ok')),
                    'error': calc.get('error') or '',
                    'planned_minutes': int(calc.get('planned_minutes') or 0),
                    'planned_hours': float(calc.get('planned_hours') or 0.0),
                    'day_kind_note': calc.get('day_kind_note') or '',
                },
                'overlap_error': ov,
            }

        if handler_kind == 'shift_swap':
            d_from = fields.Date.from_string(params['swap_from_date']) if params.get('swap_from_date') else None
            d_to = fields.Date.from_string(params['swap_to_date']) if params.get('swap_to_date') else None
            calc = compute_shift_swap_details(
                self.env, emp, company, params.get('swap_kind') or 'shift_swap',
                d_from, d_to, params.get('swap_from_shift') or '', params.get('swap_to_shift') or '',
                exclude_request_id=req_id or None,
            ) if (d_from and d_to) else {'ok': False, 'error': ''}
            ov = checker._tp_check_shift_swap_overlap(emp, d_from, d_to, exclude_id=req_id) if calc.get('ok') else ''
            return {
                'ok': bool(calc.get('ok') and not ov),
                'calculation': {
                    'ok': bool(calc.get('ok')),
                    'error': calc.get('error') or '',
                    'from_shift': calc.get('from_shift') or '',
                    'to_shift': calc.get('to_shift') or '',
                    'same_day': bool(calc.get('same_day')),
                },
                'overlap_error': ov,
            }

        return {'ok': False, 'calculation': {'ok': False, 'error': 'Loại yêu cầu không hợp lệ.'}}

    # ------------------------------------------------------------------ Attendance-Scoped List, Counts & Menu Gate
    @api.model
    def _tp_user_attendance_approval_capabilities(self, user=None, company=None):
        """Determine whether caller can see 'Cần tôi duyệt' & 'Đã xử lý' in Chấm công (DEC-081 §1 & §11)."""
        user = user or self.env.user
        company = company or self.env.company
        is_sys = is_original_admin_user(user, company=company)
        is_live_adm = is_live_admin_user(user, company=company)

        # Check if user is direct manager of >=1 active employee or manager of >=1 active department
        own_emp = self._tp_own_employee(user, company)
        has_reports = False
        if own_emp:
            has_reports = bool(self.env['hr.employee'].sudo().search_count([
                ('company_id', '=', company.id),
                ('active', '=', True),
                ('parent_id', '=', own_emp.id),
                ('id', '!=', own_emp.id),
            ]))
            if not has_reports:
                has_reports = bool(self.env['hr.department'].sudo().search_count([
                    ('company_id', '=', company.id),
                    ('active', '=', True),
                    ('manager_id', '=', own_emp.id),
                ]))

        pending_live = self._tp_live_attendance_to_approve_ids(user=user, company=company)
        has_handled = bool(self.env['tp.request'].search_count([
            ('company_id', '=', company.id),
            ('handler_kind', 'in', ATTENDANCE_HANDLER_KINDS),
            ('approval_state', '!=', 'draft'),
            '|', ('step_ids.decided_by_id', '=', user.id), ('all_approver_ids', 'in', [user.id]),
        ]))
        can_see_to_approve = bool(is_sys or has_reports or bool(pending_live))
        # Business Admin without direct reports / handled attendance requests does NOT get extra scope (§11)
        can_see_processed = bool(can_see_to_approve or has_handled)
        return {
            'is_system_admin': is_sys,
            'is_live_admin': is_live_adm,
            'has_direct_reports': has_reports,
            'pending_to_approve_ids': pending_live,
            'can_see_to_approve': can_see_to_approve,
            'can_see_processed': can_see_processed,
        }

    @api.model
    def _tp_live_attendance_to_approve_ids(self, user=None, company=None):
        """Return IDs of pending attendance requests caller is LIVE-authorized to decide right now (all 8 types)."""
        return self._tp_live_to_approve_ids(
            user=user,
            company=company,
            handler_kinds=ATTENDANCE_HANDLER_KINDS,
        )

    @api.model
    def tp_attendance_request_counts(self):
        """Live badge counts & menu/tab visibility flags for Chấm công -> Yêu cầu."""
        uid = self.env.uid
        company = self.env.company
        caps = self._tp_user_attendance_approval_capabilities(self.env.user, company)
        mine_pending = self.search_count([
            ('company_id', '=', company.id),
            ('handler_kind', 'in', ATTENDANCE_HANDLER_KINDS),
            ('requester_user_id', '=', uid),
            ('approval_state', '=', 'pending'),
        ])
        mine_returned = self.search_count([
            ('company_id', '=', company.id),
            ('handler_kind', 'in', ATTENDANCE_HANDLER_KINDS),
            ('requester_user_id', '=', uid),
            ('approval_state', '=', 'returned'),
        ])
        to_approve_cnt = len(caps['pending_to_approve_ids'])
        badge_count = to_approve_cnt
        return {
            'to_approve': to_approve_cnt,
            'mine_pending': mine_pending,
            'mine_returned': mine_returned,
            'badge_count': badge_count,
            'can_see_to_approve': caps['can_see_to_approve'],
            'can_see_processed': caps['can_see_processed'],
            'is_system_admin': caps['is_system_admin'],
        }

    @api.model
    def tp_attendance_requests_data(self, mode='mine', params=None):
        """Server-filtered, paginated list of attendance requests inside Chấm công (single source: tp.request)."""
        params = params or {}
        uid = self.env.uid
        company = self.env.company
        caps = self._tp_user_attendance_approval_capabilities(self.env.user, company)

        eff_mode = mode if mode in ('mine', 'to_approve', 'processed', 'company') else 'mine'
        if eff_mode == 'company' and not caps['is_system_admin']:
            raise AccessError(_('Chỉ Admin hệ thống mới được giám sát toàn bộ đơn chấm công toàn công ty.'))
        if eff_mode == 'to_approve' and not caps['can_see_to_approve']:
            return {
                'mode': eff_mode, 'rows': [], 'total': 0, 'page': 1, 'page_size': 20, 'page_count': 1,
                'counts': self.tp_attendance_request_counts(),
                'filter_options': {'departments': [], 'employees': [], 'approvers': []},
                'status_counts': {},
                'can_company_monitor': caps['is_system_admin'],
            }

        base_dom = [
            ('company_id', '=', company.id),
            ('handler_kind', 'in', ATTENDANCE_HANDLER_KINDS),
        ]
        if eff_mode == 'mine':
            mode_dom = [('requester_user_id', '=', uid)]
        elif eff_mode == 'to_approve':
            mode_dom = [('id', 'in', caps['pending_to_approve_ids'] or [0])]
        elif eff_mode == 'processed':
            # Requests caller decided OR participated in that already have a decision (so ANY/OR peers see result!)
            dec_req_ids = self.env['tp.request.step.decision'].sudo().search([
                ('user_id', '=', uid),
                ('decision', 'in', ('approved', 'returned', 'rejected')),
            ]).mapped('request_id').ids
            mode_dom = [
                ('approval_state', 'in', ('approved', 'rejected', 'returned', 'withdrawn', 'invalidated')),
                '|', ('step_ids.decided_by_id', '=', uid),
                '|', ('id', 'in', dec_req_ids),
                ('all_approver_ids', 'in', [uid]),
            ]
        else:  # company supervision for System Admin
            mode_dom = [('approval_state', '!=', 'draft')]

        scope_dom = list(base_dom) + list(mode_dom)

        # Compute status badge counts BEFORE applying status tab filter
        status_counts = {}
        if eff_mode in ('mine', 'processed', 'company'):
            grouped = self._read_group(scope_dom, ['approval_state'], ['__count'])
            raw_map = dict(grouped)
            status_counts = {
                'all': sum(raw_map.values()),
                'draft': raw_map.get('draft', 0),
                'pending': raw_map.get('pending', 0),
                'approved': raw_map.get('approved', 0),
                'returned': raw_map.get('returned', 0),
                'rejected': raw_map.get('rejected', 0),
                'withdrawn_cancelled': raw_map.get('withdrawn', 0) + raw_map.get('invalidated', 0),
            }

        dom = list(scope_dom)

        # Filter: handler_kind (leave_request | late_arrival | attendance_correction)
        hk = (params.get('handler_kind') or '').strip()
        if hk and hk in ATTENDANCE_HANDLER_KINDS:
            dom.append(('handler_kind', '=', hk))

        # Filter: status tab / dropdown
        st = (params.get('status') or '').strip()
        if st and st != 'all':
            if st == 'withdrawn_cancelled':
                dom.append(('approval_state', 'in', ('withdrawn', 'invalidated')))
            elif st in ('draft', 'pending', 'approved', 'returned', 'rejected', 'withdrawn', 'invalidated'):
                dom.append(('approval_state', '=', st))

        # Filter: department_id (only in non-mine modes)
        dept_id = int(params.get('department_id') or 0)
        if dept_id and eff_mode != 'mine':
            dom.append(('department_id', '=', dept_id))

        # Filter: employee / requester_user_id (only in non-mine modes)
        req_uid = int(params.get('requester_user_id') or 0)
        if req_uid and eff_mode != 'mine':
            dom.append(('requester_user_id', '=', req_uid))

        # Filter: approver / processor
        dec_uid = int(params.get('approver_user_id') or 0)
        if dec_uid:
            dom.append(('step_ids.decided_by_id', '=', dec_uid))

        # Filter: date range across all 8 attendance request types
        d_from_raw = (params.get('date_from') or '').strip()
        d_to_raw = (params.get('date_to') or '').strip()
        if d_from_raw or d_to_raw:
            d_from = fields.Date.from_string(d_from_raw) if d_from_raw else None
            d_to = fields.Date.from_string(d_to_raw) if d_to_raw else None
            if d_from and d_to and d_to < d_from:
                raise UserError(_('Ngày bắt đầu lọc không được sau ngày kết thúc.'))
            leave_t = [('handler_kind', 'in', ('leave_request', 'business_trip'))]
            late_t = [('handler_kind', '=', 'late_arrival')]
            early_t = [('handler_kind', '=', 'early_leave')]
            att_t = [('handler_kind', 'in', ATTENDANCE_BRIDGE_HANDLER_KINDS)]
            ot_t = [('handler_kind', '=', 'overtime_request')]
            swap_from_t = [('handler_kind', '=', 'shift_swap')]
            swap_to_t = [('handler_kind', '=', 'shift_swap')]
            if d_from:
                leave_t.append(('leave_date_to', '>=', d_from))
                late_t.append(('late_date', '>=', d_from))
                early_t.append(('early_date', '>=', d_from))
                att_t.append(('att_work_date', '>=', d_from))
                ot_t.append(('ot_date', '>=', d_from))
                swap_from_t.append(('swap_from_date', '>=', d_from))
                swap_to_t.append(('swap_to_date', '>=', d_from))
            if d_to:
                leave_t.append(('leave_date_from', '<=', d_to))
                late_t.append(('late_date', '<=', d_to))
                early_t.append(('early_date', '<=', d_to))
                att_t.append(('att_work_date', '<=', d_to))
                ot_t.append(('ot_date', '<=', d_to))
                swap_from_t.append(('swap_from_date', '<=', d_to))
                swap_to_t.append(('swap_to_date', '<=', d_to))
            dom.extend(list(
                Domain(leave_t) | Domain(late_t) | Domain(early_t)
                | Domain(att_t) | Domain(ot_t) | Domain(swap_from_t) | Domain(swap_to_t),
            ))

        # Filter: search (Vietnamese tone-insensitive on code, title, requester name/code)
        search_q = (params.get('search') or '').strip()
        recs_all = self.search(dom, order='submitted_at desc, create_date desc, id desc')
        if search_q:
            needle = fold_text(search_q)
            recs_all = recs_all.filtered(
                lambda r: needle in fold_text(f'{r.code} {r.title} {r.requester_name_snap} {r.requester_code_snap} {r.department_name_snap}'),
            )

        total = len(recs_all)
        page_size = int(params.get('page_size') or 20)
        if page_size not in (10, 20, 50, 100):
            page_size = 20
        page_count = max(1, -(-total // page_size))
        page = min(max(1, int(params.get('page') or 1)), page_count)
        page_recs = recs_all[(page - 1) * page_size:page * page_size]

        bm_ids = set(self.env['tp.request.bookmark'].search([
            ('user_id', '=', uid), ('request_id', 'in', page_recs.ids),
        ]).mapped('request_id').ids)
        rows = page_recs._tp_prefetch_serialize_rows(bookmarked_ids=bm_ids)
        live_approve_set = set(caps['pending_to_approve_ids'])
        for row, rec in zip(rows, page_recs, strict=True):
            row['can_approve'] = rec.id in live_approve_set
            row['can_edit'] = bool(
                rec.requester_user_id.id == uid
                and rec.approval_state in ('draft', 'returned'),
            )
            row['can_withdraw'] = bool(
                rec.requester_user_id.id == uid
                and rec.approval_state in ('draft', 'pending', 'returned')
                and rec.type_id.allow_withdraw,
            )
            row['can_invalidate'] = bool(
                caps['is_system_admin']
                and rec.approval_state == 'approved'
                and rec.requester_user_id.id != uid
                and rec.handler_kind in ATTENDANCE_HANDLER_KINDS
                and not rec._tp_invalidation_block_reason(),
            )

        # Build strictly permission-scoped filter options from records ALREADY in caller's authorized scope_dom
        filter_options = {'departments': [], 'employees': [], 'approvers': []}
        if eff_mode != 'mine':
            scoped_recs = self.search(scope_dom, limit=1000)
            dept_map = {}
            emp_map = {}
            appr_map = {}
            for r in scoped_recs:
                if r.department_id:
                    dept_map[r.department_id.id] = r.department_id.sudo().name
                if r.requester_user_id:
                    emp_map[r.requester_user_id.id] = (r.requester_name_snap or r.requester_user_id.sudo().name)
                for st_rec in r.step_ids:
                    if st_rec.decided_by_id:
                        appr_map[st_rec.decided_by_id.id] = st_rec.decided_by_id.sudo().name
            filter_options = {
                'departments': [{'id': k, 'name': v} for k, v in sorted(dept_map.items(), key=lambda x: x[1].casefold())],
                'employees': [{'id': k, 'name': v} for k, v in sorted(emp_map.items(), key=lambda x: x[1].casefold())],
                'approvers': [{'id': k, 'name': v} for k, v in sorted(appr_map.items(), key=lambda x: x[1].casefold())],
            }

        return {
            'mode': eff_mode,
            'rows': rows,
            'total': total,
            'page': page,
            'page_size': page_size,
            'page_count': page_count,
            'counts': self.tp_attendance_request_counts(),
            'status_counts': status_counts,
            'filter_options': filter_options,
            'can_company_monitor': caps['is_system_admin'],
        }


# ------------------------------------------------------------------ Reconciliation Hooks on HR Changes
class HrEmployeeAttendanceReconcile(models.Model):
    _inherit = 'hr.employee'

    def write(self, vals):
        res = super().write(vals)
        if set(vals) & {'parent_id', 'department_id', 'active'}:
            if 'tp.request' in self.env:
                self.env['tp.request']._tp_reconcile_pending_attendance_approvers(
                    self.ids, reason='Cập nhật hồ sơ nhân sự',
                )
        return res


class HrVersionAttendanceReconcile(models.Model):
    _inherit = 'hr.version'

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        if 'tp.request' in self.env:
            emp_ids = [r.employee_id.id for r in records if r.employee_id and r.department_id]
            if emp_ids:
                self.env['tp.request']._tp_reconcile_pending_attendance_approvers(
                    emp_ids, reason='Điều chuyển phòng ban',
                )
        return records

    def write(self, vals):
        res = super().write(vals)
        if 'department_id' in vals and 'tp.request' in self.env:
            emp_ids = self.mapped('employee_id').ids
            if emp_ids:
                self.env['tp.request']._tp_reconcile_pending_attendance_approvers(
                    emp_ids, reason='Điều chuyển phòng ban',
                )
        return res


class HrDepartmentAttendanceReconcile(models.Model):
    _inherit = 'hr.department'

    def write(self, vals):
        res = super().write(vals)
        if 'manager_id' in vals and 'tp.request' in self.env:
            emp_ids = self.env['hr.employee'].sudo().search([
                ('department_id', 'in', self.ids), ('active', '=', True),
            ]).ids
            if emp_ids:
                self.env['tp.request']._tp_reconcile_pending_attendance_approvers(
                    emp_ids, reason='Cập nhật trưởng phòng',
                )
        return res


class IrUiMenuAttendanceRequests(models.Model):
    _inherit = 'ir.ui.menu'

    def _visible_menu_ids(self, debug=False):
        visible = set(super()._visible_menu_ids(debug=debug))
        if self.env.su:
            return visible
        # Gate 'Cần tôi duyệt' & 'Đã xử lý' inside Chấm công strictly to accounts with scope
        menu_approve = self.env.ref('tp_request.menu_att_req_to_approve', raise_if_not_found=False)
        menu_processed = self.env.ref('tp_request.menu_att_req_processed', raise_if_not_found=False)
        if not menu_approve and not menu_processed:
            return visible
        if (menu_approve and menu_approve.id in visible) or (menu_processed and menu_processed.id in visible):
            caps = self.env['tp.request']._tp_user_attendance_approval_capabilities(self.env.user, self.env.company)
            if menu_approve and not caps['can_see_to_approve']:
                visible.discard(menu_approve.id)
            if menu_processed and not caps['can_see_processed']:
                visible.discard(menu_processed.id)
        return visible
