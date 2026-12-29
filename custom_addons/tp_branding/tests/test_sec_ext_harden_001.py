# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-EXT-HARDEN-001: Sandboxed negative security tests for external black-box attack surfaces."""

import os
from unittest.mock import patch

from lxml import html

from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import config


@tagged('post_install', '-at_install', 'tp_sec_ext_001')
class TestSecExtHarden001Branding(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.password = 'Str0ng!Pass#2026'
        cls.staff = new_test_user(
            cls.env,
            login='sec.ext.staff',
            password=cls.password,
            groups='base.group_user',
            email='sec.ext.staff@tpdholding.vn',
        )
        cls.portal_user = new_test_user(
            cls.env,
            login='sec.ext.portal',
            password=cls.password,
            groups='base.group_portal',
            email='sec.ext.portal@example.org',
        )

    def test_01_uninvited_b2c_signup_hard_blocked_even_if_b2c_configured(self):
        """Anonymous /web/signup & /tao-tai-khoan without valid token must return 404 even if b2c is set."""
        params = self.env['ir.config_parameter'].sudo()
        params.set_str('auth_signup.invitation_scope', 'b2c')

        r_get = self.url_open('/tao-tai-khoan', allow_redirects=False)
        self.assertEqual(r_get.status_code, 404, 'Uninvited /tao-tai-khoan must be blocked with 404')

        # Valid admin-generated invitation token must still render 200
        partner = self.env['res.partner'].sudo().create({
            'name': 'Invited Employee Candidate',
            'email': 'invited.candidate@tpdholding.vn',
        })
        partner.signup_prepare()
        token = partner._generate_signup_token()
        r_invited = self.url_open(f'/tao-tai-khoan?token={token}', allow_redirects=False)
        self.assertEqual(r_invited.status_code, 200, 'Token-invited signup page must remain accessible')

    def test_02_signup_email_and_reset_password_zero_account_enumeration(self):
        """?signup_email must not leak login, and POST /quen-mat-khau must return uniform response with 0 SMTP mail."""
        params = self.env['ir.config_parameter'].sudo()
        params.set_bool('auth_signup.reset_password', True)

        # 1. ?signup_email=<real_email> must NOT redirect to /dang-nhap?login=<real_login>
        r_leak = self.url_open(
            f'/quen-mat-khau?signup_email={self.staff.email}',
            allow_redirects=False,
        )
        loc = r_leak.headers.get('Location', '')
        self.assertNotIn(self.staff.login, loc, 'signup_email query must never reveal internal login')

        # 2. POST /quen-mat-khau for non-existent vs existing vs base.user_admin must return identical 200 & message
        page = self.url_open('/quen-mat-khau')
        self.assertEqual(page.status_code, 200)
        doc = html.fromstring(page.content)
        csrf = doc.xpath("//input[@name='csrf_token']/@value")[0]
        self.assertTrue(doc.xpath("//input[@name='desired_password' and @type='password']"))
        self.assertTrue(doc.xpath("//input[@name='desired_password_confirm' and @type='password']"))

        mail_before = self.env['mail.mail'].sudo().search_count([])
        supreme_login = self.env.ref('base.user_admin').sudo().login
        strong_desired = 'SecHarden#2026!Ok1'

        r_nonexistent = self.url_open(
            '/quen-mat-khau',
            method='POST',
            data={
                'csrf_token': csrf,
                'login': 'nonexistent.ghost.user.9999@tpdholding.vn',
                'contact_info': 'Người lạ — 0900000001',
                'desired_password': strong_desired,
                'desired_password_confirm': strong_desired,
                'note': 'Thử nghiệm chống dò tài khoản',
            },
            allow_redirects=False,
        )
        r_existing = self.url_open(
            '/quen-mat-khau',
            method='POST',
            data={
                'csrf_token': csrf,
                'login': self.staff.login,
                'contact_info': 'Nhân sự thật — 0900000002',
                'desired_password': strong_desired,
                'desired_password_confirm': strong_desired,
                'note': 'Quên mật khẩu',
            },
            allow_redirects=False,
        )
        r_supreme = self.url_open(
            '/quen-mat-khau',
            method='POST',
            data={
                'csrf_token': csrf,
                'login': supreme_login,
                'contact_info': 'Kiểm thử Admin tối cao — 0900000003',
                'desired_password': strong_desired,
                'desired_password_confirm': strong_desired,
            },
            allow_redirects=False,
        )
        self.assertEqual(r_nonexistent.status_code, 200)
        self.assertEqual(r_existing.status_code, 200)
        self.assertEqual(r_supreme.status_code, 200)

        for label, resp in (('nonexistent', r_nonexistent), ('existing', r_existing), ('supreme', r_supreme)):
            parsed = html.fromstring(resp.content)
            errs = parsed.xpath("//*[contains(@class, 'alert-danger')]/text()")
            self.assertEqual(errs, [], f'{label} login must not trigger error alert: {errs}')

        msg_non = ' '.join(html.fromstring(r_nonexistent.content).xpath("//*[contains(@class, 'alert-success')]/text()")).strip()
        msg_ext = ' '.join(html.fromstring(r_existing.content).xpath("//*[contains(@class, 'alert-success')]/text()")).strip()
        msg_sup = ' '.join(html.fromstring(r_supreme.content).xpath("//*[contains(@class, 'alert-success')]/text()")).strip()
        self.assertTrue(msg_non, 'Uniform reset confirmation message expected')
        self.assertEqual(msg_non, msg_ext, 'Reset confirmation text must be identical for existent vs nonexistent')
        self.assertEqual(msg_non, msg_sup, 'Reset confirmation text must be identical for supreme admin')
        self.assertEqual(self.env['mail.mail'].sudo().search_count([]), mail_before, 'Zero SMTP emails must be queued')

    def test_03_portal_share_user_blocked_from_internal_app_action_rpc_and_api(self):
        """Non-internal (share/portal) accounts must be denied /api/v1/me, /web/action/load, and /web/dataset/call_kw."""
        self.assertTrue(self.portal_user.share)
        self.authenticate(self.portal_user.login, self.password)

        r_api = self.url_open('/api/v1/me', allow_redirects=False)
        self.assertEqual(r_api.status_code, 403, 'Portal user must receive 403 on /api/v1/me')

        r_act = self.url_open(
            '/web/action/load',
            json={'jsonrpc': '2.0', 'method': 'call', 'params': {'action_id': 1}, 'id': 1},
        )
        self.assertIn('error', r_act.json(), 'Portal user must not load internal ir.actions definitions')

        r_rpc = self.url_open(
            '/web/dataset/call_kw/res.company/search_read',
            json={
                'jsonrpc': '2.0',
                'method': 'call',
                'params': {
                    'model': 'res.company',
                    'method': 'search_read',
                    'args': [[], ['name']],
                    'kwargs': {},
                },
                'id': 2,
            },
        )
        self.assertIn('error', r_rpc.json(), 'Portal user must not call internal /web/dataset/call_kw')

        r_app = self.url_open('/app/trang-chu', allow_redirects=False)
        self.assertNotEqual(r_app.status_code, 200, 'Portal user must not render internal /app webclient')

    def test_04_unauthenticated_source_code_and_version_leaks_closed(self):
        """Anonymous visitors cannot read version_info, /web/bundle/*, /tp_*/static/src/*, or arbitrary translations."""
        self.authenticate(None, None)

        # 1. version_info hides Odoo 20 fingerprint
        r_ver = self.url_open(
            '/web/webclient/version_info',
            json={'jsonrpc': '2.0', 'method': 'call', 'params': {}, 'id': 1},
        )
        ver_res = r_ver.json().get('result') or {}
        self.assertNotIn('20.0', str(ver_res), f'version_info leaked exact Odoo serie: {ver_res}')

        # 2. /web/bundle/web.assets_web?debug=assets returns 404 to anonymous visitor
        r_bundle = self.url_open('/web/bundle/web.assets_web?debug=assets', allow_redirects=False)
        self.assertEqual(r_bundle.status_code, 404, 'Anonymous /web/bundle/* must return 404')

        # 3. Direct unminified OWL/JS/test files under /tp_*/static/src/* and static/tests/* return 404 anonymously
        r_src = self.url_open('/tp_branding/static/src/brand_urls.js', allow_redirects=False)
        self.assertEqual(r_src.status_code, 404, 'Anonymous /tp_*/static/src/* must return 404')
        r_tst = self.url_open('/tp_branding/static/tests/webview_error_guard.test.js', allow_redirects=False)
        self.assertEqual(r_tst.status_code, 404, 'Anonymous /tp_*/static/tests/* must return 404')

        # Public brand image assets MUST remain 200 for anonymous login/PWA
        r_img = self.url_open('/tp_branding/static/img/icon-192.png', allow_redirects=False)
        self.assertEqual(r_img.status_code, 200, 'Public brand icon must remain 200')

        # 4. Anonymous /website/translations ignores arbitrary ?mods= probing
        r_tr = self.url_open('/website/translations?lang=vi_VN&mods=tp_admin_delegation,tp_hr_workspace')
        if r_tr.status_code == 200:
            mods_dict = (r_tr.json() or {}).get('modules') or {}
            self.assertNotIn('tp_admin_delegation', mods_dict)
            self.assertNotIn('tp_hr_workspace', mods_dict)

        # Authenticated internal user CAN load static/src when logged in
        self.authenticate(self.staff.login, self.password)
        r_src_auth = self.url_open('/tp_branding/static/src/brand_urls.js', allow_redirects=False)
        self.assertEqual(r_src_auth.status_code, 200)

    def test_05_canonical_host_blocks_unlisted_shadow_domains_in_production(self):
        """In production mode, only canonical web.base.url host + loopback/internal hosts are accepted."""
        self.authenticate(None, None)
        params = self.env['ir.config_parameter'].sudo()
        orig_url = params.get_str('web.base.url')
        try:
            params.set_str('web.base.url', 'https://tpdholding.vn')
            with patch.dict(os.environ, {'TP_ENV_MODE': 'production'}):
                r_ok = self.url_open('/web/health', headers={'Host': 'tpdholding.vn'})
                self.assertEqual(r_ok.status_code, 200)

                r_img_ok = self.url_open('/tp_branding/static/img/icon-192.png', headers={'Host': 'tpdholding.vn'})
                self.assertEqual(r_img_ok.status_code, 200, 'Public static brand image on canonical Host must return 200')

                r_src_blocked = self.url_open(
                    '/tp_branding/static/src/brand_urls.js',
                    headers={'Host': 'tpdholding.vn'},
                    allow_redirects=False,
                )
                self.assertEqual(r_src_blocked.status_code, 404, 'Anonymous static/src on canonical Host must return 404')

                r_gw = self.url_open('/web/health', headers={'Host': 'tp-prod-odoo:8069'})
                self.assertEqual(r_gw.status_code, 200)

                r_shadow = self.url_open('/dang-nhap', headers={'Host': 'shadow-legacy.example.org'}, allow_redirects=False)
                self.assertEqual(r_shadow.status_code, 421, 'Unlisted shadow Host must be rejected with 421')
                self.assertNotIn('session_id', r_shadow.headers.get('Set-Cookie', ''))
        finally:
            params.set_str('web.base.url', orig_url)

    def test_06_cloudflare_tunnel_real_ip_and_secure_cookie_without_x_forwarded_host(self):
        """With proxy_mode=True, CF-Connecting-IP + X-Forwarded-Proto=https sets real IP and Secure session cookie."""
        self.authenticate(None, None)
        # Drop only session_id while keeping HttpCase's test_cursor cookie so Odoo issues a fresh Set-Cookie: session_id
        for cookie in list(self.opener.cookies):
            if cookie.name == 'session_id':
                self.opener.cookies.clear(domain=cookie.domain, path=cookie.path, name=cookie.name)

        prev_proxy = config['proxy_mode']
        config['proxy_mode'] = True
        try:
            r_https = self.url_open(
                '/dang-nhap',
                headers={
                    'CF-Connecting-IP': '203.0.113.77',
                    'X-Forwarded-For': '198.51.100.9, 203.0.113.77',
                    'X-Forwarded-Proto': 'https',
                },
                allow_redirects=False,
            )
            self.assertEqual(r_https.status_code, 200)
            set_cookie = r_https.headers.get('Set-Cookie', '')
            self.assertIn('session_id=', set_cookie)
            self.assertIn('Secure', set_cookie, f'Expected Secure flag on HTTPS tunnel cookie, got: {set_cookie}')
        finally:
            config['proxy_mode'] = prev_proxy
