from odoo import api, fields, models
from odoo.exceptions import AccessError, ValidationError

from .subsidiary import mother_company_short_name

TP_DEPARTMENT_KINDS = [
    ('standard', 'Thông thường'),
    ('virtual', 'Phòng ảo'),
]

_DEPARTMENT_ORG_FIELDS = frozenset({
    'name', 'tp_code', 'tp_department_kind', 'tp_subsidiary_id', 'manager_id',
    'parent_id', 'company_id', 'active', 'tp_sequence',
})


class HrDepartment(models.Model):
    _inherit = 'hr.department'

    tp_code = fields.Char(string='Mã phòng ban Tân Phát', copy=False, index=True)
    tp_department_kind = fields.Selection(
        TP_DEPARTMENT_KINDS,
        string='Loại phòng ban',
        default='standard',
        required=True,
        index=True,
        tracking=True,
        help='Phân loại phòng ban thông thường hoặc phòng ảo. Phòng ảo dùng chung cơ cấu nhân sự, trưởng phòng, chấm công và phê duyệt như phòng ban thông thường.',
    )
    tp_is_virtual = fields.Boolean(
        string='Là phòng ảo',
        compute='_compute_tp_is_virtual',
        store=True,
        index=True,
    )
    tp_subsidiary_id = fields.Many2one(
        'tp.subsidiary',
        string='Thuộc Công ty thành viên',
        ondelete='restrict',
        index=True,
        check_company=True,
        tracking=True,
        help='Để trống nếu là phòng ban thuộc Công ty mẹ (Công ty CP Tấn Phát). '
             'Chọn công ty thành viên nếu là phòng ban/phân xưởng của công ty thành viên.',
    )
    tp_unit_display_name = fields.Char(
        string='Đơn vị trực thuộc',
        compute='_compute_tp_unit_display_name',
    )

    _tp_company_code_unique = models.Constraint(
        'UNIQUE(company_id, tp_code)', 'Mã phòng ban phải là duy nhất trong cùng một công ty.',
    )

    @api.depends('tp_department_kind')
    def _compute_tp_is_virtual(self):
        for dept in self:
            dept.tp_is_virtual = dept.tp_department_kind == 'virtual'

    @api.depends('tp_subsidiary_id', 'tp_subsidiary_id.name', 'company_id', 'company_id.name')
    def _compute_tp_unit_display_name(self):
        for dept in self:
            if dept.tp_subsidiary_id:
                dept.tp_unit_display_name = dept.tp_subsidiary_id.name
            else:
                dept.tp_unit_display_name = mother_company_short_name(dept.company_id or self.env.company)

    def tp_qualified_name(self, include_mother=False):
        """Return department label prefixed with its subsidiary name when belonging to a subsidiary."""
        self.ensure_one()
        base = (self.complete_name or self.name or '').strip()
        if self.tp_subsidiary_id:
            sub_name = (self.tp_subsidiary_id.name or '').strip()
            if sub_name and base.casefold() != sub_name.casefold():
                return f'{sub_name} · {base}'
            return sub_name or base
        if include_mother:
            comp_name = mother_company_short_name(self.company_id or self.env.company)
            return f'{comp_name} · {base}' if comp_name else base
        return base

    @api.constrains('parent_id', 'tp_subsidiary_id')
    def _check_tp_parent_subsidiary_consistency(self):
        for dept in self:
            if dept.parent_id and dept.parent_id.tp_subsidiary_id != dept.tp_subsidiary_id:
                raise ValidationError(self.env._(
                    'Phòng ban cấp trên và phòng ban trực thuộc phải thuộc cùng một đơn vị '
                    '(cùng Công ty mẹ hoặc cùng một Công ty thành viên).',
                ))

    @api.onchange('parent_id')
    def _onchange_tp_parent_subsidiary(self):
        if self.parent_id:
            self.tp_subsidiary_id = self.parent_id.tp_subsidiary_id

    def _tp_check_department_manage_access(self):
        if self.env.su:
            return
        user = self.env.user
        if (
            user.has_group('hr.group_hr_user')
            or user.has_group('tp_core.group_manager')
            or user.has_group('base.group_system')
        ):
            return
        raise AccessError(self.env._(
            'Chỉ cán bộ Nhân sự hoặc Quản trị viên mới được tạo, chỉnh sửa cơ cấu hoặc đổi loại phòng ban.',
        ))

    @api.model_create_multi
    def create(self, vals_list):
        self._tp_check_department_manage_access()
        prepared = []
        for vals in vals_list:
            item = dict(vals)
            if item.get('parent_id') and 'tp_subsidiary_id' not in item:
                parent = self.sudo().browse(int(item['parent_id'])).exists()
                if parent:
                    item['tp_subsidiary_id'] = parent.tp_subsidiary_id.id or False
            prepared.append(item)
        return super().create(prepared)

    def write(self, vals):
        if set(vals) & _DEPARTMENT_ORG_FIELDS:
            self._tp_check_department_manage_access()
        old_mgr_users = self.sudo().mapped('manager_id.user_id') if ('manager_id' in vals and 'bus.bus' in self.env) else self.env['res.users']
        res = super().write(vals)
        if 'tp_subsidiary_id' in vals and not self.env.context.get('_tp_subsidiary_sync'):
            Emp = self.env['hr.employee'].sudo().with_context(active_test=False)
            for dept in self:
                target_sub_id = dept.tp_subsidiary_id.id or False
                emps = Emp.search([
                    ('department_id', '=', dept.id),
                    ('tp_subsidiary_id', '!=', target_sub_id),
                ])
                if emps:
                    emps.write({'tp_subsidiary_id': target_sub_id})
        if 'manager_id' in vals and 'bus.bus' in self.env:
            new_mgr_users = self.sudo().mapped('manager_id.user_id') | self.env.user
            bus = self.env['bus.bus'].sudo()
            for u in (old_mgr_users | new_mgr_users).filtered(lambda usr: usr.active and not usr.share):
                bus._sendone(u, 'tp_request/updated', {'event': 'org_manager_changed'})
        return res

    def unlink(self):
        self._tp_check_department_manage_access()
        return super().unlink()
