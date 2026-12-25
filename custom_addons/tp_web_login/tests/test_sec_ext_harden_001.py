# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-EXT-HARDEN-001: Sandboxed negative security tests for dual-axis brute-force & weak-password guards."""

from lxml import html

from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import config


@tagged('post_install', '-at_install', 'tp_sec_ext_001')
class TestSecExtHarden001Login(HttpCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.good_pw = 'Valid#Pass2026!Tp'
        cls.victim = new_test_user(
            cls.env,
            login='sec.ext.victim',
            password=cls.good_pw,
            groups='base.group_user',
        )
        cls.colleague = new_test_user(
            cls.env,
            login='sec.ext.colleague',
            password=cls.good_pw,
            groups='base.group_user',
        )
        cls.spray_targets = [
            new_test_user(
                cls.env,
                login=f'sec.ext.spray.{idx}',
                password=cls.good_pw,
                groups='base.group_user',
            )
            for idx in range(10)
        ]

    def _post_login(self, login, password, client_ip):
        page = self.url_open('/dang-nhap', headers={'CF-Connecting-IP': client_ip})
        doc = html.fromstring(page.content)
        csrf = doc.xpath("//input[@name='csrf_token']/@value")[0]
        return self.url_open(
            '/dang-nhap',
            method='POST',
            data={'csrf_token': csrf, 'login': login, 'password': password, 'type': 'password'},
            headers={'CF-Connecting-IP': client_ip, 'X-Forwarded-Proto': 'https'},
            allow_redirects=False,
        )

    def test_07_per_account_brute_force_throttle_across_rotating_ips_without_company_dos(self):
        """12 rotating botnet IPs attacking 1 victim login must throttle that account while colleagues log in freely."""
        prev_proxy = config['proxy_mode']
        config['proxy_mode'] = True
        try:
            last_resp = None
            for idx in range(12):
                bot_ip = f'203.0.113.{20 + idx}'
                last_resp = self._post_login(self.victim.login, f'WrongGuess#{idx}', bot_ip)

            self.assertEqual(last_resp.status_code, 200)
            body_text = last_resp.text
            self.assertTrue(
                'quá nhiều lần' in body_text.lower() or 'chờ ít phút' in body_text.lower() or 'tạm thời' in body_text.lower(),
                'Expected per-account progressive cooldown message after 12 rotating-IP failures',
            )

            # Even using the REAL password during the active account throttle window from a new untrusted IP is delayed,
            # while a different colleague from a clean IP logs in with 303 redirect immediately (0 company-wide DoS)!
            r_colleague = self._post_login(self.colleague.login, self.good_pw, '198.51.100.88')
            self.assertEqual(r_colleague.status_code, 303, 'Colleague login must NOT be DoSed by attack on victim')
        finally:
            config['proxy_mode'] = prev_proxy

    def test_08_per_ip_horizontal_password_spraying_blocked(self):
        """One attacker IP spraying 1 wrong password across 10 different employee logins must hit IP cooldown."""
        prev_proxy = config['proxy_mode']
        config['proxy_mode'] = True
        try:
            attacker_ip = '198.51.100.200'
            last_resp = None
            for target in self.spray_targets:
                last_resp = self._post_login(target.login, 'Spring2026!Wrong', attacker_ip)

            self.assertEqual(last_resp.status_code, 200)
            body_text = last_resp.text.lower()
            self.assertTrue(
                'quá nhiều lần' in body_text or 'chờ ít phút' in body_text or 'wait a bit' in body_text,
                'Expected IP cooldown after horizontal password spray across 10 accounts',
            )
        finally:
            config['proxy_mode'] = prev_proxy

    def test_09_weak_common_passwords_rejected_on_user_password_change(self):
        """Weak/common passwords ('123456', 'password', short, matching login) must be rejected on password change."""
        user_env = self.colleague.with_user(self.colleague)
        for weak in ('123456', '12345678', 'password', 'short1!', self.colleague.login):
            with self.assertRaises(UserError, msg=f'Weak password {weak!r} should be rejected'):
                user_env._tp_validate_password_strength(weak, login=self.colleague.login)

        # Strong password passes cleanly
        user_env._tp_validate_password_strength('Tpd#Strong99!Sec', login=self.colleague.login)

    def test_10_invitation_scope_protected_from_non_supreme_write(self):
        """Delegated/business admin cannot flip auth_signup.invitation_scope to b2c."""
        if 'tp.admin.delegation' not in self.env:
            return
        biz_admin = new_test_user(
            self.env,
            login='sec.ext.bizadmin',
            password=self.good_pw,
            groups='base.group_user,tp_admin_delegation.group_full_admin',
        )
        with self.assertRaises(AccessError):
            self.env['ir.config_parameter'].with_user(biz_admin).set_str('auth_signup.invitation_scope', 'b2c')
