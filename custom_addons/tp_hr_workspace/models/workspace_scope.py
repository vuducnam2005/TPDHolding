"""Menu presentation and workspace RPC share the same server-side scope."""
from copy import deepcopy

from odoo import api, models


class WorkspaceUser(models.Model):
    _inherit = 'res.users'

    def _tp_main_employee(self):
        self.ensure_one()
        return self.env['hr.employee'].sudo().search([
            ('user_id', '=', self.id), ('company_id', '=', self.env.company.id), ('active', '=', True),
        ], limit=1).with_context(version_id=False)

    @api.model
    def get_tp_department_workspace(self):
        """Only the caller's work identity; no HR private fields or arbitrary user IDs."""
        ir_http = self.env['ir.http']
        if hasattr(ir_http, '_tp_require_feature_released'):
            ir_http._tp_require_feature_released('hr.department_workspace')
        employee = self.env.user._tp_main_employee()
        department = employee.current_version_id.department_id
        return {
            'id': department.id,
            'name': department.name if department else 'Chưa có phòng ban',
            'status': 'Đang phát triển',
        }


class WorkspaceMenus(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _visible_menu_ids(self, debug=False):
        ids = set(super()._visible_menu_ids(debug))
        user = self.env.user
        placeholder = self.env.ref('tp_hr_workspace.menu_department_workspace', raise_if_not_found=False)
        if not placeholder:
            return ids
        if user.has_group('base.group_system'):
            return ids - set(placeholder.ids)
        employee = user._tp_main_employee()
        department = employee.current_version_id.department_id
        if not department:
            ids -= set(placeholder.ids)
        return ids

    @api.model
    def load_menus(self, debug):
        result = deepcopy(super().load_menus(debug))
        placeholder = self.env.ref('tp_hr_workspace.menu_department_workspace', raise_if_not_found=False)
        if placeholder and placeholder.id in result:
            result[placeholder.id]['name'] = self.env.user._tp_main_employee().current_version_id.department_id.name or 'Phòng ban của tôi'
        return result
