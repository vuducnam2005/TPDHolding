"""HR Workspace UI helpers & navigation actions for tp.subsidiary (SUBSIDIARY-ORG-001)."""
from odoo import api, models
from odoo.exceptions import AccessError, ValidationError


class TpSubsidiaryWorkspaceUi(models.Model):
    _inherit = 'tp.subsidiary'

    def _tp_unit_employee_action(self, unit_scope):
        user = self.env.user
        is_hr = user.has_group('hr.group_hr_user')
        if is_hr:
            action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_employees')
            leaf = 'tp_hr_workspace.menu_employees'
        else:
            action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_directory')
            leaf = 'tp_hr_workspace.menu_directory'

        if unit_scope == 'mother':
            domain = [('tp_subsidiary_id', '=', False)]
            scope_val = 'mother'
            default_sub = False
        elif unit_scope == 'all':
            domain = []
            scope_val = 'all'
            default_sub = False
        else:
            sub = self.sudo(False).with_context(active_test=False).browse(int(unit_scope or 0)).exists()
            if not sub or sub.company_id != self.env.company:
                raise ValidationError(self.env._('Công ty thành viên không nằm trong phạm vi công ty hiện tại.'))
            domain = [('tp_subsidiary_id', '=', sub.id)]
            scope_val = sub.id
            default_sub = sub.id

        ctx = {
            'tp_hr_workspace': True,
            'tp_hr_leaf': leaf,
            'tp_unit_scope': scope_val,
            'default_tp_subsidiary_id': default_sub,
        }
        if not is_hr:
            ctx['tp_filter_profile'] = 'directory'
        action.update(domain=domain, context=ctx)
        return action

    def _tp_unit_department_action(self, unit_scope):
        if not self.env.user.has_group('hr.group_hr_user'):
            raise AccessError(self.env._('Chỉ cán bộ Nhân sự mới được quản lý danh sách phòng ban.'))
        action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_departments')
        if unit_scope == 'mother':
            domain = [('tp_subsidiary_id', '=', False)]
            scope_val = 'mother'
            default_sub = False
        elif unit_scope == 'all':
            domain = []
            scope_val = 'all'
            default_sub = False
        else:
            sub = self.sudo(False).with_context(active_test=False).browse(int(unit_scope or 0)).exists()
            if not sub or sub.company_id != self.env.company:
                raise ValidationError(self.env._('Công ty thành viên không nằm trong phạm vi công ty hiện tại.'))
            domain = [('tp_subsidiary_id', '=', sub.id)]
            scope_val = sub.id
            default_sub = sub.id

        action.update(
            domain=domain,
            context={
                'tp_hr_leaf': 'tp_hr_workspace.menu_departments',
                'tp_unit_scope': scope_val,
                'default_tp_subsidiary_id': default_sub,
            },
        )
        return action

    def action_open_employees(self):
        self.ensure_one()
        self.check_access('read')
        return self._tp_unit_employee_action(self.id)

    def action_open_departments(self):
        self.ensure_one()
        self.check_access('read')
        return self._tp_unit_department_action(self.id)

    def action_open_org_chart(self):
        self.ensure_one()
        self.check_access('read')
        action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_org_chart')
        action['params'] = {'unit_scope': self.id}
        action['context'] = {'tp_unit_scope': self.id, 'tp_hr_leaf': 'tp_hr_workspace.menu_hierarchy'}
        return action

    @api.model
    def tp_action_open_unit_employees(self, unit_scope='mother'):
        return self._tp_unit_employee_action(unit_scope)

    @api.model
    def tp_action_open_unit_departments(self, unit_scope='mother'):
        return self._tp_unit_department_action(unit_scope)

    @api.model
    def tp_action_open_unit_org_chart(self, unit_scope='mother'):
        action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_org_chart')
        scope_val = unit_scope if unit_scope in ('mother', 'all') else int(unit_scope or 0) or 'mother'
        action['params'] = {'unit_scope': scope_val}
        action['context'] = {'tp_unit_scope': scope_val, 'tp_hr_leaf': 'tp_hr_workspace.menu_hierarchy'}
        return action

    @api.model
    def tp_action_open_subsidiary_form(self, subsidiary_id):
        sub = self.sudo(False).with_context(active_test=False).browse(int(subsidiary_id or 0)).exists()
        if not sub or sub.company_id != self.env.company:
            raise ValidationError(self.env._('Không tìm thấy công ty thành viên.'))
        sub.check_access('read')
        action = self.env['ir.actions.actions']._for_xml_id('tp_hr_workspace.action_subsidiary_records')
        action.update(
            res_id=sub.id,
            view_mode='form',
            views=[(self.env.ref('tp_hr_workspace.subsidiary_form').id, 'form')],
            context={'tp_hr_leaf': 'tp_hr_workspace.menu_subsidiaries'},
        )
        return action

    @api.model
    def tp_search_director_candidates(self, query='', limit=30):
        self._tp_check_manage_access()
        company = self.env.company
        domain = [('company_id', '=', company.id), ('active', '=', True)]
        term = str(query or '').strip()
        if term:
            domain += ['|', ('name', 'ilike', term), ('tp_employee_code', 'ilike', term)]
        emps = self.env['hr.employee'].sudo().search(domain, order='name asc, id asc', limit=max(1, min(int(limit or 30), 60)))
        return [
            {
                'id': emp.id,
                'name': emp.name or '',
                'code': emp.tp_employee_code or '',
                'job_title': (emp.job_title or '').strip() or (emp.job_id.name if emp.job_id else '') or '',
                'department_name': emp.department_id.tp_qualified_name() if emp.department_id else '',
            }
            for emp in emps
        ]
