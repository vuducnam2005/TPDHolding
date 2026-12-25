# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression tests for Device Gateway RPC isolation, rule context spoofing, and Supreme attendance guard."""
from odoo import fields
from odoo.exceptions import AccessDenied, AccessError, UserError
from odoo.models import get_public_method
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001AttendanceSecurity(TransactionCase):

    def test_01_gateway_ingestion_methods_blocked_from_public_rpc(self):
        """Internal Device Gateway callbacks must be @api.private and rejected by call_kw / get_public_method."""
        staff = new_test_user(self.env, login='secqa001.att.staff', groups='base.group_user')
        source_model = self.env['tp.hr.attendance.source'].with_user(staff)
        face_model = self.env['tp.hr.attendance.face.profile'].with_user(staff)

        for model, method_name in (
            (source_model, 'tp_receive_gateway_heartbeat'),
            (source_model, 'tp_ingest_gateway_payload'),
            (source_model, 'tp_ingest_gateway_events'),
            (face_model, 'tp_receive_gateway_command_results'),
            (face_model, 'tp_receive_gateway_device_data'),
        ):
            with self.assertRaises((AccessDenied, AccessError, AttributeError), msg=f'{method_name} must not be callable via RPC'):
                get_public_method(model, method_name)

    def test_02_rule_reset_context_cannot_be_spoofed(self):
        """Passing context={'_tp_rule_reset': True} must not allow editing a confirmed attendance rule."""
        hr_mgr = new_test_user(
            self.env,
            login='secqa001.att.hrmgr',
            groups='base.group_user,hr.group_hr_user,hr.group_hr_manager',
        )
        rule = self.env['tp.hr.attendance.rule'].with_user(hr_mgr).create({
            'name': 'Quy tắc QA SEC-001',
            'company_id': self.env.company.id,
            'date_from': fields.Date.from_string('2099-01-01'),
            'date_to': fields.Date.from_string('2099-01-31'),
        })
        rule.with_user(hr_mgr).action_confirm()
        self.assertEqual(rule.state, 'confirmed')
        with self.assertRaises(UserError):
            rule.with_user(hr_mgr).with_context(_tp_rule_reset=True).write({'standard_hours': 4.0})
