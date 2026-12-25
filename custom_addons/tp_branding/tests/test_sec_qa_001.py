# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression tests for /web/database/* blocking and Cache-Control/DEV-REVIEW_ headers."""
from odoo.tests import HttpCase, tagged

from odoo.addons.tp_branding.env_info import rewrite_export_content_disposition


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001BrandingDatabaseGuard(HttpCase):

    def test_01_database_management_routes_hard_blocked(self):
        """All /web/database/* endpoints must return 404 even when hit directly."""
        for path in (
            '/web/database',
            '/web/database/manager',
            '/web/database/selector',
            '/web/database/backup',
            '/web/database/drop',
            '/web/database/create',
            '/web/database/duplicate',
            '/web/database/restore',
        ):
            resp = self.url_open(path, allow_redirects=False)
            self.assertEqual(resp.status_code, 404, f'{path} must be hard-blocked with 404')

        post_resp = self.url_open(
            '/web/database/change_password',
            data={'master_pwd': 'probe', 'master_pwd_new': 'probe2'},
            allow_redirects=False,
        )
        self.assertEqual(post_resp.status_code, 404, 'POST /web/database/change_password must be hard-blocked with 404')

    def test_02_raw_attachment_routes_not_prefixed_with_dev_review(self):
        """Raw user uploads on /tp/dossier/download/ and /tp_hr/my_contract/ keep original filenames on DEV."""
        cd = 'attachment; filename="hop-dong.pdf"'
        self.assertEqual(rewrite_export_content_disposition('/tp/dossier/download/12', cd), cd)
        self.assertEqual(rewrite_export_content_disposition('/tp_hr/my_contract/5/file', cd), cd)
        self.assertIn('DEV-REVIEW_bao-cao.xlsx', rewrite_export_content_disposition('/tp_hr/export', 'attachment; filename="bao-cao.xlsx"'))
