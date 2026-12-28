"""Overview, sheet, person detail and own attendance (HR-ATTENDANCE-SIMPLE-002, DEC-055/056, ENTI-ATTENDANCE-002).

All screens read the same PostgreSQL data through ``_tp_presence``: canonical day summaries (ENTI API first,
approved corrections on top, older Excel imports as history), mapped device events and, only for days ENTI never
covered, the machine late totals per Excel source period. One main state per person and day and one meaning for
every figure (``attendance_figures``); nothing is invented — no 17:00 out, no leave from an empty cell, no 0 for
an unknown late value, and one punch is never an absence.
"""
import base64
import json
import logging
from collections import defaultdict
from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .attendance_common import (
    DEFAULT_TZ,
    GATEWAY_HEARTBEAT_STALE_SECONDS,
    HR_MANAGER,
    is_correction_admin,
    local_now,
    local_today,
    utc_to_local,
)
from .attendance_correction import clock_label, out_label
from .attendance_export import (
    build_attendance_book,
    compose_day_note_entries,
    export_late_totals,
    person_note,
    worked_days_count,
)
from .attendance_figures import (
    ATTENTION,
    GROUP_HINTS,
    GROUP_KEYS,
    GROUP_LABELS,
    NO_HALF_DAY,
    STATUS_ORDER,
    UNDRAWN,
    UNKNOWN_REASONS,
    absence_total,
    class_date,
    clock_has_seconds,
    daily_late,
    day_group,
    distribution,
    fold_text,
    group_counts,
    late_of,
    late_text,
    late_total,
    no_punch_state,
    parse_hours,
    recent_marks,
    week_of,
)
from .attendance_logic import (
    MINE_STATE_FILTERS,
    MINE_WEEKDAY_FILTERS,
    PRESENCE,
    WEEKDAY_FULL_LABELS,
    WEEKDAY_LABELS,
    dates_between,
    day_label,
    filter_mine_rows,
    mine_row_status,
    period_range,
    presence_from_day,
    presence_from_events,
    short_range,
    summarize_mine_rows,
)

PAGE_SIZES = (10, 20, 50, 100)
MAX_RANGE_DAYS = 62
_logger = logging.getLogger(__name__)
SHEET_MODES = ('day', 'week', 'month', 'range')
OVERVIEW_MODES = SHEET_MODES
LEAVE = 'leave'
LABELS = dict(PRESENCE, leave='Nghỉ đã xác nhận')
STATE_ORDER = STATUS_ORDER
TABLE_FILTERS = ('attention', 'all', 'late', *STATUS_ORDER)
SOURCE_LABELS = {
    'excel': 'Tổng hợp phiên vào-ra',
    'api': 'API máy chấm công',
    'enti': 'Lịch sử ENTI (đã ngừng đồng bộ)',
    'device': 'Máy chấm công trực tiếp (TPD)',
    'mixed': 'Máy chấm công trực tiếp + dữ liệu lịch sử',
    'none': 'Chưa có nguồn dữ liệu',
}
MINE_STATE_FILTER_LABELS = {
    'out_recorded': 'Đủ vào/ra',
    'working': 'Chờ ghi nhận giờ ra',
    'attention': 'Thiếu giờ / Cần kiểm tra',
    'missing_in': 'Thiếu giờ vào',
    'missing_out': 'Thiếu giờ ra',
    'review': 'Cần kiểm tra',
    'absent': 'Vắng theo lịch',
    'no_punch': 'Chưa chấm công',
    'rest': 'Nghỉ theo lịch',
    'no_source': 'Chưa có dữ liệu',
    'leave': 'Nghỉ đã xác nhận',
    'future': 'Ngày tương lai',
}
MINE_WEEKDAY_FILTER_LABELS = {
    'workdays': 'Thứ 2 – Thứ 6',
    'weekend': 'Thứ 7 – Chủ nhật',
    **{str(index): label for index, label in enumerate(WEEKDAY_FULL_LABELS)},
}
NO_LATE = 'Chưa có số liệu'
ENTI_LATE_NOTE = ''  # ATT-ENTI-NOTES-001: no source note on screens
NO_PUNCH_LATE_NOTE = 'Không có ngày có giờ chấm công trong kỳ'
RULE_NOTE = 'Đếm ngày vắng cả ngày theo quy tắc ca đã xác nhận; chưa tách buổi.'
DEFAULT_PLAN_NOTE = ('Chưa có quy tắc ca đã xác nhận: tạm coi Thứ 2 – Thứ 7 là ngày làm, giờ {hours}; '
                     'Chủ nhật là ngày nghỉ.')
STALE_AFTER = 600  # seconds without a successful ENTI read (during polling hours) before the strip warns
BG_STALE_AFTER = 2400  # seconds without a successful ENTI read outside fast hours before warning
RECENT_LIMIT = None
GROUP_PAGE_SIZES = (10, 20, 50, 100)
RECENT_TITLES = {
    'events': ('Chấm công gần nhất', 'Toàn bộ lượt chấm công trong ngày do nguồn ghi nhận, mới nhất ở trên.'),
    'daily': ('Chấm công gần nhất', 'Toàn bộ mốc chấm công trong ngày nguồn hiện cung cấp, mới nhất ở trên.'),
}


def range_label(start, end):
    """``09-15/11/2026``; the year is written once (twice only when the range crosses a year)."""
    label = short_range(start, end)
    return label if start.year != end.year else f'{label}/{end.year}'


def period_title(mode, start, end):
    if mode == 'day':
        return day_label(start)
    if mode == 'month':
        return f'Tháng {start:%m/%Y}'
    return range_label(start, end)


