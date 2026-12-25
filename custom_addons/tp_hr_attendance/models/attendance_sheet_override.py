"""System Admin full sheet-row overrides & note deletion for the Attendance Board (ATT-ADMIN-SHEET-EDIT-001).

Strictly restricted to Supreme Admin and co-equal System Admins (``require_original_admin`` — DEC-076).
Allows editing, clearing, or restoring every displayed column of an employee's attendance sheet row
(code, name, machine ID, job title, late count, late minutes, absent days, worked days, and note)
for a specific period, synchronized identically between Web (``tp_sheet``) and Excel (``tp_export_sheet``),
while preserving HR master records and attendance correction audit history intact.
"""
import logging
from datetime import timedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .attendance_common import (
    ADVISORY_KEY,
    DEFAULT_TZ,
    deny_direct,
    internal,
    local_today,
    require_original_admin,
)
from .attendance_export import export_late_totals, person_note, worked_days_count
from .attendance_logic import dates_between
from .attendance_overview import MAX_RANGE_DAYS, RULE_NOTE, period_title

_logger = logging.getLogger(__name__)

MODE_FULL = [
    ('auto', 'Tự động'),
    ('custom', 'Tùy chỉnh'),
    ('cleared', 'Xóa trống'),
]
MODE_NAME = [
    ('auto', 'Tự động'),
    ('custom', 'Tùy chỉnh'),
]
TEXT_FIELD_SPECS = {
    'code': ('code_mode', 'code_override', 64, True, 'Mã nhân viên'),
    'name': ('name_mode', 'name_override', 160, False, 'Tên nhân viên'),
    'machine_code': ('machine_code_mode', 'machine_code_override', 64, True, 'ID máy chấm công'),
    'job': ('job_mode', 'job_override', 160, True, 'Chức vụ'),
    'note': ('note_mode', 'note_override', 2000, True, 'Ghi chú'),
}
INT_FIELD_SPECS = {
    'late_count': ('late_count_mode', 'late_count_override', 366, 'Số lần đi muộn'),
    'late_minutes': ('late_minutes_mode', 'late_minutes_override', 100000, 'Số phút đi muộn'),
}
FLOAT_FIELD_SPECS = {
    'absent_days': ('absent_days_mode', 'absent_days_override', float(MAX_RANGE_DAYS), 'Số ngày vắng'),
    'worked_days': ('worked_days_mode', 'worked_days_override', float(MAX_RANGE_DAYS), 'Số ngày công'),
}
ALL_OVERRIDE_MODES = (
    'code_mode', 'name_mode', 'machine_code_mode', 'job_mode',
    'late_count_mode', 'late_minutes_mode', 'absent_days_mode', 'worked_days_mode', 'note_mode',
)


def _clean_number(value):
    """Return int when whole number, else rounded float (up to 2 decimals) for crisp sheet display."""
    if value is None:
        return None
    rounded = round(float(value), 2)
    return int(rounded) if rounded.is_integer() else rounded


