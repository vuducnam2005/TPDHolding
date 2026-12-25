# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression test blocking privilege escalation via /web/become."""
import secrets

from odoo import SUPERUSER_ID
from odoo.http.session import session_store
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001BecomeGuard(HttpCase):

    def test_01_web_become_cannot_escalate_session_to_superuser(self):
        """An account in base.group_system (including Business Admin) must never escalate session uid to SUPERUSER_ID via /web/become."""
        pwd = secrets.token_urlsafe(24)
        actor = new_test_user(
            self.env,
            login='secqa001.become.admin',
            password=pwd,
            groups='base.group_user,base.group_system',
        )
        self.authenticate(actor.login, pwd)
        resp = self.url_open('/web/become', allow_redirects=False)
        self.assertEqual(resp.status_code, 403, '/web/become must deny HTTP session elevation to SUPERUSER_ID')
        sid = self.opener.cookies.get('session_id')
        sess = session_store().get(sid, keep_sid=True)
        self.assertNotEqual(sess.uid, SUPERUSER_ID, 'Session uid must never become SUPERUSER_ID')
        self.assertEqual(sess.uid, actor.id)
