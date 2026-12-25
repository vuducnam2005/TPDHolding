# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
from datetime import date, timedelta

from odoo import Command
from odoo.tests import HttpCase, TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_request_realtime_concurrency')
class TestRequestRealtimeAndConcurrency(TransactionCase):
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

        cls.company = cls.env['res.company'].create({'name': 'Công ty Realtime (Test)'})
        cls.admin = cls.env.ref('base.user_admin')
        cls.admin.sudo().write({'company_ids': [Command.link(cls.company.id)]})
        cls.env['tp.admin.delegation']._migrate_admin_full_001()

        cls.u_sysadmin = new_test_user(
            cls.env, login='rt.sysadmin', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_biz_admin = new_test_user(
            cls.env, login='rt.bizadmin', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_thuan = new_test_user(
            cls.env, login='rt.thuan', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_other_mgr = new_test_user(
            cls.env, login='rt.othermgr', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_hung = new_test_user(
            cls.env, login='rt.hung', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )
        cls.u_delegate = new_test_user(
            cls.env, login='rt.delegate', groups='base.group_user',
            company_id=cls.company.id, company_ids=[Command.set([cls.company.id])],
        )

        Ledger = cls.env['tp.admin.delegation'].with_user(cls.admin)
        Ledger._change(cls.u_sysadmin, cls.company, 'grant', 'Test System Admin', admin_level='system_admin')
        Ledger._change(cls.u_biz_admin, cls.company, 'grant', 'Test Business Admin', admin_level='admin')

        Dept = cls.env['hr.department'].with_company(cls.company).sudo()
        cls.dept_a = Dept.create({'name': 'TADIC (Test)', 'company_id': cls.company.id})
        cls.dept_b = Dept.create({'name': 'Phòng Khác (Test)', 'company_id': cls.company.id})

        Emp = cls.env['hr.employee'].with_company(cls.company).sudo()
        cls.e_thuan = Emp.create({
            'name': 'Thuận (Test)', 'tp_employee_code': 'TP631', 'user_id': cls.u_thuan.id,
            'company_id': cls.company.id, 'department_id': cls.dept_a.id,
        })
        cls.dept_a.write({'manager_id': cls.e_thuan.id})
        cls.e_hung = Emp.create({
            'name': 'Hưng (Test)', 'tp_employee_code': 'TP632', 'user_id': cls.u_hung.id,
            'company_id': cls.company.id, 'department_id': cls.dept_a.id,
            'parent_id': cls.e_thuan.id,
        })
        cls.e_other_mgr = Emp.create({
            'name': 'Quản lý B (Test)', 'tp_employee_code': 'TP633', 'user_id': cls.u_other_mgr.id,
            'company_id': cls.company.id, 'department_id': cls.dept_b.id,
        })
        cls.dept_b.write({'manager_id': cls.e_other_mgr.id})
        Emp.create({
            'name': 'SysAdmin (Test)', 'tp_employee_code': 'TP634', 'user_id': cls.u_sysadmin.id,
            'company_id': cls.company.id, 'department_id': cls.dept_a.id,
        })
        Emp.create({
            'name': 'BizAdmin (Test)', 'tp_employee_code': 'TP635', 'user_id': cls.u_biz_admin.id,
            'company_id': cls.company.id, 'department_id': cls.dept_b.id,
        })
        Emp.create({
            'name': 'Delegate (Test)', 'tp_employee_code': 'TP636', 'user_id': cls.u_delegate.id,
            'company_id': cls.company.id, 'department_id': cls.dept_a.id,
        })

    def _att_req(self, user):
        return self.env['tp.request'].with_user(user).with_company(self.company)

    def _save_and_browse(self, user, payload, submit=False):
        res = self._att_req(user).tp_save_request(payload, submit=submit)
        self.assertTrue(res.get('ok'), f'tp_save_request failed: {res}')
        return self._att_req(user).browse(res['id'])

    def test_01_canonical_badge_parity_draft_zero_and_business_admin_excluded(self):
        t_leave = self.env['tp.request.type'].sudo().search([('handler_kind', '=', 'leave_request'), ('active', '=', True)], limit=1)
        self.assertTrue(t_leave)
        target_day = (date.today() + timedelta(days=5)).isoformat()

        # Draft save must NOT bump badge count
        rec = self._save_and_browse(self.u_hung, {
            'type_id': t_leave.id,
            'title': 'Xin nghỉ phép draft (Test)',
            'leave_kind': 'annual',
            'leave_unit': 'full_day',
            'leave_date_from': target_day,
            'leave_date_to': target_day,
            'description': 'Nghỉ việc cá nhân',
        }, submit=False)
        self.assertEqual(self._att_req(self.u_thuan).tp_attendance_request_counts()['badge_count'], 0)
        self.assertEqual(self._att_req(self.u_thuan).tp_sidebar_counts()['to_approve'], 0)

        # Submit -> Thuận & System Admin receive +1, Other Manager & Business Admin stay 0!
        self.env.cr.precommit.data.clear()
        rec.with_user(self.u_hung).action_submit()

        for u, expected in [
            (self.u_thuan, 1),
            (self.u_sysadmin, 1),
            (self.u_other_mgr, 0),
            (self.u_biz_admin, 0),
            (self.u_hung, 0),
        ]:
            att_cnts = self._att_req(u).tp_attendance_request_counts()
            sb_cnts = self._att_req(u).tp_sidebar_counts()
            list_rows = self._att_req(u).tp_list_data('to_approve', {})['rows']
            att_rows = self._att_req(u).tp_attendance_requests_data('to_approve', {})['rows'] if att_cnts['can_see_to_approve'] else []
            self.assertEqual(att_cnts['badge_count'], expected)
            self.assertEqual(att_cnts['to_approve'], expected)
            self.assertEqual(sb_cnts['to_approve'], expected)
            self.assertEqual(len(list_rows), expected)
            self.assertEqual(len(att_rows), expected)

        # Bus messages emitted on submit
        bus_vals = list(self.env.cr.precommit.data.get('bus.bus.values') or [])
        self.assertTrue(any('tp_request/updated' in str(v) for v in bus_vals))

        # Rollback savepoint -> rolled back DB operations
        with self.env.cr.savepoint() as sp:
            rec_bad = self._save_and_browse(self.u_hung, {
                'type_id': t_leave.id,
                'leave_kind': 'annual',
                'leave_unit': 'full_day',
                'leave_date_from': (date.today() + timedelta(days=8)).isoformat(),
                'leave_date_to': (date.today() + timedelta(days=8)).isoformat(),
                'description': 'Phiếu rollback',
            }, submit=True)
            self.assertTrue(rec_bad.id)
            sp.rollback()
        self.assertFalse(self.env['tp.request'].sudo().browse(rec_bad.id).exists())

        # Approve -> badge drops to 0 for BOTH Thuận & System Admin!
        rec.with_user(self.u_thuan).action_approve_step(note='Đồng ý', expected_version=rec.version)
        self.assertEqual(self._att_req(self.u_thuan).tp_attendance_request_counts()['badge_count'], 0)
        self.assertEqual(self._att_req(self.u_sysadmin).tp_attendance_request_counts()['badge_count'], 0)

    def test_02_returned_own_request_does_not_inflate_approval_badge(self):
        t_leave = self.env['tp.request.type'].sudo().search([('handler_kind', '=', 'leave_request'), ('active', '=', True)], limit=1)
        # Thuận himself is a direct manager, also has an own returned request -> badge_count stays 0!
        self.e_thuan.sudo().write({'parent_id': self.e_other_mgr.id})
        rec_own = self._save_and_browse(self.u_thuan, {
            'type_id': t_leave.id,
            'leave_kind': 'annual',
            'leave_unit': 'full_day',
            'leave_date_from': (date.today() + timedelta(days=10)).isoformat(),
            'leave_date_to': (date.today() + timedelta(days=10)).isoformat(),
            'description': 'Đơn của Thuận',
        }, submit=True)
        rec_own.with_user(self.u_other_mgr).action_return('Cần bổ sung ngày', expected_version=rec_own.version)
        cnts = self._att_req(self.u_thuan).tp_attendance_request_counts()
        self.assertEqual(cnts['mine_returned'], 1)
        self.assertEqual(cnts['to_approve'], 0)
        self.assertEqual(cnts['badge_count'], 0)


@tagged('post_install', '-at_install', 'tp_request_realtime_concurrency')
class TestRequestConcurrentApprove(HttpCase):
    def test_03_concurrent_approve_two_sessions_single_result_no_double_effect(self):
        """Real 2-session HTTP JSON-RPC concurrency test via Odoo WSGI + TestCursor."""
        import json

        employee_model = self.env['hr.employee']
        sequence = employee_model._tp_code_sequence()
        self.env.cr.execute('SELECT last_value, is_called FROM ir_sequence_%03d' % sequence.id)
        seq_id, seq_last, seq_called = sequence.id, *self.env.cr.fetchone()

        def _restore():
            with self.registry.cursor() as cr:
                cr.execute('SELECT setval(%s, %s, %s)', [f'ir_sequence_{seq_id:03d}', seq_last, seq_called])

        self.addCleanup(_restore)
        employee_model._tp_reset_code_sequence(employee_model._tp_code_floor())

        comp = self.env['res.company'].sudo().create({'name': 'Công ty Đồng Thời (Test)'})
        pw = 'CcPass2026!@'
        Users = self.env['res.users'].with_context(no_reset_password=True).sudo()
        grp = self.env.ref('base.group_user')
        u_mgr = Users.create({
            'name': 'Concurrent Mgr', 'login': 'cc.mgr.2026', 'password': pw,
            'group_ids': [Command.set([grp.id])],
            'company_id': comp.id, 'company_ids': [Command.set([comp.id])],
        })
        u_sys = Users.create({
            'name': 'Concurrent Sys', 'login': 'cc.sys.2026', 'password': pw,
            'group_ids': [Command.set([grp.id])],
            'company_id': comp.id, 'company_ids': [Command.set([comp.id])],
        })
        u_emp = Users.create({
            'name': 'Concurrent Emp', 'login': 'cc.emp.2026', 'password': pw,
            'group_ids': [Command.set([grp.id])],
            'company_id': comp.id, 'company_ids': [Command.set([comp.id])],
        })
        admin_u = self.env.ref('base.user_admin')
        admin_u.sudo().write({'company_ids': [Command.link(comp.id)]})
        self.env['tp.admin.delegation'].with_user(admin_u)._change(
            u_sys, comp, 'grant', 'CC SysAdmin', admin_level='system_admin',
        )

        dept = self.env['hr.department'].with_company(comp).sudo().create({'name': 'Dept CC', 'company_id': comp.id})
        e_mgr = self.env['hr.employee'].with_company(comp).sudo().create({
            'name': 'CC Mgr Emp', 'tp_employee_code': 'TP641', 'user_id': u_mgr.id, 'company_id': comp.id, 'department_id': dept.id,
        })
        dept.write({'manager_id': e_mgr.id})
        self.env['hr.employee'].with_company(comp).sudo().create({
            'name': 'CC Staff Emp', 'tp_employee_code': 'TP642', 'user_id': u_emp.id, 'company_id': comp.id, 'department_id': dept.id, 'parent_id': e_mgr.id,
        })

        t_leave = self.env['tp.request.type'].sudo().search([('handler_kind', '=', 'leave_request'), ('active', '=', True)], limit=1)
        day_str = (date.today() + timedelta(days=12)).isoformat()
        res = self.env['tp.request'].with_context(allowed_company_ids=[comp.id]).with_user(u_emp).tp_save_request({
            'type_id': t_leave.id,
            'leave_kind': 'annual',
            'leave_unit': 'full_day',
            'leave_date_from': day_str,
            'leave_date_to': day_str,
            'description': 'Nghỉ đồng thời test',
        }, submit=True)
        self.assertTrue(res.get('ok'), res)
        req_rec = self.env['tp.request'].sudo().browse(res['id'])
        v_stale = req_rec.version
        # Flush into savepoint so HttpCase requests see it
        self.env.cr.flush()

        def _rpc_approve(login, note):
            self.authenticate(login, pw)
            payload = {
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'model': 'tp.request',
                    'method': 'action_approve_step',
                    'args': [[req_rec.id]],
                    'kwargs': {'note': note, 'expected_version': v_stale, 'context': {'allowed_company_ids': [comp.id]}},
                },
                'id': 1,
            }
            resp = self.url_open(
                '/web/dataset/call_kw/tp.request/action_approve_step',
                data=json.dumps(payload),
                headers={'Content-Type': 'application/json'},
            )
            return resp.json()

        r1 = _rpc_approve('cc.mgr.2026', 'Mgr duyệt trước')
        self.assertIn('result', r1, r1)

        r2 = _rpc_approve('cc.sys.2026', 'SysAdmin duyệt trùng version cũ')
        self.assertIn('error', r2, r2)

        self.env.invalidate_all()
        req_chk = self.env['tp.request'].sudo().browse(req_rec.id)
        self.assertEqual(req_chk.approval_state, 'approved')
        self.assertEqual(len(req_chk.history_ids.filtered(lambda h: h.action == 'approve_final')), 1)
        self.assertEqual(
            self.env['tp.request'].with_context(allowed_company_ids=[comp.id]).with_user(u_mgr).tp_attendance_request_counts()['badge_count'],
            0,
        )
        self.assertEqual(
            self.env['tp.request'].with_context(allowed_company_ids=[comp.id]).with_user(u_sys).tp_attendance_request_counts()['badge_count'],
            0,
        )
