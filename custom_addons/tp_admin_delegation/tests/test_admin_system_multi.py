"""DEC-076 comprehensive regression and browser UI suite for multiple co-equal System Admins."""
import json
import os
import subprocess
from datetime import timedelta
from pathlib import Path

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, get_db_name, tagged

from .test_delegation import DelegationCase, pick_free_employee_codes


@tagged('post_install', '-at_install')
class TestMultiSystemAdminPolicy(DelegationCase):
    """Covers Supreme vs Granted System Admin, Regular Admin, 6 transitions, immutability, and cross-module parity."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['tp.admin.delegation']._migrate_admin_system_001()
        cls.sys_a = cls.users[0]
        cls.emp_a = cls.employees[0]
        cls.sys_b = cls.users[1]
        cls.emp_b = cls.employees[1]
        cls.reg_admin = cls.users[2]
        cls.emp_reg = cls.employees[2]

        extra_codes = pick_free_employee_codes(cls.env, 2)
        cls.staff = cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic MultiSys Staff',
            'login': 'multisys.synthetic.staff',
            'company_id': cls.company.id,
            'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('base.group_user').id])],
        })
        cls.hr_user = cls.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic MultiSys HR',
            'login': 'multisys.synthetic.hr',
            'company_id': cls.company.id,
            'company_ids': [Command.set(cls.company.ids)],
            'group_ids': [Command.set([cls.env.ref('hr.group_hr_user').id])],
        })
        cls.emp_staff, cls.emp_hr = cls.env['hr.employee'].create([
            {
                'name': cls.staff.name,
                'company_id': cls.company.id,
                'department_id': cls.departments[0].id,
                'job_title': 'Kỹ sư hiện trường',
                'user_id': cls.staff.id,
                'tp_employee_code': extra_codes[0],
                'date_version': fields.Date.today(),
            },
            {
                'name': cls.hr_user.name,
                'company_id': cls.company.id,
                'department_id': cls.departments[1].id,
                'job_title': 'Nhân sự',
                'user_id': cls.hr_user.id,
                'tp_employee_code': extra_codes[1],
                'date_version': fields.Date.today(),
            },
        ])
        cls.supreme_emp = cls.env['hr.employee'].search([('user_id', '=', cls.admin.id)], limit=1)
        if not cls.supreme_emp:
            sup_code = pick_free_employee_codes(cls.env, 1)[0]
            cls.supreme_emp = cls.env['hr.employee'].create({
                'name': cls.admin.name,
                'company_id': cls.company.id,
                'department_id': cls.departments[0].id,
                'user_id': cls.admin.id,
                'tp_employee_code': sup_code,
                'date_version': fields.Date.today(),
            })

    def _delegation(self, actor=None):
        return self.env['tp.admin.delegation'].with_user(actor or self.admin).with_company(self.company)

    def test_01_three_tiers_plus_supreme_capabilities_and_no_split_brain(self):
        # Grant peer regular Admin and Granted System Admin.
        self._delegation()._change(self.reg_admin, self.company, 'grant', 'Cấp Admin chuẩn', admin_level='admin')
        self._delegation()._change(self.sys_a, self.company, 'grant', 'Cấp Admin hệ thống', admin_level='system_admin')

        group_sup = self.env.ref('tp_admin_delegation.group_supreme_admin')
        group_orig = self.env.ref('tp_admin_delegation.group_original_admin')
        group_full = self.env.ref('tp_admin_delegation.group_full_admin')

        # 1. Supreme Admin
        self.assertTrue(self.admin._tp_is_supreme_admin())
        self.assertTrue(self.admin._tp_is_system_admin())
        self.assertTrue(self.admin._tp_is_original_admin())
        self.assertFalse(self.admin._tp_is_granted_admin())
        self.assertEqual(self.admin._tp_admin_tier(), 'supreme_admin')
        self.assertIn(group_sup, self.admin.group_ids)
        self.assertIn(group_orig, self.admin.group_ids)
        self.assertNotIn(group_full, self.admin.group_ids)

        # 2. Granted System Admin: co-equal system capabilities, not supreme.
        self.assertFalse(self.sys_a._tp_is_supreme_admin())
        self.assertTrue(self.sys_a._tp_is_system_admin())
        self.assertTrue(self.sys_a._tp_is_original_admin())
        self.assertFalse(self.sys_a._tp_is_granted_admin())
        self.assertEqual(self.sys_a._tp_admin_tier(), 'system_admin')
        self.assertIn(group_orig, self.sys_a.group_ids)
        self.assertNotIn(group_sup, self.sys_a.group_ids)
        self.assertNotIn(group_full, self.sys_a.group_ids)

        caps_sys = self.sys_a.with_user(self.sys_a).get_tp_admin_capabilities()
        self.assertEqual(caps_sys['admin_tier'], 'system_admin')
        self.assertFalse(caps_sys['is_supreme_admin'])
        self.assertFalse(caps_sys['is_regular_admin'])
        self.assertFalse(caps_sys['can_manage_supreme_admin'])
        for flag in (
            'is_system_admin', 'is_original_admin', 'is_full_admin',
            'can_manage_delegation', 'can_manage_system_admins',
            'can_demote_system_admins', 'can_self_edit_attendance',
        ):
            self.assertTrue(caps_sys[flag], f'Expected System Admin capability {flag}=True')

        # 3. Regular Admin: kept at granted_admin, system flags False.
        self.assertFalse(self.reg_admin._tp_is_supreme_admin())
        self.assertFalse(self.reg_admin._tp_is_system_admin())
        self.assertFalse(self.reg_admin._tp_is_original_admin())
        self.assertTrue(self.reg_admin._tp_is_granted_admin())
        self.assertEqual(self.reg_admin._tp_admin_tier(), 'admin')
        self.assertIn(group_full, self.reg_admin.group_ids)
        self.assertNotIn(group_orig, self.reg_admin.group_ids)
        self.assertNotIn(group_sup, self.reg_admin.group_ids)

        caps_reg = self.reg_admin.with_user(self.reg_admin).get_tp_admin_capabilities()
        self.assertEqual(caps_reg['admin_tier'], 'admin')
        self.assertTrue(caps_reg['is_regular_admin'])
        self.assertTrue(caps_reg['is_full_admin'])
        for flag in (
            'is_supreme_admin', 'is_system_admin', 'is_original_admin',
            'can_manage_delegation', 'can_manage_system_admins',
            'can_demote_system_admins', 'can_manage_supreme_admin',
            'can_self_edit_attendance',
        ):
            self.assertFalse(caps_reg[flag], f'Regular Admin must not have {flag}=True')

        # 4. Normal Staff: all False.
        caps_staff = self.staff.with_user(self.staff).get_tp_admin_capabilities()
        self.assertEqual(caps_staff['admin_tier'], 'user')
        self.assertFalse(caps_staff['is_regular_admin'])
        self.assertFalse(caps_staff['is_full_admin'])
        self.assertFalse(caps_staff['is_system_admin'])

        # Labels on hr.employee consistent.
        self.assertEqual(self.emp_a.tp_admin_level, 'main')
        self.assertEqual(self.emp_reg.tp_admin_level, 'delegated')
        self.assertEqual(self.emp_staff.tp_admin_level, 'business')

    def test_02_coequal_system_admin_delegation_technical_and_account_ops(self):
        self._delegation()._change(self.sys_a, self.company, 'grant', 'Cấp sys_a', admin_level='system_admin')

        # Granted System Admin can grant both levels, upgrade, downgrade peer System Admin, and revoke.
        self._delegation(self.sys_a)._change(self.reg_admin, self.company, 'grant', 'sys_a cấp Admin', admin_level='admin')
        self.assertTrue(self.reg_admin._tp_is_granted_admin())

        self._delegation(self.sys_a)._change(self.sys_b, self.company, 'grant', 'sys_a cấp Admin hệ thống', admin_level='system_admin')
        self.assertTrue(self.sys_b._tp_is_system_admin())

        self._delegation(self.sys_a)._change(self.reg_admin, self.company, 'grant', 'sys_a nâng Admin lên Admin hệ thống', admin_level='system_admin')
        self.assertTrue(self.reg_admin._tp_is_system_admin())

        self._delegation(self.sys_a)._change(self.sys_b, self.company, 'grant', 'sys_a hạ peer Admin hệ thống xuống Admin', admin_level='admin')
        self.assertTrue(self.sys_b._tp_is_granted_admin())
        self.assertFalse(self.sys_b._tp_is_system_admin())

        # Peer Granted System Admins can manage each other's HR accounts (rename login / lock / unlock),
        # while regular Admin is still blocked.
        self.emp_reg.with_user(self.sys_a).with_company(self.company).action_change_user_login('multisys.peer.renamed')
        self.assertEqual(self.reg_admin.login, 'multisys.peer.renamed')
        wiz = self.env['tp.hr.account.wizard'].with_user(self.sys_a).with_company(self.company).create({
            'employee_id': self.emp_reg.id,
            'expected_user_id': self.reg_admin.id,
            'reason': 'sys_a locks peer Granted System Admin',
        })
        wiz.action_lock()
        self.assertTrue(self.reg_admin.tp_hr_locked)
        wiz.reason = 'sys_a unlocks peer Granted System Admin'
        wiz.action_unlock()
        self.assertFalse(self.reg_admin.tp_hr_locked)

        # Regular Admin (sys_b now) CANNOT delegate, manage technical ir.config_parameter, or rename/lock sys_a.
        with self.assertRaises(AccessError):
            self._delegation(self.sys_b)._change(self.staff, self.company, 'grant', 'Cấp trái phép', admin_level='admin')
        with self.assertRaises(AccessError):
            self.env['ir.config_parameter'].with_user(self.sys_b).create({'key': 'tp.synthetic.guard', 'value': 'denied'})
        with self.assertRaises(AccessError):
            self.emp_a.with_user(self.sys_b).with_company(self.company).action_change_user_login('illegal.sys.rename')

        # Granted System Admin CAN manage technical ir.config_parameter and view history.
        param = self.env['ir.config_parameter'].with_user(self.sys_a).create({'key': 'tp.synthetic.guard', 'value': 'sys-ok'})
        self.assertEqual(param.with_user(self.sys_a).value, 'sys-ok')
        param.with_user(self.sys_a).write({'value': 'sys-updated'})
        self.assertEqual(param.with_user(self.sys_a).value, 'sys-updated')
        history = self.env['tp.admin.delegation.history'].with_user(self.sys_a).search([('user_id', '=', self.sys_b.id)])
        self.assertEqual(len(history), 2)

    def test_03_supreme_protection_and_anti_escalation(self):
        self._delegation()._change(self.sys_a, self.company, 'grant', 'Cấp sys_a', admin_level='system_admin')
        self._delegation()._change(self.reg_admin, self.company, 'grant', 'Cấp reg_admin', admin_level='admin')

        group_sup = self.env.ref('tp_admin_delegation.group_supreme_admin')
        group_orig = self.env.ref('tp_admin_delegation.group_original_admin')

        # Granted System Admin CANNOT touch Supreme System Admin via delegation, HR wizard, ORM writes, or .sudo().
        with self.assertRaises(AccessError):
            self._delegation(self.sys_a)._change(self.admin, self.company, 'grant', 'Hạ tối cao', admin_level='admin')
        with self.assertRaises(AccessError):
            self._delegation(self.sys_a)._change(self.admin, self.company, 'revoke', 'Thu hồi tối cao')
        with self.assertRaises(AccessError):
            self.supreme_emp.with_user(self.sys_a).with_company(self.company).action_change_user_login('hijack.supreme')
        with self.assertRaises(AccessError):
            self.env['tp.hr.account.wizard'].with_user(self.sys_a).with_company(self.company).create({
                'employee_id': self.supreme_emp.id,
                'expected_user_id': self.admin.id,
                'reason': 'Khóa tối cao',
            }).action_lock()
        for write_fn in (
            lambda: self.admin.with_user(self.sys_a).write({'name': 'Tampered Supreme'}),
            lambda: self.admin.with_user(self.sys_a).sudo().write({'name': 'Tampered Supreme Sudo'}),
            lambda: self.admin.partner_id.with_user(self.sys_a).write({'email': 'hijack@tp.local'}),
            lambda: self.supreme_emp.with_user(self.sys_a).write({'job_title': 'Tampered'}),
            lambda: self.supreme_emp.resource_id.with_user(self.sys_a).write({'name': 'Tampered'}),
            lambda: self.staff.with_user(self.sys_a).write({'group_ids': [Command.link(group_sup.id)]}),
            lambda: self.staff.with_user(self.sys_a).write({'group_ids': [Command.link(group_orig.id)]}),
        ):
            with self.assertRaises((AccessError, UserError)), self.cr.savepoint():
                write_fn()

        # Granted System Admin CANNOT self-demote or self-revoke; Regular Admin cannot self-escalate or assign groups.
        with self.assertRaises(AccessError):
            self._delegation(self.sys_a)._change(self.sys_a, self.company, 'grant', 'Tự hạ', admin_level='admin')
        with self.assertRaises(AccessError):
            self._delegation(self.sys_a)._change(self.sys_a, self.company, 'revoke', 'Tự thu')
        with self.assertRaises(AccessError):
            self._delegation(self.reg_admin)._change(self.reg_admin, self.company, 'grant', 'Tự nâng', admin_level='system_admin')
        with self.assertRaises((AccessError, UserError)):
            self.reg_admin.with_user(self.reg_admin).write({'group_ids': [Command.link(group_orig.id)]})
        with self.assertRaises(AccessError):
            self.env['tp.admin.delegation'].with_user(self.reg_admin).create({
                'company_id': self.company.id,
                'user_id': self.reg_admin.id,
                'admin_level': 'system_admin',
                'reason': 'Bypass ledger',
            })

        # Supreme Admin CAN downgrade and revoke Granted System Admin cleanly.
        self._delegation(self.admin)._change(self.sys_a, self.company, 'grant', 'Tối cao hạ sys_a xuống Admin', admin_level='admin')
        self.assertTrue(self.sys_a._tp_is_granted_admin())
        self.assertFalse(self.sys_a._tp_is_system_admin())
        self._delegation(self.admin)._change(self.sys_a, self.company, 'revoke', 'Tối cao thu hồi sys_a')
        self.assertEqual(self.sys_a._tp_admin_tier(), 'user')

    def test_04_all_six_transitions_history_immutability_and_role_preservation(self):
        # Preserve pre-existing non-admin groups, dept, job, and active unlocked account across all 6 transitions.
        hr_group = self.env.ref('hr.group_hr_user')
        self.sys_a.write({'group_ids': [Command.link(hr_group.id)]})
        dept_before = self.emp_a.department_id
        job_before = self.emp_a.job_title
        old_groups = set(self.sys_a.group_ids.ids)

        dlg = self._delegation()

        def latest_row():
            return dlg.sudo().search([('user_id', '=', self.sys_a.id), ('company_id', '=', self.company.id)], order='id desc', limit=1)

        # 1. user -> admin
        dlg._change(self.sys_a, self.company, 'grant', 'Transition 1: user -> admin', admin_level='admin')
        self.assertEqual((latest_row().state, latest_row().admin_level, self.sys_a._tp_admin_tier()), ('active', 'admin', 'admin'))
        # 2. admin -> system_admin
        dlg._change(self.sys_a, self.company, 'grant', 'Transition 2: admin -> system_admin', admin_level='system_admin')
        self.assertEqual((latest_row().state, latest_row().admin_level, self.sys_a._tp_admin_tier()), ('active', 'system_admin', 'system_admin'))
        # 3. system_admin -> admin
        dlg._change(self.sys_a, self.company, 'grant', 'Transition 3: system_admin -> admin', admin_level='admin')
        self.assertEqual((latest_row().state, latest_row().admin_level, self.sys_a._tp_admin_tier()), ('active', 'admin', 'admin'))
        # 4. admin -> user (revoke)
        dlg._change(self.sys_a, self.company, 'revoke', 'Transition 4: admin -> user')
        self.assertEqual((latest_row().state, self.sys_a._tp_admin_tier()), ('revoked', 'user'))
        # 5. user -> system_admin
        dlg._change(self.sys_a, self.company, 'grant', 'Transition 5: user -> system_admin', admin_level='system_admin')
        self.assertEqual((latest_row().state, latest_row().admin_level, self.sys_a._tp_admin_tier()), ('active', 'system_admin', 'system_admin'))
        # 6. system_admin -> user (revoke)
        dlg._change(self.sys_a, self.company, 'revoke', 'Transition 6: system_admin -> user')
        self.assertEqual((latest_row().state, self.sys_a._tp_admin_tier()), ('revoked', 'user'))

        # Account stays active/unlocked, pre-existing HR group, dept & job intact.
        self.assertTrue(self.sys_a.active)
        self.assertFalse(self.sys_a.tp_hr_locked)
        self.assertIn(hr_group, self.sys_a.group_ids)
        self.assertTrue(old_groups.issubset(set(self.sys_a.group_ids.ids)))
        self.assertEqual(self.emp_a.department_id, dept_before)
        self.assertEqual(self.emp_a.job_title, job_before)

        # Verify immutable audit history captures every transition in exact sequence.
        Hist = self.env['tp.admin.delegation.history'].sudo()
        rows = Hist.search([('user_id', '=', self.sys_a.id)], order='id asc')
        self.assertEqual(
            [(r.action_type, r.level_before, r.level_after) for r in rows],
            [
                ('grant', 'none', 'admin'),
                ('upgrade', 'admin', 'system_admin'),
                ('downgrade', 'system_admin', 'admin'),
                ('revoke', 'admin', 'none'),
                ('grant', 'none', 'system_admin'),
                ('revoke', 'system_admin', 'none'),
            ],
        )
        with self.assertRaises((AccessError, UserError)), self.cr.savepoint():
            rows[0].with_user(self.admin).write({'reason': 'Tampered'})
        with self.assertRaises((AccessError, UserError)), self.cr.savepoint():
            rows[0].with_user(self.admin).unlink()

    def test_05_wizard_defaults_preview_validation_and_last_admin_guards(self):
        Wizard = self.env['tp.admin.delegation.wizard'].with_user(self.admin).with_company(self.company)
        # Normal user: neither choice pre-selected, blank submit raises UserError.
        w = Wizard.create({'employee_id': self.emp_a.id})
        self.assertFalse(w.grant_choice)
        self.assertFalse(w.manage_choice)
        self.assertEqual(w.current_level, 'none')
        w.write({'reason': 'Quên chọn mức quyền'})
        with self.assertRaises((UserError, ValidationError)):
            w.action_apply.__wrapped__(w)
        w.write({'grant_choice': 'system_admin'})
        w._compute_preview()
        self.assertIn('Admin hệ thống', w.scope_preview)
        self.assertIn('Người dùng thông thường', w.scope_preview)
        w.write({'reason': ''})
        with self.assertRaises((UserError, ValidationError)):
            w.action_apply.__wrapped__(w)
        w.write({'reason': 'Cấp qua wizard kiểm chứng'})
        w.action_apply.__wrapped__(w)
        self.assertTrue(self.sys_a._tp_is_system_admin())

        # Reopen wizard on Granted System Admin: choices start unselected, preview shows all details cleanly.
        w2 = Wizard.create({'employee_id': self.emp_a.id})
        self.assertEqual(w2.current_level, 'system_admin')
        self.assertFalse(w2.manage_choice)
        w2.write({'manage_choice': 'revoke', 'reason': 'Thu hồi qua wizard'})
        w2._compute_preview()
        self.assertIn('Người dùng thông thường', w2.scope_preview)
        w2.action_apply.__wrapped__(w2)
        self.assertEqual(self.sys_a._tp_admin_tier(), 'user')

        # Last active unlocked Supreme / System Admin guard: cannot archive/remove group_supreme_admin of base.user_admin.
        group_sup = self.env.ref('tp_admin_delegation.group_supreme_admin')
        with self.assertRaises((AccessError, UserError, ValidationError)), self.cr.savepoint():
            self.admin.with_user(self.admin).write({'group_ids': [Command.unlink(group_sup.id)]})
        with self.assertRaises((AccessError, UserError, ValidationError)), self.cr.savepoint():
            self.admin.with_user(self.admin).write({'active': False})

        # Migration idempotence + zero auto-promotion of real/existing users.
        self._delegation()._change(self.reg_admin, self.company, 'grant', 'Existing Admin stay Admin', admin_level='admin')
        self.env['tp.admin.delegation']._migrate_admin_system_001()
        self.assertTrue(self.reg_admin._tp_is_granted_admin())
        self.assertFalse(self.reg_admin._tp_is_system_admin())
        self.assertEqual(self.staff._tp_admin_tier(), 'user')

    def test_06_attendance_announcements_request_ai_coequal_system_admin(self):
        self._delegation()._change(self.sys_a, self.company, 'grant', 'Coequal cross-module check', admin_level='system_admin')
        self._delegation()._change(self.reg_admin, self.company, 'grant', 'Regular admin cross-module check', admin_level='admin')

        # A. Attendance (`tp_hr_attendance`): Granted System Admin edits BOTH self and another employee;
        # Regular Admin & HR are blocked from both.
        if 'tp.hr.attendance.correction' in self.env:
            Corr = self.env['tp.hr.attendance.correction']
            Overview = self.env['tp.hr.attendance.day']
            past_day = (fields.Date.today() - timedelta(days=2)).isoformat()

            self.assertTrue(Corr.with_user(self.sys_a).with_company(self.company)._tp_is_edit_admin(self.company))
            self.assertFalse(Corr.with_user(self.reg_admin).with_company(self.company)._tp_is_edit_admin(self.company))
            self.assertFalse(Corr.with_user(self.hr_user).with_company(self.company)._tp_is_edit_admin(self.company))

            # Self-edit by Granted System Admin works directly!
            self_res = Corr.with_user(self.sys_a).with_company(self.company).tp_admin_edit_day(
                self.emp_a.id, past_day, 8.5, 17.5, 'System Admin self-edit attendance', operation_token='0123456789abcde0',
            )
            self.assertTrue(self_res['id'])
            # Peer-edit by Granted System Admin works directly!
            other_res = Corr.with_user(self.sys_a).with_company(self.company).tp_admin_edit_day(
                self.emp_staff.id, past_day, 8.0, 17.0, 'System Admin edits peer attendance', operation_token='fedcba9876543210',
            )
            self.assertTrue(other_res['id'])

            mine_sys = Overview.with_user(self.sys_a).with_company(self.company).tp_mine({})
            self.assertTrue(mine_sys['can_admin_edit'])
            sheet_sys = Overview.with_user(self.sys_a).with_company(self.company).tp_sheet({'date': past_day})
            self.assertTrue(sheet_sys['can_admin_edit'])
            own_row = next((r for r in sheet_sys['rows'] if r['id'] == self.emp_a.id), None)
            if own_row:
                self.assertTrue(own_row['can_edit'])

            # Regular Admin cannot use direct edit or see can_admin_edit=True.
            mine_reg = Overview.with_user(self.reg_admin).with_company(self.company).tp_mine({})
            self.assertFalse(mine_reg['can_admin_edit'])
            for denied_actor, target_emp in ((self.reg_admin, self.emp_reg), (self.reg_admin, self.emp_staff), (self.hr_user, self.emp_hr)):
                with self.assertRaises(AccessError):
                    Corr.with_user(denied_actor).with_company(self.company).tp_admin_edit_day(
                        target_emp.id, past_day, 8.0, 17.0, 'Forbidden edit',
                    )

        # B. Announcements (`tp_digital_office`)
        if 'tp.announcement' in self.env:
            Ann = self.env['tp.announcement']
            Grant = self.env['tp.announcement.grant']
            self.assertTrue(Ann.with_user(self.sys_a).tp_announcement_nav_data()['nav']['is_announcement_admin'])
            self.assertFalse(Ann.with_user(self.reg_admin).tp_announcement_nav_data()['nav']['is_announcement_admin'])
            Grant.with_user(self.sys_a).with_company(self.company).tp_announcement_grant_list_data({})
            saved_grant = Grant.with_user(self.sys_a).with_company(self.company).tp_save_announcement_grant({
                'user_id': self.staff.id, 'allow_users': True, 'limit_by_department': False,
                'grant_reason': 'System Admin grants announcement right',
            })
            self.assertTrue(saved_grant['ok'])
            self.assertTrue(saved_grant['grant']['id'])
            with self.assertRaises(AccessError):
                Grant.with_user(self.reg_admin).with_company(self.company).tp_announcement_grant_list_data({})

        # C. Requests (`tp_request`)
        if 'tp.request' in self.env:
            from odoo.addons.tp_request.models import request_common  # noqa: PLC0415

            orig_users = request_common.original_admin_users(self.env, self.company)
            del_users = request_common.delegated_admin_users(self.env, self.company)
            self.assertIn(self.admin, orig_users)
            self.assertIn(self.sys_a, orig_users)
            self.assertNotIn(self.reg_admin, orig_users)
            self.assertIn(self.reg_admin, del_users)
            self.assertNotIn(self.sys_a, del_users)
            self.assertTrue(request_common.is_original_admin_user(self.sys_a, self.company))
            self.assertFalse(request_common.is_original_admin_user(self.reg_admin, self.company))

        # D. AI (`tp_enterprise_ops`)
        if 'tp.ai.assistant' in self.env:
            cfg = self.env['tp.ai.assistant'].with_user(self.sys_a).with_company(self.company).tp_get_ai_admin_config()
            self.assertIsInstance(cfg, dict)
            self.env['tp.ai.audit.log'].with_user(self.sys_a).search([], limit=1)
            self.env['tp.ai.usage.counter'].with_user(self.sys_a).search([], limit=1)
            with self.assertRaises(AccessError):
                self.env['tp.ai.assistant'].with_user(self.reg_admin).with_company(self.company).tp_get_ai_admin_config()

    def test_08_hr_job_and_catalog_three_tier_rbac_and_bypass_protection(self):
        """Three-tier Admin RBAC on hr.job + bypass closure on hr.job/hr.department/wizards + live grant/revoke."""
        self._delegation()._change(self.sys_a, self.company, 'grant', 'Cấp Admin hệ thống kiểm hr.job', admin_level='system_admin')
        self._delegation()._change(self.reg_admin, self.company, 'grant', 'Cấp Admin phân quyền kiểm hr.job', admin_level='admin')

        Job = self.env['hr.job']
        # 1. All 3 admin tiers can create and rename hr.job; regular staff is blocked.
        job_sup = Job.with_user(self.admin).with_company(self.company).create({
            'name': 'Chức vụ test tối cao',
            'company_id': self.company.id,
        })
        job_sys = Job.with_user(self.sys_a).with_company(self.company).create({
            'name': 'Chức vụ test hệ thống',
            'company_id': self.company.id,
        })
        job_adm = Job.with_user(self.reg_admin).with_company(self.company).create({
            'name': 'Chức vụ test phân quyền',
            'company_id': self.company.id,
        })
        with self.assertRaises(AccessError):
            Job.with_user(self.staff).with_company(self.company).create({
                'name': 'Chức vụ nhân viên tự tạo',
                'company_id': self.company.id,
            })
        with self.assertRaises(AccessError):
            job_adm.with_user(self.staff).with_company(self.company).write({'name': 'Nhân viên tự sửa'})

        # 2. Assign shared job to Supreme Admin, System Admin, and regular staff; verify rename preserves ID & links
        #    and propagates consistently to hr.employee, hr.employee.public, org_chart, and attendance overview.
        self.supreme_emp.sudo().write({'job_id': job_sup.id})
        self.emp_a.sudo().write({'job_id': job_sup.id})
        self.emp_staff.with_user(self.reg_admin).with_company(self.company).write({'job_id': job_sup.id})
        orig_job_id = job_sup.id

        # Admin phân quyền renames shared job (held by Supreme + System + Staff) -> allowed, preserves ID & links!
        job_sup.with_user(self.reg_admin).with_company(self.company).write({'name': 'Kỹ sư trưởng (đã đổi tên)'})
        self.assertEqual(job_sup.id, orig_job_id)
        self.assertEqual(self.emp_staff.job_id.id, orig_job_id)
        self.assertEqual(self.emp_staff.job_id.name, 'Kỹ sư trưởng (đã đổi tên)')
        pub_staff = self.env['hr.employee.public'].sudo().browse(self.emp_staff.id)
        self.assertEqual(pub_staff.job_id.name, 'Kỹ sư trưởng (đã đổi tên)')

        # System Admin also renames the shared job cleanly.
        job_sup.with_user(self.sys_a).with_company(self.company).write({'name': 'Chuyên gia kỹ thuật cao cấp'})
        self.assertEqual(self.emp_staff.job_id.name, 'Chuyên gia kỹ thuật cao cấp')
        self.assertTrue(self.admin._tp_is_supreme_admin(), 'Renaming hr.job must never alter admin privileges')
        self.assertTrue(self.sys_a._tp_is_system_admin())
        self.assertTrue(self.reg_admin._tp_is_granted_admin())

        if 'tp.hr.org.chart' in self.env:
            chart = self.env['tp.hr.org.chart'].with_user(self.reg_admin).with_company(self.company).get_org_chart_data()
            self.assertIn('Chuyên gia kỹ thuật cao cấp', json.dumps(chart, ensure_ascii=False))

        # 3. Assign job via action_change_position on regular staff succeeds for Admin phân quyền;
        #    archiving unused job succeeds; unlinking unused job succeeds.
        action_pos = self.emp_staff.with_user(self.reg_admin).with_company(self.company).action_change_position()
        self.assertEqual(action_pos['res_model'], 'tp.hr.role.wizard')
        wiz_pos = self.env['tp.hr.role.wizard'].with_user(self.reg_admin).with_company(self.company).create({
            'employee_id': self.emp_staff.id,
            'change_kind': 'job',
            'job_id': job_adm.id,
            'reason': 'Đổi chức vụ nhân viên thường',
        })
        wiz_pos.action_preview()
        wiz_pos.action_apply()
        self.assertEqual(self.emp_staff.job_id, job_adm)

        job_sys.with_user(self.reg_admin).with_company(self.company).write({'active': False})
        self.assertFalse(job_sys.active)
        job_sys.with_user(self.sys_a).with_company(self.company).unlink()
        self.assertFalse(job_sys.exists())

        # 4. Bypass closure on hr.job / hr.department / wizards / delete preview against protected admins.
        with self.assertRaises(AccessError):
            job_sup.with_user(self.reg_admin).with_company(self.company).write({
                'employee_ids': [Command.unlink(self.emp_a.id)],
            })
        if 'interviewer_ids' in Job._fields:
            with self.assertRaises(AccessError):
                job_sup.with_user(self.reg_admin).with_company(self.company).write({
                    'interviewer_ids': [Command.link(self.admin.id)],
                })
            with self.assertRaises(AccessError):
                job_sup.with_user(self.sys_a).with_company(self.company).write({
                    'interviewer_ids': [Command.link(self.admin.id)],
                })
        # Cannot delete hr.job held by Supreme/System Admin (would wipe job_id via ON DELETE SET NULL).
        with self.assertRaises(AccessError):
            job_sup.with_user(self.reg_admin).with_company(self.company).unlink()
        with self.assertRaises(AccessError):
            job_sup.with_user(self.sys_a).with_company(self.company).unlink()

        # Cannot delete hr.department containing protected admins or tamper member_ids.
        dept_with_admins = self.supreme_emp.department_id
        with self.assertRaises(AccessError):
            dept_with_admins.with_user(self.reg_admin).with_company(self.company).unlink()
        with self.assertRaises(AccessError):
            dept_with_admins.with_user(self.sys_a).with_company(self.company).unlink()
        with self.assertRaises(AccessError):
            dept_with_admins.with_user(self.reg_admin).with_company(self.company).write({
                'member_ids': [Command.unlink(self.emp_a.id)],
            })

        # Cannot open action_change_position or tp_permanent_delete_preview on protected admins.
        with self.assertRaises(AccessError):
            self.emp_a.with_user(self.reg_admin).with_company(self.company).action_change_position()
        with self.assertRaises(AccessError):
            self.supreme_emp.with_user(self.sys_a).with_company(self.company).action_change_position()
        with self.assertRaises(AccessError):
            self.emp_a.with_user(self.reg_admin).with_company(self.company).tp_permanent_delete_preview()
        with self.assertRaises(AccessError):
            self.supreme_emp.with_user(self.sys_a).with_company(self.company).tp_permanent_delete_preview()

        # 5. Multi-company isolation on hr.job.
        other_company = self.env['res.company'].sudo().create({'name': 'Synthetic Other Co Job RBAC'})
        other_job = Job.sudo().create({'name': 'Chức vụ công ty khác', 'company_id': other_company.id})
        with self.assertRaises(AccessError):
            other_job.with_user(self.reg_admin).with_company(self.company).write({'name': 'Sửa vượt công ty'})
        with self.assertRaises(AccessError):
            other_job.with_user(self.sys_a).with_company(self.company).write({'name': 'Sửa vượt công ty sys'})

        # 6. Live grant/revoke effect without manual cache clear + HR fields untouched + idempotent migration.
        staff_dept_before = self.emp_staff.department_id
        staff_job_before = self.emp_staff.job_id
        self._delegation()._change(self.staff, self.company, 'grant', 'Cấp Admin cho staff', admin_level='admin')
        self.assertEqual(self.emp_staff.department_id, staff_dept_before)
        self.assertEqual(self.emp_staff.job_id, staff_job_before)
        self.assertTrue(Job.with_user(self.staff).with_company(self.company).has_access('write'))
        job_adm.with_user(self.staff).with_company(self.company).write({'name': 'Staff mới cấp Admin sửa được'})

        self._delegation()._change(self.staff, self.company, 'revoke', 'Thu hồi quyền Admin staff')
        self.assertFalse(Job.with_user(self.staff).with_company(self.company).has_access('write'))
        with self.assertRaises(AccessError):
            job_adm.with_user(self.staff).with_company(self.company).write({'name': 'Sau thu hồi phải bị chặn'})
        self.assertEqual(self.emp_staff.department_id, staff_dept_before)
        self.assertEqual(self.emp_staff.job_id, staff_job_before)

        # Migration re-run stays idempotent and never revives revoked grant.
        self.env['tp.admin.delegation']._migrate_admin_system_001()
        self.assertFalse(self.staff._tp_is_granted_admin())
        self.assertFalse(Job.with_user(self.staff).with_company(self.company).has_access('write'))


@tagged('post_install', '-at_install')
class TestMultiSystemAdminHttp(HttpCase):
    """Browser Chromium Playwright UI test and real HTTP session invalidation on downgrade/revoke."""

    def test_01_session_invalidation_on_downgrade_and_revoke(self):
        company = self.env.company
        admin = self.env.ref('base.user_admin')
        self.env['tp.admin.delegation']._migrate_admin_system_001()
        pw = 'Synthetic-MultiSys-Http-2026!'
        user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic Http System Admin',
            'login': 'multisys.http.session',
            'password': pw,
            'company_id': company.id,
            'company_ids': [Command.set(company.ids)],
            'group_ids': [Command.set([self.env.ref('base.group_user').id])],
        })
        code = pick_free_employee_codes(self.env, 1)[0]
        self.env['hr.employee'].create({
            'name': user.name,
            'company_id': company.id,
            'user_id': user.id,
            'tp_employee_code': code,
            'date_version': fields.Date.today(),
        })
        self.env['tp.admin.delegation'].with_user(admin)._change(
            user, company, 'grant', 'Promote for HTTP session test', admin_level='system_admin',
        )

        # Real login and confirm System Admin session works.
        resp = self.url_open('/web/session/authenticate', data=json.dumps({
            'jsonrpc': '2.0', 'id': 1, 'params': {'db': get_db_name(), 'login': user.login, 'password': pw},
        }), headers={'Content-Type': 'application/json'}).json()
        self.assertEqual(resp['result']['uid'], user.id)
        old_sid = self.opener.cookies.get('session_id')
        old_token = user._compute_session_token(old_sid)

        caps_resp = self.url_open('/web/dataset/call_kw/res.users/get_tp_admin_capabilities', data=json.dumps({
            'jsonrpc': '2.0', 'id': 2, 'params': {
                'model': 'res.users', 'method': 'get_tp_admin_capabilities', 'args': [], 'kwargs': {},
            },
        }), headers={'Content-Type': 'application/json'}).json()
        self.assertTrue(caps_resp['result']['is_system_admin'])

        # Supreme Admin downgrades System Admin -> Regular Admin: session token MUST invalidate immediately!
        self.env['tp.admin.delegation'].with_user(admin)._change(
            user, company, 'grant', 'Downgrade mid-session', admin_level='admin',
        )
        user.invalidate_recordset(['tp_admin_scope_revision', 'group_ids'])
        self.assertNotEqual(user._compute_session_token(old_sid), old_token)

        # Re-authenticate cleanly and confirm capabilities now reflect regular Admin only.
        for cookie in list(self.opener.cookies):
            if cookie.name == 'session_id':
                self.opener.cookies.clear(cookie.domain, cookie.path, cookie.name)
        resp2 = self.url_open('/web/session/authenticate', data=json.dumps({
            'jsonrpc': '2.0', 'id': 3, 'params': {'db': get_db_name(), 'login': user.login, 'password': pw},
        }), headers={'Content-Type': 'application/json'}).json()
        self.assertEqual(resp2['result']['uid'], user.id)
        caps_after = self.url_open('/web/dataset/call_kw/res.users/get_tp_admin_capabilities', data=json.dumps({
            'jsonrpc': '2.0', 'id': 4, 'params': {
                'model': 'res.users', 'method': 'get_tp_admin_capabilities', 'args': [], 'kwargs': {},
            },
        }), headers={'Content-Type': 'application/json'}).json()
        self.assertEqual(caps_after['result']['admin_tier'], 'admin')
        self.assertFalse(caps_after['result']['is_system_admin'])

    def test_02_playwright_browser_promotion_delegation_and_self_attendance(self):
        company = self.env.company
        self.env['tp.admin.delegation']._migrate_admin_system_001()
        sup_pw = 'Synthetic-Supreme-UI-2026!'
        cand_pw = 'Synthetic-Cand-UI-2026!'
        peer_pw = 'Synthetic-Peer-UI-2026!'

        dept = self.env['hr.department'].create({'name': 'Synthetic MultiSys Dept', 'company_id': company.id})
        group_sup = self.env.ref('tp_admin_delegation.group_supreme_admin')
        group_orig = self.env.ref('tp_admin_delegation.group_original_admin')
        group_hr = self.env.ref('hr.group_hr_manager')
        group_user = self.env.ref('base.group_user')

        sup_user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic UI Supreme',
            'login': 'multisys.ui.supreme',
            'password': sup_pw,
            'company_id': company.id,
            'company_ids': [Command.set(company.ids)],
            'group_ids': [Command.set([group_sup.id, group_orig.id, group_hr.id])],
        })
        cand_user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic UI Candidate',
            'login': 'multisys.ui.candidate',
            'password': cand_pw,
            'company_id': company.id,
            'company_ids': [Command.set(company.ids)],
            'group_ids': [Command.set([group_user.id])],
        })
        peer_user = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic UI Peer',
            'login': 'multisys.ui.peer',
            'password': peer_pw,
            'company_id': company.id,
            'company_ids': [Command.set(company.ids)],
            'group_ids': [Command.set([group_user.id])],
        })
        codes = pick_free_employee_codes(self.env, 3)
        sup_emp, cand_emp, peer_emp = self.env['hr.employee'].create([
            {'name': sup_user.name, 'company_id': company.id, 'department_id': dept.id, 'job_title': 'Giám đốc', 'user_id': sup_user.id, 'tp_employee_code': codes[0], 'date_version': fields.Date.today()},
            {'name': cand_user.name, 'company_id': company.id, 'department_id': dept.id, 'job_title': 'Trưởng nhóm', 'user_id': cand_user.id, 'tp_employee_code': codes[1], 'date_version': fields.Date.today()},
            {'name': peer_user.name, 'company_id': company.id, 'department_id': dept.id, 'job_title': 'Nhân viên', 'user_id': peer_user.id, 'tp_employee_code': codes[2], 'date_version': fields.Date.today()},
        ])

        # Authenticate Supreme session BEFORE entering Playwright, expiring identity-check so re-auth prompt is verified live.
        self.authenticate(sup_user.login, sup_pw, session_extra={'context': {'lang': 'vi_VN'}})
        from odoo.http.session import session_store  # noqa: PLC0415

        store = session_store()
        sess = store.get(self.session.sid, keep_sid=True)
        if sess is not None:
            sess['identity-check-last'] = 0
            store.save(sess)

        root = Path(__file__).resolve().parents[3]
        while not (root / 'scripts/tests/test_admin_system_multi.cjs').is_file():
            if root == root.parent:
                self.fail('Cannot locate test_admin_system_multi.cjs')
            root = root.parent
        output = root / '.local/admin-system-multi-001/browser'
        output.mkdir(parents=True, exist_ok=True)
        fixture_path = output / 'fixture-private.json'
        with self.allow_requests():
            sup_cookies = [
                {'name': 'session_id', 'value': self.session.sid, 'url': self.base_url(), 'httpOnly': True},
                {'name': 'test_request_key', 'value': self.http_request_key, 'url': self.base_url()},
            ]
            fixture_path.write_text(json.dumps({
                'base': self.base_url(),
                'supremeEmpId': sup_emp.id,
                'supremePassword': sup_pw,
                'candidateEmpId': cand_emp.id,
                'candidateEmpName': cand_emp.name,
                'newSysLogin': cand_user.login,
                'newSysPassword': cand_pw,
                'peerEmpId': peer_emp.id,
                'testRequestKey': self.http_request_key,
                'output': str(output),
                'supremeCookies': sup_cookies,
            }), encoding='utf-8')
            try:
                result = subprocess.run(
                    ['node', str(root / 'scripts/tests/test_admin_system_multi.cjs')],
                    env={**os.environ, 'TP_ADMIN_MULTI_FIXTURE': str(fixture_path)},
                    capture_output=True, text=True, timeout=240, check=False,
                )
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            finally:
                fixture_path.unlink(missing_ok=True)

        cand_user.invalidate_recordset()
        peer_user.invalidate_recordset()
        self.assertTrue(cand_user._tp_is_system_admin())
        self.assertTrue(peer_user._tp_is_granted_admin())
