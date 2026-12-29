from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSubsidiaryOrg(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        employee_model = cls.env['hr.employee']
        sequence = employee_model._tp_code_sequence()
        cls.env.cr.execute('SELECT last_value, is_called FROM ir_sequence_%03d' % sequence.id)
        state = cls.env.cr.fetchone()
        cls.addClassCleanup(cls._restore_employee_sequence, sequence.id, *state)
        employee_model._tp_reset_code_sequence(employee_model._tp_code_floor())

        cls.company = cls.env['res.company'].create({'name': 'Công ty Mẹ Test Subsidiary'})
        cls.hr_manager = cls.env['res.users'].create({
            'name': 'Sub Test HR Manager',
            'login': 'suborg.hrmgr.test',
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([cls.env.ref('hr.group_hr_manager').id])],
        })
        cls.staff_user = cls.env['res.users'].create({
            'name': 'Sub Test Staff',
            'login': 'suborg.staff.test',
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([cls.env.ref('base.group_user').id])],
        })
        cls.admin = cls.env.ref('base.user_admin')
        cls.admin.write({'company_ids': [Command.link(cls.company.id)]})

    @classmethod
    def _restore_employee_sequence(cls, sequence_id, last_value, is_called):
        with cls.registry.cursor() as cr:
            cr.execute('SELECT setval(%s, %s, %s)', ['ir_sequence_%03d' % sequence_id, last_value, is_called])

    def _seed_legacy_hierarchy(self):
        Dept = self.env['hr.department'].with_company(self.company).sudo()
        Emp = self.env['hr.employee'].with_company(self.company).sudo()

        dept_mother_office = Dept.create({'name': 'Văn Phòng', 'company_id': self.company.id})
        dept_mother_tech = Dept.create({'name': 'Phòng Kỹ Thuật', 'company_id': self.company.id})

        # Legacy XN22.12 shell + 4 direct children + 1 grandchild
        dept_xn_shell = Dept.create({'name': 'XN22.12', 'company_id': self.company.id})
        dept_xn_office = Dept.create({'name': 'Bộ phận Văn phòng', 'parent_id': dept_xn_shell.id, 'company_id': self.company.id})
        dept_xn_prod = Dept.create({'name': 'PX Sản xuất', 'parent_id': dept_xn_shell.id, 'company_id': self.company.id})
        dept_xn_load = Dept.create({'name': 'Tổ Bốc xếp', 'parent_id': dept_xn_shell.id, 'company_id': self.company.id})
        dept_xn_piece = Dept.create({'name': 'Bộ phận Khoán sản phẩm', 'parent_id': dept_xn_shell.id, 'company_id': self.company.id})
        dept_xn_kiln = Dept.create({'name': 'Tổ Đốt lò', 'parent_id': dept_xn_piece.id, 'company_id': self.company.id})

        # Legacy TADIC + TACICO flat departments
        dept_tadic = Dept.create({'name': 'TADIC', 'company_id': self.company.id})
        dept_tacico = Dept.create({'name': 'TACICO', 'company_id': self.company.id})

        emp_mother = Emp.create({'name': 'Nguyễn Văn Mẹ', 'company_id': self.company.id, 'department_id': dept_mother_office.id})
        emp_dual_mgr = Emp.create({'name': 'Nguyễn Công Quang Test', 'company_id': self.company.id, 'department_id': dept_mother_tech.id})
        emp_xn_dir = Emp.create({'name': 'Phạm Tùng Việt Test', 'job_title': 'Giám đốc', 'company_id': self.company.id, 'department_id': dept_xn_office.id})
        emp_xn_prod = Emp.create({'name': 'Công nhân PX', 'company_id': self.company.id, 'department_id': dept_xn_prod.id})
        emp_xn_kiln = Emp.create({'name': 'Công nhân Đốt lò', 'company_id': self.company.id, 'department_id': dept_xn_kiln.id})
        emp_cn_dir = Emp.create({'name': 'Nguyễn Văn Thuận Test', 'job_title': 'Giám đốc', 'company_id': self.company.id, 'department_id': dept_tadic.id})
        emp_tacico = Emp.create({'name': 'Nguyễn Thị Huyền Test', 'company_id': self.company.id, 'department_id': dept_tacico.id})

        dept_xn_shell.write({'manager_id': emp_xn_dir.id})
        dept_tadic.write({'manager_id': emp_cn_dir.id})
        dept_tacico.write({'manager_id': emp_dual_mgr.id})

        return {
            'depts': {
                'mother_office': dept_mother_office,
                'mother_tech': dept_mother_tech,
                'xn_shell': dept_xn_shell,
                'xn_office': dept_xn_office,
                'xn_prod': dept_xn_prod,
                'xn_load': dept_xn_load,
                'xn_piece': dept_xn_piece,
                'xn_kiln': dept_xn_kiln,
                'tadic': dept_tadic,
                'tacico': dept_tacico,
            },
            'emps': {
                'mother': emp_mother,
                'dual_mgr': emp_dual_mgr,
                'xn_dir': emp_xn_dir,
                'xn_prod': emp_xn_prod,
                'xn_kiln': emp_xn_kiln,
                'cn_dir': emp_cn_dir,
                'tacico': emp_tacico,
            },
        }

    def test_01_idempotent_migration_twice_zero_data_loss(self):
        seeded = self._seed_legacy_hierarchy()
        Emp = self.env['hr.employee'].sudo().with_context(active_test=False)
        Dept = self.env['hr.department'].sudo().with_context(active_test=False)
        Sub = self.env['tp.subsidiary'].sudo()

        pre_emps = Emp.search([('company_id', '=', self.company.id), ('active', '=', True)])
        pre_codes = {e.id: e.tp_employee_code for e in pre_emps}
        self.assertEqual(len(pre_emps), 7)

        # First migration pass (also verify accidental Mother Company rename recovery when name is free)
        res1 = Sub._tp_run_subsidiary_migration(company=self.company)
        self.assertEqual(res1['status'], 'ok')

        # Verify company #1 restoration when a company is named 'XN22.12' and default name is unoccupied
        main_co = self.env.ref('base.main_company', raise_if_not_found=False)
        if main_co and main_co.exists():
            main_co.sudo().write({'name': 'XN22.12'})
            Sub._tp_run_subsidiary_migration(company=main_co)
            self.assertEqual(main_co.sudo().name, 'Công ty cổ phần Tấn Phát')

        subs = Sub.search([('company_id', '=', self.company.id), ('active', '=', True)], order='sequence, id')
        self.assertEqual(subs.mapped('code'), ['CONG_NGHE', 'TACICO', 'XN22.12'])
        self.assertEqual(subs.mapped('name'), ['Công nghệ', 'TACICO', 'XN22.12'])
        self.assertEqual(subs.mapped('sequence'), [10, 20, 30])
        sub_cn, sub_tacico, sub_xn = subs[0], subs[1], subs[2]

        # Shell XN22.12 archived; 5 sub-depts cleanly under XN22.12 without 'XN22.12 / ' prefix
        self.assertFalse(seeded['depts']['xn_shell'].active)
        self.assertEqual(seeded['depts']['xn_office'].tp_subsidiary_id, sub_xn)
        self.assertFalse(seeded['depts']['xn_office'].parent_id)
        self.assertEqual(seeded['depts']['xn_office'].complete_name, 'Bộ phận Văn phòng')
        self.assertEqual(seeded['depts']['xn_kiln'].parent_id, seeded['depts']['xn_piece'])
        self.assertEqual(seeded['depts']['xn_kiln'].tp_subsidiary_id, sub_xn)
        self.assertEqual(seeded['depts']['xn_kiln'].complete_name, 'Bộ phận Khoán sản phẩm / Tổ Đốt lò')
        self.assertEqual(sub_xn.director_employee_id, seeded['emps']['xn_dir'])

        # TADIC -> Công nghệ, TACICO -> TACICO (preserving department IDs & dual-hat director, clean names)
        self.assertEqual(seeded['depts']['tadic'].tp_subsidiary_id, sub_cn)
        self.assertEqual(seeded['depts']['tadic'].name, 'Công nghệ')
        self.assertEqual(seeded['depts']['tadic'].tp_qualified_name(), 'Công nghệ')
        self.assertEqual(sub_cn.director_employee_id, seeded['emps']['cn_dir'])
        self.assertEqual(seeded['depts']['tacico'].tp_subsidiary_id, sub_tacico)
        self.assertEqual(seeded['depts']['tacico'].name, 'TACICO')
        self.assertEqual(seeded['depts']['tacico'].tp_qualified_name(), 'TACICO')
        self.assertEqual(sub_tacico.director_employee_id, seeded['emps']['dual_mgr'])

        # Mother Company departments have ZERO subsidiary contamination
        mother_depts = Dept.search([('company_id', '=', self.company.id), ('active', '=', True), ('tp_subsidiary_id', '=', False)])
        self.assertEqual(set(mother_depts.ids), {seeded['depts']['mother_office'].id, seeded['depts']['mother_tech'].id})

        # PRE == POST employee count & 100% TP... code preservation
        post_emps = Emp.search([('company_id', '=', self.company.id), ('active', '=', True)])
        self.assertEqual(len(post_emps), len(pre_emps))
        self.assertEqual({e.id: e.tp_employee_code for e in post_emps}, pre_codes)
        self.assertEqual(seeded['emps']['mother'].tp_subsidiary_id.id, False)
        self.assertEqual(seeded['emps']['xn_kiln'].tp_subsidiary_id, sub_xn)
        self.assertEqual(seeded['emps']['cn_dir'].tp_subsidiary_id, sub_cn)
        self.assertEqual(seeded['emps']['tacico'].tp_subsidiary_id, sub_tacico)

        # Second consecutive migration pass must be 100% idempotent
        res2 = Sub._tp_run_subsidiary_migration(company=self.company)
        self.assertEqual(res2['status'], 'ok')
        self.assertEqual(Sub.search_count([('company_id', '=', self.company.id), ('active', '=', True)]), 3)
        self.assertEqual(Emp.search_count([('company_id', '=', self.company.id), ('active', '=', True)]), 7)

        # Simulate legacy sequence order (XN22.12=10, CONG_NGHE=20, TACICO=30) and verify 20.0.3.2.0 sync fixes it
        sub_xn.write({'sequence': 10})
        sub_cn.write({'sequence': 20})
        sub_tacico.write({'sequence': 30})
        Sub._tp_sync_canonical_subsidiary_sequences(company=self.company)
        reordered = Sub.search([('company_id', '=', self.company.id), ('active', '=', True)], order='sequence, id')
        self.assertEqual(reordered.mapped('name'), ['Công nghệ', 'TACICO', 'XN22.12'])
        self.assertEqual(reordered.mapped('sequence'), [10, 20, 30])

    def test_02_constraints_acl_public_projection_and_tp_code_continuity(self):
        Sub = self.env['tp.subsidiary'].with_user(self.hr_manager).with_context(allowed_company_ids=[self.company.id])
        Dept = self.env['hr.department'].with_user(self.hr_manager).with_context(allowed_company_ids=[self.company.id])
        Emp = self.env['hr.employee'].with_user(self.hr_manager).with_context(allowed_company_ids=[self.company.id])

        sub_a = Sub.create({'name': 'XN22.12', 'code': 'XN22.12', 'company_id': self.company.id})
        sub_b = Sub.create({'name': 'TACICO', 'code': 'TACICO', 'company_id': self.company.id})

        # Same department name allowed across Mother Company & different Subsidiaries
        d_mother = Dept.create({'name': 'Bộ phận Văn phòng', 'company_id': self.company.id})
        d_sub_a = Dept.create({'name': 'Bộ phận Văn phòng', 'tp_subsidiary_id': sub_a.id, 'company_id': self.company.id})
        d_sub_b = Dept.create({'name': 'Bộ phận Văn phòng', 'tp_subsidiary_id': sub_b.id, 'company_id': self.company.id})
        self.assertEqual(d_mother.tp_qualified_name(), 'Bộ phận Văn phòng')
        self.assertEqual(d_sub_a.tp_qualified_name(), 'XN22.12 · Bộ phận Văn phòng')
        self.assertEqual(d_sub_b.tp_qualified_name(), 'TACICO · Bộ phận Văn phòng')

        # Creating child under subsidiary parent auto-inherits tp_subsidiary_id
        d_child = Dept.create({'name': 'Tổ Kế toán', 'parent_id': d_sub_a.id, 'company_id': self.company.id})
        self.assertEqual(d_child.tp_subsidiary_id, sub_a)

        # Cross-unit parent-child must raise ValidationError
        with self.assertRaises(ValidationError):
            Dept.create({'name': 'Sai cấp 1', 'parent_id': d_mother.id, 'tp_subsidiary_id': sub_a.id, 'company_id': self.company.id})
        with self.assertRaises(ValidationError):
            Dept.create({'name': 'Sai cấp 2', 'parent_id': d_sub_a.id, 'tp_subsidiary_id': sub_b.id, 'company_id': self.company.id})

        # New employee in subsidiary still receives sequential TP... code & auto-syncs tp_subsidiary_id
        emp_m = Emp.create({'name': 'Nhân viên Mẹ', 'department_id': d_mother.id, 'company_id': self.company.id})
        emp_a = Emp.create({'name': 'Nhân viên XN', 'department_id': d_sub_a.id, 'company_id': self.company.id})
        self.assertTrue(emp_m.tp_employee_code.startswith('TP'))
        self.assertTrue(emp_a.tp_employee_code.startswith('TP'))
        self.assertNotEqual(emp_m.tp_employee_code, emp_a.tp_employee_code)
        self.assertEqual(emp_a.tp_subsidiary_id, sub_a)

        # Mismatched direct employee subsidiary vs department raises ValidationError
        with self.assertRaises(ValidationError):
            emp_a.write({'tp_subsidiary_id': sub_b.id})

        # Unlink blocked while departments or employees exist
        with self.assertRaises(UserError):
            sub_a.unlink()

        # Non-HR internal user can read tp.subsidiary & hr.employee.public, but cannot create/write/unlink
        sub_staff = self.env['tp.subsidiary'].with_user(self.staff_user).with_context(allowed_company_ids=[self.company.id])
        self.assertEqual(sub_staff.search_count([('company_id', '=', self.company.id)]), 2)
        with self.assertRaises(AccessError):
            sub_staff.create({'name': 'Hack Sub', 'code': 'HACK', 'company_id': self.company.id})
        with self.assertRaises(AccessError):
            sub_a.with_user(self.staff_user).write({'name': 'Renamed'})

        # Verify mother short display name ('Tấn Phát' for main company)
        main_co = self.env.ref('base.main_company', raise_if_not_found=False)
        if main_co and main_co.exists():
            from odoo.addons.tp_organization.models.subsidiary import mother_company_short_name
            self.assertEqual(mother_company_short_name(main_co), 'Tấn Phát')

        pub_rows = self.env['hr.employee.public'].with_user(self.staff_user).with_context(allowed_company_ids=[self.company.id]).search([
            ('id', 'in', [emp_m.id, emp_a.id]),
        ])
        pub_by_id = {r.id: r for r in pub_rows}
        self.assertFalse(pub_by_id[emp_m.id].tp_subsidiary_id)
        self.assertEqual(pub_by_id[emp_a.id].tp_subsidiary_id.id, sub_a.id)
        self.assertEqual(pub_by_id[emp_a.id].tp_unit_display_name, 'XN22.12')
