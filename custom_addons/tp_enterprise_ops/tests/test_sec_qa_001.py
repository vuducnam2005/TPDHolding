# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 regression tests for AI knowledge sanitization, partner import RPC privacy, avatar context spoofing, and xlsx_safe."""
import base64

from odoo.exceptions import AccessDenied, AccessError, ValidationError
from odoo.models import get_public_method
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.tp_enterprise_ops.models.ai_knowledge import (
    sanitize_reference_text,
    validate_document_bytes_not_html,
)
from odoo.addons.tp_equipment.models.reports import safe_text as equip_safe_text
from odoo.addons.tp_reporting.models.export import safe_cell as report_safe_cell


@tagged('post_install', '-at_install', 'tp_sec_qa_001')
class TestSecQa001EnterpriseOpsAndCrossCutting(TransactionCase):

    def test_01_ai_knowledge_sanitizes_event_attrs_and_rejects_svg(self):
        """sanitize_reference_text must neutralize on*= attributes and validate_document_bytes_not_html must reject SVG."""
        cleaned = sanitize_reference_text('Nội quy onerror=alert(1) onload=test() hợp lệ')
        self.assertNotIn('onerror=', cleaned.lower())
        self.assertNotIn('onload=', cleaned.lower())
        with self.assertRaises(ValidationError):
            validate_document_bytes_not_html(b'<svg xmlns="http://www.w3.org/2000/svg"><text>svg</text></svg>')

    def test_02_partner_import_filesystem_methods_blocked_from_rpc(self):
        """CLI filesystem import helpers on tp.partner.import.batch must be @api.private."""
        staff = new_test_user(self.env, login='secqa001.ops.staff', groups='base.group_user')
        imp_model = self.env['tp.partner.import.batch'].with_user(staff)
        for mname in ('preview_excel_import', 'apply_excel_import', 'preview_excel_bytes', 'apply_excel_bytes'):
            with self.assertRaises((AccessDenied, AccessError, AttributeError)):
                get_public_method(imp_model, mname)

    def test_03_enti_image_sync_context_cannot_bypass_svg_avatar_validation(self):
        """Passing _tp_enti_image_sync=True in RPC context must not bypass raster avatar normalization."""
        staff = new_test_user(self.env, login='secqa001.ops.avatar', groups='base.group_user')
        svg_b64 = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"></svg>').decode()
        with self.assertRaises(ValidationError):
            staff.partner_id.with_user(staff).with_context(_tp_enti_image_sync=True).write({'image_1920': svg_b64})

    def test_04_excel_formula_injection_guards_cover_leading_whitespace_and_tabs(self):
        """All export helpers must escape formulas even when preceded by spaces or tab/CR characters."""
        self.assertTrue(equip_safe_text('  =1+1').startswith("'"))
        self.assertTrue(report_safe_cell('\t=1+1').startswith("'"))
