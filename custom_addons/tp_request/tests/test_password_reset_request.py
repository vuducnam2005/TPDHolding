# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""AUTH-RESET-REQUEST-001: End-to-end HTTP, security, privacy, deduplication, and RBAC tests
for public forgot-password -> internal tp.request -> System Admin atomic password reset."""
import json
from lxml import html

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_auth_reset_req')
class TestPasswordResetRequestFlow(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.ref('base.main_company')
        cls.init_pw = 'Initial#Pass2026!'

        # 1. Target regular employee with active HR profile
        cls.dept = cls.env['hr.department'].sudo().create({
            'name': 'Phòng Kiểm Thử Mật Khẩu',
            'company_id': cls.company.id,
        })
        cls.u_staff = new_test_user(
            cls.env,
            login='pwdreq.staff.01',
            password=cls.init_pw,
            name='Nguyễn Văn Quên Mật Khẩu',
            groups='base.group_user',
            company_id=cls.company.id,
            company_ids=[Command.set([cls.company.id])],
        )
        cls.emp_staff = cls.env['hr.employee'].sudo().create({
            'name': 'Nguyễn Văn Quên Mật Khẩu',
            'company_id': cls.company.id,
            'department_id': cls.dept.id,
            'job_title': 'Kỹ sư dự án',
            'user_id': cls.u_staff.id,
        })

        # 2. Peer regular employee (must NEVER see or touch u_staff's password reset request)
        cls.u_peer = new_test_user(
            cls.env,
            login='pwdreq.peer.02',
            password=cls.init_pw,
            name='Trần Đồng Nghiệp',
            groups='base.group_user',
            company_id=cls.company.id,
            company_ids=[Command.set([cls.company.id])],
        )

        # 3. Delegated Business Admin (`admin_level='admin'`, group_full_admin — must NEVER see/reset)
        cls.u_biz_admin = new_test_user(
            cls.env,
            login='pwdreq.bizadmin.03',
            password=cls.init_pw,
            name='Admin Nghiệp Vụ Test',
            groups='base.group_user,tp_admin_delegation.group_full_admin',
            company_id=cls.company.id,
            company_ids=[Command.set([cls.company.id])],
        )

        # 4. Granted System Admin (`admin_level='system_admin'`, group_original_admin — CAN handle staff, CANNOT touch Supreme Admin)
        cls.u_sys_admin = new_test_user(
            cls.env,
            login='pwdreq.sysadmin.04',
            password=cls.init_pw,
            name='Admin Hệ Thống Test',
            groups='base.group_user,base.group_system,tp_admin_delegation.group_original_admin',
            company_id=cls.company.id,
            company_ids=[Command.set([cls.company.id])],
        )

        # 5. Locked employee & Portal user (must NEVER spawn requests)
        cls.u_locked = new_test_user(
            cls.env,
            login='pwdreq.locked.05',
            password=cls.init_pw,
            name='Nhân sự Đã Khóa',
            groups='base.group_user',
            company_id=cls.company.id,
            company_ids=[Command.set([cls.company.id])],
        )
        cls.u_locked._tp_set_account_lock(True, 'Khóa thử nghiệm AUTH-RESET-REQUEST-001')

        cls.u_portal = new_test_user(
            cls.env,
            login='pwdreq.portal.06',
            password=cls.init_pw,
            name='Khách Portal',
            groups='base.group_portal',
            company_id=cls.company.id,
            company_ids=[Command.set([cls.company.id])],
        )

        cls.supreme_admin = cls.env.ref('base.user_admin').sudo()

    def _get_reset_csrf(self):
        resp = self.url_open('/quen-mat-khau')
        self.assertEqual(resp.status_code, 200)
        doc = html.fromstring(resp.content)
        self.assertTrue(doc.xpath("//input[@name='login']"))
        self.assertTrue(doc.xpath("//input[@name='contact_info']"))
        self.assertTrue(doc.xpath("//input[@name='desired_password' and @type='password']"))
        self.assertTrue(doc.xpath("//input[@name='desired_password_confirm' and @type='password']"))
        self.assertTrue(doc.xpath("//textarea[@name='note']"))
        return doc.xpath("//input[@name='csrf_token']/@value")[0]

    def _post_reset(
        self,
        login,
        contact_info,
        note='',
        desired_password='UserWanted#2026!Ok9',
        desired_password_confirm=None,
        client_ip='203.0.113.50',
    ):
        csrf = self._get_reset_csrf()
        confirm = desired_password if desired_password_confirm is None else desired_password_confirm
        return self.url_open(
            '/quen-mat-khau',
            method='POST',
            data={
                'csrf_token': csrf,
                'login': login,
                'contact_info': contact_info,
                'desired_password': desired_password,
                'desired_password_confirm': confirm,
                'note': note,
            },
            headers={'CF-Connecting-IP': client_ip},
            allow_redirects=False,
        )

    def test_01_full_forgot_password_to_admin_reset_and_login_flow(self):
        """Anonymous POST /quen-mat-khau with desired password -> 1 tp.request (hashed, 0 plaintext, 0 mail.mail) + dedup guard -> 1-click System Admin approve -> login works with exact desired password."""
        Req = self.env['tp.request'].sudo()
        mail_before = self.env['mail.mail'].sudo().search_count([])
        desired_pw = 'UserWanted#2026!Ok9'
        attacker_pw = 'AttackerSwap#2026!Bad'

        # 0. Login page always shows Quên mật khẩu? -> /quen-mat-khau
        login_page = self.url_open('/dang-nhap')
        self.assertEqual(login_page.status_code, 200)
        login_doc = html.fromstring(login_page.content)
        self.assertTrue(login_doc.xpath("//a[starts-with(@href, '/quen-mat-khau')]"))

        # 1. Missing contact_info, weak desired password, or mismatch -> form alert, 0 requests, NEVER echoes password back!
        r_missing = self._post_reset(self.u_staff.login, '', 'Thiếu liên hệ', client_ip='203.0.113.51')
        self.assertEqual(r_missing.status_code, 200)
        self.assertTrue(html.fromstring(r_missing.content).xpath("//*[contains(@class, 'alert-danger')]"))
        self.assertNotIn(desired_pw, r_missing.text)

        r_weak = self._post_reset(self.u_staff.login, 'Nguyễn Văn Quên — 0912345678', desired_password='123456', client_ip='203.0.113.51')
        self.assertEqual(r_weak.status_code, 200)
        self.assertTrue(html.fromstring(r_weak.content).xpath("//*[contains(@class, 'alert-danger')]"))

        r_mismatch = self._post_reset(
            self.u_staff.login,
            'Nguyễn Văn Quên — 0912345678',
            desired_password=desired_pw,
            desired_password_confirm='Different#2026!99',
            client_ip='203.0.113.51',
        )
        self.assertEqual(r_mismatch.status_code, 200)
        self.assertTrue(html.fromstring(r_mismatch.content).xpath("//*[contains(@class, 'alert-danger')]"))
        self.assertNotIn(desired_pw, r_mismatch.text)
        self.assertEqual(
            Req.search_count([('handler_kind', '=', 'password_reset'), ('requester_user_id', '=', self.u_staff.id)]),
            0,
        )

        # 2. Valid public submission with desired password (including XSS payload in contact_info & note)
        raw_contact = 'Nguyễn Văn Quên <script>alert(1)</script> — 0912 345 678'
        raw_note = 'Đổi điện thoại <b>mới</b> nên quên mật khẩu'
        r1 = self._post_reset(self.u_staff.login, raw_contact, raw_note, desired_password=desired_pw, client_ip='203.0.113.52')
        self.assertEqual(r1.status_code, 200)
        self.assertNotIn(desired_pw, r1.text)
        msg1 = ' '.join(html.fromstring(r1.content).xpath("//*[contains(@class, 'alert-success')]/text()")).strip()
        self.assertTrue(msg1)

        # Exactly 1 request created, 0 SMTP emails, desired password stored ONLY as non-plaintext hash
        reqs = Req.search([('handler_kind', '=', 'password_reset'), ('requester_user_id', '=', self.u_staff.id)])
        self.assertEqual(len(reqs), 1)
        req = reqs[0]
        self.assertEqual(req.type_id.code, 'AUTH_PASSWORD_RESET')
        self.assertEqual(req.approval_state, 'pending')
        self.assertEqual(req.requester_employee_id, self.emp_staff)
        self.assertEqual(req.pwd_reset_target_login, self.u_staff.login)
        self.assertEqual(req.pwd_reset_reminder_count, 0)
        stored_hash = req.sudo().pwd_reset_desired_hash
        self.assertTrue(stored_hash)
        self.assertNotIn(desired_pw, stored_hash)
        self.assertNotEqual(self.u_staff._crypt_context().identify(stored_hash), 'plaintext')
        self.assertEqual(self.env['mail.mail'].sudo().search_count([]), mail_before)

        # System Admin receives unread inbox notification + live to_approve + Bell item
        sys_env = self.env(user=self.u_sys_admin.id, context={'allowed_company_ids': [self.company.id]})
        self.assertIn(req.id, sys_env['tp.request']._tp_live_to_approve_ids())
        bell = sys_env['tp.request'].tp_request_bell_data(limit=15)
        self.assertTrue(any(item['request_id'] == req.id for item in bell['items']))

        # 3. Duplicate submission while request #1 is pending -> deduplicated AND MUST NOT overwrite stored hash!
        r2 = self._post_reset(
            self.u_staff.login,
            'Nguyễn Văn Quên — 0912 345 678',
            'Nhắc lần 2',
            desired_password=attacker_pw,
            client_ip='203.0.113.53',
        )
        self.assertEqual(r2.status_code, 200)
        msg2 = ' '.join(html.fromstring(r2.content).xpath("//*[contains(@class, 'alert-success')]/text()")).strip()
        self.assertEqual(msg1, msg2)
        self.assertEqual(
            Req.search_count([('handler_kind', '=', 'password_reset'), ('requester_user_id', '=', self.u_staff.id)]),
            1,
        )
        req.invalidate_recordset()
        self.assertEqual(req.pwd_reset_reminder_count, 1)
        self.assertEqual(req.sudo().pwd_reset_desired_hash, stored_hash, 'Anonymous reminder MUST NOT swap stored desired password hash!')
        self.assertTrue(req.history_ids.filtered(lambda h: h.action == 'password_reset_reminder'))

        # 4. Non-existent, locked, portal, and Supreme Admin -> identical 200 message & 0 requests created!
        for idx, probe_login in enumerate(
            ('ghost.unknown.account', self.u_locked.login, self.u_portal.login, self.supreme_admin.login),
            start=60,
        ):
            r_probe = self._post_reset(probe_login, f'Kiểm tra {idx} — 09000000{idx}', client_ip=f'203.0.113.{idx}')
            self.assertEqual(r_probe.status_code, 200)
            p_msg = ' '.join(html.fromstring(r_probe.content).xpath("//*[contains(@class, 'alert-success')]/text()")).strip()
            self.assertEqual(p_msg, msg1, f'Enumeration leak on probe {probe_login}')
        self.assertEqual(
            Req.search_count([
                ('handler_kind', '=', 'password_reset'),
                ('requester_user_id', 'in', [self.u_locked.id, self.u_portal.id, self.supreme_admin.id]),
            ]),
            0,
        )
        self.assertEqual(self.env['mail.mail'].sudo().search_count([]), mail_before)

        # 5. AUTH_PASSWORD_RESET hidden from manual creation bootstrap & catalog; manual save blocked
        staff_env = self.env(user=self.u_staff.id, context={'allowed_company_ids': [self.company.id]})
        boot_codes = [t['code'] for t in staff_env['tp.request'].tp_create_bootstrap()['types']]
        cat_codes = [t['code'] for t in staff_env['tp.request'].tp_catalog_data()['types']]
        self.assertNotIn('AUTH_PASSWORD_RESET', boot_codes)
        self.assertNotIn('AUTH_PASSWORD_RESET', cat_codes)
        with self.assertRaises(AccessError):
            staff_env['tp.request'].tp_save_request({'type_id': req.type_id.id, 'title': 'Manual try'})

        # 6. Detail payload for System Admin has full identity + can_approve_desired_password=True, NEVER leaks hash!
        detail = sys_env['tp.request'].tp_detail_data(req.id)
        self.assertTrue(detail['permissions']['can_reset_password'])
        self.assertTrue(detail['permissions']['can_approve_desired_password'])
        self.assertTrue(detail['permissions']['can_reject'])
        self.assertFalse(detail['permissions']['can_approve'])
        self.assertTrue(detail['password_reset']['has_desired_password'])
        self.assertNotIn(stored_hash, json.dumps(detail))
        self.assertNotIn(desired_pw, json.dumps(detail))
        self.assertEqual(detail['password_reset']['target_login'], self.u_staff.login)
        self.assertEqual(detail['password_reset']['employee_name'], self.emp_staff.name)
        self.assertEqual(detail['password_reset']['contact_info'], raw_contact)

        # Plain action_approve_step must be blocked (must use dedicated password reset approval!)
        with self.assertRaises(UserError):
            sys_env['tp.request'].browse(req.id).action_approve_step(note='Try plain approve', expected_version=req.version)

        # 7. Weak passwords rejected on manual override RPC too
        sys_req = sys_env['tp.request'].browse(req.id)
        for weak_pw in ('123456', 'password', 'short1!', self.u_staff.login):
            with self.assertRaises((ValidationError, UserError), msg=f'Weak password {weak_pw!r} must fail'):
                sys_req.action_complete_password_reset(weak_pw, weak_pw, expected_version=req.version)
        with self.assertRaises(ValidationError):
            sys_req.action_complete_password_reset('Strong#Pass2026!', 'Mismatch#Pass2026!', expected_version=req.version)

        # 8. System Admin 1-click approves user's desired password -> applies exact desired_pw, wipes hash, revokes sessions, completes!
        prev_lock_rev = self.u_staff.sudo().tp_lock_revision
        res = sys_req.action_approve_desired_password_reset(expected_version=req.version)
        self.assertTrue(res['ok'])
        self.assertEqual(res['approval_state'], 'approved')
        self.assertEqual(res['mode'], 'user_desired_approved')

        req.invalidate_recordset()
        self.u_staff.sudo().invalidate_recordset()
        self.assertEqual(req.approval_state, 'approved')
        self.assertEqual(req.pwd_reset_completed_by_id, self.u_sys_admin)
        self.assertFalse(req.sudo().pwd_reset_desired_hash, 'Stored hash MUST be wiped after approval!')
        self.assertGreater(self.u_staff.sudo().tp_lock_revision, prev_lock_rev)
        done_hist = req.history_ids.filtered(lambda h: h.action == 'password_reset_done')
        self.assertEqual(len(done_hist), 1)
        self.assertIn(self.u_sys_admin.name, done_hist.note)
        self.assertIn(self.u_staff.login, done_hist.note)

        # Audit row written in tp.hr.employee.audit
        audits = self.env['tp.hr.employee.audit'].sudo().search([
            ('action', '=', 'password_reset'),
            ('account_ref', '=', self.u_staff.id),
        ])
        self.assertTrue(audits)

        # 9. ZERO PLAINTEXT PASSWORD anywhere in tp_yeu_cau, tp_lich_su_yeu_cau, mail_message, tp_nhat_ky_ho_so_nhan_vien!
        for sql_check in (
            "SELECT count(*) FROM tp_yeu_cau WHERE description ILIKE %s OR title ILIKE %s OR COALESCE(pwd_reset_note, '') ILIKE %s OR COALESCE(pwd_reset_desired_hash, '') ILIKE %s",
            "SELECT count(*) FROM tp_lich_su_yeu_cau WHERE COALESCE(note, '') ILIKE %s",
            "SELECT count(*) FROM mail_message WHERE COALESCE(body, '') ILIKE %s OR COALESCE(subject, '') ILIKE %s",
            "SELECT count(*) FROM tp_nhat_ky_ho_so_nhan_vien WHERE COALESCE(reason, '') ILIKE %s OR COALESCE(snapshot::text, '') ILIKE %s",
        ):
            n_params = sql_check.count('%s')
            self.env.cr.execute(sql_check, [f'%{desired_pw}%'] * n_params)
            self.assertEqual(self.env.cr.fetchone()[0], 0, f'Plaintext password leaked in query: {sql_check}')

        self.assertEqual(self.env['mail.mail'].sudo().search_count([]), mail_before)

        # 10. Target user logs in cleanly over real HTTP with EXACT desired_pw (and attacker_pw is rejected!)
        self.opener.cookies.clear()
        lp = self.url_open('/dang-nhap')
        l_csrf = html.fromstring(lp.content).xpath("//input[@name='csrf_token']/@value")[0]
        r_bad = self.url_open(
            '/dang-nhap',
            method='POST',
            data={
                'csrf_token': l_csrf,
                'login': self.u_staff.login,
                'password': attacker_pw,
                'type': 'password',
                'redirect': '/app/trang-chu',
            },
            allow_redirects=False,
        )
        self.assertEqual(r_bad.status_code, 200, 'Overwritten attacker password must NOT work')

        lp2 = self.url_open('/dang-nhap')
        l_csrf2 = html.fromstring(lp2.content).xpath("//input[@name='csrf_token']/@value")[0]
        r_login = self.url_open(
            '/dang-nhap',
            method='POST',
            data={
                'csrf_token': l_csrf2,
                'login': self.u_staff.login,
                'password': desired_pw,
                'type': 'password',
                'redirect': '/app/trang-chu',
            },
            allow_redirects=False,
        )
        self.assertEqual(r_login.status_code, 303)
        own_detail = staff_env['tp.request'].tp_detail_data(req.id)
        self.assertEqual(own_detail['approval_state'], 'approved')
        self.assertFalse(own_detail['permissions']['can_reset_password'])
        self.assertFalse(own_detail['permissions']['can_approve_desired_password'])

    def test_02_negative_rbac_privacy_supreme_protection_and_reject(self):
        """Peer staff & Business Admin cannot see/reset; no self-reset; delegated System Admin cannot reset Supreme Admin; reject requires reason."""
        Req = self.env['tp.request'].sudo()
        created = Req._tp_submit_public_password_reset_request(
            login=self.u_staff.login,
            contact_info='Nguyễn Văn Quên — 0987 654 321',
            note='Kiểm thử phân quyền âm',
            desired_password='StaffDesired#2026!',
        )
        self.assertTrue(created['created'])
        req = Req.browse(created['request_id'])
        self.assertTrue(req.sudo().pwd_reset_desired_hash)

        # 1. Peer employee: invisible in search, blocked on detail/approve-desired/reset/reject
        peer_env = self.env(user=self.u_peer.id, context={'allowed_company_ids': [self.company.id]})
        self.assertEqual(peer_env['tp.request'].search_count([('id', '=', req.id)]), 0)
        with self.assertRaises(AccessError):
            peer_env['tp.request'].tp_detail_data(req.id)
        with self.assertRaises(AccessError):
            peer_env['tp.request'].browse(req.id).action_approve_desired_password_reset(expected_version=req.version)
        with self.assertRaises(AccessError):
            peer_env['tp.request'].browse(req.id).action_complete_password_reset('Tpd#Peer2026!Ok', 'Tpd#Peer2026!Ok')
        with self.assertRaises(AccessError):
            peer_env['tp.request'].browse(req.id).action_reject('Lý do trái quyền')

        # 2. Business Admin (admin_level='admin', group_full_admin): invisible & blocked!
        biz_env = self.env(user=self.u_biz_admin.id, context={'allowed_company_ids': [self.company.id]})
        self.assertEqual(biz_env['tp.request'].search_count([('id', '=', req.id)]), 0)
        self.assertNotIn(req.id, biz_env['tp.request']._tp_live_to_approve_ids())
        with self.assertRaises(AccessError):
            biz_env['tp.request'].tp_detail_data(req.id)
        with self.assertRaises(AccessError):
            biz_env['tp.request'].browse(req.id).action_approve_desired_password_reset(expected_version=req.version)
        with self.assertRaises(AccessError):
            biz_env['tp.request'].browse(req.id).action_complete_password_reset('Tpd#Biz2026!Ok', 'Tpd#Biz2026!Ok')
        with self.assertRaises(AccessError):
            biz_env['tp.request'].browse(req.id).action_reject('Admin nghiệp vụ thử từ chối')

        # 3. Target employee themselves cannot approve or reset their own password via RPC
        staff_env = self.env(user=self.u_staff.id, context={'allowed_company_ids': [self.company.id]})
        with self.assertRaises(AccessError):
            staff_env['tp.request'].browse(req.id).action_approve_desired_password_reset(expected_version=req.version)
        with self.assertRaises(AccessError):
            staff_env['tp.request'].browse(req.id).action_complete_password_reset('Tpd#Self2026!Ok', 'Tpd#Self2026!Ok')

        # 4. System Admin rejection requires mandatory reason AND wipes stored desired hash!
        sys_env = self.env(user=self.u_sys_admin.id, context={'allowed_company_ids': [self.company.id]})
        with self.assertRaises(UserError):
            sys_env['tp.request'].browse(req.id).action_reject('   ', expected_version=req.version)
        self.assertTrue(
            sys_env['tp.request'].browse(req.id).action_reject(
                'Thông tin số điện thoại không khớp hồ sơ nhân sự.',
                expected_version=req.version,
            ),
        )
        req.invalidate_recordset()
        self.assertEqual(req.approval_state, 'rejected')
        self.assertFalse(req.sudo().pwd_reset_desired_hash, 'Stored desired hash MUST be wiped on reject!')

        # 5. Delegated System Admin self-reset blocked & Supreme Admin target hard-blocked (DEC-076)
        sys_self_res = Req._tp_submit_public_password_reset_request(
            login=self.u_sys_admin.login,
            contact_info='Admin Hệ Thống — 0911 222 333',
            desired_password='SysSelf#2026!No',
        )
        self.assertTrue(sys_self_res['created'])
        sys_self_req = Req.browse(sys_self_res['request_id'])
        with self.assertRaises(AccessError):
            sys_env['tp.request'].browse(sys_self_req.id).action_approve_desired_password_reset()
        with self.assertRaises(AccessError):
            sys_env['tp.request'].browse(sys_self_req.id).action_complete_password_reset('Tpd#SelfSys26!', 'Tpd#SelfSys26!')

        # Supreme Admin CAN approve delegated System Admin's desired password reset (DEC-076)
        sup_env = self.env(user=self.supreme_admin.id, context={'allowed_company_ids': [self.company.id]})
        sup_res = sup_env['tp.request'].browse(sys_self_req.id).action_approve_desired_password_reset(expected_version=sys_self_req.version)
        self.assertTrue(sup_res['ok'])
        sys_self_req.invalidate_recordset()
        self.assertEqual(sys_self_req.approval_state, 'approved')
        self.assertFalse(sys_self_req.sudo().pwd_reset_desired_hash)

        # Even if a synthetic request targeting base.user_admin were forcibly inserted in DB, delegated System Admin is hard-blocked
        rtype = Req._tp_ensure_password_reset_request_type()
        from odoo.addons.tp_request.models.request_common import internal
        forged = internal(Req.with_company(self.company)).create({
            'title': 'Forged supreme target',
            'type_id': rtype.id,
            'company_id': self.company.id,
            'requester_user_id': self.supreme_admin.id,
            'approval_state': 'pending',
            'pwd_reset_desired_hash': self.supreme_admin._crypt_context().hash('ForgedSup#2026!'),
            'current_approver_ids': [Command.set([self.u_sys_admin.id])],
            'all_approver_ids': [Command.set([self.u_sys_admin.id])],
        })
        step = internal(self.env['tp.request.step']).create({
            'request_id': forged.id,
            'sequence': 10,
            'name': 'Admin hệ thống',
            'approver_rule': 'system_admin',
            'approval_policy': 'any_one',
            'state': 'pending',
            'eligible_user_ids': [Command.set([self.u_sys_admin.id])],
        })
        internal(forged).write({'current_step_id': step.id})
        with self.assertRaises(AccessError):
            sys_env['tp.request'].browse(forged.id).action_approve_desired_password_reset()
        with self.assertRaises(AccessError):
            sys_env['tp.request'].browse(forged.id).action_complete_password_reset('Tpd#HackSup26!', 'Tpd#HackSup26!')

    def test_03_http_prepare_check_identity_and_rpc_guard(self):
        """HTTP RPC action_prepare_password_reset returns res.users.identitycheck until verified, and action_complete_password_reset enforces recent identity."""
        Req = self.env['tp.request'].sudo()
        created = Req._tp_submit_public_password_reset_request(
            login=self.u_staff.login,
            contact_info='Nguyễn Văn Quên — 0912 888 999',
            note='Kiểm thử check_identity qua HTTP',
        )
        self.assertTrue(created['created'])
        req = Req.browse(created['request_id'])

        self.authenticate(self.u_sys_admin.login, self.init_pw)

        # 1. Calling action_prepare_password_reset without recent identity check returns res.users.identitycheck wizard
        r_prep = self.url_open(
            '/web/dataset/call_kw/tp.request/action_prepare_password_reset',
            headers={'Content-Type': 'application/json'},
            data=json.dumps({
                'jsonrpc': '2.0',
                'method': 'call',
                'id': 101,
                'params': {
                    'model': 'tp.request',
                    'method': 'action_prepare_password_reset',
                    'args': [[req.id]],
                    'kwargs': {},
                },
            }),
        )
        self.assertEqual(r_prep.status_code, 200)
        prep_res = r_prep.json().get('result') or {}
        self.assertEqual(prep_res.get('type'), 'ir.actions.act_window')
        self.assertEqual(prep_res.get('res_model'), 'res.users.identitycheck')
        check_id = prep_res.get('res_id')
        self.assertTrue(check_id)

        # 2. Calling action_complete_password_reset over HTTP BEFORE completing identitycheck must fail!
        r_unverified = self.url_open(
            '/web/dataset/call_kw/tp.request/action_complete_password_reset',
            headers={'Content-Type': 'application/json'},
            data=json.dumps({
                'jsonrpc': '2.0',
                'method': 'call',
                'id': 102,
                'params': {
                    'model': 'tp.request',
                    'method': 'action_complete_password_reset',
                    'args': [[req.id], 'Tpd#Http2026!Ok', 'Tpd#Http2026!Ok'],
                    'kwargs': {'expected_version': req.version},
                },
            }),
        )
        self.assertIn('error', r_unverified.json(), 'Unverified HTTP session must be rejected')

        # 3. Complete res.users.identitycheck with Admin password -> returns client action tp_request.password_reset_dialog
        r_chk = self.url_open(
            '/web/dataset/call_kw/res.users.identitycheck/run_check',
            headers={'Content-Type': 'application/json'},
            data=json.dumps({
                'jsonrpc': '2.0',
                'method': 'call',
                'id': 103,
                'params': {
                    'model': 'res.users.identitycheck',
                    'method': 'run_check',
                    'args': [[check_id]],
                    'kwargs': {'context': {'password': self.init_pw}},
                },
            }),
        )
        self.assertEqual(r_chk.status_code, 200)
        chk_res = r_chk.json().get('result') or {}
        self.assertEqual(chk_res.get('type'), 'ir.actions.client')
        self.assertEqual(chk_res.get('tag'), 'tp_request.password_reset_dialog')
        self.assertEqual((chk_res.get('params') or {}).get('targetLogin'), self.u_staff.login)

        # 4. Now action_complete_password_reset succeeds over HTTP!
        r_done = self.url_open(
            '/web/dataset/call_kw/tp.request/action_complete_password_reset',
            headers={'Content-Type': 'application/json'},
            data=json.dumps({
                'jsonrpc': '2.0',
                'method': 'call',
                'id': 104,
                'params': {
                    'model': 'tp.request',
                    'method': 'action_complete_password_reset',
                    'args': [[req.id], 'Tpd#Http2026!Ok', 'Tpd#Http2026!Ok'],
                    'kwargs': {'expected_version': req.version},
                },
            }),
        )
        self.assertEqual(r_done.status_code, 200)
        done_res = r_done.json().get('result') or {}
        self.assertTrue(done_res.get('ok'), r_done.text)
        self.assertEqual(done_res.get('approval_state'), 'approved')

    def test_04_http_one_click_approve_desired_password_via_check_identity(self):
        """HTTP RPC 1-click action_approve_desired_password_reset enforces @check_identity, applies exact desired password, and user logs in immediately."""
        Req = self.env['tp.request'].sudo()
        desired_pw = 'HttpOneClick#2026!Ok'
        created = Req._tp_submit_public_password_reset_request(
            login=self.u_staff.login,
            contact_info='Nguyễn Văn Quên — 0912 777 666',
            note='Kiểm thử bấm Duyệt 1 chạm qua HTTP',
            desired_password=desired_pw,
        )
        self.assertTrue(created['created'])
        req = Req.browse(created['request_id'])
        self.assertTrue(req.sudo().pwd_reset_desired_hash)

        self.authenticate(self.u_sys_admin.login, self.init_pw)

        # 1. First click without recent identity check triggers res.users.identitycheck
        r_click = self.url_open(
            '/web/dataset/call_kw/tp.request/action_approve_desired_password_reset',
            headers={'Content-Type': 'application/json'},
            data=json.dumps({
                'jsonrpc': '2.0',
                'method': 'call',
                'id': 201,
                'params': {
                    'model': 'tp.request',
                    'method': 'action_approve_desired_password_reset',
                    'args': [[req.id]],
                    'kwargs': {'expected_version': req.version},
                },
            }),
        )
        self.assertEqual(r_click.status_code, 200)
        click_res = r_click.json().get('result') or {}
        self.assertEqual(click_res.get('type'), 'ir.actions.act_window')
        self.assertEqual(click_res.get('res_model'), 'res.users.identitycheck')
        check_id = click_res.get('res_id')
        self.assertTrue(check_id)

        # 2. Confirm Admin identity -> immediately executes desired password reset & returns tp_request.password_reset_approved
        r_chk = self.url_open(
            '/web/dataset/call_kw/res.users.identitycheck/run_check',
            headers={'Content-Type': 'application/json'},
            data=json.dumps({
                'jsonrpc': '2.0',
                'method': 'call',
                'id': 202,
                'params': {
                    'model': 'res.users.identitycheck',
                    'method': 'run_check',
                    'args': [[check_id]],
                    'kwargs': {'context': {'password': self.init_pw}},
                },
            }),
        )
        self.assertEqual(r_chk.status_code, 200)
        chk_res = r_chk.json().get('result') or {}
        self.assertEqual(chk_res.get('type'), 'ir.actions.client')
        self.assertEqual(chk_res.get('tag'), 'tp_request.password_reset_approved')
        self.assertEqual((chk_res.get('params') or {}).get('targetLogin'), self.u_staff.login)

        req.invalidate_recordset()
        self.assertEqual(req.approval_state, 'approved')
        self.assertFalse(req.sudo().pwd_reset_desired_hash)

        # 3. Employee logs in over real HTTP with EXACT desired_pw
        self.opener.cookies.clear()
        lp = self.url_open('/dang-nhap')
        l_csrf = html.fromstring(lp.content).xpath("//input[@name='csrf_token']/@value")[0]
        r_login = self.url_open(
            '/dang-nhap',
            method='POST',
            data={
                'csrf_token': l_csrf,
                'login': self.u_staff.login,
                'password': desired_pw,
                'type': 'password',
                'redirect': '/app/trang-chu',
            },
            allow_redirects=False,
        )
        self.assertEqual(r_login.status_code, 303)
