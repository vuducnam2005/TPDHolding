from odoo import Command
from odoo.tests import TransactionCase, tagged

from .test_delegation import pick_free_employee_codes


@tagged('post_install', '-at_install')
class TestFullAdminBusinessScope(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        employee_model = cls.env['hr.employee']
        sequence = employee_model._tp_code_sequence()
        cls.env.cr.execute('SELECT last_value, is_called FROM ir_sequence_%03d' % sequence.id)
        cls.addClassCleanup(cls._restore_employee_sequence, sequence.id, *cls.env.cr.fetchone())
        cls.company = cls.env.company
        cls.admin = cls.env.ref('base.user_admin')
        cls.env['tp.admin.delegation']._migrate_admin_full_001()
        cls.departments = cls.env['hr.department'].create([
            {'name': 'Synthetic FullAdmin KD ' + name, 'company_id': cls.company.id}
            for name in ('Own', 'Other')
        ])
        cls.user = cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic Scoped Staff To Admin',
            'login': 'fulladmin.business.synthetic',
            'company_id': cls.company.id,
            'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('tp_core.group_user').id])],
        })
        emp_code = pick_free_employee_codes(cls.env, 1)[0]
        cls.employee = cls.env['hr.employee'].create({
            'name': cls.user.name,
            'user_id': cls.user.id,
            'company_id': cls.company.id,
            'department_id': cls.departments[0].id,
            'tp_employee_code': emp_code,
        })
        cls.projects = cls.env['project.project'].create([
            {
                'name': f'Synthetic Project {i}',
                'tp_code': f'FA-SYNTH-{i}',
                'tp_managed': True,
                'company_id': cls.company.id,
                'tp_department_id': dept.id,
            }
            for i, dept in enumerate([cls.departments[0], cls.departments[0], cls.departments[1]])
        ])
        cls.env['tp.project.assignment'].create({
            'project_id': cls.projects[0].id,
            'user_id': cls.user.id,
            'role': 'reader',
        })

    @classmethod
    def _restore_employee_sequence(cls, sequence_id, last_value, is_called):
        with cls.registry.cursor() as cr:
            cr.execute('SELECT setval(%s, %s, %s)', ['ir_sequence_%03d' % sequence_id, last_value, is_called])

    def change(self, operation='grant'):
        self.env['tp.admin.delegation'].with_user(self.admin)._change(
            self.user, self.company, operation, 'Synthetic full admin KH-KD check',
        )

    def test_old_scoped_staff_role_never_blocks_full_admin_and_resumes_on_revoke(self):
        projects = self.env['project.project'].with_user(self.user).with_context(allowed_company_ids=self.company.ids)
        before_ids = set(projects.search([('id', 'in', self.projects.ids)]).ids)
        self.assertEqual(before_ids, {self.projects[0].id})

        self.change('grant')
        # Granted Full Admin sees and writes ALL projects across own and other departments!
        after_ids = set(projects.search([('id', 'in', self.projects.ids)]).ids)
        self.assertEqual(after_ids, set(self.projects.ids))
        for proj in self.projects:
            self.assertTrue(proj.with_user(self.user).has_access('write'))

        self.change('revoke')
        revoked_ids = set(projects.search([('id', 'in', self.projects.ids)]).ids)
        self.assertEqual(revoked_ids, before_ids)
