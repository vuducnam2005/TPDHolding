# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""REL-PRUNE-001 end-to-end Odoo tests (15 scenarios across 5 roles + rollback + Host non-bypass)."""

import json
import os
import secrets
from unittest.mock import patch

from odoo import Command, fields
from odoo.addons.tp_admin_delegation.tests.test_delegation import pick_free_employee_codes
from odoo.tests import HttpCase, tagged


@tagged('post_install', '-at_install')
class TestReleasePruning(HttpCase):
    """Verify release-status separation from RBAC across all 5 user tiers."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.password = secrets.token_urlsafe(24)

        cls.dept_design = cls.env['hr.department'].create({
            'name': 'SYNTH Thiết kế',
            'company_id': cls.company.id,
        })
        cls.dept_kd = cls.env['hr.department'].create({
            'name': 'SYNTH Kinh doanh',
            'company_id': cls.company.id,
        })
        if 'crm.team' in cls.env:
            cls.env['crm.team'].create({
                'name': 'SYNTH Sales Team',
                'company_id': cls.company.id,
            })

        # 5 Role Tiers: Supreme Admin, System Admin, Admin (full_admin), Manager (dept head), Employee
        cls.supreme_admin = cls.env.ref('base.user_admin')
        cls.env['tp.admin.delegation']._migrate_admin_full_001()
        cls.env['tp.admin.delegation']._migrate_admin_system_001()

        Users = cls.env['res.users'].with_context(no_reset_password=True)
        base_user_grp = cls.env.ref('base.group_user').id
        cls.emp_user = Users.create({
            'name': 'SYNTH Employee',
            'login': 'prune001.emp',
            'password': cls.password,
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([base_user_grp])],
        })
        cls.mgr_user = Users.create({
            'name': 'SYNTH Manager',
            'login': 'prune001.mgr',
            'password': cls.password,
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([base_user_grp])],
        })
        cls.admin_user = Users.create({
            'name': 'SYNTH Admin',
            'login': 'prune001.admin',
            'password': cls.password,
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([base_user_grp])],
        })
        cls.sys_user = Users.create({
            'name': 'SYNTH System Admin',
            'login': 'prune001.sys',
            'password': cls.password,
            'company_id': cls.company.id,
            'company_ids': [Command.set([cls.company.id])],
            'group_ids': [Command.set([base_user_grp])],
        })

        Emp = cls.env['hr.employee']
        free_codes = pick_free_employee_codes(cls.env, 4)
        cls.mgr_emp = Emp.create({
            'name': cls.mgr_user.name,
            'user_id': cls.mgr_user.id,
            'department_id': cls.dept_design.id,
            'company_id': cls.company.id,
            'tp_employee_code': free_codes[0],
            'date_version': fields.Date.today(),
        })
        cls.dept_design.write({'manager_id': cls.mgr_emp.id})
        for idx, (u, dept) in enumerate((
            (cls.emp_user, cls.dept_design),
            (cls.admin_user, cls.dept_kd),
            (cls.sys_user, cls.dept_kd),
        ), start=1):
            Emp.create({
                'name': u.name,
                'user_id': u.id,
                'department_id': dept.id,
                'company_id': cls.company.id,
                'tp_employee_code': free_codes[idx],
                'date_version': fields.Date.today(),
            })

        delegation = cls.env['tp.admin.delegation'].with_user(cls.supreme_admin).with_company(cls.company)
        delegation._change(cls.admin_user, cls.company, 'grant', 'REL-PRUNE-001 Admin tier', admin_level='admin')
        delegation._change(cls.sys_user, cls.company, 'grant', 'REL-PRUNE-001 System tier', admin_level='system_admin')

        cls.env['ir.config_parameter'].sudo().set_str('tp_env.mode', 'production')
        cls.env['ir.config_parameter'].sudo().set_str('tp_release.production_overrides', '')

    def _set_mode(self, mode, overrides=''):
        Param = self.env['ir.config_parameter'].sudo()
        Param.set_str('tp_env.mode', mode)
        Param.set_str('tp_release.production_overrides', overrides)

    def _loaded_xmlids(self, user):
        menus = self.env['ir.ui.menu'].with_user(user).load_menus(False)
        return {
            v.get('xmlid')
            for k, v in menus.items()
            if isinstance(k, int) and isinstance(v, dict) and v.get('xmlid')
        }

    def _rpc(self, url, params, headers=None):
        cookies = {'session_id': self.session.sid} if getattr(self, 'session', None) else None
        resp = self.url_open(
            url,
            data=json.dumps({'jsonrpc': '2.0', 'method': 'call', 'id': 1, 'params': params}),
            headers={'Content-Type': 'application/json', **(headers or {})},
            cookies=cookies,
        )
        self.assertEqual(resp.status_code, 200, resp.text)
        return resp.json()

    def test_01_to_05_all_5_roles_menu_visibility_on_production(self):
        """Cases 1-5: No role (including System/Supreme Admin) sees withdrawn menus in production."""
        self._set_mode('production')
        withdrawn_xmlids = {
            'tp_reporting.menu_root',
            'tp_reporting.menu_personal',
            'tp_admin_delegation.menu_delegated_reports',
            'tp_enterprise_governance.menu_governance_root',
            'tp_enterprise_ops.menu_recruitment_root',
            'tp_enterprise_ops.menu_payroll_reconcile',
            'tp_enterprise_ops.menu_survey_gear',
            'tp_hr_workspace.menu_department_workspace',
            'tp_digital_office.menu_digital_office_minutes',
            'tp_contract.menu_tp_contracts',
            'mail.menu_root_discuss',
            'tp_core.menu_platform',
            'contacts.menu_contacts',
            'spreadsheet_dashboard.spreadsheet_dashboard_menu_root',
            'account.menu_finance',
            'project.menu_main_pm',
            'hr_timesheet.timesheet_menu_root',
            'maintenance.menu_maintenance_title',
            'hr.menu_hr_root',
            'hr_recruitment.menu_hr_recruitment_root',
            'hr_expense.menu_hr_expense_root',
            'utm.menu_link_tracker_root',
            'base.menu_tests',
        }
        for role_name, user in (
            ('Employee', self.emp_user),
            ('Manager', self.mgr_user),
            ('Admin', self.admin_user),
            ('System Admin', self.sys_user),
            ('Supreme Admin', self.supreme_admin),
        ):
            xmlids = self._loaded_xmlids(user)
            leaked = withdrawn_xmlids & xmlids
            self.assertFalse(leaked, f'{role_name} leaked withdrawn menus: {leaked}')
            self.assertIn('tp_web_home.menu_home', xmlids, role_name)
            self.assertIn('tp_hr_attendance.menu_root', xmlids, role_name)
            self.assertIn('tp_request.menu_root', xmlids, role_name)
            self.assertIn('tp_digital_office.menu_digital_office_root', xmlids, role_name)
            self.assertIn('project_todo.menu_todo_todos', xmlids, role_name)
            self.assertIn('calendar.mail_menu_calendar', xmlids, role_name)

            menus_dict = self.env['ir.ui.menu'].with_user(user).load_menus(False)
            do_menu = self.env.ref('tp_digital_office.menu_digital_office_root')
            if do_menu.id in menus_dict:
                self.assertEqual(menus_dict[do_menu.id]['name'], 'Thông báo nội bộ')

            if user._tp_is_system_admin():
                self.assertIn('base.menu_management', xmlids, role_name)
                self.assertIn('base.menu_administration', xmlids, role_name)
            else:
                self.assertNotIn('base.menu_management', xmlids, role_name)
                self.assertNotIn('base.menu_administration', xmlids, role_name)

        # User groups were NOT altered to hide menus.
        self.assertTrue(self.supreme_admin._tp_is_supreme_admin())
        self.assertTrue(self.sys_user._tp_is_system_admin())
        self.assertTrue(self.admin_user._tp_is_granted_admin())

    def test_06_global_search_excludes_unreleased_keeps_released(self):
        """Case 6: search_tp_home_global hides dossier & meeting minute hits on production."""
        self._set_mode('production')
        # Create announcement through supported tp_save_announcement service so ACL/audit gates pass cleanly.
        ann_res = self.env['tp.announcement'].with_user(self.supreme_admin).tp_save_announcement(
            {
                'name': 'PRUNE001 Thông báo nội bộ thử nghiệm',
                'audience_scope': 'company',
                'body': '<p>Noi dung thu nghiem</p>',
            },
            publish_now=True,
        )
        ann = self.env['tp.announcement'].browse(ann_res['id'])
        proj = self.env['project.project'].sudo().create({
            'name': 'PRUNE001 Dự án KD',
            'company_id': self.company.id,
            'tp_managed': True,
            'tp_code': 'PRUNE001-PJ',
        })
        dossier = self.env['tp.project.dossier'].with_user(self.supreme_admin).create({
            'name': 'PRUNE001 Hồ sơ NAS thử nghiệm',
            'project_id': proj.id,
        })
        minute = self.env['tp.meeting.minute'].with_user(self.supreme_admin).create({
            'name': 'PRUNE001 Biên bản họp thử nghiệm',
            'company_id': self.company.id,
        })

        hits = self.env['res.users'].with_user(self.supreme_admin).search_tp_home_global('PRUNE001', 10)['documents']
        keys = {h['key'] for h in hits}
        self.assertIn(f'ann-{ann.id}', keys)
        self.assertNotIn(f'dossier-{dossier.id}', keys)
        self.assertNotIn(f'minute-{minute.id}', keys)

    def test_07_to_09_direct_action_and_rpc_blocked_even_with_host_spoof(self):
        """Cases 7-9: Direct URL/action load, HTTP controller, and RPC blocked cleanly regardless of Host."""
        self._set_mode('production')
        self.authenticate(self.sys_user.login, self.password)

        # Direct action load by XML ID, native slug, and numeric ID returns feature_unreleased client action.
        dept_action = self.env.ref('tp_hr_workspace.action_department_workspace')
        for identifier in (
            'tp_reporting.action_plans',
            'tp_enterprise_governance.action_executive_dashboard',
            'tp_digital_office.action_meeting_minutes',
            'tp_enterprise_ops.action_recruitment_workspace',
            'tp_contract.action_tp_contracts_list',
            'mail.action_discuss',
            dept_action.id,
        ):
            payload = self._rpc(
                '/web/action/load',
                {'action_id': identifier},
                headers={'Host': 'tpdholding.vn'},
            )
            result = payload.get('result') or {}
            self.assertEqual(result.get('tag'), 'tp_branding.feature_unreleased', identifier)
            self.assertEqual((result.get('params') or {}).get('message'), 'Chức năng này chưa được phát hành.')

        # Direct HTTP controller routes for withdrawn features return 403; removed KH-KD route returns 404.
        for path in ('/tp_reporting/export', '/tp/dossier/download/1'):
            resp = self.url_open(path)
            self.assertEqual(resp.status_code, 403, path)
            self.assertIn('Chức năng này chưa được phát hành.', resp.text)
        self.assertEqual(self.url_open('/tp_kd/report/export').status_code, 404)

        # RPC /web/dataset/call_kw for withdrawn models returns UserError("Chức năng này chưa được phát hành.").
        for model, method, args in (
            ('tp.report.document', 'search_read', [[]]),
            ('tp.project.dossier', 'tp_dossier_list_data', []),
            ('tp.meeting.minute', 'tp_minute_list_data', []),
            ('tp.payroll.input.sheet', 'tp_get_input_reconciliation', ['2026-11']),
            ('res.users', 'get_tp_department_workspace', []),
            ('hr.applicant', 'tp_recruitment_workspace_data', []),
            ('maintenance.equipment', 'tp_survey_workspace_data', []),
            ('tp.contract', 'search_read', [[]]),
            ('discuss.channel', 'tp_list_share_targets', []),
        ):
            res = self._rpc('/web/dataset/call_kw', {'model': model, 'method': method, 'args': args, 'kwargs': {}})
            err_msg = ((res.get('error') or {}).get('data') or {}).get('message') or ''
            self.assertIn('Chức năng này chưa được phát hành.', err_msg, f'{model}.{method}')

        # Unauthorized employee still fails ACL before hitting release error on restricted models.
        self.authenticate(self.emp_user.login, self.password)
        emp_res = self._rpc('/web/dataset/call_kw', {'model': 'tp.payroll.input.sheet', 'method': 'search_read', 'args': [[]], 'kwargs': {}})
        emp_exc_name = ((emp_res.get('error') or {}).get('data') or {}).get('name') or ''
        self.assertEqual(emp_exc_name, 'odoo.exceptions.AccessError')

    def test_10_to_14_released_modules_and_departments_intact(self):
        """Cases 10-14: Released modules, shared models, real departments, and AI citation gating work."""
        self._set_mode('production')
        self.authenticate(self.sys_user.login, self.password)

        # Shared project/task/equipment RPCs stay operational for released modules.
        proj_res = self._rpc('/web/dataset/call_kw', {'model': 'project.project', 'method': 'search_read', 'args': [[]], 'kwargs': {'limit': 5, 'fields': ['name']}})
        self.assertIn('result', proj_res)

        eq_res = self._rpc('/web/dataset/call_kw', {'model': 'maintenance.equipment', 'method': 'search_read', 'args': [[]], 'kwargs': {'limit': 5, 'fields': ['name']}})
        self.assertIn('result', eq_res)

        # Released AI knowledge & announcements remain accessible.
        knowledge_act = self._rpc('/web/action/load', {'action_id': 'tp_enterprise_ops.action_knowledge_docs'})
        self.assertEqual((knowledge_act.get('result') or {}).get('res_model'), 'tp.ai.knowledge.doc')
        ann_act = self._rpc('/web/action/load', {'action_id': 'tp_digital_office.action_announcements'})
        self.assertEqual((ann_act.get('result') or {}).get('tag'), 'tp_digital_office.announcements')

        # AI citations MUST exclude withdrawn features on production while allowing released ones.
        ai_model = self.env['tp.ai.assistant'].with_user(self.supreme_admin)
        self.assertIsNone(ai_model._tp_make_citation('tp_reporting.action_plans', 'Báo cáo'))
        self.assertIsNone(ai_model._tp_make_citation('tp_enterprise_governance.action_executive_dashboard', 'Điều hành'))
        self.assertIsNone(ai_model._tp_make_citation('tp_digital_office.action_meeting_minutes', 'Biên bản'))
        self.assertIsNone(ai_model._tp_make_citation('tp_kd_workspace.action_overview', 'KH-KD'))
        self.assertIsNone(ai_model._tp_make_citation('tp_contract.action_tp_contracts_list', 'Hợp đồng'))
        self.assertIsNotNone(ai_model._tp_make_citation('tp_digital_office.action_announcements', 'Thông báo'))
        self.assertIsNotNone(ai_model._tp_make_citation('tp_hr_attendance.action_mine', 'Công của tôi'))
        self.assertIsNotNone(ai_model._tp_make_citation('tp_personal_tools.action_personal_todo', 'Việc cá nhân'))
        self.assertIsNotNone(ai_model._tp_make_citation('calendar.action_calendar_event', 'Lịch làm việc'))

        # Assigned project task remains accessible inside Việc cá nhân without opening KH-KD.
        assigned_task = self.env['project.task'].sudo().create({
            'name': 'PRUNE002 Assigned Task Via Project',
            'project_id': self.env['project.project'].sudo().search([], limit=1).id or False,
            'user_ids': [Command.set([self.emp_user.id])],
        })
        ws_emp = self.env['project.task'].with_user(self.emp_user).tp_get_personal_workspace({'bucket': 'all'})
        self.assertIn(assigned_task.id, [t['id'] for t in ws_emp['tasks']])

        # Personal todo + calendar actions stay active in Production.
        todo_act = self._rpc('/web/action/load', {'action_id': 'tp_personal_tools.action_personal_todo'})
        self.assertEqual((todo_act.get('result') or {}).get('tag'), 'tp_personal_tools.todo_workspace')
        cal_act = self._rpc('/web/action/load', {'action_id': 'calendar.action_calendar_event'})
        self.assertEqual((cal_act.get('result') or {}).get('res_model'), 'calendar.event')

        # Real department records remain intact and readable in HR.
        depts = self.env['hr.department'].with_user(self.emp_user).search([('id', 'in', [self.dept_design.id, self.dept_kd.id])])
        self.assertEqual(len(depts), 2)

        # Home session_info exposes tp_release flag.
        page = self.url_open('/app/trang-chu')
        self.assertEqual(page.status_code, 200)
        self.assertIn('"tp_release"', page.text)
        self.assertIn('"is_production": true', page.text)

    def test_15_dev_mode_and_non_destructive_single_feature_rollback(self):
        """Case 15: DEV mode restores dev menus; single-feature override allows non-destructive rollback."""
        try:
            self._set_mode('dev_review')
            with patch.dict(os.environ, {'TP_ENV_MODE': ''}, clear=False):
                xmlids = self._loaded_xmlids(self.sys_user)
                self.assertIn('tp_reporting.menu_root', xmlids)
                self.assertIn('tp_enterprise_governance.menu_governance_root', xmlids)
                self.assertIn('tp_digital_office.menu_digital_office_minutes', xmlids)
                self.assertIn('tp_contract.menu_tp_contracts', xmlids)
                self.assertIn('mail.menu_root_discuss', xmlids)

            # Single-feature rollback override on production restores meeting_minutes without DB restore.
            self._set_mode('production', json.dumps({'digital_office.meeting_minutes': True}))
            xmlids_rb = self._loaded_xmlids(self.emp_user)
            self.assertIn('tp_digital_office.menu_digital_office_minutes', xmlids_rb)
            self.assertNotIn('tp_reporting.menu_root', xmlids_rb)
        finally:
            self._set_mode('production', '')

    def test_16_prod_ai_gates_khkd_and_contracts(self):
        """Case 16 (REL-PRUNE-002): Production AI hides KH-KD projects/contracts and emits zero KH-KD citations."""
        self._set_mode('production')
        if 'tp.ai.assistant' not in self.env:
            return
        from odoo.addons.tp_enterprise_ops.models.ai_tools import AliasRegistry

        ai = self.env['tp.ai.assistant'].with_user(self.sys_user)
        with patch.dict(os.environ, {'TP_ENV_MODE': ''}, clear=False):
            profile = ai._tp_role_profile()
            cits = []
            aliases = AliasRegistry()
            ctr_res = ai._tp_execute_tool('get_contract_information', {}, profile, cits, aliases)
            self.assertEqual(ctr_res.get('commercial_contracts_status'), 'unreleased')
            self.assertEqual(ctr_res.get('contracts'), [])

            proj_res = ai._tp_execute_tool('get_project_and_bid_information', {'mode': 'overview'}, profile, cits, aliases)
            self.assertEqual(proj_res.get('projects'), [])
            self.assertIsNone(ai._tp_make_citation('tp_kd_workspace.action_projects', 'Dự án'))
            self.assertIsNone(ai._tp_make_citation('tp_contract.action_tp_contracts_list', 'Hợp đồng'))

            for c in cits:
                act = c.get('action_xmlid') or ''
                self.assertFalse(act.startswith('tp_kd_workspace.'), act)
                self.assertFalse(act.startswith('tp_contract.'), act)
