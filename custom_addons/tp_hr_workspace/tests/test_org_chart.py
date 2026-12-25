# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
from odoo import Command
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_org_chart')
class TestTpHrOrgChart(TransactionCase):
    @classmethod
    def _restore_sequence(cls, sequence_id, last_value, is_called):
        with cls.registry.cursor() as cr:
            cr.execute('SELECT setval(%s, %s, %s)', ['ir_sequence_%03d' % sequence_id, last_value, is_called])

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        employee_model = cls.env['hr.employee']
        sequence = employee_model._tp_code_sequence()
        cls.env.cr.execute('SELECT last_value, is_called FROM ir_sequence_%03d' % sequence.id)
        cls.addClassCleanup(cls._restore_sequence, sequence.id, *cls.env.cr.fetchone())
        employee_model._tp_reset_code_sequence(employee_model._tp_code_floor())

        cls.company = cls.env['res.company'].create({'name': 'Công ty Sơ Đồ (Test)'})
        cls.other_company = cls.env['res.company'].create({'name': 'Công ty Ngoài (Test)'})
        cls.admin = cls.env.ref('base.user_admin')
        cls.admin.sudo().write({
            'company_ids': [Command.link(cls.company.id), Command.link(cls.other_company.id)],
        })

        cls.u_hr = new_test_user(
            cls.env, login='oc.hr', groups='base.group_user,hr.group_hr_user,hr.group_hr_manager',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_staff = new_test_user(
            cls.env, login='oc.staff', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_sys = new_test_user(
            cls.env, login='oc.sysadmin', groups='base.group_user,base.group_system',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )

        Dept = cls.env['hr.department'].with_company(cls.company).sudo()
        cls.dept_board = Dept.create({'name': 'Ban Giám đốc', 'company_id': cls.company.id, 'tp_sequence': 1})
        cls.dept_eng = Dept.create({'name': 'Phòng Thiết kế', 'company_id': cls.company.id, 'tp_sequence': 2})
        cls.dept_dual = Dept.create({'name': 'Ban Khảo sát Ảo', 'tp_department_kind': 'virtual', 'company_id': cls.company.id, 'tp_sequence': 3})

        Job = cls.env['hr.job'].with_company(cls.company).sudo()
        cls.job_chair = Job.create({'name': 'Chủ tịch HĐQT', 'company_id': cls.company.id})
        cls.job_ceo = Job.create({'name': 'Tổng Giám đốc', 'company_id': cls.company.id})
        cls.job_head = Job.create({'name': 'Giám đốc phòng Thiết kế', 'company_id': cls.company.id})
        cls.job_deputy = Job.create({'name': 'Phó phòng Thiết kế', 'company_id': cls.company.id})
        cls.job_eng = Job.create({'name': 'Kỹ sư cầu đường', 'company_id': cls.company.id})

        Emp = cls.env['hr.employee'].with_company(cls.company).sudo()
        # Note: sysadmin user employee intentionally holds regular Engineer job (NEVER chairman!)
        cls.e_sys_eng = Emp.create({
            'name': 'Admin Phần Mềm',
            'tp_employee_code': 'TP601',
            'user_id': cls.u_sys.id,
            'company_id': cls.company.id,
            'department_id': cls.dept_eng.id,
            'job_id': cls.job_eng.id,
            'wage': 55000000,
            'private_phone': '0911111111',
        })
        cls.e_ceo = Emp.create({
            'name': 'Lê Nguyên Tuấn (Test)',
            'tp_employee_code': 'TP602',
            'company_id': cls.company.id,
            'department_id': cls.dept_board.id,
            'job_id': cls.job_ceo.id,
        })
        cls.e_head = Emp.create({
            'name': 'Nguyễn Văn Thuận (Test)',
            'tp_employee_code': 'TP603',
            'company_id': cls.company.id,
            'department_id': cls.dept_eng.id,
            'job_id': cls.job_head.id,
            'parent_id': cls.e_ceo.id,
        })
        cls.e_deputy = Emp.create({
            'name': 'Trần Phó Phòng (Test)',
            'tp_employee_code': 'TP604',
            'company_id': cls.company.id,
            'department_id': cls.dept_eng.id,
            'job_id': cls.job_deputy.id,
            'parent_id': cls.e_head.id,
        })
        cls.e_staff = Emp.create({
            'name': 'Nhân Viên Thiết Kế (Test)',
            'tp_employee_code': 'TP605',
            'user_id': cls.u_staff.id,
            'company_id': cls.company.id,
            'department_id': cls.dept_eng.id,
            'job_id': cls.job_eng.id,
            'parent_id': cls.e_head.id,
            'wage': 18000000,
            'private_phone': '0988888888',
            'identification_id': '001099000123',
        })
        cls.dept_eng.write({'manager_id': cls.e_head.id})
        # Dual hat: e_head manages dept_dual too without duplicating total headcount!
        cls.dept_dual.write({'manager_id': cls.e_head.id})
        cls.e_sys_eng.write({'parent_id': cls.e_head.id})

    def test_01_undeclared_chairman_honest_never_elevates_admin(self):
        Chart = self.env['tp.hr.org.chart'].with_user(self.u_hr).with_company(self.company)
        data = Chart.get_org_chart_data({})
        self.assertFalse(data['chairman_declared'])
        self.assertFalse(data['chairman_nodes'])
        self.assertTrue(any(a['code'] == 'missing_chairman' for a in data['anomalies']))
        # Admin phần mềm must NOT be promoted to executive or chairman apex!
        exec_ids = {n['id'] for n in data['executive_nodes']}
        self.assertNotIn(self.e_sys_eng.id, exec_ids)
        self.assertIn(self.e_ceo.id, exec_ids)

        # Now add an explicit Chủ tịch
        e_chair = self.env['hr.employee'].with_company(self.company).sudo().create({
            'name': 'Trần Phương Đông (Test)',
            'tp_employee_code': 'TP606',
            'company_id': self.company.id,
            'department_id': self.dept_board.id,
            'job_id': self.job_chair.id,
        })
        self.e_ceo.sudo().write({'parent_id': e_chair.id})
        data2 = Chart.get_org_chart_data({})
        self.assertTrue(data2['chairman_declared'])
        self.assertEqual([n['id'] for n in data2['chairman_nodes']], [e_chair.id])
        self.assertFalse(any(a['code'] == 'missing_chairman' for a in data2['anomalies']))

    def test_02_roles_dual_hat_and_exact_headcount(self):
        data = self.env['tp.hr.org.chart'].with_user(self.u_hr).with_company(self.company).get_org_chart_data({})
        # 5 active employees created in setup -> dual hat doesn't make it 6
        self.assertEqual(data['summary']['total_employees'], 5)
        dual_unit = next(u for u in data['units'] if u['id'] == self.dept_dual.id)
        self.assertTrue(dual_unit['is_virtual'])
        self.assertTrue(dual_unit['head_is_dual_hat'])
        self.assertEqual(dual_unit['head_node']['id'], self.e_head.id)
        eng_unit = next(u for u in data['units'] if u['id'] == self.dept_eng.id)
        self.assertTrue(eng_unit['head_in_trees'])
        self.assertEqual(eng_unit['head_node']['job_title'], 'Giám đốc phòng Thiết kế')

    def test_03_anomaly_and_cycle_detection(self):
        Emp = self.env['hr.employee'].with_company(self.company).sudo()
        e_a = Emp.create({'name': 'Cycle A', 'tp_employee_code': 'TP607', 'company_id': self.company.id, 'department_id': self.dept_eng.id})
        e_b = Emp.create({'name': 'Cycle B', 'tp_employee_code': 'TP608', 'company_id': self.company.id, 'department_id': self.dept_eng.id, 'parent_id': e_a.id})
        # Bypass Odoo parent_id constraint in SQL or test model constraint cleanly
        self.env.cr.execute('UPDATE hr_employee SET parent_id = %s WHERE id = %s', [e_b.id, e_a.id])
        e_self = Emp.create({'name': 'Self Manager', 'tp_employee_code': 'TP609', 'company_id': self.company.id, 'department_id': self.dept_eng.id})
        self.env.cr.execute('UPDATE hr_employee SET parent_id = %s WHERE id = %s', [e_self.id, e_self.id])

        e_other = Emp.with_company(self.other_company).create({'name': 'Other Co Emp', 'tp_employee_code': 'TP610', 'company_id': self.other_company.id})
        e_cross = Emp.create({'name': 'Cross Co Report', 'tp_employee_code': 'TP611', 'company_id': self.company.id, 'department_id': self.dept_eng.id})
        self.env.cr.execute('UPDATE hr_employee SET parent_id = %s WHERE id = %s', [e_other.id, e_cross.id])
        self.env.invalidate_all()

        data = self.env['tp.hr.org.chart'].with_user(self.u_hr).with_company(self.company).get_org_chart_data({})
        codes = {a['code'] for a in data['anomalies']}
        self.assertIn('manager_cycle', codes)
        self.assertIn('self_manager', codes)
        self.assertIn('cross_company_relation', codes)
        self.assertIn(e_cross.id, {n['node']['id'] for u in data['units'] for n in u['trees']})

    def test_04_regular_staff_public_whitelist_privacy(self):
        Chart = self.env['tp.hr.org.chart'].with_user(self.u_staff).with_company(self.company)
        data = Chart.get_org_chart_data({})
        self.assertFalse(data['permissions']['is_hr'])
        self.assertFalse(data['permissions']['can_manage_org'])
        for anom in data['anomalies']:
            self.assertFalse(anom['target_model'])
        eng_unit = next(u for u in data['units'] if u['id'] == self.dept_eng.id)
        for item in eng_unit['trees']:
            node = item['node']
            for secret in ('wage', 'salary', 'private_phone', 'identification_id', 'mobile_phone', 'tp_account_status', 'admin_level'):
                self.assertNotIn(secret, node)
        # Regular staff opens peer profile -> public directory form (NOT private hr.employee)
        peer_act = Chart.action_open_node_profile(self.e_head.id)
        self.assertEqual(peer_act['res_model'], 'hr.employee.public')

    def test_05_multilevel_subdepartment_hierarchy_and_rollup_counts(self):
        Dept = self.env['hr.department'].with_company(self.company).sudo()
        d_factory = Dept.create({'name': 'XN22.12 (Test)', 'company_id': self.company.id, 'tp_sequence': 100})
        d_office = Dept.create({'name': 'Bộ phận Văn phòng', 'parent_id': d_factory.id, 'company_id': self.company.id, 'tp_sequence': 101})
        d_piecework = Dept.create({'name': 'Bộ phận Khoán sản phẩm', 'parent_id': d_factory.id, 'company_id': self.company.id, 'tp_sequence': 102})
        d_kiln = Dept.create({'name': 'Tổ Đốt lò', 'parent_id': d_piecework.id, 'company_id': self.company.id, 'tp_sequence': 103})

        Job = self.env['hr.job'].with_company(self.company).sudo()
        j_dir = Job.create({'name': 'Giám đốc', 'company_id': self.company.id})
        j_dep_sx = Job.create({'name': 'P. Giám Đốc SX', 'company_id': self.company.id})
        j_kiln = Job.create({'name': 'Đốt lò', 'company_id': self.company.id})

        Emp = self.env['hr.employee'].with_company(self.company).sudo()
        e_dir = Emp.create({
            'name': 'Giám Đốc XN (Test)', 'tp_employee_code': 'TP620',
            'company_id': self.company.id, 'department_id': d_office.id, 'job_id': j_dir.id, 'job_title': 'Giám đốc',
        })
        e_dep = Emp.create({
            'name': 'Phó GĐ SX (Test)', 'tp_employee_code': 'TP621',
            'company_id': self.company.id, 'department_id': d_office.id, 'job_id': j_dep_sx.id, 'job_title': 'P. Giám Đốc SX',
            'parent_id': e_dir.id,
        })
        e_kiln = Emp.create({
            'name': 'Công Nhân Đốt Lò (Test)', 'tp_employee_code': 'TP622',
            'company_id': self.company.id, 'department_id': d_kiln.id, 'job_id': j_kiln.id, 'job_title': 'Đốt lò',
            'parent_id': e_dir.id,
        })
        d_factory.write({'manager_id': e_dir.id})
        d_office.write({'manager_id': e_dir.id})

        # Rollup visible employee counts and drill-down action across 3-level sub-departments
        hr_ctx = {'allowed_company_ids': [self.company.id]}
        self.assertEqual(d_factory.with_user(self.u_hr).with_context(**hr_ctx).tp_visible_employee_count, 3)
        self.assertEqual(d_piecework.with_user(self.u_hr).with_context(**hr_ctx).tp_visible_employee_count, 1)
        self.assertEqual(d_kiln.with_user(self.u_hr).with_context(**hr_ctx).tp_visible_employee_count, 1)
        drill_act = d_factory.with_user(self.u_hr).with_context(**hr_ctx).action_tp_employees()
        drill_emps = self.env['hr.employee'].with_user(self.u_hr).with_context(**hr_ctx).search(drill_act['domain'])
        self.assertIn(e_kiln, drill_emps)

        # HR Overview & Public Overview filter by parent XN22.12 returns all 3 descendants with complete_name labels
        Workspace = self.env['tp.hr.workspace'].with_user(self.u_hr).with_context(**hr_ctx)
        ov = Workspace.get_overview({'department_id': d_factory.id})
        self.assertEqual(ov['total'], 3)
        dept_names = {row['name'] for row in ov['departments']}
        self.assertIn('XN22.12 (Test) / Bộ phận Văn phòng', dept_names)
        self.assertIn('XN22.12 (Test) / Bộ phận Khoán sản phẩm / Tổ Đốt lò', dept_names)

        pub_ov = self.env['tp.hr.workspace'].with_user(self.u_staff).with_context(**hr_ctx).get_public_overview({'department_id': d_factory.id})
        self.assertEqual(pub_ov['total'], 3)

        # Org chart filter by root d_factory includes 3rd-level grandchild Tổ Đốt lò and marks P. Giám Đốc SX as deputy
        Chart = self.env['tp.hr.org.chart'].with_user(self.u_hr).with_context(**hr_ctx)
        chart_data = Chart.get_org_chart_data({'department_id': d_factory.id})
        unit_ids = {u['id'] for u in chart_data['units']}
        self.assertIn(d_office.id, unit_ids)
        self.assertIn(d_kiln.id, unit_ids)
        self.assertNotIn(d_factory.id, unit_ids)
        kiln_unit = next(u for u in chart_data['units'] if u['id'] == d_kiln.id)
        self.assertEqual(kiln_unit['parent_name'], 'XN22.12 (Test) / Bộ phận Khoán sản phẩm')
        off_unit = next(u for u in chart_data['units'] if u['id'] == d_office.id)
        self.assertEqual([n['id'] for n in off_unit['deputy_nodes']], [e_dep.id])
