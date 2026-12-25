# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression tests for delegation context spoofing, expense redaction, and SVG upload blocking."""
import io
import secrets
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import HttpCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001RequestSecurity(HttpCase):

    def test_01_delegation_context_spoofing_blocked(self):
        """Passing _tp_delegation_internal=True in context cannot hijack another user's approval delegation."""
        staff = new_test_user(self.env, login='secqa001.req.staff', groups='base.group_user')
        leader = new_test_user(self.env, login='secqa001.req.leader', groups='base.group_user')
        now = fields.Datetime.now()
        del_rec = self.env['tp.request.delegation'].with_user(staff).create({
            'company_id': self.env.company.id,
            'delegator_id': staff.id,
            'delegate_id': leader.id,
            'date_from': now,
            'date_to': now + timedelta(days=3),
            'scope_mode': 'all_permitted',
            'reason': 'Kiểm thử bảo mật ủy quyền',
        })
        with self.assertRaises(AccessError):
            del_rec.with_user(staff).with_context(_tp_delegation_internal=True).write({
                'delegator_id': leader.id,
                'delegate_id': staff.id,
            })

    def test_02_follower_cannot_read_expense_money_in_detail(self):
        """A follower without _tp_can_view_money() must not receive expense amounts or bank notes in detail RPC."""
        owner = new_test_user(self.env, login='secqa001.req.owner', groups='base.group_user')
        approver = new_test_user(self.env, login='secqa001.req.approver', groups='base.group_user')
        follower = new_test_user(self.env, login='secqa001.req.follower', groups='base.group_user')

        exp_type = self.env['tp.request.type'].sudo().search([('handler_kind', '=', 'expense_advance')], limit=1)
        if not exp_type:
            exp_type = self.env['tp.request.type'].sudo().create({
                'name': 'Tạm ứng QA SEC',
                'code': 'SEC_EXP_001',
                'handler_kind': 'expense_advance',
                'category_key': 'finance_cost',
                'company_id': self.env.company.id,
                'allow_approved_amount': True,
            })
        from odoo.addons.tp_request.models.request_common import internal
        req = internal(self.env['tp.request'].with_user(owner)).create({
            'title': 'Đề nghị tạm ứng mật',
            'type_id': exp_type.id,
            'company_id': self.env.company.id,
            'requester_user_id': owner.id,
            'requested_amount': 75000000.0,
            'beneficiary_note': 'STK mật 999988887777',
            'voucher_ref': 'UNC-SECRET-01',
        })
        internal(req).write({
            'approval_state': 'pending',
            'follower_user_ids': [Command.set([follower.id])],
            'all_approver_ids': [Command.set([approver.id])],
        })
        self.assertFalse(req.with_user(follower)._tp_can_view_money())
        detail = self.env['tp.request'].with_user(follower).tp_detail_data(req.id)
        self.assertEqual(detail['expense']['requested_amount'], 0.0)
        self.assertEqual(detail['expense']['beneficiary_note'], '')
        self.assertEqual(detail['expense']['voucher_ref'], '')

    def test_03_svg_upload_rejected_on_request_attachment_endpoint(self):
        """Uploading an SVG payload to /tp_request/attachment/upload must be rejected (HTTP 400)."""
        pwd = secrets.token_urlsafe(24)
        staff = new_test_user(self.env, login='secqa001.req.uploader', password=pwd, groups='base.group_user')
        self.authenticate(staff.login, pwd)
        svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg"><text>benign svg check</text></svg>'
        csrf = self.csrf_token()
        resp = self.url_open(
            '/tp_request/attachment/upload',
            data={'csrf_token': csrf},
            files={'file': ('diagram.svg', io.BytesIO(svg_bytes), 'image/svg+xml')},
        )
        self.assertEqual(resp.status_code, 400, 'SVG upload must be rejected to prevent inline Stored XSS')
        self.assertIn('SVG', resp.text)
