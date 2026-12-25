# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression tests for private calendar attachment IDOR and operation_token RPC privacy."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessDenied, AccessError
from odoo.models import get_public_method
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001PersonalToolsSecurity(TransactionCase):

    def test_01_private_calendar_event_attachments_isolated_from_colleagues(self):
        """Colleagues must not discover or read ir.attachment belonging to another user's private calendar.event."""
        owner = new_test_user(self.env, login='secqa001.cal.owner', groups='base.group_user')
        other = new_test_user(self.env, login='secqa001.cal.other', groups='base.group_user')
        start = fields.Datetime.now() + timedelta(days=1)
        ev = self.env['calendar.event'].with_user(owner).create({
            'name': 'Lịch khám riêng tư',
            'start': start,
            'stop': start + timedelta(hours=1),
            'privacy': 'private',
            'user_id': owner.id,
        })
        att = self.env['ir.attachment'].with_user(owner).create({
            'name': 'ho-so-ca-nhan.pdf',
            'raw': b'%PDF-1.4 private content',
            'mimetype': 'application/pdf',
            'res_model': 'calendar.event',
            'res_id': ev.id,
        })
        # Owner can read their own attachment
        self.assertEqual(att.with_user(owner).name, 'ho-so-ca-nhan.pdf')
        # Colleague cannot find it via search or read its content
        found = self.env['ir.attachment'].with_user(other).search([
            ('res_model', '=', 'calendar.event'), ('res_id', '=', ev.id),
        ])
        self.assertFalse(found, 'Private calendar event attachments must not appear in colleague search')
        with self.assertRaises(AccessError):
            att.with_user(other).check_access('read')

    def test_02_operation_token_internal_methods_private(self):
        """TpPersonalOperationLog internal helpers must not be callable over call_kw."""
        staff = new_test_user(self.env, login='secqa001.cal.staff', groups='base.group_user')
        op_model = self.env['tp.personal.operation.log'].with_user(staff)
        for mname in ('acquire_or_replay', 'record_success', 'compute_fingerprint'):
            with self.assertRaises((AccessDenied, AccessError, AttributeError)):
                get_public_method(op_model, mname)
