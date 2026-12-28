"""CRM-002 P1: dashboard RPC — independent counts, owner rule, payload hiding, drill-down."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.tests import tagged

from ..models.dashboard import KPI_KEYS
from ..models.res_partner import directory_domain
from .common import PartnerCommon


@tagged("post_install", "-at_install")
class TestPartnerDashboard(PartnerCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        today = fields.Date.today()
        cls.customer = cls._partner("PT Dash customer", roles=("customer", "investor"), user=cls.leader)
        cls.customer.tp_cooperation_state = "active"
        cls.sub = cls._partner("PT Dash sub", roles=("subcontractor", "supplier"), user=cls.editor)
        cls.sub.tp_cooperation_state = "active"
        cls.consultant = cls._partner("PT Dash consultant", roles=("consultant",), user=cls.editor)
        Doc = cls.env["tp.partner.document"]
        Doc.create([
            {"partner_id": cls.sub.id, "doc_type": "business_license", "expiry_date": today + timedelta(days=10)},
            {"partner_id": cls.sub.id, "doc_type": "business_license", "expiry_date": today - timedelta(days=1)},
            {"partner_id": cls.customer.id, "doc_type": "business_license", "expiry_date": today + timedelta(days=90)},
        ])
        cls.env["mail.activity"].create({
            "res_model_id": cls.env["ir.model"]._get_id("res.partner"), "res_id": cls.sub.id,
            "activity_type_id": cls.env.ref("mail.mail_activity_data_todo").id,
            "summary": "PT overdue", "date_deadline": today - timedelta(days=2), "user_id": cls.editor.id,
        })

    def dash(self, user, **filters):
        return self.env["res.partner"].with_user(user).get_tp_partner_dashboard(filters)

    def cards(self, user, **filters):
        return {c["key"]: c for c in self.dash(user, **filters)["cards"]}

    def test_kpis_match_independent_counts(self):
        cards = self.cards(self.leader, owner="all")
        Partner = self.env["res.partner"].with_user(self.leader)
        base = directory_domain()
        self.assertEqual(cards["total"]["value"], Partner.search_count(base))
        self.assertEqual(cards["total"]["active_count"], Partner.search_count(base & Domain([("tp_cooperation_state", "=", "active")])))
        self.assertEqual(cards["customer"]["value"], Partner.search_count(base & Domain([("tp_partner_role_ids.code", "=", "customer")])))
        self.assertEqual(cards["partner"]["value"], Partner.search_count(
            base & Domain([("tp_partner_role_ids.code", "in", ["general_contractor", "consortium", "supplier", "consultant"])])))
        self.assertEqual(cards["subcontractor"]["value"], Partner.search_count(base & Domain([("tp_partner_role_ids.code", "=", "subcontractor")])))
        self.assertEqual(cards["investor"]["value"], Partner.search_count(base & Domain([("tp_partner_role_ids.code", "=", "investor")])))
        self.assertEqual(cards["attention"]["value"], Partner.search_count(base & Domain([("tp_is_missing_info", "=", True)])))
        # Multi-role overlap: total unique records must NOT equal blind sum of role counts
        role_sum = cards["customer"]["value"] + cards["partner"]["value"] + cards["subcontractor"]["value"] + cards["investor"]["value"]
        self.assertGreater(role_sum, cards["total"]["value"])
        limit = fields.Date.today() + timedelta(days=30)
        docs = self.env["tp.partner.document"].search(
            [("expiry_date", "<=", limit), ("partner_id", "in", Partner.search(base).ids)])
        self.assertEqual(cards["documents"]["value"], len(docs))
        self.assertEqual(cards["documents"]["expired"], len(docs.filtered(lambda d: d.expiry_date < fields.Date.today())))
        self.assertGreaterEqual(cards["activities"]["value"], 1)
        self.assertGreaterEqual(cards["total"]["new_in_period"], 3)

    def test_owner_rule(self):
        self.assertEqual(self.dash(self.leader)["owner_mode"], "all")
        self.assertEqual(self.dash(self.leader, owner="me")["owner_mode"], "me")
        mine = self.cards(self.editor, owner="all")  # editors cannot widen to "Tất cả"
        self.assertEqual(self.dash(self.editor, owner="all")["owner_mode"], "me")
        Partner = self.env["res.partner"].with_user(self.editor)
        self.assertEqual(mine["subcontractor"]["value"], Partner.search_count(
            directory_domain() & Domain([("tp_owner_user_id", "=", self.editor.id), ("tp_partner_role_ids.code", "=", "subcontractor")])))
        self.assertEqual(mine["customer"]["value"], 0)
        self.assertIsNone(self.dash(self.viewer)["owner_mode"])

    def test_filters(self):
        role = self.role["consultant"]
        cards = self.cards(self.leader, role_id=role.id)
        self.assertEqual(cards["partner"]["value"], self.env["res.partner"].search_count(
            directory_domain() & Domain([("tp_partner_role_ids", "in", role.ids)])))
        self.assertEqual(cards["customer"]["value"], 0)
        period = self.dash(self.leader, period="custom", date_from="2026-01-01", date_to="2026-03-31")["period"]
        self.assertEqual((period["date_from"], period["date_to"]), ("2026-01-01", "2026-03-31"))
        with self.assertRaises(UserError):
            self.dash(self.leader, period="custom", date_from="2026-03-01", date_to="2026-01-01")
        self.assertEqual(self.dash(self.leader, period="quarter")["period"]["key"], "quarter")

    def test_viewer_payload_hides_restricted_cards(self):
        with self.assertRaises(AccessError):
            self.dash(self.non_crm_staff)
        payload = self.dash(self.viewer)
        cards = {c["key"]: c for c in payload["cards"]}
        for key in ("total", "customer", "partner", "subcontractor", "investor", "attention"):
            self.assertTrue(cards[key]["access"], key)
            self.assertIsInstance(cards[key]["value"], int)
        for key in ("documents", "activities"):
            self.assertEqual(cards[key], {"key": key, "access": False})
        self.assertEqual(payload["tables"]["documents"], {"access": False})
        self.assertEqual(payload["tables"]["unresolved"], {"access": False})
        self.assertEqual(payload["tables"]["watch"], {"access": False})
        self.assertEqual(payload["rights"], {"editor": False, "manager": False, "create": False, "finance": False})
        text = str(payload)
        for secret in ("value_total", "contract_value", "evaluation", "score", "tax_note"):
            self.assertNotIn(secret, text)

    def test_drilldown_opens_the_counted_domain(self):
        for user in (self.leader, self.editor):
            cards = self.cards(user)
            for key in KPI_KEYS:
                action = self.env["res.partner"].with_user(user).action_tp_partner_open_kpi(key, {})
                count = self.env[action["res_model"]].with_user(user).search_count(action["domain"])
                self.assertEqual(count, cards[key]["value"], (user.login, key))
                self.assertNotIn("path", action)
        with self.assertRaises(AccessError):
            self.env["res.partner"].with_user(self.viewer).action_tp_partner_open_kpi("documents", {})
        with self.assertRaises(UserError):
            self.env["res.partner"].with_user(self.leader).action_tp_partner_open_kpi("pipeline", {})

    def test_role_counts_follow_rights_and_scope(self):
        rows = {r["code"]: r["count"] for r in self.env["res.partner"].with_user(self.viewer).get_tp_partner_role_counts([])}
        self.assertEqual(rows["consultant"], self.env["res.partner"].search_count(
            directory_domain() & Domain([("tp_partner_role_ids.code", "=", "consultant")])))
        scoped = {r["code"]: r["count"] for r in self.env["res.partner"].get_tp_partner_role_counts(
            [("id", "=", self.sub.id)])}
        self.assertEqual((scoped["subcontractor"], scoped["supplier"], scoped["customer"]), (1, 1, 0))

    def test_empty_flag(self):
        self.assertFalse(self.dash(self.leader)["empty"])
