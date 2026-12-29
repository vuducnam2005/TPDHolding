"""CRM-002 P1: directory on res.partner (roles, code, membership, rights, history, menus)."""
import psycopg2

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tools import mute_logger

from ..models.res_partner import directory_domain
from .common import DIRECTORY, PartnerCommon


@tagged("post_install", "-at_install")
class TestPartnerDirectory(PartnerCommon):

    def test_roles_are_many_to_many(self):
        partner = self._partner("PT Multi role", roles=("customer", "subcontractor", "supplier"))
        self.assertEqual(len(partner.tp_partner_role_ids), 3)
        other = self._partner("PT Second customer", roles=("customer",))
        customers = self.env["res.partner"].search([("tp_partner_role_ids", "in", self.role["customer"].ids)])
        self.assertIn(partner, customers)
        self.assertIn(other, customers)
        subcontractors = self.env["res.partner"].search([("tp_partner_role_ids", "in", self.role["subcontractor"].ids)])
        self.assertIn(partner, subcontractors)
        self.assertNotIn(other, subcontractors)
        self.assertEqual(len(self.role), 7)
        self.assertEqual(self.role["customer"].name, "Khách hàng")
        self.assertEqual(self.role["investor"].name, "Chủ đầu tư")
        # Multi-role customer + investor stays on ONE res.partner without duplication
        both = self._partner("Ban Quản lý dự án Mỹ Thuận (test)", roles=("customer", "investor"))
        self.assertEqual(set(both.tp_partner_role_ids.mapped("code")), {"customer", "investor"})
        # Accent-insensitive Vietnamese search via tp_search_query
        found = self.env["res.partner"].search([("tp_search_query", "ilike", "My Thuan")])
        self.assertIn(both, found)

    def test_codes_are_sequential_and_only_on_top_level(self):
        first = self._partner("PT Code A")
        second = self._partner("PT Code B")
        self.assertRegex(first.tp_partner_code, r"^DT-\d{4,}$")
        self.assertEqual(int(second.tp_partner_code[3:]), int(first.tp_partner_code[3:]) + 1)
        contact = self.env["res.partner"].with_context(**DIRECTORY).create({"name": "PT Contact", "parent_id": first.id})
        self.assertFalse(contact.tp_partner_code)
        plain = self.env["res.partner"].create({"name": "PT Unregistered"})
        self.assertFalse(plain.tp_partner_code)
        plain.tp_partner_role_ids = [(4, self.role["supplier"].id)]
        self.assertTrue(plain.tp_partner_code)
        self.assertEqual(first.tp_owner_user_id, self.env.user)
        # The web form sends False for an empty owner: the creator still becomes the owner.
        empty_owner = self._partner("PT Empty owner", user=self.editor, tp_owner_user_id=False)
        self.assertEqual(empty_owner.tp_owner_user_id, self.editor)
        with self.assertRaises(psycopg2.IntegrityError), mute_logger("odoo.sql_db"), self.cr.savepoint():
            second.sudo().tp_partner_code = first.tp_partner_code
            second.flush_recordset()

    def test_directory_contains_no_users_employees_or_companies(self):
        directory = self.env["res.partner"].search(directory_domain())
        self.assertNotIn(self.editor.partner_id, directory)
        self.assertNotIn(self.company.partner_id, directory)
        employee = self.env["hr.employee"].create({"name": "PT Synthetic employee", "company_id": self.company.id})
        self.assertTrue(employee.work_contact_id)
        self.assertTrue(employee.work_contact_id.tp_is_internal)
        for internal in (self.editor.partner_id, self.company.partner_id, employee.work_contact_id):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                internal.tp_partner_role_ids = [(4, self.role["customer"].id)]
        partner = self._partner("PT External")
        self.assertIn(partner, self.env["res.partner"].search(directory_domain()))
        self.assertFalse(partner.tp_is_internal)

    def test_blacklist_needs_reason_and_leader(self):
        partner = self._partner("PT Blacklist", user=self.editor)
        with self.assertRaises(AccessError):
            partner.with_user(self.editor).write({"tp_cooperation_state": "blacklisted", "tp_blacklist_reason": "x"})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            partner.with_user(self.leader).write({"tp_cooperation_state": "blacklisted"})
        partner.with_user(self.leader).write({"tp_cooperation_state": "blacklisted", "tp_blacklist_reason": "Vi phạm an toàn"})
        self.assertEqual(partner.tp_cooperation_state, "blacklisted")
        with self.assertRaises(AccessError):
            partner.with_user(self.editor).write({"tp_cooperation_state": "active"})
        with self.assertRaises(AccessError):
            self._partner("PT Direct blacklist", user=self.editor,
                          tp_cooperation_state="blacklisted", tp_blacklist_reason="x")
        # Editors still change the ordinary states.
        other = self._partner("PT Suspend", user=self.editor)
        other.with_user(self.editor).tp_cooperation_state = "suspended"
        self.assertEqual(other.tp_cooperation_state, "suspended")

    def test_permission_matrix(self):
        partner = self._partner("PT Matrix")
        # Viewer: reads the directory, creates and edits nothing.
        self.assertEqual(partner.with_user(self.viewer).read(["name"])[0]["name"], "PT Matrix")
        with self.assertRaises(AccessError):
            self._partner("PT Viewer create", user=self.viewer)
        with self.assertRaises(AccessError):
            partner.with_user(self.viewer).write({"name": "changed"})
        # Sales and KH-KD staff create and edit (KH-KD heads included, see _kd_head_contact_guard).
        for user in (self.editor, self.kd_staff):
            created = self._partner(f"PT {user.login}", user=user)
            created.with_user(user).write({"comment": "ok"})
            self.env["res.partner"].with_user(user).with_context(**DIRECTORY).create(
                {"name": f"Contact {user.login}", "parent_id": created.id})
        self.assertTrue(self.kd_staff.has_group("tp_partner.group_partner_editor"))
        self.assertFalse(self.viewer.has_group("tp_partner.group_partner_editor"))
        self.assertTrue(self.leader.has_group("tp_partner.group_partner_manager"))
        self.assertFalse(self.editor.has_group("tp_partner.group_partner_manager"))
        # Roles are configured by administrators only.
        with self.assertRaises(AccessError):
            self.Role.with_user(self.leader).create({"name": "X", "code": "x_leader"})
        self.assertEqual(partner.with_user(self.viewer).tp_can_edit_directory, False)
        self.assertEqual(partner.with_user(self.leader).tp_can_manage_directory, True)

    def test_partner_with_history_is_archived_not_deleted(self):
        partner = self._partner("PT With contract")
        self.contract_a.partner_id = partner
        with self.assertRaises(UserError), self.cr.savepoint():
            partner.unlink()
        partner.with_user(self.editor).action_tp_partner_archive()
        self.assertFalse(partner.active)
        partner.with_user(self.editor).action_tp_partner_unarchive()
        self.assertTrue(partner.active)
        participant = self._partner("PT With project")
        self.project_b.partner_id = participant
        with self.assertRaises(UserError), self.cr.savepoint():
            participant.with_user(self.leader).unlink()
        unused = self._partner("PT Unused")
        with self.assertRaises(AccessError), self.cr.savepoint():
            unused.with_user(self.editor).unlink()
        unused.with_user(self.leader).unlink()
        self.assertFalse(unused.exists())

    def test_counts_come_from_projects_and_contracts(self):
        partner = self._partner("PT Counts")
        self.contract_a.partner_id = partner
        self.contract_b.partner_id = partner
        self.project_a.partner_id = partner
        partner.invalidate_recordset()
        self.assertEqual(partner.tp_contract_count, 2)
        self.assertEqual(partner.tp_project_count, 2)  # project_a counted once
        # Read with the user's rights: a reader assigned to project_a only sees that contract.
        as_reader = partner.with_user(self.reader)
        self.assertEqual(as_reader.tp_contract_count, 1)
        self.assertEqual(as_reader.tp_project_count, 1)

    def test_contract_value_needs_financial_grant(self):
        partner = self._partner("PT Value")
        self.contract_a.partner_id = partner
        as_reader = partner.with_user(self.reader)
        self.assertFalse(as_reader.tp_can_read_finance)
        self.assertEqual(as_reader.tp_contract_value, 0)
        as_finance = partner.with_user(self.finance_a)
        self.assertTrue(as_finance.tp_can_read_finance)
        revision, _warnings = self.contract_a.with_user(self.finance_a)._effective_revision(fields.Date.today())
        expected = revision._amount_summary()["value"]
        self.assertIsNotNone(expected)
        self.assertAlmostEqual(as_finance.tp_contract_value, float(expected))

    def test_register_existing_partners_from_contracts(self):
        outsider = self.env["res.partner"].create({"name": "PT Legacy owner", "is_company": True})
        self.contract_b.partner_id = outsider
        ids = self.env["res.partner"]._tp_partner_register_existing()
        self.assertIn(outsider.id, ids)
        self.assertTrue(outsider.tp_partner_code)
        self.assertIn(self.role["customer"], outsider.tp_partner_role_ids)
        self.assertEqual(outsider.tp_cooperation_state, "active")
        code = outsider.tp_partner_code
        self.env["res.partner"]._tp_partner_register_existing()  # idempotent
        self.assertEqual(outsider.tp_partner_code, code)

        outsider_sub = self.env["res.partner"].create({"name": "PT Legacy subcontractor", "is_company": True})
        self.env["tp.contract"].create({
            "code": "HD-SUB-REG",
            "name": "Subcontract Reg",
            "project_id": self.project_a.id,
            "partner_id": outsider_sub.id,
            "contract_type": "subcontractor",
            "currency_id": self.currency.id,
        })
        self.env["res.partner"]._tp_partner_register_existing()
        self.assertIn(self.role["subcontractor"], outsider_sub.tp_partner_role_ids)
        self.assertNotIn(self.role["investor"], outsider_sub.tp_partner_role_ids)

    def test_sensitive_fields_and_unrated_display(self):
        sub = self._partner("PT Sensitive Sub", roles=("subcontractor",), user=self.editor, tp_tax_note="Hóa đơn VAT riêng")
        self.assertEqual(sub.with_user(self.editor).tp_tax_note, "Hóa đơn VAT riêng")
        self.assertEqual(sub.with_user(self.editor).tp_evaluation_display, "Chưa đánh giá")
        with self.assertRaises(AccessError), self.cr.savepoint():
            sub.with_user(self.viewer).read(["tp_tax_note"])
        with self.assertRaises(AccessError), self.cr.savepoint():
            sub.with_user(self.viewer).read(["tp_evaluation_display"])

    def test_app_menus_have_no_pipeline(self):
        root = self.env.ref("crm.crm_menu_root")
        self.assertEqual(root.with_context(lang="vi_VN").name, "CRM")
        self.assertEqual(root.action, self.env.ref("tp_partner.action_dashboard"))

        def visible(user):
            menus = self.env["ir.ui.menu"].with_user(user).search([("id", "child_of", root.id)])
            return {m.get_external_id()[m.id] for m in menus._filter_visible_menus()}

        non_crm, viewer, editor, leader, admin = (
            visible(self.non_crm_staff), visible(self.viewer), visible(self.editor), visible(self.leader), visible(self.env.ref("base.user_admin"))
        )
        self.assertNotIn("crm.crm_menu_root", non_crm)
        self.assertIn("crm.crm_menu_root", viewer)
        for m in (
            "tp_partner.menu_partners_all",
            "tp_partner.menu_partners_customer",
            "tp_partner.menu_partners_collaborators",
            "tp_partner.menu_partners_subcontractor",
            "tp_partner.menu_partners_investor",
            "tp_partner.menu_contacts",
        ):
            self.assertIn(m, viewer, m)
        self.assertNotIn("tp_partner.menu_partners_contractor", admin)
        self.assertNotIn("tp_partner.menu_partners_supplier", admin)
        self.assertNotIn("tp_partner.menu_documents", viewer)
        self.assertIn("tp_partner.menu_documents", editor)
        self.assertNotIn("tp_partner.menu_import_batches", viewer)
        self.assertNotIn("tp_partner.menu_import_batches", editor)
        self.assertIn("tp_partner.menu_import_batches", leader)
        self.assertIn("tp_partner.menu_import_unresolved", leader)
        self.assertNotIn("tp_partner.menu_roles", editor)
        self.assertIn("tp_partner.menu_roles", admin)
        for names in (viewer, editor, leader, admin):
            self.assertFalse({n for n in names if not n.startswith("tp_partner.") and n not in ("crm.crm_menu_root", "tp_hr_bank.menu_tp_bank")}, names)
        menus = self.env["ir.ui.menu"].search([("id", "child_of", root.id)])._filter_visible_menus()
        models = {m.action.res_model for m in menus if m.action and m.action._name == "ir.actions.act_window"}
        self.assertNotIn("crm.lead", models)
