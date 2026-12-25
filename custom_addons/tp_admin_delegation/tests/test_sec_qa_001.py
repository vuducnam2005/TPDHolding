# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression tests for DEC-076 Supreme Admin protection against ir.model.data & ir.cron bypasses."""
from odoo.exceptions import AccessError
from odoo.tests import tagged

from .test_delegation import DelegationCase


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001SupremeProtection(DelegationCase):

    def test_01_delegated_system_admin_cannot_repoint_supreme_xmlids_or_edit_cron_code(self):
        """A delegated system_admin cannot tamper with core security XMLIDs or inject Python code into ir.cron/ir.actions.server."""
        sys_user = self.users[0]
        self.env['tp.admin.delegation'].with_user(self.admin).with_company(self.company)._change(
            sys_user, self.company, 'grant', 'Cấp system_admin kiểm thử bảo vệ tối cao', admin_level='system_admin',
        )
        self.assertTrue(sys_user._tp_is_system_admin(company=self.company))
        self.assertFalse(sys_user._tp_is_supreme_admin())

        # 1. Attempting to repoint or unlink base.user_admin or group_supreme_admin XMLID must fail
        imd_admin = self.env['ir.model.data'].sudo().search([
            ('module', '=', 'base'), ('name', '=', 'user_admin'),
        ], limit=1)
        self.assertTrue(imd_admin)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            imd_admin.with_user(sys_user).write({'res_id': sys_user.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            imd_admin.with_user(sys_user).unlink()

        # 2. Attempting to create/edit Python code in ir.cron or ir.actions.server as delegated system_admin must fail
        autovac = self.env.ref('base.autovacuum_job')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            autovac.with_user(sys_user).write({'code': 'env["res.users"].browse(2).write({"active": False})'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.env['ir.actions.server'].with_user(sys_user).create({
                'name': 'Injected Action',
                'model_id': self.env['ir.model']._get_id('res.users'),
                'state': 'code',
                'code': 'records.write({"active": False})',
            })
