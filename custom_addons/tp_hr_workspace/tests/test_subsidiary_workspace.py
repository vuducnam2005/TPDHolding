from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestSubsidiaryWorkspace(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        employee_model = cls.env['hr.employee']
        sequence = employee_model._tp_code_sequence()
        cls.env.cr.execute('SELECT last_value, is_called FROM ir_sequence_%03d' % sequence.id)
        state = cls.env.cr.fetchone()
        cls.addClassCleanup(cls._restore_employee_sequence, sequence.id, *state)
        employee_model._tp_reset_code_sequence(employee_model._tp_code_floor())

        cls.company = cls.env['res.company'].create({'name': 'Công ty cổ phần Tấn Phát Test'})
        cls.hr_mgr = cls.env['res.users'].create({
            'name': 'Sub WS HR Mgr',
            'login': 'subws.hrmgr.test',
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([cls.env.ref('hr.group_hr_manager').id])],
        })
        cls.staff = cls.env['res.users'].create({
            'name': 'Sub WS Staff',
            'login': 'subws.staff.test',
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([cls.env.ref('base.group_user').id])],
        })
        cls.admin = cls.env.ref('base.user_admin')
        cls.admin.write({'company_ids': [Command.link(cls.company.id)]})

        Sub = cls.env['tp.subsidiary'].with_company(cls.company).sudo()
        Dept = cls.env['hr.department'].with_company(cls.company).sudo()
        Emp = cls.env['hr.employee'].with_company(cls.company).sudo()

        cls.sub_xn = Sub.create({'name': 'XN22.12', 'code': 'XN22.12', 'sequence': 10, 'company_id': cls.company.id})
        cls.sub_cn = Sub.create({'name': 'Công nghệ', 'code': 'CONG_NGHE', 'sequence': 20, 'company_id': cls.company.id})

        cls.dept_mother = Dept.create({'name': 'Văn Phòng', 'company_id': cls.company.id})
        cls.dept_xn_vp = Dept.create({'name': 'Bộ phận Văn phòng', 'tp_subsidiary_id': cls.sub_xn.id, 'company_id': cls.company.id})
        cls.dept_xn_px = Dept.create({'name': 'PX Sản xuất', 'tp_subsidiary_id': cls.sub_xn.id, 'company_id': cls.company.id})
        cls.dept_cn = Dept.create({'name': 'Công nghệ', 'tp_subsidiary_id': cls.sub_cn.id, 'company_id': cls.company.id})

        cls.emp_m1 = Emp.create({'name': 'NV Mẹ 1', 'department_id': cls.dept_mother.id, 'company_id': cls.company.id})
        cls.emp_m2 = Emp.create({'name': 'NV Mẹ 2', 'department_id': cls.dept_mother.id, 'company_id': cls.company.id})
        cls.emp_xn1 = Emp.create({'name': 'Giám đốc XN', 'job_title': 'Giám đốc', 'department_id': cls.dept_xn_vp.id, 'company_id': cls.company.id})
        cls.emp_xn2 = Emp.create({'name': 'Công nhân XN', 'department_id': cls.dept_xn_px.id, 'company_id': cls.company.id})
        cls.emp_cn1 = Emp.create({'name': 'Kỹ sư CN', 'department_id': cls.dept_cn.id, 'company_id': cls.company.id})
        cls.sub_xn.write({'director_employee_id': cls.emp_xn1.id})

    @classmethod
    def _restore_employee_sequence(cls, sequence_id, last_value, is_called):
        with cls.registry.cursor() as cr:
            cr.execute('SELECT setval(%s, %s, %s)', ['ir_sequence_%03d' % sequence_id, last_value, is_called])

    def _env_for(self, user):
        return self.env(
            user=user,
            context=dict(self.env.context, allowed_company_ids=[self.company.id]),
        )

    def test_01_unit_scope_separation_overview_and_tabs(self):
        env_hr = self._env_for(self.hr_mgr)
        env_staff = self._env_for(self.staff)

        # Tabs report exact counts per unit + total ecosystem
        tabs_info = env_hr['tp.subsidiary'].tp_get_unit_scope_tabs('hr.employee', 'active')
        counts_by_key = {t['key']: t['count'] for t in tabs_info['tabs']}
        self.assertEqual(counts_by_key['mother'], 2)
        self.assertEqual(counts_by_key[str(self.sub_xn.id)], 2)
        self.assertEqual(counts_by_key[str(self.sub_cn.id)], 1)
        self.assertEqual(counts_by_key['all'], 5)

        # HR overview scoped cleanly to mother / subsidiary / all
        ov_mother = env_hr['tp.hr.workspace'].get_overview({'unit_scope': 'mother'})
        self.assertEqual(ov_mother['total'], 2)
        self.assertEqual([d['name'] for d in ov_mother['departments']], ['Văn Phòng'])

        ov_xn = env_hr['tp.hr.workspace'].get_overview({'unit_scope': self.sub_xn.id})
        self.assertEqual(ov_xn['total'], 2)
        self.assertEqual({d['name'] for d in ov_xn['departments']}, {'Bộ phận Văn phòng', 'PX Sản xuất'})

        ov_all = env_hr['tp.hr.workspace'].get_overview({'unit_scope': 'all'})
        self.assertEqual(ov_all['total'], 5)
        self.assertEqual(ov_all['units'], 3)
        self.assertEqual([d['name'] for d in ov_all['departments']], ['Văn Phòng', 'XN22.12', 'Công nghệ'])
        xn_row = next(d for d in ov_all['departments'] if d['name'] == 'XN22.12')
        self.assertTrue(xn_row['is_subsidiary'])
        self.assertEqual(xn_row['count'], 2)
        self.assertEqual(xn_row['subsidiary_id'], self.sub_xn.id)
        # No split sub-department labels in ecosystem overview
        self.assertNotIn('XN22.12 · Bộ phận Văn phòng', {d['name'] for d in ov_all['departments']})

        # Public readonly overview for regular employee respects rollup & unit_scope without leaking HR fields
        pub_all = env_staff['tp.hr.workspace'].get_public_overview({'unit_scope': 'all'})
        self.assertEqual(pub_all['total'], 5)
        self.assertEqual([d['name'] for d in pub_all['departments']], ['Văn Phòng', 'XN22.12', 'Công nghệ'])
        self.assertNotIn('linked', pub_all)
        pub_mother = env_staff['tp.hr.workspace'].get_public_overview({'unit_scope': 'mother'})
        self.assertEqual(pub_mother['total'], 2)
        pub_xn = env_staff['tp.hr.workspace'].get_public_overview({'unit_scope': self.sub_xn.id})
        self.assertEqual(pub_xn['total'], 2)
        self.assertEqual({d['name'] for d in pub_xn['departments']}, {'Bộ phận Văn phòng', 'PX Sản xuất'})

    def test_02_org_chart_three_scopes_and_hub_rpc(self):
        env_staff = self._env_for(self.staff)
        env_hr = self._env_for(self.hr_mgr)

        # Default mother chart excludes subsidiary units
        chart_mother = env_staff['tp.hr.org.chart'].get_org_chart_data({'unit_scope': 'mother'})
        self.assertEqual(chart_mother['active_unit']['kind'], 'mother')
        self.assertEqual(chart_mother['summary']['total_employees'], 2)
        self.assertEqual([u['name'] for u in chart_mother['units']], ['Văn Phòng'])

        # Subsidiary chart shows its own director and depts, without 'missing_chairman' warning
        chart_xn = env_staff['tp.hr.org.chart'].get_org_chart_data({'unit_scope': self.sub_xn.id})
        self.assertEqual(chart_xn['active_unit']['kind'], 'subsidiary')
        self.assertEqual(chart_xn['summary']['total_employees'], 2)
        self.assertEqual([n['id'] for n in chart_xn['executive_nodes']], [self.emp_xn1.id])
        self.assertFalse(any(a['code'] == 'missing_chairman' for a in chart_xn['anomalies']))

        # Holding chart ('all') separates mother_units and subsidiary_groups
        chart_all = env_staff['tp.hr.org.chart'].get_org_chart_data({'unit_scope': 'all'})
        self.assertEqual(chart_all['active_unit']['kind'], 'all')
        self.assertEqual(chart_all['summary']['total_employees'], 5)
        self.assertEqual([u['name'] for u in chart_all['mother_units']], ['Văn Phòng'])
        self.assertEqual([sg['code'] for sg in chart_all['subsidiary_groups']], ['XN22.12', 'CONG_NGHE'])

        # Subsidiaries Hub payload + quick create validation & ACL
        hub = env_staff['tp.subsidiary'].tp_get_subsidiaries_hub_data()
        self.assertEqual(hub['company']['employee_count'], 2)
        self.assertEqual(hub['summary']['subsidiary_count'], 2)
        self.assertEqual(hub['summary']['subsidiary_employee_count'], 3)
        self.assertFalse(hub['permissions']['can_manage'])

        with self.assertRaises(AccessError):
            env_staff['tp.subsidiary'].tp_quick_create_subsidiary({'name': 'Bad', 'code': 'BAD'})
        with self.assertRaises(ValidationError):
            env_hr['tp.subsidiary'].tp_quick_create_subsidiary({'name': 'Dup', 'code': 'XN22.12'})
        created = env_hr['tp.subsidiary'].tp_quick_create_subsidiary({'name': 'Đơn vị mới', 'code': 'NEW_UNIT'})
        self.assertEqual(created['code'], 'NEW_UNIT')

    def test_03_attendance_unit_filter_and_picker_labels(self):
        env_hr = self._env_for(self.hr_mgr)
        if 'tp.hr.attendance.day' in self.env:
            Day = env_hr['tp.hr.attendance.day']
            sheet_all = Day.tp_sheet({'mode': 'day'})
            self.assertEqual(sheet_all['total'], 5)
            self.assertGreaterEqual(len(sheet_all['units']), 4)

            sheet_mother = Day.tp_sheet({'mode': 'day', 'unit_scope': 'mother'})
            self.assertEqual(sheet_mother['total'], 2)

            sheet_xn = Day.tp_sheet({'mode': 'day', 'unit_scope': str(self.sub_xn.id)})
            self.assertEqual(sheet_xn['total'], 2)
            self.assertEqual({r['department'] for r in sheet_xn['rows']}, {'Bộ phận Văn phòng', 'PX Sản xuất'})

        if hasattr(self.env['calendar.event'], 'tp_meeting_participant_options'):
            opts = env_hr['calendar.event'].tp_meeting_participant_options(kind='departments')
            names = {d['name'] for d in opts['departments']}
            self.assertIn('Văn Phòng', names)
            self.assertIn('XN22.12 · Bộ phận Văn phòng', names)

    def test_04_canonical_subsidiary_order_and_org_chart_template_cleanup(self):
        from pathlib import Path

        Sub = self.env['tp.subsidiary'].with_company(self.company).sudo()
        sub_tacico = Sub.create({'name': 'TACICO', 'code': 'TACICO', 'sequence': 30, 'company_id': self.company.id})
        dept_tac = self.env['hr.department'].with_company(self.company).sudo().create({
            'name': 'TACICO',
            'tp_subsidiary_id': sub_tacico.id,
            'company_id': self.company.id,
        })
        self.env['hr.employee'].with_company(self.company).sudo().create({
            'name': 'Nhân sự TACICO',
            'department_id': dept_tac.id,
            'company_id': self.company.id,
        })

        # Apply canonical sequence sync (ORG-ORDER-001: Công nghệ -> TACICO -> XN22.12)
        Sub._tp_sync_canonical_subsidiary_sequences(company=self.company)
        env_hr = self._env_for(self.hr_mgr)

        # 1. DB order
        ordered = Sub.search([('company_id', '=', self.company.id), ('active', '=', True)], order='sequence, id')
        self.assertEqual(ordered.mapped('name'), ['Công nghệ', 'TACICO', 'XN22.12'])

        # 2. Org Chart API order
        chart_all = env_hr['tp.hr.org.chart'].get_org_chart_data({'unit_scope': 'all'})
        self.assertEqual([sg['name'] for sg in chart_all['subsidiary_groups']], ['Công nghệ', 'TACICO', 'XN22.12'])

        # 3. Unit Scope Tabs order
        tabs_info = env_hr['tp.subsidiary'].tp_get_unit_scope_tabs('hr.employee', 'active')
        sub_tab_names = [t['name'] for t in tabs_info['tabs'] if t['kind'] == 'subsidiary']
        self.assertEqual(sub_tab_names, ['Công nghệ', 'TACICO', 'XN22.12'])

        # 4. Subsidiaries Hub order
        hub = env_hr['tp.subsidiary'].tp_get_subsidiaries_hub_data()
        self.assertEqual([s['name'] for s in hub['subsidiaries']], ['Công nghệ', 'TACICO', 'XN22.12'])

        # 5. Org chart template no longer renders removed heading text
        xml_path = Path(__file__).resolve().parent.parent / 'static' / 'src' / 'org_chart' / 'org_chart.xml'
        xml_text = xml_path.read_text(encoding='utf-8')
        self.assertNotIn('Các Công ty thành viên trực thuộc', xml_text)
        self.assertIn('KHỐI CÔNG TY THÀNH VIÊN', xml_text)