class AttendanceSheetOverride(models.Model):
    _name = 'tp.hr.attendance.sheet.override'
    _table = 'tp_dieu_chinh_bang_cong'
    _description = 'Điều chỉnh trực tiếp dòng bảng chấm công (Admin hệ thống)'
    _order = 'date_from desc, id desc'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', 'Công ty', required=True, index=True, ondelete='cascade')
    employee_id = fields.Many2one(
        'hr.employee', 'Nhân viên', required=True, index=True, check_company=True, ondelete='cascade',
    )
    date_from = fields.Date('Từ ngày', required=True, index=True)
    date_to = fields.Date('Đến ngày', required=True, index=True)

    code_mode = fields.Selection(MODE_FULL, 'Chế độ mã NV', default='auto', required=True)
    code_override = fields.Char('Mã nhân viên tùy chỉnh')
    name_mode = fields.Selection(MODE_NAME, 'Chế độ tên NV', default='auto', required=True)
    name_override = fields.Char('Tên nhân viên tùy chỉnh')
    machine_code_mode = fields.Selection(MODE_FULL, 'Chế độ ID máy', default='auto', required=True)
    machine_code_override = fields.Char('ID máy chấm công tùy chỉnh')
    job_mode = fields.Selection(MODE_FULL, 'Chế độ chức vụ', default='auto', required=True)
    job_override = fields.Char('Chức vụ tùy chỉnh')

    late_count_mode = fields.Selection(MODE_FULL, 'Chế độ số lần đi muộn', default='auto', required=True)
    late_count_override = fields.Integer('Số lần đi muộn tùy chỉnh', default=0)
    late_minutes_mode = fields.Selection(MODE_FULL, 'Chế độ phút đi muộn', default='auto', required=True)
    late_minutes_override = fields.Integer('Số phút đi muộn tùy chỉnh', default=0)
    absent_days_mode = fields.Selection(MODE_FULL, 'Chế độ số ngày vắng', default='auto', required=True)
    absent_days_override = fields.Float('Số ngày vắng tùy chỉnh', digits=(5, 2), default=0.0)
    worked_days_mode = fields.Selection(MODE_FULL, 'Chế độ số ngày công', default='auto', required=True)
    worked_days_override = fields.Float('Số ngày công tùy chỉnh', digits=(5, 2), default=0.0)

    note_mode = fields.Selection(MODE_FULL, 'Chế độ ghi chú', default='auto', required=True)
    note_override = fields.Text('Ghi chú tùy chỉnh')

    updated_by_id = fields.Many2one('res.users', 'Người chỉnh cuối', readonly=True, groups='base.group_system')
    updated_at = fields.Datetime('Chỉnh sửa lúc', readonly=True, groups='base.group_system')
    last_reason = fields.Char('Lý do gần nhất', readonly=True, groups='base.group_system')
    audit_log = fields.Json('Nhật ký điều chỉnh', readonly=True, groups='base.group_system')

    _period_unique = models.UniqueIndex(
        '(company_id, employee_id, date_from, date_to)',
        'Mỗi nhân viên chỉ có một bản ghi điều chỉnh cho mỗi kỳ bảng công.',
    )
    _period_valid = models.Constraint(
        'CHECK(date_to >= date_from)',
        'Ngày kết thúc kỳ phải sau hoặc bằng ngày bắt đầu.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        deny_direct(self)
        return super().create(vals_list)

    def write(self, vals):
        deny_direct(self)
        return super().write(vals)

    def unlink(self):
        deny_direct(self)
        return super().unlink()

    def _has_any_override(self):
        self.ensure_one()
        return any(self[field] != 'auto' for field in ALL_OVERRIDE_MODES)

    @api.model
    def _tp_map_for_period(self, company, employee_ids, date_from, date_to):
        """Batch-load ``{employee_id: override_record}`` for one exact sheet period (zero N+1)."""
        if not employee_ids or not date_from or not date_to:
            return {}
        recs = self.sudo().search([
            ('company_id', '=', company.id),
            ('employee_id', 'in', list(employee_ids)),
            ('date_from', '=', date_from),
            ('date_to', '=', date_to),
        ])
        return {rec.employee_id.id: rec for rec in recs}

    @api.model
    def _tp_validate_target(self, employee_id, date_from, date_to):
        company = self.env.company
        require_original_admin(
            self.env, company,
            self.env._('Chỉ Admin tối cao và Admin hệ thống mới được chỉnh sửa hoặc xóa ghi chú trên bảng chấm công.'),
        )
        employee = self.env['hr.employee'].sudo().with_context(active_test=False).browse(int(employee_id or 0)).exists()
        if not employee or employee.company_id != company:
            raise UserError(self.env._('Không tìm thấy nhân viên trong công ty đang chọn.'))
        if employee.user_id:
            from odoo.addons.tp_admin_delegation.models.guards import can_manage_account_target
            if not can_manage_account_target(self.env, employee.user_id, allow_self=True):
                raise AccessError(self.env._('Admin hệ thống được phân quyền không thể chỉnh sửa hoặc xóa ghi chú bảng công của Admin hệ thống tối cao.'))
        try:
            d_from = fields.Date.to_date(date_from) if date_from else False
            d_to = fields.Date.to_date(date_to) if date_to else False
        except (TypeError, ValueError):
            d_from, d_to = False, False
        if not d_from or not d_to or d_to < d_from:
            raise ValidationError(self.env._('Kỳ bảng chấm công không hợp lệ.'))
        if (d_to - d_from).days >= MAX_RANGE_DAYS:
            raise ValidationError(self.env._('Khoảng ngày vượt quá giới hạn %(days)s ngày.', days=MAX_RANGE_DAYS))
        return company, employee, d_from, d_to

    @api.model
    def _tp_broadcast_update(self, dates):
        group = self.env.ref('base.group_user', raise_if_not_found=False)
        if group:
            self.env['bus.bus'].sudo()._sendone(group, 'tp_hr_attendance/updated', {
                'at': fields.Datetime.now().isoformat(),
                'dates': [d.isoformat() for d in dates],
            })

    @api.model
    def _tp_sync_period_note_suppression(self, company, employee, d_from, d_to, suppressed):
        """Propagate period note deletion / restoration to per-day manual notes & correction note flags."""
        Day = internal(self.env['tp.hr.attendance.day'])
        Corr = internal(self.env['tp.hr.attendance.correction'])
        days = Day.search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('work_date', '>=', d_from),
            ('work_date', '<=', d_to),
        ])
        corrs = Corr.search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('work_date', '>=', d_from),
            ('work_date', '<=', d_to),
            ('state', '=', 'approved'),
        ])
        if suppressed:
            if days:
                days.write({'manual_note': False, 'note_suppressed': True})
            if corrs:
                corrs.write({'suppress_note': True})
        else:
            flagged_days = days.filtered('note_suppressed')
            if flagged_days:
                flagged_days.write({'note_suppressed': False})
            flagged_corrs = corrs.filtered('suppress_note')
            if flagged_corrs:
                flagged_corrs.write({'suppress_note': False})

    @api.model
    def _tp_compute_auto_row(self, company, employee, d_from, d_to):
        """Compute canonical auto values for one employee in ``[d_from, d_to]`` before sheet overrides."""
        Day = self.env['tp.hr.attendance.day']
        today = local_today(DEFAULT_TZ)
        people = Day._tp_people(company, start=d_from, end=d_to)
        person = people.get(employee.id) or {
            'id': employee.id,
            'code': employee.tp_employee_code or '',
            'name': employee.name or '',
            'department': employee.department_id.name or '',
            'department_id': employee.department_id.id or False,
            'job': employee.job_title or employee.job_id.name or '',
            'archived': not employee.active,
        }
        cells, _has_leave = Day._tp_presence(company, [employee.id], d_from, d_to, today)
        days = dates_between(d_from, d_to)
        person_cells = {day: cells[employee.id, day] for day in days}
        late = Day._tp_late_views(company, [employee.id], cells, d_from, d_to)[employee.id]
        absence_note = Day._tp_absence_note(company, d_from, d_to)
        absent = Day._tp_absences([employee.id], cells, d_from, d_to, absence_note == RULE_NOTE)[employee.id]
        machine_code = Day._tp_sheet_codes(company, [employee.id]).get(employee.id, '')
        dup_days = Day._tp_duplicate_days(company, [employee.id], d_from, d_to).get(employee.id)
        auto_note = person_note(
            person_cells, late, None, person.get('archived', False),
            duplicate_days=dup_days, today=today, include_adjustments=True,
        )
        worked_days = worked_days_count(person_cells)
        start_hour = Day._tp_plan(company, [employee.id], d_from, d_to).start_hour
        exp_late_count, exp_late_min = export_late_totals(person_cells, late, start_hour=start_hour, today=today)
        return {
            'code': person.get('code') or '',
            'name': person.get('name') or '',
            'machine_code': machine_code or '',
            'job': person.get('job') or '',
            'department': person.get('department') or '',
            'late_count': late['count'],
            'late_minutes': late['minutes'],
            'export_late_count': exp_late_count,
            'export_late_minutes': exp_late_min,
            'absent_days': _clean_number(absent['days']),
            'worked_days': _clean_number(worked_days),
            'note': auto_note or '',
        }

    def _tp_apply_to_sheet_row(self, row):
        """Apply this period override onto a single ``tp_sheet`` row dict in place."""
        self.ensure_one()
        has_ov = self._has_any_override()
        row['has_override'] = has_ov
        row['note_mode'] = self.note_mode
        if not has_ov:
            return row
        if self.code_mode == 'custom':
            row['code'] = self.code_override or ''
        elif self.code_mode == 'cleared':
            row['code'] = ''
        if self.name_mode == 'custom' and (self.name_override or '').strip():
            row['name'] = self.name_override.strip()
        if self.machine_code_mode == 'custom':
            row['machine_code'] = self.machine_code_override or ''
        elif self.machine_code_mode == 'cleared':
            row['machine_code'] = ''
        if self.job_mode == 'custom':
            row['job'] = self.job_override or ''
        elif self.job_mode == 'cleared':
            row['job'] = ''

        late = dict(row.get('late') or {})
        if self.late_count_mode == 'custom':
            late['count'] = max(0, int(self.late_count_override or 0))
            late['overridden_count'] = True
            if late.get('state') != 'exact' and late.get('minutes') is not None:
                late['state'] = 'exact'
        elif self.late_count_mode == 'cleared':
            late['count'] = None
            late['overridden_count'] = True
        if self.late_minutes_mode == 'custom':
            late['minutes'] = max(0, int(self.late_minutes_override or 0))
            late['overridden_minutes'] = True
            if late.get('state') != 'exact' and late.get('count') is not None:
                late['state'] = 'exact'
        elif self.late_minutes_mode == 'cleared':
            late['minutes'] = None
            late['overridden_minutes'] = True
        row['late'] = late

        absent = dict(row.get('absent') or {})
        if self.absent_days_mode == 'custom':
            absent['days'] = _clean_number(max(0.0, float(self.absent_days_override or 0.0)))
            absent['unknown'] = 0
            absent['overridden'] = True
        elif self.absent_days_mode == 'cleared':
            absent['days'] = None
            absent['unknown'] = 0
            absent['overridden'] = True
        row['absent'] = absent

        if self.note_mode == 'custom':
            row['note'] = (self.note_override or '').strip()
        elif self.note_mode == 'cleared':
            row['note'] = ''
        return row

    def _tp_apply_to_export_person(self, person_dict):
        """Apply this period override onto one ``_tp_export_book`` person dict so Excel matches Web 100%."""
        self.ensure_one()
        if not self._has_any_override():
            return person_dict
        if self.code_mode == 'custom':
            person_dict['code'] = self.code_override or ''
        elif self.code_mode == 'cleared':
            person_dict['code'] = ''
        if self.name_mode == 'custom' and (self.name_override or '').strip():
            person_dict['name'] = self.name_override.strip()
        if self.machine_code_mode == 'custom':
            person_dict['machine_code'] = self.machine_code_override or ''
        elif self.machine_code_mode == 'cleared':
            person_dict['machine_code'] = ''
        if self.job_mode == 'custom':
            person_dict['job'] = self.job_override or ''
        elif self.job_mode == 'cleared':
            person_dict['job'] = ''

        late = dict(person_dict.get('late') or {})
        if self.late_count_mode == 'custom':
            late['count'] = max(0, int(self.late_count_override or 0))
            late['count_cleared'] = False
        elif self.late_count_mode == 'cleared':
            late['count'] = None
            late['count_cleared'] = True
        if self.late_minutes_mode == 'custom':
            late['minutes'] = max(0, int(self.late_minutes_override or 0))
            late['minutes_cleared'] = False
        elif self.late_minutes_mode == 'cleared':
            late['minutes'] = None
            late['minutes_cleared'] = True
        person_dict['late'] = late

        if self.worked_days_mode == 'custom':
            person_dict['worked_days'] = _clean_number(max(0.0, float(self.worked_days_override or 0.0)))
            person_dict['worked_days_cleared'] = False
        elif self.worked_days_mode == 'cleared':
            person_dict['worked_days'] = None
            person_dict['worked_days_cleared'] = True

        if self.note_mode == 'custom':
            person_dict['note'] = (self.note_override or '').strip()
        elif self.note_mode == 'cleared':
            person_dict['note'] = ''
        return person_dict

    # ------------------------------------------------------- System Admin RPCs
    @api.model
    def tp_admin_sheet_row_info(self, employee_id, date_from, date_to):
        """Return auto values, current overrides & history for the Row Edit dialog (System Admin only)."""
        company, employee, d_from, d_to = self._tp_validate_target(employee_id, date_from, date_to)
        auto = self._tp_compute_auto_row(company, employee, d_from, d_to)
        ov = self.sudo().search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('date_from', '=', d_from),
            ('date_to', '=', d_to),
        ], limit=1)

        def _field_state(mode_field, val_field, auto_val, *, numeric=False):
            mode = ov[mode_field] if ov else 'auto'
            if mode == 'custom':
                val = _clean_number(ov[val_field]) if numeric else (ov[val_field] or '')
            elif mode == 'cleared':
                val = None if numeric else ''
            else:
                val = auto_val
            return {'mode': mode, 'value': val, 'auto': auto_val}

        tz_ctx = self.with_context(tz=DEFAULT_TZ)
        updated_at = ''
        if ov and ov.updated_at:
            updated_at = fields.Datetime.context_timestamp(tz_ctx, ov.updated_at).strftime('%H:%M %d/%m/%Y')
        history = list(reversed((ov.audit_log or [])[-10:])) if ov else []
        mode_guess = 'day' if d_from == d_to else (
            'month' if d_from.day == 1 and (d_to + timedelta(days=1)).day == 1 else 'range'
        )
        return {
            'employee': {
                'id': employee.id,
                'name': employee.name or '',
                'code': employee.tp_employee_code or '',
                'department': auto['department'],
            },
            'date_from': d_from.isoformat(),
            'date_to': d_to.isoformat(),
            'period_label': period_title(mode_guess, d_from, d_to),
            'has_override': bool(ov and ov._has_any_override()),
            'updated_by': ov.updated_by_id.name if (ov and ov.updated_by_id) else '',
            'updated_at': updated_at,
            'last_reason': (ov.last_reason or '') if ov else '',
            'fields': {
                'code': _field_state('code_mode', 'code_override', auto['code']),
                'name': _field_state('name_mode', 'name_override', auto['name']),
                'machine_code': _field_state('machine_code_mode', 'machine_code_override', auto['machine_code']),
                'job': _field_state('job_mode', 'job_override', auto['job']),
                'late_count': _field_state('late_count_mode', 'late_count_override', auto['late_count'], numeric=True),
                'late_minutes': _field_state('late_minutes_mode', 'late_minutes_override', auto['late_minutes'], numeric=True),
                'absent_days': _field_state('absent_days_mode', 'absent_days_override', auto['absent_days'], numeric=True),
                'worked_days': _field_state('worked_days_mode', 'worked_days_override', auto['worked_days'], numeric=True),
                'note': _field_state('note_mode', 'note_override', auto['note']),
            },
            'history': history,
        }

    @api.model
    def tp_admin_save_sheet_row(self, employee_id, date_from, date_to, payload, reason=''):
        """Save any subset of sheet-row overrides atomically (System Admin / Supreme Admin only)."""
        company, employee, d_from, d_to = self._tp_validate_target(employee_id, date_from, date_to)
        if not isinstance(payload, dict) or not payload:
            raise ValidationError(self.env._('Không có dữ liệu cần cập nhật.'))
        clean_reason = (reason or '').strip()
        if len(clean_reason) > 300:
            raise ValidationError(self.env._('Lý do chỉnh sửa tối đa 300 ký tự.'))

        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, company.id])
        ov = self.sudo().search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('date_from', '=', d_from),
            ('date_to', '=', d_to),
        ], limit=1)

        vals = {}
        changes = {}
        note_action = None

        for key, spec in payload.items():
            if not isinstance(spec, dict):
                raise ValidationError(self.env._('Định dạng trường điều chỉnh không hợp lệ: %(key)s.', key=key))
            mode = (spec.get('mode') or 'auto').strip()
            raw_val = spec.get('value')

            if key in TEXT_FIELD_SPECS:
                mode_col, val_col, max_len, allow_clear, label = TEXT_FIELD_SPECS[key]
                allowed = ('auto', 'custom', 'cleared') if allow_clear else ('auto', 'custom')
                if mode not in allowed:
                    raise ValidationError(self.env._('Chế độ không hợp lệ cho %(label)s.', label=label))
                if mode == 'custom':
                    text = str(raw_val or '').strip()
                    if key == 'name' and not text:
                        raise ValidationError(self.env._('Tên nhân viên không được để trống.'))
                    if len(text) > max_len:
                        raise ValidationError(self.env._('%(label)s tối đa %(max)s ký tự.', label=label, max=max_len))
                    if not text and allow_clear:
                        mode = 'cleared'
                        vals[mode_col] = 'cleared'
                        vals[val_col] = False
                    else:
                        vals[mode_col] = 'custom'
                        vals[val_col] = text
                else:
                    vals[mode_col] = mode
                    vals[val_col] = False
                changes[key] = {'mode': vals[mode_col], 'value': vals[val_col] or ''}
                if key == 'note':
                    note_action = vals[mode_col]

            elif key in INT_FIELD_SPECS:
                mode_col, val_col, max_val, label = INT_FIELD_SPECS[key]
                if mode not in ('auto', 'custom', 'cleared'):
                    raise ValidationError(self.env._('Chế độ không hợp lệ cho %(label)s.', label=label))
                if mode == 'custom':
                    if raw_val is None or raw_val is False or (isinstance(raw_val, str) and not raw_val.strip()):
                        vals[mode_col] = 'cleared'
                        vals[val_col] = 0
                    else:
                        try:
                            if isinstance(raw_val, bool):
                                raise ValueError()
                            num = int(raw_val)
                        except (TypeError, ValueError):
                            raise ValidationError(self.env._('%(label)s phải là số nguyên không âm.', label=label)) from None
                        if num < 0 or num > max_val:
                            raise ValidationError(
                                self.env._('%(label)s phải từ 0 đến %(max)s.', label=label, max=max_val),
                            )
                        vals[mode_col] = 'custom'
                        vals[val_col] = num
                else:
                    vals[mode_col] = mode
                    vals[val_col] = 0
                changes[key] = {'mode': vals[mode_col], 'value': vals[val_col] if vals[mode_col] == 'custom' else None}

            elif key in FLOAT_FIELD_SPECS:
                mode_col, val_col, max_val, label = FLOAT_FIELD_SPECS[key]
                if mode not in ('auto', 'custom', 'cleared'):
                    raise ValidationError(self.env._('Chế độ không hợp lệ cho %(label)s.', label=label))
                if mode == 'custom':
                    if raw_val is None or raw_val is False or (isinstance(raw_val, str) and not raw_val.strip()):
                        vals[mode_col] = 'cleared'
                        vals[val_col] = 0.0
                    else:
                        try:
                            if isinstance(raw_val, bool):
                                raise ValueError()
                            num = round(float(str(raw_val).replace(',', '.').strip()), 2)
                        except (TypeError, ValueError):
                            raise ValidationError(self.env._('%(label)s phải là số hợp lệ không âm.', label=label)) from None
                        if num < 0 or num > max_val:
                            raise ValidationError(
                                self.env._('%(label)s phải từ 0 đến %(max)s.', label=label, max=int(max_val)),
                            )
                        vals[mode_col] = 'custom'
                        vals[val_col] = num
                else:
                    vals[mode_col] = mode
                    vals[val_col] = 0.0
                changes[key] = {
                    'mode': vals[mode_col],
                    'value': _clean_number(vals[val_col]) if vals[mode_col] == 'custom' else None,
                }
            else:
                raise ValidationError(self.env._('Không hỗ trợ chỉnh trường: %(key)s.', key=key))

        now = fields.Datetime.now()
        tz_ctx = self.with_context(tz=DEFAULT_TZ)
        acted_at = fields.Datetime.context_timestamp(tz_ctx, now).strftime('%H:%M %d/%m/%Y')
        entry = {
            'at': acted_at,
            'uid': self.env.uid,
            'actor': self.env.user.name or '',
            'reason': clean_reason,
            'changes': changes,
        }
        existing_log = list(ov.audit_log or []) if ov else []
        existing_log.append(entry)
        vals.update({
            'updated_by_id': self.env.uid,
            'updated_at': now,
            'last_reason': clean_reason or False,
            'audit_log': existing_log[-50:],
        })
        if ov:
            internal(ov).write(vals)
        else:
            ov = internal(self).create({
                'company_id': company.id,
                'employee_id': employee.id,
                'date_from': d_from,
                'date_to': d_to,
                **vals,
            })

        if note_action == 'cleared':
            self._tp_sync_period_note_suppression(company, employee, d_from, d_to, suppressed=True)
        elif note_action == 'auto':
            self._tp_sync_period_note_suppression(company, employee, d_from, d_to, suppressed=False)

        self._tp_broadcast_update(dates_between(d_from, d_to))
        _logger.info(
            'Attendance sheet row override emp=%s period=%s..%s by uid=%s keys=%s',
            employee.id, d_from, d_to, self.env.uid, sorted(changes),
        )
        return {
            'employee_id': employee.id,
            'date_from': d_from.isoformat(),
            'date_to': d_to.isoformat(),
            'has_override': ov._has_any_override(),
            'changes': changes,
        }

    @api.model
    def tp_admin_clear_sheet_note(self, employee_id, date_from, date_to, reason=''):
        """One-click clear of an employee's Attendance Board note for the viewed period (System Admin only)."""
        return self.tp_admin_save_sheet_row(
            employee_id, date_from, date_to,
            {'note': {'mode': 'cleared', 'value': ''}},
            reason=(reason or '').strip() or 'Xóa ghi chú trên bảng chấm công',
        )

    @api.model
    def tp_admin_reset_sheet_row(self, employee_id, date_from, date_to, reason=''):
        """Restore every overridden column of an employee's sheet row back to auto-computed values."""
        payload = {key: {'mode': 'auto', 'value': ''} for key in (*TEXT_FIELD_SPECS, *INT_FIELD_SPECS, *FLOAT_FIELD_SPECS)}
        return self.tp_admin_save_sheet_row(
            employee_id, date_from, date_to, payload,
            reason=(reason or '').strip() or 'Khôi phục toàn bộ dòng bảng công về tự động',
        )

    @api.model
    def tp_admin_clear_day_note(self, employee_id, work_date, reason=''):
        """Clear/suppress one employee's note on a single day (System Admin / Supreme Admin only)."""
        company = self.env.company
        require_original_admin(
            self.env, company,
            self.env._('Chỉ Admin tối cao và Admin hệ thống mới được xóa ghi chú chấm công.'),
        )
        employee = self.env['hr.employee'].sudo().with_context(active_test=False).browse(int(employee_id or 0)).exists()
        if not employee or employee.company_id != company:
            raise UserError(self.env._('Không tìm thấy nhân viên trong công ty đang chọn.'))
        if employee.user_id:
            from odoo.addons.tp_admin_delegation.models.guards import can_manage_account_target
            if not can_manage_account_target(self.env, employee.user_id, allow_self=True):
                raise AccessError(self.env._('Admin hệ thống được phân quyền không thể chỉnh sửa hoặc xóa ghi chú bảng công của Admin hệ thống tối cao.'))
        try:
            day_date = fields.Date.to_date(work_date) if work_date else False
        except (TypeError, ValueError):
            day_date = False
        if not day_date:
            raise ValidationError(self.env._('Chọn ngày công cần xóa ghi chú.'))

        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [ADVISORY_KEY, company.id])
        Day = internal(self.env['tp.hr.attendance.day'])
        day = Day.search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('work_date', '=', day_date),
        ], limit=1)
        if day:
            day.write({'manual_note': False, 'note_suppressed': True})
        else:
            Day.create({
                'employee_id': employee.id,
                'company_id': company.id,
                'work_date': day_date,
                'employee_code': employee.tp_employee_code,
                'employee_name': employee.name,
                'department_id': employee.department_id.id,
                'source_kind': 'enti',
                'manual_note': False,
                'note_suppressed': True,
            })
        corrs = internal(self.env['tp.hr.attendance.correction']).search([
            ('company_id', '=', company.id),
            ('employee_id', '=', employee.id),
            ('work_date', '=', day_date),
            ('state', '=', 'approved'),
        ])
        if corrs:
            corrs.write({'suppress_note': True})
        self._tp_broadcast_update([day_date])
        _logger.info(
            'Attendance day note cleared emp=%s date=%s by uid=%s',
            employee.id, day_date, self.env.uid,
        )
        return {'employee_id': employee.id, 'work_date': day_date.isoformat(), 'cleared': True}