def _page(rows, params, default_size=100, sizes=PAGE_SIZES):
    size = int(params.get('page_size') or default_size)
    size = size if size in sizes else default_size
    count = max(1, -(-len(rows) // size))
    page = min(max(1, int(params.get('page') or 1)), count)
    return rows[(page - 1) * size:page * size], {'page': page, 'page_count': count, 'page_size': size, 'total': len(rows)}


def _stamp_ms(value):
    """Epoch milliseconds of a naive UTC datetime (for change highlighting in the browser)."""
    return int(value.replace(tzinfo=UTC).timestamp() * 1000) if value else 0


def _cell_can_delete(cell):
    """Display hint: True when the cell has recorded attendance data that a System Admin can delete."""
    return bool(
        cell and not cell.get('cleared') and cell.get('state') != 'future' and (
            cell.get('in') or cell.get('out') or cell.get('punches')
            or (cell.get('day_id') and cell.get('source') not in ('', 'enti', 'device'))
        ),
    )


def late_view(total):
    """One late answer for one person and exact range: the per-day sums when every day is known, else the honest
    partial value (known days only, plus how many days are unknown)."""
    extra_excused = {
        'has_excused': bool(total.get('has_excused')),
        'excused_minutes': total.get('excused_minutes'),
        'unexcused_minutes': total.get('unexcused_minutes'),
        'unexcused_count': total.get('unexcused_count'),
    }
    if total['state'] == 'exact' and total.get('real', True):
        return {'state': 'exact', 'count': total['count'], 'minutes': total['minutes'], 'text': '',
                'source': 'device', 'note': ENTI_LATE_NOTE, 'unknown': 0, **extra_excused}
    if total['state'] == 'exact':
        # Only days without any punch in the range: nobody can be late on them.
        return {'state': 'exact', 'count': 0, 'minutes': 0, 'text': '', 'source': '', 'unknown': 0,
                'note': NO_PUNCH_LATE_NOTE, **extra_excused}
    if total['state'] == 'partial':
        return {'state': 'partial', 'count': None, 'minutes': None, 'source': 'device', 'note': '',
                'unknown': total['unknown'], 'known_count': total['count'], 'known_minutes': total['minutes'],
                'text': f"{late_text(total)} · đã biết {total['count']} lần, {total['minutes']} phút", **extra_excused}
    return {'state': 'none', 'count': None, 'minutes': None, 'text': NO_LATE, 'source': '', 'note': '',
            'unknown': total['unknown'], 'has_excused': bool(total.get('has_excused')),
            'excused_minutes': None, 'unexcused_minutes': None, 'unexcused_count': None}


def _employee_value(employee, name):
    return employee[name] if name in employee._fields else False


class _Plan:
    """Working schedule and employment of the people in scope.

    A confirmed attendance rule decides working weekdays and the end of hours (a department rule wins over a
    company-wide one); without any confirmed rule Monday to Saturday are working days and the reference hours apply.
    Employment comes from the HR contract dates (no date = no limit).
    """

    def __init__(self, rules, employees, hours):
        self.rules = list(rules)
        self.department = {emp.id: emp.department_id for emp in employees}
        self.employment = {}
        for emp in employees:
            first = _employee_value(emp, 'first_contract_date') or _employee_value(emp, 'contract_date_start') or None
            last = _employee_value(emp, 'departure_date') or _employee_value(emp, 'contract_date_end') or None
            self.employment[emp.id] = (first, last)
        self.start_hour, self.default_end = hours
        self.has_rule = bool(self.rules)
        self._cache = {}

    def rule(self, employee_id, day):
        department = self.department.get(employee_id)
        key = (department.id if department else 0, day)
        if key not in self._cache:
            matched = [rule for rule in self.rules if rule.covers(day, department)]
            specific = [rule for rule in matched if rule.department_ids]
            self._cache[key] = (specific or matched or [None])[0]
        return self._cache[key]

    def scheduled(self, employee_id, day):
        rule = self.rule(employee_id, day)
        return bool(rule._weekday_on(day)) if rule else day.weekday() < 6

    def end_hour(self, employee_id, day):
        rule = self.rule(employee_id, day)
        return rule.end_hour if rule and rule.end_hour else self.default_end

    def employed(self, employee_id, day):
        first, last = self.employment.get(employee_id, (None, None))
        return (not first or day >= first) and (not last or day <= last)


class AttendanceDayOverview(models.Model):
    _inherit = 'tp.hr.attendance.day'

    # ------------------------------------------------------------- scope
    @api.model
    def _tp_now_utc(self):
        return fields.Datetime.now()

    @api.model
    def _tp_business_tz(self, company):
        if company:
            sources = self.env['tp.hr.attendance.source'].sudo().search([
                ('company_id', '=', company.id),
                ('kind', 'in', ('device_gateway', 'enti_api')),
            ])
            preferred = sources.filtered(lambda s: s.live_enabled and s.state != 'paused')[:1] or sources[:1]
            candidate = (preferred.timezone or '').strip() if preferred else ''
            if candidate:
                try:
                    ZoneInfo(candidate)
                    return candidate
                except Exception:
                    pass
        return DEFAULT_TZ

    @api.model
    def _tp_server_clock(self, company=None, now_utc=None, tz_name=None):
        """Return server-authoritative business clock metadata + local datetime + naive UTC instant."""
        tz_name = tz_name or self._tp_business_tz(company)
        zone = ZoneInfo(tz_name or DEFAULT_TZ)
        utc_raw = now_utc if now_utc is not None else self._tp_now_utc()
        utc_aware = utc_raw.replace(tzinfo=UTC) if utc_raw.tzinfo is None else utc_raw.astimezone(UTC)
        utc_naive = utc_aware.replace(tzinfo=None)
        local_dt = utc_aware.astimezone(zone)
        today = local_dt.date()
        next_day = today + timedelta(days=1)
        next_midnight_local = datetime.combine(next_day, time.min).replace(tzinfo=zone)
        now_ms = int(utc_aware.timestamp() * 1000)
        next_midnight_ms = int(next_midnight_local.astimezone(UTC).timestamp() * 1000)
        clock = {
            'tz': tz_name,
            'today': today.isoformat(),
            'now_iso': local_dt.isoformat(timespec='seconds'),
            'now_label': local_dt.strftime('%H:%M:%S %d/%m/%Y'),
            'now_ms': now_ms,
            'next_day': next_day.isoformat(),
            'next_midnight_iso': next_midnight_local.isoformat(timespec='seconds'),
            'next_midnight_ms': next_midnight_ms,
            'ms_until_next_day': max(0, next_midnight_ms - now_ms),
        }
        return clock, local_dt, utc_naive

    @api.model
    def _tp_period(self, params, modes=SHEET_MODES, today=None):
        mode = params.get('mode') if params.get('mode') in modes else 'day'
        if today is None:
            _clock, local_dt, _utc = self._tp_server_clock(self.env.company)
            today = local_dt.date()
        follow_current = bool(params.get('follow_current')) and mode != 'range'
        anchor = today if follow_current else (self._tp_parse_date(params.get('date')) or today)
        if mode == 'range':
            start, end = self._tp_parse_date(params.get('from')), self._tp_parse_date(params.get('to'))
            if not start or not end or end < start:
                raise UserError(self.env._('Khoảng ngày không hợp lệ.'))
            if (end - start).days >= MAX_RANGE_DAYS:
                raise UserError(self.env._('Chỉ xem tối đa %(days)s ngày một lần.', days=MAX_RANGE_DAYS))
            anchor = start
        else:
            start, end = period_range(mode, anchor)
        return mode, anchor, start, end, today

    @api.model
    def _tp_parse_unit_scope(self, company, raw_scope):
        """Parse optional unit_scope (''/'all' = whole ecosystem, 'mother' = mother company, '<sub_id>' = subsidiary)."""
        if raw_scope in (None, False, '', 'all'):
            return '', False
        if raw_scope == 'mother':
            return 'mother', False
        if 'tp.subsidiary' not in self.env:
            return '', False
        try:
            sub_id = int(raw_scope)
        except (TypeError, ValueError):
            return '', False
        if sub_id <= 0:
            return '', False
        sub = self.env['tp.subsidiary'].sudo(False).with_context(active_test=False).browse(sub_id).exists()
        if not sub or sub.company_id != company:
            return '', False
        return str(sub.id), sub

    @api.model
    def _tp_unit_options(self, company):
        """Unit dropdown options for Attendance board/overview."""
        mother_label = company.name or 'Tấn Phát'
        if 'tp.subsidiary' in self.env:
            from odoo.addons.tp_organization.models.subsidiary import mother_company_short_name
            mother_label = mother_company_short_name(company)
        options = [
            {'key': '', 'label': 'Tất cả hệ sinh thái'},
            {'key': 'mother', 'label': mother_label},
        ]
        if 'tp.subsidiary' in self.env:
            subs = self.env['tp.subsidiary'].sudo(False).search(
                [('company_id', '=', company.id), ('active', '=', True)],
                order='sequence, id',
            )
            for sub in subs:
                options.append({'key': str(sub.id), 'label': sub.name})
        return options

    @api.model
    def _tp_people(self, company, department_id=0, term='', start=None, end=None, unit_scope=''):
        """Active HR employees of the company in scope (the KPI denominator), in the HR drag order (department
        order, then employee order inside it); with a range, archived people who still have day data in it are
        appended for the sheet (flagged ``archived``)."""
        Public = self.env['hr.employee.public']
        scope_key, active_sub = self._tp_parse_unit_scope(company, unit_scope)
        has_sub_field = 'tp_subsidiary_id' in Public._fields
        domain = [('company_id', '=', company.id)]
        if has_sub_field:
            if scope_key == 'mother':
                domain.append(('tp_subsidiary_id', '=', False))
            elif active_sub:
                domain.append(('tp_subsidiary_id', '=', active_sub.id))
        if department_id:
            domain.append(('department_id', 'child_of', department_id))
        if term:
            domain += ['|', ('name', 'ilike', term), ('tp_employee_code', 'ilike', term)]
        found = Public.search(domain)
        rank = {}
        avatar_ver = {}
        has_avatar_ver = 'tp_avatar_version' in self.env['hr.employee']._fields
        real_avatar_ids = (
            self.env['hr.employee']._tp_real_avatar_ids(found.ids)
            if hasattr(self.env['hr.employee'], '_tp_real_avatar_ids')
            else set()
        )
        for emp in self.env['hr.employee'].sudo().browse(found.ids):
            department = emp.department_id
            rank[emp.id] = (not department, department.tp_sequence if department else 0, department.id or 0,
                            emp.sequence, emp.id)
            av = str(emp.tp_avatar_version or '') if has_avatar_ver else ''
            if not av and emp.write_date:
                av = str(int(emp.write_date.timestamp()))
            avatar_ver[emp.id] = av
        people = {}
        for emp in found.sorted(lambda record: rank.get(record.id, (True, 0, 0, 0, record.id))):
            dept = emp.department_id
            if dept:
                if not scope_key and hasattr(dept, 'tp_qualified_name'):
                    dept_name = (dept.tp_qualified_name() or '').strip()
                else:
                    dept_name = (dept.complete_name or dept.name or '').strip()
            else:
                dept_name = ''
            job_name = (emp.job_id.name or '').strip() if emp.job_id else ''
            job_title = (emp.job_title or '').strip()
            has_av = emp.id in real_avatar_ids
            av = avatar_ver.get(emp.id, '')
            people[emp.id] = {
                'id': emp.id, 'code': emp.tp_employee_code or '', 'name': emp.name or '',
                'department': dept_name, 'department_id': emp.department_id.id or False,
                'job': job_title or job_name, 'position': job_name or job_title,
                'has_avatar': has_av, 'avatar_version': av,
            }
        if start and end:
            day_domain = [('company_id', '=', company.id), ('work_date', '>=', start), ('work_date', '<=', end),
                          ('employee_id', 'not in', list(people))]
            if has_sub_field:
                if scope_key == 'mother':
                    day_domain.append(('employee_id.tp_subsidiary_id', '=', False))
                elif active_sub:
                    day_domain.append(('employee_id.tp_subsidiary_id', '=', active_sub.id))
            if department_id:
                day_domain.append(('department_id', 'child_of', department_id))
            if term:
                day_domain += ['|', ('employee_name', 'ilike', term), ('employee_code', 'ilike', term)]
            for day in self.search(day_domain, order='employee_code, employee_name, id'):
                d = day.department_id
                d_label = (
                    (d.tp_qualified_name() if (not scope_key and hasattr(d, 'tp_qualified_name')) else (d.complete_name or d.name))
                    if d else ''
                )
                people.setdefault(day.employee_id.id, {
                    'id': day.employee_id.id, 'code': day.employee_code or '', 'name': day.employee_name or '',
                    'department': d_label or '', 'department_id': day.department_id.id or False,
                    'job': '', 'position': '', 'archived': True})
        return people

    @api.model
    def _tp_leave_days(self, company, employee_ids, start, end):
        """``{(employee_id, date): info_dict}`` of approved leave / business trip (full & half-day), or ``None``."""
        has_hr_leave = 'hr.leave' in self.env
        has_tp_request = 'tp.request' in self.env
        if not has_hr_leave and not has_tp_request:
            return None
        ids = list(employee_ids)
        result = {}
        if not ids:
            return result

        def _merge_entry(key, unit, label, kind, req_info=None, trip_kind=''):
            cur = result.get(key)
            if not cur:
                result[key] = {
                    'unit': unit,
                    'label': label,
                    'handler_kind': kind,
                    'trip_kind': trip_kind,
                    'combined_halves': False,
                    'requests': [req_info] if req_info else [],
                }
                return
            if req_info and not any(r.get('id') == req_info.get('id') for r in cur['requests']):
                cur['requests'].append(req_info)
            if cur['unit'] == 'full_day' or unit == 'full_day' or (
                {cur['unit'], unit} == {'half_morning', 'half_afternoon'}
            ):
                prev_unit = cur['unit']
                cur['unit'] = 'full_day'
                if {prev_unit, unit} == {'half_morning', 'half_afternoon'}:
                    cur['combined_halves'] = True
                    cur['label'] = 'Nghỉ phép đã duyệt — cả ngày (sáng + chiều)'
                else:
                    cur['label'] = label
            else:
                cur['unit'] = unit
                cur['label'] = label
            if trip_kind:
                cur['trip_kind'] = trip_kind
            cur['handler_kind'] = kind

        if has_hr_leave:
            Leave = self.env['hr.leave'].sudo()
            start_dt = fields.Datetime.to_datetime(start) - timedelta(days=1)
            end_dt = fields.Datetime.to_datetime(end) + timedelta(days=2)
            for leave in Leave.search([
                ('employee_id', 'in', ids), ('state', '=', 'validate'),
                ('date_from', '<=', end_dt), ('date_to', '>=', start_dt),
            ]):
                first = utc_to_local(leave.date_from).date()
                last = utc_to_local(leave.date_to).date()
                for day in dates_between(max(first, start), min(last, end)):
                    _merge_entry((leave.employee_id.id, day), 'full_day', 'Nghỉ phép đã duyệt — cả ngày', 'hr_leave')

        if has_tp_request:
            Request = self.env['tp.request'].sudo()
            has_unit = 'leave_unit' in Request._fields
            has_detail = 'leave_workdays_detail_json' in Request._fields
            for req in Request.search([
                ('company_id', '=', company.id),
                ('requester_employee_id', 'in', ids),
                ('approval_state', '=', 'approved'),
                ('handler_kind', 'in', ('leave_request', 'business_trip')),
                ('leave_date_from', '!=', False),
                ('leave_date_to', '!=', False),
                ('leave_date_from', '<=', end),
                ('leave_date_to', '>=', start),
            ], order='approved_at asc, id asc'):
                unit = (req.leave_unit or 'full_day') if (has_unit and req.handler_kind == 'leave_request') else 'full_day'
                tk = ''
                if req.handler_kind == 'business_trip':
                    tk = getattr(req, 'trip_kind', 'business_trip') or 'business_trip'
                    label = 'Làm việc ngoài VP đã duyệt' if tk == 'onsite_work' else 'Công tác đã duyệt'
                elif unit == 'half_morning':
                    label = 'Nghỉ phép đã duyệt — buổi sáng'
                elif unit == 'half_afternoon':
                    label = 'Nghỉ phép đã duyệt — buổi chiều'
                else:
                    label = 'Nghỉ phép đã duyệt — cả ngày'

                target_days = []
                if has_detail and req.leave_workdays_detail_json:
                    try:
                        detail = json.loads(req.leave_workdays_detail_json)
                        for raw_d in detail.get('working_dates') or []:
                            parsed = fields.Date.from_string(raw_d)
                            if start <= parsed <= end:
                                target_days.append(parsed)
                    except (json.JSONDecodeError, TypeError, ValueError):
                        target_days = []
                if not target_days and not (has_detail and req.leave_workdays_detail_json):
                    first = max(req.leave_date_from, start)
                    last = min(req.leave_date_to, end)
                    if first <= last:
                        target_days = list(dates_between(first, last))
                req_info = {
                    'id': req.id,
                    'version': req.version,
                    'code': req.code,
                    'handler_kind': req.handler_kind,
                    'leave_unit': unit,
                    'trip_kind': tk,
                    'days_count': req.leave_days_count or 0.0,
                    'url': f'/app/cham-cong/yeu-cau?don={req.id}',
                }
                for day in target_days:
                    _merge_entry((req.requester_employee_id.id, day), unit, label, req.handler_kind, req_info=req_info, trip_kind=tk)
        return result

    @api.model
    def _tp_late_arrival_requests(self, company, employee_ids, start, end):
        """``{(employee_id, date): info_dict}`` of approved late-arrival requests in tp.request."""
        if not employee_ids or 'tp.request' not in self.env:
            return {}
        Request = self.env['tp.request'].sudo()
        if 'late_date' not in Request._fields:
            return {}
        result = {}
        for req in Request.search([
            ('company_id', '=', company.id),
            ('requester_employee_id', 'in', list(employee_ids)),
            ('approval_state', '=', 'approved'),
            ('handler_kind', '=', 'late_arrival'),
            ('late_date', '>=', start),
            ('late_date', '<=', end),
        ], order='approved_at asc, id asc'):
            result[req.requester_employee_id.id, req.late_date] = {
                'id': req.id,
                'version': req.version,
                'code': req.code,
                'schedule_start': req.late_schedule_start or '',
                'expected_time': req.late_expected_time or '',
                'approved_minutes': int(req.late_minutes or 0),
                'schedule_note': req.late_schedule_note or '',
                'url': f'/app/cham-cong/yeu-cau?don={req.id}',
            }
        return result

    @api.model
    def _tp_early_leave_requests(self, company, employee_ids, start, end):
        """``{(employee_id, date): info_dict}`` of approved early-leave requests in tp.request."""
        if not employee_ids or 'tp.request' not in self.env:
            return {}
        Request = self.env['tp.request'].sudo()
        if 'early_date' not in Request._fields:
            return {}
        result = {}
        for req in Request.search([
            ('company_id', '=', company.id),
            ('requester_employee_id', 'in', list(employee_ids)),
            ('approval_state', '=', 'approved'),
            ('handler_kind', '=', 'early_leave'),
            ('early_date', '>=', start),
            ('early_date', '<=', end),
        ], order='approved_at asc, id asc'):
            result[req.requester_employee_id.id, req.early_date] = {
                'id': req.id,
                'version': req.version,
                'code': req.code,
                'schedule_end': req.early_schedule_end or '',
                'expected_time': req.early_expected_time or '',
                'approved_minutes': int(req.early_minutes or 0),
                'schedule_note': req.early_schedule_note or '',
                'url': f'/app/cham-cong/yeu-cau?don={req.id}',
            }
        return result

    @api.model
    def _tp_overtime_requests(self, company, employee_ids, start, end):
        """``{(employee_id, date): [info_dict, ...]}`` of approved overtime requests in tp.request."""
        if not employee_ids or 'tp.request' not in self.env:
            return {}
        Request = self.env['tp.request'].sudo()
        if 'ot_date' not in Request._fields:
            return {}
        result = defaultdict(list)
        for req in Request.search([
            ('company_id', '=', company.id),
            ('requester_employee_id', 'in', list(employee_ids)),
            ('approval_state', '=', 'approved'),
            ('handler_kind', '=', 'overtime_request'),
            ('ot_date', '>=', start),
            ('ot_date', '<=', end),
        ], order='ot_time_from asc, id asc'):
            result[req.requester_employee_id.id, req.ot_date].append({
                'id': req.id,
                'version': req.version,
                'code': req.code,
                'time_from': req.ot_time_from or '',
                'time_to': req.ot_time_to or '',
                'planned_minutes': int(req.ot_planned_minutes or 0),
                'planned_hours': float(req.ot_planned_hours or 0.0),
                'url': f'/app/cham-cong/yeu-cau?don={req.id}',
            })
        return result

    @api.model
    def _tp_shift_swap_requests(self, company, employee_ids, start, end):
        """``{(employee_id, date): info_dict}`` of approved per-employee shift swap / comp work overrides."""
        if not employee_ids or 'tp.request' not in self.env:
            return {}
        Request = self.env['tp.request'].sudo()
        if 'swap_from_date' not in Request._fields:
            return {}
        result = {}
        recs = Request.search([
            ('company_id', '=', company.id),
            ('requester_employee_id', 'in', list(employee_ids)),
            ('approval_state', '=', 'approved'),
            ('handler_kind', '=', 'shift_swap'),
            '|',
            '&', ('swap_from_date', '>=', start), ('swap_from_date', '<=', end),
            '&', ('swap_to_date', '>=', start), ('swap_to_date', '<=', end),
        ], order='approved_at asc, id asc')
        for req in recs:
            emp_id = req.requester_employee_id.id
            sk = req.swap_kind or 'shift_swap'
            sk_lbl = 'Làm bù' if sk == 'comp_work' else 'Đổi ca'
            same_day = bool(req.swap_from_date and req.swap_from_date == req.swap_to_date)
            if same_day and start <= req.swap_from_date <= end:
                result[emp_id, req.swap_from_date] = {
                    'id': req.id, 'version': req.version, 'code': req.code, 'swap_kind': sk, 'role': 'same_day_shift',
                    'from_date': req.swap_from_date.isoformat(),
                    'to_date': req.swap_to_date.isoformat(),
                    'from_shift': req.swap_from_shift or '',
                    'to_shift': req.swap_to_shift or '',
                    'label': f"{sk_lbl} {req.code}: {req.swap_to_shift or '—'}",
                    'url': f'/app/cham-cong/yeu-cau?don={req.id}',
                }
            else:
                if req.swap_from_date and start <= req.swap_from_date <= end:
                    to_lbl = req.swap_to_date.strftime('%d/%m/%Y') if req.swap_to_date else '—'
                    result[emp_id, req.swap_from_date] = {
                        'id': req.id, 'version': req.version, 'code': req.code, 'swap_kind': sk, 'role': 'swapped_off',
                        'from_date': req.swap_from_date.isoformat(),
                        'to_date': req.swap_to_date.isoformat() if req.swap_to_date else '',
                        'from_shift': req.swap_from_shift or '',
                        'to_shift': req.swap_to_shift or '',
                        'label': f"{sk_lbl} {req.code}: chuyển sang {to_lbl}",
                        'url': f'/app/cham-cong/yeu-cau?don={req.id}',
                    }
                if req.swap_to_date and start <= req.swap_to_date <= end:
                    fr_lbl = req.swap_from_date.strftime('%d/%m/%Y') if req.swap_from_date else '—'
                    result[emp_id, req.swap_to_date] = {
                        'id': req.id, 'version': req.version, 'code': req.code, 'swap_kind': sk, 'role': 'swapped_in',
                        'from_date': req.swap_from_date.isoformat() if req.swap_from_date else '',
                        'to_date': req.swap_to_date.isoformat(),
                        'from_shift': req.swap_from_shift or '',
                        'to_shift': req.swap_to_shift or '',
                        'label': f"{sk_lbl} {req.code}: làm thay ngày {fr_lbl}",
                        'url': f'/app/cham-cong/yeu-cau?don={req.id}',
                    }
        return result

    @api.model
    def _tp_reference_hours(self):
        return self.env['ir.config_parameter'].sudo().get_str('tp_hr_attendance.reference_hours') or '08:30-17:00'

    @api.model
    def _tp_rules(self, company, start, end):
        return self.env['tp.hr.attendance.rule'].sudo().search([
            ('company_id', '=', company.id), ('state', '=', 'confirmed'), ('date_from', '<=', end),
            '|', ('date_to', '=', False), ('date_to', '>=', start)], order='date_from desc, id desc')

    @api.model
    def _tp_plan(self, company, employee_ids, start, end):
        employees = self.env['hr.employee'].sudo().with_context(active_test=False).browse(list(employee_ids))
        return _Plan(self._tp_rules(company, start, end), employees, parse_hours(self._tp_reference_hours()))

    @api.model
    def _tp_absence_note(self, company, start, end):
        if self._tp_rules(company, start, end):
            return RULE_NOTE
        return f'{NO_HALF_DAY}. ' + DEFAULT_PLAN_NOTE.format(hours=self._tp_reference_hours())

    @api.model
    def _tp_presence(self, company, employee_ids, start, end, today):
        """``({(employee_id, date): cell}, has_leave_source)``; exactly one main state per person and day.

        A cell carries the shown clock times, the canonical day id, the ENTI late/early minutes of that same day
        (``None`` = unknown), the UTC first-in/last-out instants used for the newest marks, ``covered`` (a source
        answered for that person and day) and, for device events, the ``punches`` themselves. A day the
        sources cover without any punch is absent only when it is a finished scheduled working day inside the
        person's employment and not on approved leave (``no_punch_state``).
        """
        ids = list(employee_ids)
        result = {}
        leave = self._tp_leave_days(company, ids, start, end) if ids else None
        late_reqs = self._tp_late_arrival_requests(company, ids, start, end) if ids else {}
        early_reqs = self._tp_early_leave_requests(company, ids, start, end) if ids else {}
        ot_reqs = self._tp_overtime_requests(company, ids, start, end) if ids else {}
        swap_reqs = self._tp_shift_swap_requests(company, ids, start, end) if ids else {}
        if not ids:
            return result, leave is not None
        days = self.search([('company_id', '=', company.id), ('employee_id', 'in', ids), ('work_date', '>=', start),
                            ('work_date', '<=', end)])
        day_map = {(day.employee_id.id, day.work_date): day for day in days}
        gw_source_ids = set(self.env['tp.hr.attendance.source'].sudo().search([
            ('company_id', '=', company.id), ('kind', '=', 'device_gateway'),
        ]).ids)
        enti = {}
        for rec in self.env['tp.hr.attendance.enti.day'].sudo().search_fetch([
                ('company_id', '=', company.id), ('employee_id', 'in', ids), ('work_date', '>=', start),
                ('work_date', '<=', end), ('state', 'in', ('applied', 'superseded_correction'))],
                ['employee_id', 'work_date', 'vao_dau', 'di_muon', 've_som', 'source_id']):
            k = (rec.employee_id.id, rec.work_date)
            prev = enti.get(k)
            if not prev or rec.source_id.id in gw_source_ids:
                enti[k] = rec
        events = defaultdict(list)
        for event in self.env['tp.hr.attendance.event'].sudo().search([
                ('company_id', '=', company.id), ('employee_id', 'in', ids), ('state', '=', 'mapped'),
                ('source_id.kind', '!=', 'device_gateway'),
                ('local_date', '>=', start), ('local_date', '<=', end)], order='timestamp'):
            events[event.employee_id.id, event.local_date].append({
                'id': event.id, 'at': event.timestamp, 'direction': event.direction, 'tz': event.tz,
                'location': (event.source_id.sudo().location_name or '').strip(),
            })
        default_location = self.env['tp.hr.attendance.source']._tp_default_location(company)
        latest_corr = {}
        for corr in self.env['tp.hr.attendance.correction'].sudo().search([
                ('company_id', '=', company.id), ('employee_id', 'in', ids),
                ('work_date', '>=', start), ('work_date', '<=', end),
                ('state', '=', 'approved')], order='reviewed_at desc, id desc'):
            latest_corr.setdefault((corr.employee_id.id, corr.work_date), corr)
        cleared_map = {k: c for k, c in latest_corr.items() if c.operation_kind == 'clear_day'}
        plan = self._tp_plan(company, ids, start, end)
        ctx_now = self.env.context.get('_tp_att_now_local')
        now = ctx_now if isinstance(ctx_now, datetime) else local_now(
            self._tp_business_tz(company), now_utc=self._tp_now_utc(),
        )
        now_hour = now.hour + now.minute / 60

        def _hhmm_to_float(clock_str):
            if not clock_str or ':' not in str(clock_str):
                return None
            try:
                hh, mm = (int(p) for p in str(clock_str).split(':', 1))
                return hh + mm / 60.0
            except (ValueError, TypeError):
                return None

        def _hhmm_to_min(clock_str):
            if not clock_str or ':' not in str(clock_str):
                return None
            try:
                hh, mm = (int(p) for p in str(clock_str).split(':', 1))
                return hh * 60 + mm
            except (ValueError, TypeError):
                return None

        for employee_id in ids:
            for work_date in dates_between(start, end):
                key = (employee_id, work_date)
                swap_info = swap_reqs.get(key)
                scheduled = plan.scheduled(employee_id, work_date)
                if swap_info:
                    if swap_info['role'] == 'swapped_off':
                        scheduled = False
                    elif swap_info['role'] == 'swapped_in':
                        scheduled = True
                raw_leave = leave.get(key) if isinstance(leave, dict) else (
                    {'unit': 'full_day', 'label': 'Nghỉ đã xác nhận', 'handler_kind': 'hr_leave', 'requests': []}
                    if (leave and key in leave) else None
                )
                if isinstance(raw_leave, str):
                    raw_leave = {
                        'unit': 'full_day', 'label': raw_leave, 'custom_label': raw_leave,
                        'handler_kind': 'leave_request', 'requests': [],
                    }
                if raw_leave and raw_leave.get('handler_kind') == 'leave_request' and not scheduled:
                    raw_leave = None
                leave_unit = raw_leave['unit'] if raw_leave else ''
                leave_label = raw_leave['label'] if raw_leave else ''
                is_business_trip = bool(raw_leave and raw_leave.get('handler_kind') == 'business_trip')
                is_full_leave = bool(raw_leave and leave_unit == 'full_day')
                is_half_leave = bool(raw_leave and leave_unit in ('half_morning', 'half_afternoon'))
                half_label = 'Nghỉ sáng' if leave_unit == 'half_morning' else ('Nghỉ chiều' if leave_unit == 'half_afternoon' else '')
                late_req = late_reqs.get(key)
                early_req = early_reqs.get(key)
                day_ots = list(ot_reqs.get(key) or [])
                day = day_map.get(key)
                cell = {
                    'in': '', 'out': '', 'source': '', 'day_id': False, 'late': None, 'early': None,
                    'in_at': None, 'out_at': None, 'location': '', 'location_override': False,
                    'scheduled': scheduled, 'covered': False, 'cleared': False,
                    'manual_note': (day.manual_note or '').strip() if day else '',
                    'note_suppressed': bool(day and day.note_suppressed),
                    'suppress_adjustment_note': bool(
                        (day and day.note_suppressed)
                        or (latest_corr.get(key) and latest_corr[key].suppress_note)
                    ),
                    'leave_note': '', 'conflict_note': '',
                    'leave_unit': leave_unit, 'leave_half_label': half_label,
                    'leave_custom_label': raw_leave.get('custom_label', '') if raw_leave else '',
                    'leave_combined_halves': bool(raw_leave.get('combined_halves')) if raw_leave else False,
                    'trip_kind': raw_leave.get('trip_kind', '') if raw_leave else '',
                    'leave_requests': list(raw_leave.get('requests') or []) if raw_leave else [],
                    'tp_leave_conflict': False,
                    'tp_request_basis': raw_leave.get('handler_kind', '') if raw_leave else '',
                    'late_request': late_req,
                    'late_actual': None, 'late_excused': None, 'late_unexcused': None,
                    'late_effective_actual': None, 'late_request_note': '',
                    'early_request': early_req,
                    'early_actual': None, 'early_excused': None, 'early_unexcused': None,
                    'early_request_note': '',
                    'ot_requests': day_ots,
                    'ot_planned_minutes': sum(int(o.get('planned_minutes') or 0) for o in day_ots),
                    'ot_actual_minutes': None,
                    'ot_note': '',
                    'swap_info': swap_info,
                    'swap_role': swap_info['role'] if swap_info else '',
                    'swap_note': swap_info['label'] if swap_info else '',
                    'is_business_trip': is_business_trip,
                    'request_notes': [],
                    'day_note': '',
                }
                rec = enti.get(key)
                cleared_corr = cleared_map.get(key)
                punched = bool(day and (day.in_time or day.out_time or day.source_kind not in ('enti', 'device')))
                if work_date > today:
                    cell['state'] = 'future'
                    if raw_leave:
                        cell['leave_note'] = leave_label
                elif cleared_corr:
                    # Explicit System Admin day deletion tombstone (DEC-078): suppress punches/events/ENTI
                    # without deleting raw evidence; approved leave/late NEVER restores a deleted punch.
                    cell.update(source='correction', covered=True, cleared=True)
                    finished = work_date < today or now_hour >= plan.end_hour(employee_id, work_date)
                    cell['state'] = no_punch_state(
                        on_leave=is_full_leave, scheduled=scheduled,
                        employed=plan.employed(employee_id, work_date), finished=finished,
                    )
                    if is_full_leave and cell['state'] == LEAVE:
                        cell['leave_note'] = leave_label
                    elif is_half_leave:
                        cell['leave_note'] = f'{leave_label} · Không ghi nhận giờ chấm công buổi còn lại'
                elif events.get(key) and not (day and day.source_kind == 'correction'):
                    # Raw device punches, unless an approved correction / admin edit set the day's times.
                    punches = events[key]
                    cell['state'] = presence_from_events(punches, work_date == today)
                    ins = [punch for punch in punches if punch['direction'] == 'IN']
                    if ins:
                        cell['in'] = utc_to_local(ins[0]['at'], ins[0]['tz']).strftime('%H:%M')
                        cell['in_at'] = ins[0]['at']
                    if punches[-1]['direction'] == 'OUT':
                        cell['out'] = utc_to_local(punches[-1]['at'], punches[-1]['tz']).strftime('%H:%M')
                        cell['out_at'] = punches[-1]['at']
                    day_overridden = bool(day and day.location_override)
                    event_loc = punches[-1].get('location') or punches[0].get('location') or default_location
                    cell.update(
                        source='api', covered=True, punches=punches,
                        location=((day.location_name or '').strip() if day_overridden else event_loc),
                        location_override=day_overridden,
                    )
                    if is_business_trip:
                        cell['leave_note'] = f"{leave_label} (có ghi nhận chấm công thực tế {cell['in'] or '—'}–{cell['out'] or '—'})"
                    elif is_full_leave and (cell['in'] or cell['out']):
                        cell['state'] = 'review'
                        cell['tp_leave_conflict'] = True
                        cell['conflict_note'] = (
                            f"Xung đột: có {leave_label.lower()} nhưng vẫn ghi nhận giờ chấm máy "
                            f"({cell['in'] or '—'}–{cell['out'] or '—'})."
                        )
                    elif is_half_leave:
                        cell['leave_note'] = leave_label
                elif punched:
                    src_kind = day.source_kind or 'excel'
                    if day.location_override:
                        cell_location = (day.location_name or '').strip()
                    elif src_kind in ('enti', 'device', 'correction'):
                        cell_location = default_location or (day.location_name or '').strip()
                    else:
                        cell_location = (day.location_name or '').strip()
                    cell.update(state=presence_from_day(day.data_state, day.in_time, day.out_time, work_date == today),
                                source=src_kind, day_id=day.id, in_at=day.first_in or None,
                                out_at=day.last_out or None, covered=True,
                                location=cell_location, location_override=bool(day.location_override),
                                **{'in': day.in_time or '', 'out': day.out_time or ''})
                    # ENTI late belongs to ENTI's own first-in; a corrected first-in makes it unknown.
                    if rec and (rec.vao_dau or '') == (day.in_time or ''):
                        cell['late'], cell['early'] = rec.di_muon or 0, rec.ve_som or 0
                    if is_business_trip:
                        cell['leave_note'] = f"{leave_label} (có ghi nhận chấm công thực tế {cell['in'] or '—'}–{cell['out'] or '—'})"
                    elif is_full_leave and src_kind != 'correction' and (cell['in'] or cell['out']):
                        cell['state'] = 'review'
                        cell['tp_leave_conflict'] = True
                        cell['conflict_note'] = (
                            f"Xung đột: có {leave_label.lower()} nhưng vẫn ghi nhận giờ chấm máy "
                            f"({cell['in'] or '—'}–{cell['out'] or '—'})."
                        )
                    elif is_half_leave:
                        cell['leave_note'] = leave_label
                elif (
                    day and not (
                        day.note_suppressed and not day.in_time and not day.out_time
                        and day.source_kind in ('enti', 'device') and not rec
                    )
                ) or rec:
                    # A source covers the day and returned no punch at all.
                    cell['covered'] = True
                    finished = work_date < today or now_hour >= plan.end_hour(employee_id, work_date)
                    cell['state'] = no_punch_state(on_leave=is_full_leave, scheduled=scheduled,
                                                   employed=plan.employed(employee_id, work_date), finished=finished)
                    if is_full_leave and cell['state'] == LEAVE:
                        cell['leave_note'] = leave_label
                    elif is_half_leave:
                        cell['leave_note'] = f'{leave_label} · Chưa có giờ chấm công buổi còn lại'
                    if day:
                        cell.update(source=day.source_kind or 'excel', day_id=day.id)
                    elif rec:
                        cell['source'] = 'device' if rec.source_id.id in gw_source_ids else 'enti'
                elif is_full_leave:
                    cell['state'] = LEAVE
                    cell['leave_note'] = leave_label
                elif not plan.employed(employee_id, work_date):
                    cell['state'] = 'off'
                elif not scheduled:
                    cell['state'] = 'rest'
                else:
                    cell['state'] = 'no_source'
                    if is_half_leave:
                        cell['leave_note'] = f'{leave_label} · Chưa có dữ liệu chấm công buổi còn lại'

                # Half-day punch reconciliation & afternoon baseline adjustment (requires confirmed rule break window)
                if is_half_leave and work_date <= today and (cell['in'] or cell['out']):
                    rule_obj = plan.rule(employee_id, work_date)
                    has_break = bool(rule_obj and rule_obj.start_hour < rule_obj.break_start < rule_obj.break_end < rule_obj.end_hour)
                    in_f = _hhmm_to_float(cell['in'])
                    out_f = _hhmm_to_float(cell['out'])
                    if has_break:
                        if leave_unit == 'half_morning':
                            if in_f is not None and in_f < (rule_obj.break_start - 0.25):
                                cell['tp_leave_conflict'] = True
                                cell['conflict_note'] = (
                                    f"Đối chiếu: có {leave_label.lower()} nhưng ghi nhận chấm công buổi sáng "
                                    f"({cell['in'] or '—'}–{cell['out'] or '—'})."
                                )
                                if cell.get('source') != 'correction':
                                    cell['state'] = 'review'
                            elif in_f is not None:
                                eff_late = max(0, round((in_f - rule_obj.break_end) * 60))
                                cell['late_effective_actual'] = eff_late
                                if cell['late'] is not None:
                                    cell['late'] = eff_late
                        elif leave_unit == 'half_afternoon':
                            if out_f is not None and out_f > (rule_obj.break_end + 0.25):
                                cell['tp_leave_conflict'] = True
                                cell['conflict_note'] = (
                                    f"Đối chiếu: có {leave_label.lower()} nhưng ghi nhận chấm công buổi chiều "
                                    f"({cell['in'] or '—'}–{cell['out'] or '—'})."
                                )
                                if cell.get('source') != 'correction':
                                    cell['state'] = 'review'

                # Approved Late Arrival overlay: NEVER fabricates punches or alters raw ENTI timestamps!
                if late_req:
                    approved_min = max(0, int(late_req.get('approved_minutes') or 0))
                    exp_time = late_req.get('expected_time') or '—'
                    if work_date > today or not cell['in']:
                        cell['late_actual'] = None
                        cell['late_excused'] = 0
                        cell['late_unexcused'] = None
                        cell['late_request_note'] = (
                            f"Đơn đi muộn {late_req['code']} đã duyệt đến {exp_time} ({approved_min} phút)"
                            + ('' if work_date > today else ' · Chưa ghi nhận giờ vào thực tế.')
                        )
                    else:
                        actual_late = cell['late_effective_actual'] if cell['late_effective_actual'] is not None else cell['late']
                        if actual_late is not None:
                            actual_int = max(0, int(actual_late))
                            excused = min(actual_int, approved_min)
                            unexcused = max(0, actual_int - excused)
                            cell['late_actual'] = actual_int
                            cell['late_excused'] = excused
                            cell['late_unexcused'] = unexcused
                            cell['late_request_note'] = (
                                f"Đơn đi muộn {late_req['code']} (duyệt {approved_min}p): "
                                f"Muộn thực tế {actual_int}p · Cho phép {excused}p · Vượt {unexcused}p."
                            )
                        else:
                            cell['late_actual'] = None
                            cell['late_excused'] = None
                            cell['late_unexcused'] = None
                            cell['late_request_note'] = (
                                f"Đơn đi muộn {late_req['code']} đã duyệt đến {exp_time} ({approved_min} phút) · "
                                f"Chưa xác định số phút muộn thực tế từ nguồn."
                            )

                # Approved Early Leave overlay: NEVER fabricates punch-out or alters raw ENTI timestamps!
                if early_req:
                    approved_e = max(0, int(early_req.get('approved_minutes') or 0))
                    exp_e = early_req.get('expected_time') or '—'
                    if work_date > today or not cell['out']:
                        cell['early_actual'] = None
                        cell['early_excused'] = 0
                        cell['early_unexcused'] = None
                        cell['early_request_note'] = (
                            f"Đơn về sớm {early_req['code']} đã duyệt lúc {exp_e} ({approved_e} phút)"
                            + ('' if work_date > today else ' · Chưa ghi nhận giờ ra thực tế.')
                        )
                    else:
                        actual_early = cell['early']
                        if is_half_leave and leave_unit == 'half_afternoon':
                            rule_obj = plan.rule(employee_id, work_date)
                            out_f = _hhmm_to_float(cell['out'])
                            if rule_obj and rule_obj.start_hour < rule_obj.break_start < rule_obj.break_end < rule_obj.end_hour and out_f is not None:
                                actual_early = max(0, round((rule_obj.break_start - out_f) * 60))
                        elif actual_early is None:
                            sched_end_m = _hhmm_to_min(early_req.get('schedule_end'))
                            out_m = _hhmm_to_min(cell['out'])
                            if sched_end_m is not None and out_m is not None:
                                actual_early = max(0, sched_end_m - out_m)
                        if actual_early is not None:
                            act_int = max(0, int(actual_early))
                            exc = min(act_int, approved_e)
                            unexc = max(0, act_int - exc)
                            cell['early_actual'] = act_int
                            cell['early_excused'] = exc
                            cell['early_unexcused'] = unexc
                            cell['early_request_note'] = (
                                f"Đơn về sớm {early_req['code']} (duyệt {approved_e}p): "
                                f"Sớm thực tế {act_int}p · Cho phép {exc}p · Vượt {unexc}p."
                            )
                        else:
                            cell['early_request_note'] = (
                                f"Đơn về sớm {early_req['code']} đã duyệt lúc {exp_e} ({approved_e} phút) · "
                                f"Chưa xác định số phút về sớm thực tế từ nguồn."
                            )

                # Approved Overtime overlay: strictly distinguishes PLANNED vs ACTUAL punched overlap!
                if day_ots:
                    planned_total = cell['ot_planned_minutes']
                    codes_txt = ', '.join(o['code'] for o in day_ots)
                    in_m = _hhmm_to_min(cell['in'])
                    out_m = _hhmm_to_min(cell['out'])
                    if work_date <= today and in_m is not None and out_m is not None and out_m > in_m:
                        actual_ot = 0
                        for o in day_ots:
                            of_m = _hhmm_to_min(o.get('time_from'))
                            ot_m = _hhmm_to_min(o.get('time_to'))
                            if of_m is not None and ot_m is not None and ot_m > of_m:
                                actual_ot += max(0, min(out_m, ot_m) - max(in_m, of_m))
                        cell['ot_actual_minutes'] = actual_ot
                        cell['ot_note'] = (
                            f"Tăng ca {codes_txt}: được phép {planned_total}p ({round(planned_total / 60, 2):g}h) · "
                            f"đối chiếu chấm công thực tế {actual_ot}p ({round(actual_ot / 60, 2):g}h)."
                        )
                    else:
                        cell['ot_actual_minutes'] = None
                        cell['ot_note'] = (
                            f"Tăng ca {codes_txt}: được phép {planned_total}p ({round(planned_total / 60, 2):g}h)"
                            + ('' if work_date > today else ' · Chưa đủ giờ chấm công thực tế để đối chiếu.')
                        )

                # Shift swap double-punch warning (keeps real punches without double-counting workdays)
                if swap_info and swap_info['role'] == 'swapped_off' and work_date <= today and (cell['in'] or cell['out']):
                    cell['swap_note'] = (
                        f"{swap_info['label']} · Có ghi nhận chấm công thực tế ({cell['in'] or '—'}–{cell['out'] or '—'}); "
                        'không tính trùng ngày công với ngày thay thế.'
                    )

                # Explicit per-day late minutes override set by System Admin
                if day and day.late_override_set and work_date <= today and not cleared_corr:
                    cell['late'] = max(0, int(day.late_override_minutes or 0))

                # Canonical single-source-of-truth per-day notes (DEC-083) shared across Web & Excel
                if cell.get('note_suppressed'):
                    cell['request_notes'] = []
                    cell['day_note'] = ''
                    cell['leave_note'] = ''
                    cell['conflict_note'] = ''
                    cell['late_request_note'] = ''
                    cell['early_request_note'] = ''
                    cell['ot_note'] = ''
                    cell['swap_note'] = ''
                else:
                    note_entries = compose_day_note_entries(cell, work_date=work_date, today=today)
                    cell['request_notes'] = note_entries
                    cell['day_note'] = '\n'.join(entry['text'] for entry in note_entries)
                    for entry in note_entries:
                        hk = entry.get('handler_kind')
                        if hk in ('leave_request', 'hr_leave', 'business_trip'):
                            cell['leave_note'] = entry['text']
                        elif hk == 'late_arrival':
                            cell['late_request_note'] = entry['text']
                        elif hk == 'early_leave':
                            cell['early_request_note'] = entry['text']
                        elif hk == 'overtime_request':
                            cell['ot_note'] = entry['text']
                        elif hk == 'shift_swap':
                            cell['swap_note'] = entry['text']

                cell['label'] = LABELS.get(cell['state'], '')
                result[key] = cell
        return result, leave is not None

    @api.model
    def _tp_late_views(self, company, people_ids, cells, start, end):
        """``{employee_id: late view}`` for exactly ``[start, end]`` from the per-day late values."""
        dates = dates_between(start, end)
        return {
            employee_id: late_view(late_total([cells[employee_id, day] for day in dates if (employee_id, day) in cells]))
            for employee_id in people_ids
        }

    @api.model
    def _tp_day_late_note(self, company, people, cells, day):
        """Whether the late minutes of one day are known."""
        if any(cells[employee_id, day].get('late') is not None for employee_id in people):
            return ENTI_LATE_NOTE
        return NO_LATE

    @api.model
    def _tp_absences(self, people_ids, cells, start, end, half_day_known=False):
        return {employee_id: absence_total([cells[employee_id, day] for day in dates_between(start, end)
                                            if (employee_id, day) in cells], half_day_known)
                for employee_id in people_ids}

    @api.model
    def _tp_source_strip(self, company, today, now_utc=None):
        """Where the data comes from and how fresh it is; ENTI error details only for attendance processors."""
        Source = self.env['tp.hr.attendance.source'].sudo()
        sources = Source.search([('company_id', '=', company.id)])
        gw_sources = sources.filtered(lambda source: source.kind == 'device_gateway')
        gw_live = gw_sources.filtered(lambda source: source.live_enabled and source.state != 'paused')[:1]
        enti_sources = sources.filtered(lambda source: source.kind == 'enti_api')
        last_event = self.env['tp.hr.attendance.event'].sudo().search([('company_id', '=', company.id)],
                                                                      order='timestamp desc', limit=1)
        latest_enti = self.env['tp.hr.attendance.enti.day'].sudo().search(
            [('company_id', '=', company.id), ('work_date', '<=', today),
             '|', ('vao_dau', '!=', False), ('ra_cuoi', '!=', False)], order='work_date desc', limit=1).work_date
        utc_ref = now_utc if now_utc is not None else self._tp_now_utc()

        # Gateway takes primary strip status once ENTI is off OR the direct device is online / has received punches.
        gw_ref = gw_live or gw_sources[:1]
        gw_hb_age = int((utc_ref - gw_ref.last_heartbeat_at).total_seconds()) if (gw_ref and gw_ref.last_heartbeat_at) else None
        gw_effective_status = (gw_ref.gateway_status or 'unknown') if gw_ref else 'unknown'
        if gw_ref:
            if gw_ref.intake_paused or gw_ref.state == 'paused':
                gw_effective_status = 'paused'
            elif gw_hb_age is not None and gw_hb_age > GATEWAY_HEARTBEAT_STALE_SECONDS:
                gw_effective_status = 'offline'
            elif gw_ref.queue_depth > 0 and gw_effective_status == 'ok':
                gw_effective_status = 'degraded'
        gw_device_online = bool(
            gw_ref and gw_ref.device_online and gw_effective_status != 'offline'
            and (not gw_ref.last_device_seen_at or (utc_ref - gw_ref.last_device_seen_at).total_seconds() <= GATEWAY_HEARTBEAT_STALE_SECONDS)
        )
        gw_primary = bool(gw_ref)

        if gw_primary:
            kind = 'device'
        elif last_event:
            kind = 'api'
        elif enti_sources:
            kind = 'enti'
        else:
            kind = 'none'
        primary_src = gw_ref if gw_primary else (enti_sources[:1])
        tz_name = primary_src.timezone if primary_src else DEFAULT_TZ
        tz_ctx = self.with_context(tz=tz_name or DEFAULT_TZ)

        def stamp(value, pattern='%H:%M:%S %d/%m/%Y'):
            return fields.Datetime.context_timestamp(tz_ctx, value).strftime(pattern) if value else ''

        latest_day = self.search([('company_id', '=', company.id), ('work_date', '<=', today)],
                                 order='work_date desc', limit=1).work_date
        latest_event = last_event.local_date if last_event and last_event.local_date <= today else None
        latest = max(filter(None, [latest_day, latest_event, latest_enti]), default=None)
        processor = self.env.user.has_group(HR_MANAGER) or self.env.user.has_group('base.group_system')
        health, error_at, error, poll = 'off', '', '', 0
        gw_pending_map = gw_ref._tp_gateway_pending_map_count() if gw_ref else 0

        if gw_primary and gw_ref:
            if gw_ref.intake_paused or gw_ref.state in ('paused', 'retired') or not gw_ref.live_enabled:
                health = 'off'
            elif gw_effective_status == 'offline' or not gw_ref.last_heartbeat_at:
                health = 'error'
                error_at = stamp(gw_ref.last_error_at or gw_ref.last_heartbeat_at)
                error = (
                    (gw_ref.last_error or 'Mất kết nối bộ nhận máy chấm công trực tiếp.')
                    if processor else 'Mất kết nối bộ nhận máy chấm công; dữ liệu đã có được giữ nguyên.'
                )
            else:
                health = 'ok'
            last_success = gw_ref.last_event_processed_at or gw_ref.last_heartbeat_at or gw_ref.last_success_at
            connected_flag = True
            auto_flag = bool(gw_ref.live_enabled and not gw_ref.intake_paused and gw_ref.state not in ('paused', 'retired'))
        else:
            health = 'off'
            last_success = enti_sources[:1].last_success_at if enti_sources else False
            connected_flag = False
            auto_flag = False

        gateway_strip = None
        if gw_ref:
            gateway_strip = {
                'active': bool(gw_ref.live_enabled),
                'primary': gw_primary,
                'status': gw_effective_status,
                'device_online': gw_device_online,
                'intake_paused': bool(gw_ref.intake_paused),
                'queue_depth': gw_ref.queue_depth or 0,
                'pending_map_count': gw_pending_map if processor else 0,
                'last_event_clock': stamp(gw_ref.last_event_received_at, '%H:%M:%S') if gw_ref.last_event_received_at else '',
                'last_event_at': stamp(gw_ref.last_event_received_at) if gw_ref.last_event_received_at else '',
                'heartbeat_ts': _stamp_ms(gw_ref.last_heartbeat_at),
                'heartbeat_age_sec': gw_hb_age,
                'avg_latency_ms': gw_ref.avg_latency_ms or 0,
            }

        return {
            'kind': kind, 'label': SOURCE_LABELS.get(kind, 'Chưa có nguồn'),
            'connected': connected_flag, 'auto': auto_flag, 'cron_active': auto_flag,
            'health': health, 'poll_seconds': poll,
            'updated_at': stamp(last_success) if last_success else '',
            'updated_ts': _stamp_ms(last_success),
            'server_now_ts': _stamp_ms(utc_ref),
            'error_at': error_at, 'error': error,
            'data_to': latest_enti.strftime('%d/%m/%Y') if latest_enti else '',
            'latest_date': latest.isoformat() if latest else '',
            'gateway': gateway_strip,
            # ATT-ENTI-NOTES-001: no explanatory source note on screens.
            'note': '',
        }

    @api.model
    def _tp_departments(self, company):
        departments = self.env['hr.department'].search([('company_id', 'in', [company.id, False])], order='tp_sequence, id')
        has_kind = 'tp_department_kind' in self.env['hr.department']._fields
        has_sub = 'tp_subsidiary_id' in self.env['hr.department']._fields
        items = []
        for dept in departments:
            is_virtual = bool(has_kind and dept.tp_department_kind == 'virtual')
            suffix = ' (Phòng ảo)' if is_virtual else ''
            local_base = dept.complete_name or dept.name
            qual_base = dept.tp_qualified_name() if hasattr(dept, 'tp_qualified_name') else local_base
            items.append({
                'id': dept.id,
                'name': f'{qual_base}{suffix}',
                'local_name': f'{local_base}{suffix}',
                'subsidiary_id': (dept.tp_subsidiary_id.id or False) if has_sub else False,
                'is_virtual': is_virtual,
            })
        return items

    @api.model
    def _tp_flags(self, company, departments=None):
        user = self.env.user
        return {
            'processor': user.has_group(HR_MANAGER),
            'can_export': self._tp_can_export_shared(company, departments=departments),
            'reference_hours': self._tp_reference_hours(),
        }

    @api.model
    def _tp_can_export_shared(self, company, departments=None):
        """Company-wide export stays with HR managers/admins; Department Managers may export strictly within their managed department tree."""
        if not company or company not in self.env.companies:
            return False
        if self.env.user.has_group(HR_MANAGER) or is_correction_admin(self.env, company):
            return True
        if departments:
            Dept = self.env['hr.department'].sudo()
            managed = Dept.search([
                ('company_id', 'in', [company.id, False]),
                ('active', '=', True),
                ('manager_id.user_id', '=', self.env.uid),
            ])
            if managed:
                allowed = Dept.search([('id', 'child_of', managed.ids)])
                if set(departments.ids).issubset(set(allowed.ids)):
                    return True
        return False

    # ------------------------------------------------------------ overview
    @staticmethod
    def _tp_live_ok(strip, day, today):
        """False when ENTI is actively failing, or on today while a connected live source is paused/stale:
        a person without any mark is then "not determined", never "not started"."""
        if strip.get('connected') and strip.get('health') == 'error':
            return False
        return day != today or not strip.get('connected') or (strip['auto'] and strip['health'] == 'ok')

    @api.model
    def _tp_group_basis(self, mode, start, end, today):
        if mode == 'day':
            return 'day'
        if start <= today <= end:
            return 'today'
        return 'start' if start > today else 'latest'

    @api.model
    def _tp_apply_no_face_flag(self, company, people, cells, day, today):
        """Mark today's unpunched scheduled cells as ``no_face_data`` for employees without confirmed face data."""
        if day != today or not people or 'tp.hr.attendance.face.profile' not in self.env:
            return
        FaceProf = self.env['tp.hr.attendance.face.profile'].sudo()
        # Only activate once gateway face status has been verified for this company
        if FaceProf.search_count([('company_id', '=', company.id), ('sync_state', '!=', 'unverified')]) == 0:
            return
        confirmed_ids = set(
            FaceProf.search([
                ('company_id', '=', company.id),
                ('employee_id', 'in', list(people)),
                ('sync_state', '=', 'confirmed'),
            ]).mapped('employee_id').ids,
        )
        no_face_emp_ids = set(people) - confirmed_ids
        for employee_id in no_face_emp_ids:
            cell = cells.get((employee_id, day))
            if (
                cell
                and not cell.get('in')
                and not cell.get('out')
                and cell.get('state') not in (*UNDRAWN, LEAVE, 'rest')
            ):
                cell['no_face_data'] = True

    @api.model
    def _tp_groups(self, people, cells, day, today, strip, basis='day'):
        """Dashboard groups of the people in scope for one classification day (one group per person)."""
        live_ok = self._tp_live_ok(strip, day, today)
        self._tp_apply_no_face_flag(self.env.company, people, cells, day, today)
        day_cells = [cells[employee_id, day] for employee_id in people if (employee_id, day) in cells]
        counts, reasons, excluded = group_counts(day_cells, live_ok)
        notes = {
            'today': 'Thẻ tính theo hôm nay',
            'latest': 'Thẻ tính theo ngày gần nhất có chấm công trong kỳ',
            'start': 'Kỳ chưa đến; thẻ tính theo ngày đầu kỳ',
        }
        return {
            'date': day.isoformat(), 'date_label': day_label(day), 'is_today': day == today, 'basis': basis,
            'note': notes.get(basis, ''), 'people': len(people), 'total': sum(counts.values()), 'counts': counts,
            'reasons': {key: value for key, value in reasons.items() if value}, 'reason_labels': UNKNOWN_REASONS,
            'excluded': excluded, 'live_ok': live_ok, 'labels': GROUP_LABELS, 'hints': GROUP_HINTS,
        }

    @api.model
    def _tp_mark_seconds(self, company, employee_ids, day):
        """``{employee_id: (in has seconds, out has seconds)}`` from the raw source clocks of one day.

        Server side only: the raw payload is read here and never returned. A clock the source gave as ``HH:MM``
        has no seconds, so none are shown (never an invented ``:00``)."""
        result = {}
        if not employee_ids:
            return result
        gw_source_ids = set(self.env['tp.hr.attendance.source'].sudo().search([
            ('company_id', '=', company.id), ('kind', '=', 'device_gateway'),
        ]).ids)
        for rec in self.env['tp.hr.attendance.enti.day'].sudo().search_fetch([
                ('company_id', '=', company.id), ('employee_id', 'in', list(employee_ids)), ('work_date', '=', day),
                ('state', '=', 'applied')], ['employee_id', 'raw_json', 'source_id']):
            try:
                raw = json.loads(rec.raw_json or '{}')
            except ValueError:
                raw = {}
            if isinstance(raw, dict):
                if rec.employee_id.id not in result or rec.source_id.id in gw_source_ids:
                    result[rec.employee_id.id] = (clock_has_seconds(raw.get('vaoDau')), clock_has_seconds(raw.get('raCuoi')))
        return result

    @api.model
    def _tp_recent(self, company, people, cells, day, limit=RECENT_LIMIT):
        """Newest marks of one day, newest first: one row per mark the source really gives — every device punch
        when punches exist, else the day's first in and last out. Seconds only when the source has them; the
        place comes from the day's admin override or the source's configured location (``''`` when unset)."""
        order = {employee_id: index for index, employee_id in enumerate(people)}
        day_cells = {employee_id: cells[employee_id, day] for employee_id in people if (employee_id, day) in cells}
        seconds = self._tp_mark_seconds(company, [employee_id for employee_id, cell in day_cells.items()
                                                  if cell['source'] in ('enti', 'device') and (cell['in'] or cell['out'])], day)
        marks = []
        for employee_id, cell in day_cells.items():
            if cell['state'] in UNDRAWN:
                continue
            if cell.get('punches'):
                for punch in cell['punches']:
                    local = utc_to_local(punch['at'], punch['tz'])
                    place = cell['location'] if cell.get('location_override') else (punch.get('location') or cell.get('location') or '')
                    marks.append({'key': f"e{punch['id']}", 'employee_id': employee_id, 'event': True,
                                  'kind': 'in' if punch['direction'] == 'IN' else 'out', 'at': local,
                                  'time': local.strftime('%H:%M:%S' if local.second else '%H:%M'),
                                  'location': place, 'order': order[employee_id]})
                continue
            exact = seconds.get(employee_id, (False, False)) if cell['source'] in ('enti', 'device') else (False, False)
            for kind, instant, clock, precise in (('in', cell['in_at'], cell['in'], exact[0]),
                                                  ('out', cell['out_at'], cell['out'], exact[1])):
                if not clock:
                    continue
                local = utc_to_local(instant) if instant else None
                if not local or local.strftime('%H:%M') != clock[:5]:
                    hour, minute = (int(part) for part in clock.split(':')[:2])
                    local, precise = datetime.combine(day, time(hour, minute)), False
                elif cell['source'] == 'correction' and local.second:
                    precise = True
                marks.append({'key': f'{employee_id}:{day.isoformat()}:{kind}', 'employee_id': employee_id,
                              'event': False, 'kind': kind, 'at': local,
                              'time': local.strftime('%H:%M:%S') if precise else clock[:5],
                              'location': cell.get('location') or '', 'order': order[employee_id]})
        rows = []
        for mark in recent_marks(marks, limit):
            person = people[mark['employee_id']]
            av = person.get('avatar_version') or ''
            has_av = bool(person.get('has_avatar'))
            qs = f'?unique={av}' if av else ''
            rows.append({
                'key': f"{mark['key']}:{mark['time']}",
                'employee_id': person['id'],
                'code': person['code'],
                'name': person['name'],
                'time': mark['time'],
                'kind': mark['kind'],
                'department': person['department'],
                'job_title': person.get('position') or '',
                'location': mark.get('location') or '',
                'has_avatar': has_av,
                'avatar_version': av,
                'avatar_url': f"/web/image/hr.employee.public/{person['id']}/avatar_128{qs}" if has_av else '',
            })
        mode = 'events' if marks and all(mark['event'] for mark in marks) else 'daily'
        title, hint = RECENT_TITLES[mode]
        people_count = len({row['employee_id'] for row in rows})
        return rows, {
            'mode': mode,
            'title': title,
            'hint': hint,
            'date': day.isoformat(),
            'date_label': day_label(day),
            'total': len(rows),
            'people_count': people_count,
        }

    @api.model
    def tp_overview_group(self, params=None):
        """People of one dashboard group (Đang làm / Đã về / Chưa đi làm / Chưa xác định) on the classification day
        of the dashboard scope, with the dialog's own name/code search, department filter and paging.

        Same read policy, scope and classification as ``tp_overview``: before the dialog's own filters the list
        total is the card number. Rows never link to HR profiles and carry no private HR data."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        clock, local_dt, now_utc = self._tp_server_clock(company)
        mode, _anchor, start, end, today = self._tp_period(params, OVERVIEW_MODES, today=local_dt.date())
        department_id = int(params.get('department_id') or 0)
        unit_scope = params.get('unit_scope') or ''
        term = (params.get('search') or '').strip()
        group = params.get('group') if params.get('group') in GROUP_KEYS else 'working'
        people = self._tp_people(company, department_id, term, unit_scope=unit_scope)
        ids = list(people)
        day = self._tp_parse_date(params.get('class_date'))
        att_ctx = self.with_context(_tp_att_now_local=local_dt)
        if not day or not start <= day <= end:
            span, _has_leave = att_ctx._tp_presence(company, ids, start, end, today)
            marked = {work_date for (_employee_id, work_date), cell in span.items() if cell['in'] or cell['out']}
            day = class_date(start, end, today, marked)
        cells, _has_leave = att_ctx._tp_presence(company, ids, day, day, today)
        strip = self._tp_source_strip(company, today, now_utc=now_utc)
        summary = self._tp_groups(people, cells, day, today, strip, self._tp_group_basis(mode, start, end, today))
        members = []
        for employee_id in ids:
            found, reason = day_group(cells[employee_id, day], summary['live_ok'])
            if found == group:
                members.append((employee_id, reason))
        departments = {}
        for employee_id, _reason in members:
            person = people[employee_id]
            key = person['department_id'] or -1
            entry = departments.setdefault(key, {'id': key, 'name': person['department'] or 'Chưa có phòng ban', 'count': 0})
            entry['count'] += 1
        dept = int(params.get('dept') or 0)
        dept = dept if dept in departments else 0
        query = fold_text((params.get('q') or '').strip())
        can_admin_edit = self.env['tp.hr.attendance.correction']._tp_is_edit_admin(company)
        rows = []
        for employee_id, reason in members:
            person, cell = people[employee_id], cells[employee_id, day]
            if dept and (person['department_id'] or -1) != dept:
                continue
            if query and query not in fold_text(person['name']) and query not in fold_text(person['code']):
                continue
            if group == 'working':
                base_note = 'Chưa ghi nhận giờ ra' if day == today else 'Thiếu giờ ra'
            elif group == 'done':
                base_note = 'Thiếu giờ vào' if not cell['in'] else ('Cần kiểm tra' if cell['state'] == 'review' else '')
            else:
                base_note = UNKNOWN_REASONS.get(reason, '')
            day_note = cell.get('day_note') or ''
            if day_note and base_note and base_note.lower() not in day_note.lower():
                note = f'{day_note}\n{base_note}'
            else:
                note = day_note or base_note
            row_data = {'stt': len(rows) + 1, 'employee_id': employee_id, 'code': person['code'], 'name': person['name'],
                        'department': person['department'], 'date': day.isoformat(), 'in': cell['in'],
                        'out': cell['out'], 'note': note}
            if can_admin_edit:
                row_data.update(cleared=bool(cell.get('cleared')), can_delete=_cell_can_delete(cell))
            rows.append(row_data)
        page_rows, pager = _page(rows, params, default_size=20, sizes=GROUP_PAGE_SIZES)
        return dict({
            'group': group, 'label': GROUP_LABELS[group], 'hint': GROUP_HINTS[group], 'class_date': day.isoformat(),
            'date_label': day_label(day), 'is_today': day == today, 'group_total': len(members),
            'counts': summary['counts'], 'reasons': summary['reasons'], 'live_ok': summary['live_ok'],
            'departments': sorted(departments.values(), key=lambda entry: (entry['id'] == -1, entry['name'])),
            'dept': dept, 'q': (params.get('q') or '').strip(), 'rows': page_rows, 'sizes': list(GROUP_PAGE_SIZES),
            'updated_at': strip['updated_at'], 'health': strip['health'], 'can_admin_edit': can_admin_edit,
            'server_time': clock,
        }, **pager)

    @api.model
    def tp_overview(self, params=None):
        """"Tổng quan chấm công" for one day / week / month / range. Period, department and name/code search
        scope everything (KPIs, donut, trend, newest marks, table); the status filter picks the table rows."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        clock, local_dt, now_utc = self._tp_server_clock(company)
        mode, anchor, start, end, today = self._tp_period(params, OVERVIEW_MODES, today=local_dt.date())
        follow_current = bool(params.get('follow_current')) and mode != 'range'
        department_id = int(params.get('department_id') or 0)
        unit_scope, _active_sub = self._tp_parse_unit_scope(company, params.get('unit_scope'))
        term = (params.get('search') or '').strip()
        status = params.get('status') or params.get('drill') or 'attention'
        status = status if status in TABLE_FILTERS else 'attention'
        people = self._tp_people(company, department_id, term, unit_scope=unit_scope)
        ids = list(people)
        trend_start, trend_end = (week_of(anchor) if mode == 'day' else (start, end))
        span_start, span_end = min(start, trend_start), max(end, trend_end)
        cells, has_leave = self.with_context(_tp_att_now_local=local_dt)._tp_presence(
            company, ids, span_start, span_end, today,
        )
        dates = dates_between(start, end)
        strip = self._tp_source_strip(company, today, now_utc=now_utc)
        marked = {day for day in dates if any(cells[employee_id, day]['in'] or cells[employee_id, day]['out']
                                              for employee_id in ids)}
        group_day = class_date(start, end, today, marked)
        groups = self._tp_groups(people, cells, group_day, today, strip, self._tp_group_basis(mode, start, end, today))
        recent, recent_info = self._tp_recent(company, people, cells, group_day)
        scope = [cells[employee_id, day] for employee_id in ids for day in dates]
        drawn = [cell for cell in scope if cell['state'] not in UNDRAWN]
        counts = distribution(drawn)
        total_drawn = sum(counts.values())
        statuses = [{'key': state, 'label': LABELS[state], 'value': counts[state],
                     'percent': round(counts[state] * 100 / total_drawn, 1) if total_drawn else 0}
                    for state in STATE_ORDER if counts[state] or state in ('out_recorded', 'missing')]
        late = late_total(scope)
        late_people = {employee_id for employee_id in ids for day in dates if (late_of(cells[employee_id, day]) or 0) > 0}
        absence_note = self._tp_absence_note(company, start, end)
        absence = absence_total(scope, half_day_known=absence_note == RULE_NOTE)
        per_day = mode == 'day'
        unit = 'người' if per_day else 'nhân viên-ngày'
        kpis = {
            'people': len(ids),
            'person_days': len(drawn),
            'unit': unit,
            'has_in': sum(1 for cell in drawn if cell['in']),
            'has_out': sum(1 for cell in drawn if cell['out']),
            'working': counts['working'],
            'attention': counts['missing'] + counts['review'],
            'missing': counts['missing'], 'review': counts['review'],
            'no_punch': counts['no_punch'], 'no_source': counts['no_source'],
            'late': {'state': late['state'], 'people': len(late_people), 'count': late['count'],
                     'minutes': late['minutes'], 'unknown': late['unknown'], 'text': late_text(late)},
            'absent': {'value': absence['days'], 'state': absence['state'], 'unknown': absence['unknown'],
                       'note': absence_note, 'rule': absence_note == RULE_NOTE},
            'leave': counts[LEAVE] if has_leave else None,
        }
        trend = []
        for work_date in dates_between(trend_start, trend_end):
            day_cells = [cells[employee_id, work_date] for employee_id in ids]
            day_drawn = [cell for cell in day_cells if cell['state'] not in UNDRAWN]
            minutes, late_count, complete = daily_late(day_cells)
            day_counts = distribution(day_drawn)
            day_groups = group_counts(day_cells, self._tp_live_ok(strip, work_date, today))[0]
            trend.append({
                'date': work_date.isoformat(), 'label': f'{work_date:%d/%m}', 'weekday': WEEKDAY_LABELS[work_date.weekday()],
                'weekday_full': WEEKDAY_FULL_LABELS[work_date.weekday()], 'future': work_date > today,
                'is_today': work_date == today, 'selected': start <= work_date <= end, 'sunday': work_date.weekday() == 6,
                'people': len(day_drawn), 'has_in': sum(1 for cell in day_drawn if cell['in']),
                'has_out': sum(1 for cell in day_drawn if cell['out']),
                'attention': day_counts['missing'] + day_counts['review'], 'absent': day_counts['absent'],
                'late_minutes': minutes, 'late_people': late_count, 'late_complete': complete, 'counts': day_counts,
                'groups': day_groups, 'group_day': work_date == group_day,
            })
        order = {employee_id: index for index, employee_id in enumerate(ids)}
        rows = []
        for work_date in reversed([day for day in dates if day <= today]):
            for employee_id in ids:
                cell = cells[employee_id, work_date]
                if cell['state'] in UNDRAWN:
                    continue
                if status == 'attention' and cell['state'] not in ATTENTION:
                    continue
                if status == 'late' and not (late_of(cell) or 0) > 0:
                    continue
                if status not in ('attention', 'all', 'late') and cell['state'] != status:
                    continue
                person = people[employee_id]
                rows.append({'employee_id': employee_id, 'name': person['name'], 'code': person['code'],
                             'department': person['department'], 'date': work_date.isoformat(),
                             'day_label': day_label(work_date), 'in': cell['in'], 'out': cell['out'],
                             'state': cell['state'], 'state_label': cell['label'], 'late': cell['late'],
                             'day_note': cell.get('day_note') or '',
                             'source': cell['source'], 'cleared': bool(cell.get('cleared')),
                             'can_delete': _cell_can_delete(cell), 'order': order[employee_id]})
        page_rows, pager = _page(rows, params, default_size=100)
        can_admin_edit = self.env['tp.hr.attendance.correction']._tp_is_edit_admin(company)
        return dict({
            'mode': mode, 'date': anchor.isoformat(), 'start': start.isoformat(), 'end': end.isoformat(),
            'today': today.isoformat(), 'follow_current': follow_current, 'server_time': clock,
            'period_label': period_title(mode, start, end), 'unit': unit,
            'trend_label': (f'Tuần {range_label(trend_start, trend_end)}' if per_day else period_title(mode, start, end)),
            'future': start > today, 'includes_today': start <= today <= end,
            'department_id': department_id, 'unit_scope': unit_scope, 'search': term, 'status': status,
            'kpis': kpis, 'statuses': statuses, 'trend': trend, 'groups': groups,
            'recent': recent, 'recent_info': recent_info,
            'rows': page_rows, 'labels': LABELS, 'has_leave_source': has_leave,
            'source': strip, 'departments': self._tp_departments(company),
            'units': self._tp_unit_options(company),
            'can_admin_edit': can_admin_edit,
        }, **pager, **self._tp_flags(company))

    # --------------------------------------------------------------- sheet
    @api.model
    def _tp_sheet_codes(self, company, employee_ids):
        # The employee number shown by the attendance device, for an already-authorized employee scope only;
        # the device's internal identity key is never returned.
        codes = defaultdict(list)
        for image in self.env['tp.hr.attendance.enti.employee.image'].sudo().search_fetch([
            ('company_id', '=', company.id), ('employee_id', 'in', employee_ids), ('mapping_state', '=', 'mapped'),
        ], ['employee_id', 'ma_nv'], order='id'):
            if image.ma_nv and image.ma_nv not in codes[image.employee_id.id]:
                codes[image.employee_id.id].append(image.ma_nv)
        for src_code in self.env['tp.hr.attendance.source.code'].sudo().search([
            ('company_id', '=', company.id), ('employee_id', 'in', employee_ids),
            ('source_id.kind', '=', 'device_gateway'),
        ], order='id'):
            if not codes.get(src_code.employee_id.id) and src_code.external_code:
                codes[src_code.employee_id.id].append(src_code.external_code)
        return {employee_id: ' / '.join(values) for employee_id, values in codes.items() if values}

    @staticmethod
    def _tp_filter_sheet_people(ordered, cells, start, end, state_filter):
        """Filter employee rows on Bảng chấm công & Excel export across single-day and multi-day modes."""
        if not state_filter or not ordered:
            return ordered
        days = dates_between(start, end)
        if state_filter == 'attention':
            return [person for person in ordered if any(cells[person['id'], day]['state'] in ATTENTION for day in days)]
        return [person for person in ordered if any(cells[person['id'], day]['state'] == state_filter for day in days)]

    @api.model
    def tp_sheet(self, params=None):
        """Canonical Vào/Ra matrix, paginated by employee after applying the full server-side filter."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        mode, anchor, start, end, today = self._tp_period(params)
        department_id = int(params.get('department_id') or 0)
        unit_scope, _active_sub = self._tp_parse_unit_scope(company, params.get('unit_scope'))
        term = (params.get('search') or '').strip()
        state_filter = (params.get('state') or '').strip()
        people = self._tp_people(company, department_id, term, start, end, unit_scope=unit_scope)
        ordered = list(people.values())
        sheet_depts = self.env['hr.department'].browse(
            {person['department_id'] for person in ordered if person.get('department_id')}
        )
        if not sheet_depts and department_id:
            sheet_depts = self.env['hr.department'].browse(department_id).exists()
        result = {'mode': mode, 'date': anchor.isoformat(), 'start': start.isoformat(), 'end': end.isoformat(), 'today': today.isoformat(),
                  'labels': LABELS, 'departments': self._tp_departments(company),
                  'units': self._tp_unit_options(company), 'unit_scope': unit_scope,
                  'source': self._tp_source_strip(company, today), 'state': state_filter}
        result.update(self._tp_flags(company, departments=sheet_depts if department_id else None))
        cells, has_leave = self._tp_presence(company, people, start, end, today)
        result['has_leave_source'] = has_leave
        filtered_people = self._tp_filter_sheet_people(ordered, cells, start, end, state_filter)
        if mode == 'day':
            rows = []
            for person in filtered_people:
                cell = cells[person['id'], start]
                rows.append(dict(person, date=start.isoformat(), day_label=day_label(start), **{'in': cell['in'], 'out': cell['out']},
                                 state=cell['state'], state_label=cell['label'], late_minutes=late_of(cell),
                                 day_note=cell.get('day_note') or '',
                                 cleared=bool(cell.get('cleared')), can_delete=_cell_can_delete(cell)))
            result.update(period_label=day_label(start), late_note=self._tp_day_late_note(company, people, cells, start))
        else:
            views = self._tp_late_views(company, list(people), cells, start, end)
            absence_note = self._tp_absence_note(company, start, end)
            absences = self._tp_absences(list(people), cells, start, end, absence_note == RULE_NOTE)
            rows = [dict(person, late=views[person['id']], absent=absences[person['id']]) for person in filtered_people]
            exact = [row for row in rows if row['late']['state'] == 'exact']
            sources = sorted({row['late']['note'] for row in exact if row['late']['note']})
            result.update(period_label=period_title(mode, start, end), late_source=' · '.join(sources),
                          late_summary={'people': len(exact), 'count': sum(row['late']['count'] for row in exact),
                                        'minutes': sum(row['late']['minutes'] for row in exact)} if exact else None,
                          absence_note=absence_note)
        page_rows, pager = _page(rows, params)
        days = dates_between(start, end)
        views = self._tp_late_views(company, list(people), cells, start, end) if mode == 'day' else views
        absence_note = self._tp_absence_note(company, start, end)
        absences = self._tp_absences(list(people), cells, start, end, absence_note == RULE_NOTE) if mode == 'day' else absences
        codes = self._tp_sheet_codes(company, [row['id'] for row in page_rows])
        # DEC-068 / DEC-076: System Admins may directly adjust any employee's attendance, including self.
        Correction = self.env['tp.hr.attendance.correction']
        can_admin_edit = Correction._tp_is_edit_admin(company)
        result['can_admin_edit'] = can_admin_edit
        include_adjustments = bool(self.env.user.has_group(HR_MANAGER) or is_correction_admin(self.env, company))
        dup_days = self._tp_duplicate_days(company, [row['id'] for row in page_rows], start, end)
        sheet_overrides = self.env['tp.hr.attendance.sheet.override']._tp_map_for_period(
            company, [row['id'] for row in page_rows], start, end,
        )
        serials = defaultdict(int)
        for row in rows:
            serials[row['department_id']] += 1
            row['stt'] = serials[row['department_id']]
        for row in page_rows:
            row['can_edit'] = can_admin_edit
            person_cells = {day: cells[row['id'], day] for day in days}
            row_note = person_note(
                person_cells, views[row['id']], None, row.get('archived', False),
                duplicate_days=dup_days.get(row['id']), today=today, include_adjustments=include_adjustments,
            )
            row.update(machine_code=codes.get(row['id'], ''), late=views[row['id']], absent=absences[row['id']],
                       note=row_note, has_override=False, note_mode='auto',
                       cells=[{'date': day.isoformat(),
                               'can_delete': _cell_can_delete(cells[row['id'], day]),
                               **{key: cells[row['id'], day][key]
                                  for key in (
                                      'in', 'out', 'state', 'label', 'late', 'cleared',
                                      'day_note', 'request_notes', 'manual_note', 'note_suppressed', 'tp_leave_conflict',
                                      'leave_note', 'conflict_note', 'leave_unit', 'leave_half_label',
                                      'late_request', 'late_actual', 'late_excused', 'late_unexcused', 'late_request_note',
                                      'early_request', 'early_actual', 'early_excused', 'early_unexcused', 'early_request_note',
                                      'ot_planned_minutes', 'ot_actual_minutes', 'ot_note',
                                      'swap_role', 'swap_note', 'is_business_trip',
                                  )}}
                              for day in days])
            ov = sheet_overrides.get(row['id'])
            if ov:
                ov._tp_apply_to_sheet_row(row)
        result.update(day_columns=[{'date': day.isoformat(), 'label': str(day.day),
                                    'weekday': WEEKDAY_LABELS[day.weekday()], 'weekend': day.weekday() >= 5}
                                   for day in days], absence_note=absence_note)
        result.update(rows=page_rows, **pager)
        return result

    @api.model
    def _tp_person_data(self, company, person, start, end, today):
        cells, _has_leave = self._tp_presence(company, [person['id']], start, end, today)
        view = self._tp_late_views(company, [person['id']], cells, start, end)[person['id']]
        absence_note = self._tp_absence_note(company, start, end)
        absence = self._tp_absences([person['id']], cells, start, end, absence_note == RULE_NOTE)[person['id']]
        rows = []
        ordered_dates = sorted(
            dates_between(start, end),
            key=lambda d: (d > today, -d.toordinal() if d <= today else d.toordinal()),
        )
        for work_date in ordered_dates:
            cell = cells[person['id'], work_date]
            rows.append({'date': work_date.isoformat(), 'day_label': day_label(work_date), 'in': cell['in'], 'out': cell['out'],
                         'state': cell['state'], 'state_label': cell['label'], 'weekend': work_date.weekday() >= 5,
                         'sunday': work_date.weekday() == 6, 'late': late_of(cell) if cell['state'] not in UNDRAWN else None,
                         'future': work_date > today, 'is_today': work_date == today,
                         'corrected': cell.get('source') == 'correction' and not cell.get('cleared'),
                         'cleared': bool(cell.get('cleared')),
                         'leave_unit': cell.get('leave_unit') or '',
                         'leave_half_label': cell.get('leave_half_label') or '',
                         'leave_note': cell.get('leave_note') or '',
                         'conflict_note': cell.get('conflict_note') or '',
                         'manual_note': cell.get('manual_note') or '',
                         'note_suppressed': bool(cell.get('note_suppressed')),
                         'day_note': cell.get('day_note') or '',
                         'request_notes': list(cell.get('request_notes') or []),
                         'late_request': cell.get('late_request'),
                         'late_actual': cell.get('late_actual'),
                         'late_excused': cell.get('late_excused'),
                         'late_unexcused': cell.get('late_unexcused'),
                         'late_request_note': cell.get('late_request_note') or '',
                         'early_request': cell.get('early_request'),
                         'early_actual': cell.get('early_actual'),
                         'early_excused': cell.get('early_excused'),
                         'early_unexcused': cell.get('early_unexcused'),
                         'early_request_note': cell.get('early_request_note') or '',
                         'ot_planned_minutes': cell.get('ot_planned_minutes') or 0,
                         'ot_actual_minutes': cell.get('ot_actual_minutes'),
                         'ot_note': cell.get('ot_note') or '',
                         'swap_role': cell.get('swap_role') or '',
                         'swap_note': cell.get('swap_note') or '',
                         'is_business_trip': bool(cell.get('is_business_trip')),
                         'can_delete': _cell_can_delete(cell)})
        return {'employee': {key: person[key] for key in ('id', 'name', 'code', 'department')},
                'start': start.isoformat(), 'end': end.isoformat(), 'period_label': range_label(start, end),
                'late': view, 'absent': dict(absence, note=absence_note), 'rows': rows, 'today': today.isoformat(),
                'labels': LABELS}

    @api.model
    def tp_person(self, params=None):
        """Day times of one colleague for the viewed range (same shared read policy as the sheet)."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        mode, _anchor, start, end, today = self._tp_period(dict(params, mode=params.get('mode') or 'range'))
        if mode == 'day':
            start, end = period_range('week', start)
        employee_id = int(params.get('employee_id') or 0)
        people = self._tp_people(company, start=start, end=end)
        if employee_id not in people:
            raise UserError(self.env._('Không tìm thấy nhân viên trong công ty đang chọn.'))
        result = self._tp_person_data(company, people[employee_id], start, end, today)
        # Only the Original Admin gets the "Sửa công" action (DEC-068); the edit RPC re-checks it.
        employee = self.env['hr.employee'].sudo().with_context(active_test=False).browse(employee_id)
        result['can_admin_edit'] = self.env['tp.hr.attendance.correction']._tp_can_admin_edit(company, employee)
        return result

    # ----------------------------------------------------------- own view
    @api.model
    def _tp_mine_dataset(self, company, employee, params, can_admin_edit=False):
        """Build full personal attendance rows, period summary and filtered rows for the logged-in employee."""
        mode = params.get('mode') if params.get('mode') in ('week', 'month', 'range') else 'month'
        state_filter = (params.get('state') or '').strip()
        weekday_filter = str(params.get('weekday') or '').strip()
        if state_filter not in MINE_STATE_FILTERS or weekday_filter not in MINE_WEEKDAY_FILTERS:
            raise UserError(self.env._('Bộ lọc công cá nhân không hợp lệ.'))
        mode, _anchor, start, end, today = self._tp_period(dict(params, mode=mode))
        cells, has_leave = self._tp_presence(company, [employee.id], start, end, today)
        late = self._tp_late_views(company, [employee.id], cells, start, end)[employee.id]
        absence_note = self._tp_absence_note(company, start, end)
        absence = self._tp_absences([employee.id], cells, start, end, absence_note == RULE_NOTE)[employee.id]
        day_ids = [cell['day_id'] for cell in cells.values() if cell.get('day_id')]
        day_records = {day.id: day for day in self.browse(day_ids)} if day_ids else {}
        session_sources = dict(self.env['tp.hr.attendance.session']._fields['source'].selection)
        Correction = self.env['tp.hr.attendance.correction']
        request_states = dict(Correction._fields['state'].selection)
        requests = Correction.search([
            ('company_id', '=', company.id), ('employee_id', '=', employee.id),
            ('work_date', '>=', start), ('work_date', '<=', end),
        ])
        by_date_requests = defaultdict(list)
        for req in requests:
            is_clear = req.operation_kind == 'clear_day'
            by_date_requests[req.work_date].append({
                'id': req.id, 'name': req.name, 'state': req.state,
                'operation_kind': req.operation_kind,
                'state_label': (
                    'Admin hệ thống đã xóa công' if is_clear
                    else ('Admin hệ thống đã sửa' if req.admin_edit else request_states[req.state])
                ),
                'admin_edit': req.admin_edit,
                'requested_in': '' if is_clear else clock_label(req.requested_in),
                'requested_out': '' if is_clear else out_label(req.requested_out),
                'requested_in_float': False if is_clear else req.requested_in,
                'requested_out_float': False if is_clear else req.requested_out,
                'replaced_times': req.replaced_times or '',
                'reason': req.reason or '', 'evidence_name': req.evidence_name or '',
                'has_evidence': bool(req.evidence_file),
                'review_note': req.review_note or '',
                'withdraw_reason': req.withdraw_reason or '',
                'withdrawn_at': fields.Datetime.context_timestamp(
                    self.with_context(tz=DEFAULT_TZ), req.withdrawn_at,
                ).strftime('%d/%m/%Y %H:%M') if req.withdrawn_at else '',
                'can_withdraw': req.tp_can_withdraw,
            })
        # Load caller's own attendance requests (all 8 types) in [start, end] for direct day linking
        by_date_att_reqs = defaultdict(list)
        if 'tp.request' in self.env:
            Req = self.env['tp.request']
            att_kinds = (
                'leave_request', 'late_arrival', 'early_leave', 'attendance_supplement',
                'attendance_correction', 'business_trip', 'overtime_request', 'shift_swap',
            )
            kind_labels = {
                'leave_request': 'Nghỉ phép',
                'late_arrival': 'Xin đi muộn',
                'early_leave': 'Xin về sớm',
                'attendance_supplement': 'Bổ sung chấm công',
                'attendance_correction': 'Điều chỉnh công',
                'business_trip': 'Công tác / Ngoài VP',
                'overtime_request': 'Đăng ký tăng ca',
                'shift_swap': 'Đổi ca / Làm bù',
            }
            req_dom = [
                ('company_id', '=', company.id),
                ('requester_user_id', '=', self.env.uid),
                ('handler_kind', 'in', att_kinds),
            ]
            for areq in Req.search(req_dom, order='submitted_at desc, id desc'):
                info = {
                    'id': areq.id,
                    'version': areq.version,
                    'code': areq.code,
                    'title': areq.title,
                    'handler_kind': areq.handler_kind,
                    'type_label': kind_labels.get(areq.handler_kind, areq.type_id.name or 'Yêu cầu'),
                    'approval_state': areq.approval_state,
                    'status_label': areq._tp_status_label() if hasattr(areq, '_tp_status_label') else areq.approval_state,
                    'time_summary': areq._tp_attendance_time_summary() if hasattr(areq, '_tp_attendance_time_summary') else '',
                    'decided_summary': areq._tp_decided_summary() if hasattr(areq, '_tp_decided_summary') else '',
                    'can_withdraw': bool(areq.approval_state in ('draft', 'pending', 'returned') and areq.type_id.allow_withdraw),
                    'url': f'/app/cham-cong/yeu-cau?don={areq.id}',
                }
                hk = areq.handler_kind
                if hk in ('leave_request', 'business_trip') and areq.leave_date_from and areq.leave_date_to:
                    if areq.leave_date_from <= end and areq.leave_date_to >= start:
                        for d in dates_between(max(areq.leave_date_from, start), min(areq.leave_date_to, end)):
                            by_date_att_reqs[d].append(info)
                elif hk == 'late_arrival' and getattr(areq, 'late_date', False):
                    if start <= areq.late_date <= end:
                        by_date_att_reqs[areq.late_date].append(info)
                elif hk == 'early_leave' and getattr(areq, 'early_date', False):
                    if start <= areq.early_date <= end:
                        by_date_att_reqs[areq.early_date].append(info)
                elif hk in ('attendance_supplement', 'attendance_correction') and areq.att_work_date:
                    if start <= areq.att_work_date <= end:
                        by_date_att_reqs[areq.att_work_date].append(info)
                elif hk == 'overtime_request' and getattr(areq, 'ot_date', False):
                    if start <= areq.ot_date <= end:
                        by_date_att_reqs[areq.ot_date].append(info)
                elif hk == 'shift_swap':
                    seen_sw = set()
                    for sd in (getattr(areq, 'swap_from_date', False), getattr(areq, 'swap_to_date', False)):
                        if sd and sd not in seen_sw and start <= sd <= end:
                            seen_sw.add(sd)
                            by_date_att_reqs[sd].append(info)

        tz_ctx = self.with_context(tz=DEFAULT_TZ)
        all_rows = []
        ordered_dates = sorted(
            dates_between(start, end),
            key=lambda d: (d > today, -d.toordinal() if d <= today else d.toordinal()),
        )
        for work_date in ordered_dates:
            cell = cells[employee.id, work_date]
            record = day_records.get(cell.get('day_id'))
            sessions = []
            if record:
                for session in record.session_ids.sorted('check_in'):
                    sessions.append({
                        'in': utc_to_local(session.check_in).strftime('%H:%M') if session.check_in else '',
                        'out': utc_to_local(session.check_out).strftime('%H:%M') if session.check_out else '',
                        'hours': session.worked_hours,
                        'source': session.source,
                        'source_label': session_sources.get(session.source, ''),
                    })
            day_requests = by_date_requests.get(work_date, [])
            day_att_reqs = by_date_att_reqs.get(work_date, [])
            updated_at = ''
            if record and record.source_updated_at:
                stamp = fields.Datetime.context_timestamp(tz_ctx, record.source_updated_at)
                updated_at = stamp.strftime('%d/%m/%Y %H:%M')
            weekday_index = work_date.weekday()
            conflict_note = cell.get('conflict_note') or ''
            leave_note = cell.get('leave_note') or ''
            late_request_note = cell.get('late_request_note') or ''
            day_note = cell.get('day_note') or ''
            has_detail = bool(
                sessions or day_requests or day_att_reqs or cell.get('source') or record
                or conflict_note or leave_note or late_request_note or day_note
                or cell.get('cleared') or (can_admin_edit and work_date <= today) or ('tp.request' in self.env),
            )
            all_rows.append({
                'date': work_date.isoformat(),
                'day_label': day_label(work_date),
                'date_display': f'{work_date:%d/%m/%Y}',
                'weekday': WEEKDAY_LABELS[weekday_index],
                'weekday_full': WEEKDAY_FULL_LABELS[weekday_index],
                'weekday_index': weekday_index,
                'in': cell['in'],
                'out': cell['out'],
                'state': cell['state'],
                'state_label': cell['label'],
                'status_label': mine_row_status(cell['state'], cell['in'], cell['out']),
                'source': cell.get('source') or '',
                'cleared': bool(cell.get('cleared')),
                'can_delete': _cell_can_delete(cell),
                'late': late_of(cell) if cell['state'] not in UNDRAWN else None,
                'late_actual': cell.get('late_actual'),
                'late_excused': cell.get('late_excused'),
                'late_unexcused': cell.get('late_unexcused'),
                'late_request': cell.get('late_request'),
                'late_request_note': late_request_note,
                'early_actual': cell.get('early_actual'),
                'early_excused': cell.get('early_excused'),
                'early_unexcused': cell.get('early_unexcused'),
                'early_request': cell.get('early_request'),
                'early_request_note': cell.get('early_request_note') or '',
                'ot_planned_minutes': cell.get('ot_planned_minutes') or 0,
                'ot_actual_minutes': cell.get('ot_actual_minutes'),
                'ot_note': cell.get('ot_note') or '',
                'swap_role': cell.get('swap_role') or '',
                'swap_note': cell.get('swap_note') or '',
                'is_business_trip': bool(cell.get('is_business_trip')),
                'leave_unit': cell.get('leave_unit') or '',
                'leave_half_label': cell.get('leave_half_label') or '',
                'weekend': weekday_index >= 5,
                'sunday': weekday_index == 6,
                'future': work_date > today,
                'is_today': work_date == today,
                'sessions': sessions,
                'requests': day_requests,
                'attendance_requests': day_att_reqs,
                'updated_at': updated_at,
                'conflict_note': conflict_note,
                'leave_note': leave_note,
                'manual_note': cell.get('manual_note') or '',
                'day_note': day_note,
                'request_notes': list(cell.get('request_notes') or []),
                'has_detail': has_detail,
            })
        summary = summarize_mine_rows(all_rows)
        filtered_rows = filter_mine_rows(all_rows, state_filter, weekday_filter)
        return {
            'mode': mode, 'start': start, 'end': end, 'today': today,
            'has_leave_source': has_leave, 'late': late, 'absent': dict(absence, note=absence_note),
            'all_rows': all_rows, 'filtered_rows': filtered_rows, 'summary': summary,
            'applied_filters': {'state': state_filter, 'weekday': weekday_filter},
        }

    @api.model
    def tp_mine(self, params=None):
        """"Công của tôi": the employee always comes from the session user; client IDs are ignored."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        employee = self.env['tp.hr.attendance.correction']._tp_own_employee(company)
        today = local_today(DEFAULT_TZ)
        if not employee:
            return {'has_employee': False, 'today': today.isoformat(),
                    'message': self.env._('Tài khoản chưa gắn hồ sơ nhân viên trong công ty đang chọn; cần admin/HR gắn hồ sơ.')}
        Correction = self.env['tp.hr.attendance.correction']
        can_admin_edit = Correction._tp_can_admin_edit(company, employee)
        dataset = self._tp_mine_dataset(company, employee, params, can_admin_edit=can_admin_edit)
        start, end = dataset['start'], dataset['end']
        page_rows, pager = _page(dataset['filtered_rows'], params, default_size=100)
        return dict({
            'has_employee': True,
            'has_request_app': 'tp.request' in self.env,
            'can_admin_edit': can_admin_edit,
            'employee': {
                'id': employee.id,
                'name': employee.name,
                'code': employee.tp_employee_code or '',
                'department': employee.department_id.name or '',
            },
            'mode': dataset['mode'],
            'date': start.isoformat(),
            'start': start.isoformat(),
            'end': end.isoformat(),
            'today': dataset['today'].isoformat(),
            'period_label': period_title(dataset['mode'], start, end),
            'range_display': f'{start:%d/%m/%Y} – {end:%d/%m/%Y}',
            'late': dataset['late'],
            'absent': dataset['absent'],
            'summary': dataset['summary'],
            'period_days': len(dataset['all_rows']),
            'has_leave_source': dataset['has_leave_source'],
            'applied_filters': dataset['applied_filters'],
            'reference_hours': self._tp_reference_hours(),
            'rows': page_rows,
            'labels': LABELS,
            'source': self._tp_source_strip(company, dataset['today']),
        }, **pager)

    # -------------------------------------------------------------- export
    @api.model
    def _tp_duplicate_days(self, company, employee_ids, start, end):
        """Return ``{employee_id: {work_date}}`` where ENTI has >1 record for the same employee & day."""
        if not employee_ids:
            return {}
        seen = defaultdict(set)
        for rec in self.env['tp.hr.attendance.enti.day'].sudo().search_fetch([
                ('company_id', '=', company.id), ('employee_id', 'in', list(employee_ids)),
                ('work_date', '>=', start), ('work_date', '<=', end),
                ('state', 'in', ('applied', 'superseded_correction'))],
                ['source_id', 'employee_id', 'work_date', 'key_nv']):
            seen[rec.source_id.id, rec.employee_id.id, rec.work_date].add(rec.key_nv)
        dups = defaultdict(set)
        for (_source_id, employee_id, work_date), keys in seen.items():
            if len(keys) > 1:
                dups[employee_id].add(work_date)
        return dups

    @api.model
    def _tp_export_book(self, company, people, start, end, today, *, mode, scope='', detail_dates=None, detail_note='', include_adjustments=False):
        """Build the ``Report`` attendance workbook for ``people`` over ``[start, end]``."""
        ids = [person['id'] for person in people]
        cells, _has_leave = self._tp_presence(company, ids, start, end, today)
        views = self._tp_late_views(company, ids, cells, start, end)
        days = dates_between(start, end)
        codes = self._tp_sheet_codes(company, ids)
        start_hour = parse_hours(self._tp_reference_hours())[0]
        dup_days = self._tp_duplicate_days(company, ids, start, end)
        sheet_overrides = self.env['tp.hr.attendance.sheet.override']._tp_map_for_period(company, ids, start, end)
        groups, by_department = [], {}
        for person in people:
            key = person['department_id'] or 0
            if key not in by_department:
                by_department[key] = {'name': person['department'] or 'Chưa có phòng ban', 'people': []}
                groups.append(by_department[key])
            view = views[person['id']]
            person_cells = {
                day: (cells[person['id'], day] if (detail_dates is None or day in detail_dates) else {'state': 'future'})
                for day in days
            }
            late_count, late_minutes = export_late_totals(
                person_cells, None if detail_dates is not None else view, start_hour=start_hour, today=today,
            )
            worked_days = worked_days_count(person_cells)
            emp_dups = {day for day in dup_days.get(person['id'], ()) if detail_dates is None or day in detail_dates}
            entry = {
                'code': person['code'], 'name': person['name'], 'job': person.get('job') or '',
                'machine_code': codes.get(person['id'], ''),
                'cells': person_cells,
                'worked_days': worked_days,
                'late': {'count': late_count, 'minutes': late_minutes},
                'note': person_note(
                    person_cells, view, None, person.get('archived', False),
                    duplicate_days=emp_dups, today=today, include_adjustments=include_adjustments,
                ),
            }
            ov = sheet_overrides.get(person['id'])
            if ov and detail_dates is None:
                ov._tp_apply_to_export_person(entry)
            by_department[key]['people'].append(entry)
        ir_http = self.env['ir.http']
        env_info = ir_http._tp_env_info() if hasattr(ir_http, '_tp_env_info') else {}
        is_dev = bool(env_info.get('is_dev_review'))
        report = {
            'title': 'BẢNG CÔNG THÁNG [BẢN THỬ NGHIỆM DEV/REVIEW]' if is_dev else 'BẢNG CÔNG THÁNG',
            'period': f'Từ ngày {start:%d/%m/%Y} - Đến ngày {end:%d/%m/%Y}',
            'days': days,
            'groups': groups,
        }
        content, _totals = build_attendance_book(report)
        return content

    @api.model
    def _tp_book_result(self, name, start, end, content):
        ir_http = self.env['ir.http']
        env_info = ir_http._tp_env_info() if hasattr(ir_http, '_tp_env_info') else {}
        prefix = 'DEV-REVIEW_' if env_info.get('is_dev_review') else ''
        return {'filename': f'{prefix}{name}_{start:%d-%m-%Y}_den_{end:%d-%m-%Y}.xlsx',
                'data': base64.b64encode(content).decode()}

    @api.model
    def tp_export_sheet(self, params=None):
        """Shared export (whole filtered scope, never one page): HR manager, import assignee, or reviewer of every
        exported department only."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        mode, _anchor, start, end, today = self._tp_period(params)
        department_id = int(params.get('department_id') or 0)
        unit_scope = params.get('unit_scope') or ''
        term = (params.get('search') or '').strip()
        people = self._tp_people(company, department_id, term, start, end, unit_scope=unit_scope)
        departments = self.env['hr.department'].browse(
            {person['department_id'] for person in people.values() if person['department_id']})
        if not departments and department_id:
            departments = self.env['hr.department'].browse(department_id).exists()
        if not self._tp_can_export_shared(company, departments if department_id else None):
            raise AccessError(self.env._('Bạn chỉ được xuất dữ liệu bảng công trong đúng phạm vi phòng ban mình quản lý hoặc khi có quyền Quản lý nhân sự / Admin.'))
        ordered = list(people.values())
        state_filter = (params.get('state') or '').strip()
        if state_filter and ordered:
            cells, _has_leave = self._tp_presence(company, [person['id'] for person in ordered], start, end, today)
            ordered = self._tp_filter_sheet_people(ordered, cells, start, end, state_filter)
        include_adjustments = bool(self.env.user.has_group(HR_MANAGER) or is_correction_admin(self.env, company))
        content = self._tp_export_book(
            company, ordered, start, end, today, mode=mode, include_adjustments=include_adjustments,
        )
        _logger.info('Attendance sheet export by user %s: %s..%s, %s people, mode %s',
                     self.env.uid, start, end, len(ordered), mode)
        return self._tp_book_result('Bang_cong', start, end, content)

    @api.model
    def tp_export_mine(self, params=None):
        """Own attendance only (owner from the session, client ids ignored). Uses the same Report layout."""
        self.check_access('read')
        params = dict(params or {})
        company = self.env.company
        employee = self.env['tp.hr.attendance.correction']._tp_own_employee(company)
        if not employee:
            raise UserError(self.env._('Tài khoản chưa gắn hồ sơ nhân viên trong công ty đang chọn; cần admin/HR gắn hồ sơ.'))
        dataset = self._tp_mine_dataset(company, employee, params)
        start, end = dataset['start'], dataset['end']
        applied = dataset['applied_filters']
        has_filter = bool(applied['state'] or applied['weekday'])
        person = {'id': employee.id, 'code': employee.tp_employee_code or '', 'name': employee.name or '',
                  'department': employee.department_id.name or '', 'department_id': employee.department_id.id or False,
                  'job': employee.job_title or employee.job_id.name or ''}
        filtered = {fields.Date.to_date(row['date']) for row in dataset['filtered_rows']}
        people_list = [] if (has_filter and not filtered) else [person]
        content = self._tp_export_book(
            company, people_list, start, end, dataset['today'], mode=dataset['mode'],
            detail_dates=filtered if has_filter else None, include_adjustments=True)
        return self._tp_book_result('Cong_cua_toi', start, end, content)
