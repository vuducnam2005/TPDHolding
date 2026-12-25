"""Work rules used to compute attendance units (ATT-PRUNE-001 kept only the rule model here)."""
import logging

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .attendance_common import HR_MANAGER

_logger = logging.getLogger(__name__)


class AttendanceRule(models.Model):
    _name = 'tp.hr.attendance.rule'
    _table = 'tp_quy_tac_cham_cong'
    _description = 'Quy tắc tính công'
    _order = 'company_id, date_from desc, id desc'
    _check_company_auto = True

    name = fields.Char('Tên quy tắc', required=True)
    company_id = fields.Many2one('res.company', 'Công ty', required=True, default=lambda self: self.env.company)
    date_from = fields.Date('Áp dụng từ', required=True)
    date_to = fields.Date('Đến ngày')
    department_ids = fields.Many2many('hr.department', string='Phòng áp dụng', check_company=True, help='Để trống = toàn công ty.', relation='hr_department_tp_hr_attendance_rule_rel', column1='tp_hr_attendance_rule_id', column2='hr_department_id')
    mon = fields.Boolean('Thứ 2', default=True)
    tue = fields.Boolean('Thứ 3', default=True)
    wed = fields.Boolean('Thứ 4', default=True)
    thu = fields.Boolean('Thứ 5', default=True)
    fri = fields.Boolean('Thứ 6', default=True)
    sat = fields.Boolean('Thứ 7')
    sun = fields.Boolean('Chủ nhật')
    start_hour = fields.Float('Giờ bắt đầu', default=8.0)
    end_hour = fields.Float('Giờ kết thúc', default=17.0)
    break_start = fields.Float('Nghỉ trưa từ', default=12.0)
    break_end = fields.Float('Nghỉ trưa đến', default=13.0)
    standard_hours = fields.Float('Giờ chuẩn một công', default=8.0)
    state = fields.Selection([('draft', 'Nháp'), ('confirmed', 'Đã xác nhận')], 'Trạng thái', default='draft', required=True, readonly=True)
    confirmed_by = fields.Many2one('res.users', 'Người xác nhận', readonly=True)
    confirmed_at = fields.Datetime('Thời điểm xác nhận', readonly=True)
    note = fields.Text('Căn cứ / ghi chú')

    _hours_valid = models.Constraint(
        'CHECK(start_hour >= 0 AND end_hour <= 24 AND start_hour < end_hour AND standard_hours > 0 '
        'AND break_start <= break_end)', 'Khung giờ hoặc giờ chuẩn không hợp lệ.')

    @api.constrains('date_from', 'date_to')
    def _check_dates(self):
        for rule in self:
            if rule.date_to and rule.date_to < rule.date_from:
                raise ValidationError(self.env._('Ngày kết thúc phải sau ngày bắt đầu.'))

    def _weekday_on(self, day):
        return self[('mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun')[day.weekday()]]

    def covers(self, day, department):
        self.ensure_one()
        return (self.date_from <= day and (not self.date_to or day <= self.date_to)
                and (not self.department_ids or (department and department in self.department_ids)))

    def write(self, vals):
        if (
            any(rule.state == 'confirmed' for rule in self)
            and set(vals) - {'note'}
            and self.env.context.get('_tp_rule_reset') is not _RULE_RESET
        ):
            raise UserError(self.env._('Quy tắc đã xác nhận; đưa về nháp trước khi sửa.'))
        return super().write(vals)

    def unlink(self):
        if any(rule.state == 'confirmed' for rule in self):
            raise UserError(self.env._('Không xóa quy tắc đã xác nhận; đưa về nháp trước.'))
        return super().unlink()

    def _affected_days(self):
        days = self.env['tp.hr.attendance.day'].sudo()
        for rule in self:
            domain = [('company_id', '=', rule.company_id.id), ('work_date', '>=', rule.date_from)]
            if rule.date_to:
                domain.append(('work_date', '<=', rule.date_to))
            days |= days.search(domain)
        return days

    def action_confirm(self):
        if not self.env.user.has_group(HR_MANAGER):
            raise AccessError(self.env._('Chỉ quản lý nhân sự được xác nhận quy tắc tính công.'))
        for rule in self.filtered(lambda r: r.state == 'draft'):
            rule.with_context(_tp_rule_reset=_RULE_RESET).write({'state': 'confirmed', 'confirmed_by': self.env.user.id, 'confirmed_at': fields.Datetime.now()})
            _logger.info('Attendance rule %s confirmed by user %s', rule.id, self.env.uid)
        self._affected_days()._tp_recompute()
        return True

    def action_reset(self):
        if not self.env.user.has_group(HR_MANAGER):
            raise AccessError(self.env._('Chỉ quản lý nhân sự được đổi quy tắc tính công.'))
        days = self._affected_days()
        for rule in self.filtered(lambda r: r.state == 'confirmed'):
            rule.with_context(_tp_rule_reset=_RULE_RESET).write({'state': 'draft', 'confirmed_by': False, 'confirmed_at': False})
            _logger.info('Attendance rule %s reset to draft by user %s', rule.id, self.env.uid)
        days._tp_recompute()
        return True


_RULE_RESET = object()
