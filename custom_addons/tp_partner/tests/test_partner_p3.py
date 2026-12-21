"""CRM-002 P3: dashboard charts, tables, recent activity, segment drill-down, reports and Home card."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.tests import tagged

from ..models.res_partner import directory_domain
from .common import PartnerCommon


@tagged("post_install", "-at_install")
class TestPartnerP3(PartnerCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        today = fields.Date.today()
        cls.design = cls.env.ref("tp_partner.specialty_design")
        cls.survey = cls.env.ref("tp_partner.specialty_survey")
        cls.province = cls.env["res.country.state"].search([("country_id.code", "=", "VN")], limit=1)
        cls.good = cls._partner("PT3 Good sub", roles=("subcontractor",), user=cls.editor,
                                tp_specialty_ids=[(6, 0, cls.design.ids)], state_id=cls.province.id)
        cls.weak = cls._partner("PT3 Weak sub", roles=("subcontractor",), user=cls.editor,
                                tp_specialty_ids=[(6, 0, (cls.design | cls.survey).ids)])
        cls.banned = cls._partner("PT3 Banned sub", roles=("subcontractor",), user=cls.leader)
        cls.banned.with_user(cls.leader).write({"tp_cooperation_state": "blacklisted",
                                                "tp_blacklist_reason": "PT3 vi phạm an toàn"})
        cls.client = cls._partner("PT3 Client", roles=("customer",), user=cls.leader, state_id=cls.province.id)
        Evaluation = cls.env["tp.partner.evaluation"].with_user(cls.leader)
        Evaluation.create({"partner_id": cls.good.id, "project_id": cls.project_a.id, "score_quality": "5",
                           "score_schedule": "4", "score_safety": "4", "score_cooperation": "5"})
        Evaluation.create({"partner_id": cls.weak.id, "score_quality": "2", "score_schedule": "2",
                           "score_safety": "3", "score_cooperation": "2"})
        cls.doc = cls.env["tp.partner.document"].create({
            "partner_id": cls.weak.id, "doc_type": "insurance", "number": "PT3-BH",
            "expiry_date": today + timedelta(days=7)})

    def dash(self, user, **filters):
        return self.env["res.partner"].with_user(user).get_tp_partner_dashboard(filters)

    def mine(self, rows, key="id"):
        ours = (self.good | self.weak | self.banned | self.client).ids
        return [r for r in rows if r[key] in ours]

    # ------------------------------------------------------------------ charts
    def test_charts_match_independent_counts(self):
        data = self.dash(self.leader)
        Partner = self.env["res.partner"].with_user(self.leader)
        scope = directory_domain()
        role_share = {p["id"]: p["value"] for p in data["charts"]["roles"]["parts"]}
        for code, role in self.role.items():
            self.assertEqual(role_share[role.id], Partner.search_count(scope & Domain("tp_partner_role_ids", "in", role.ids)), code)
        self.assertEqual(data["charts"]["roles"]["total"], Partner.search_count(scope))

        specialties = {r["id"]: r for r in data["charts"]["specialties"]["rows"]}
        subs = scope & Domain("tp_partner_role_ids.code", "=", "subcontractor")
        self.assertEqual(specialties[self.design.id]["value"],
                         Partner.search_count(subs & Domain("tp_specialty_ids", "in", self.design.ids)))
        self.assertIn("avg_score", specialties[self.design.id])

        provinces = {r["id"]: r["value"] for r in data["charts"]["provinces"]["rows"]}
        self.assertEqual(provinces.get(self.province.id),
                         Partner.search_count(scope & Domain("state_id", "=", self.province.id)))
        self.assertLessEqual(len(data["charts"]["provinces"]["rows"]), 10)

        monthly = data["charts"]["monthly"]
        self.assertEqual(len(monthly["months"]), 12)
        self.assertEqual(monthly["months"][-1]["key"], fields.Date.today().strftime("%Y-%m"))
        # This month includes every partner created in this test.
        self.assertGreaterEqual(monthly["totals"][-1], 4)
        sub_series = next(s for s in monthly["series"] if s["id"] == self.role["subcontractor"].id)
        self.assertGreaterEqual(sub_series["values"][-1], 3)

    def test_specialty_filter(self):
        data = self.dash(self.leader, specialty_id=self.survey.id)
        active = {c["key"]: c for c in data["cards"]}
        expected = self.env["res.partner"].with_user(self.leader).search_count(
            directory_domain() & Domain("tp_specialty_ids", "in", self.survey.ids)
            & Domain("tp_partner_role_ids.code", "=", "subcontractor"))
        self.assertEqual(active["subcontractor"]["value"], expected)
        self.assertEqual(data["charts"]["roles"]["total"], self.env["res.partner"].with_user(self.leader).search_count(
            directory_domain() & Domain("tp_specialty_ids", "in", self.survey.ids)))

    # ------------------------------------------------------------------ rights in the payload
    def test_viewer_payload_has_no_evaluation_or_money(self):
        data = self.dash(self.viewer)
        sub = next(c for c in data["cards"] if c["key"] == "subcontractor")
        self.assertNotIn("avg_score", sub)
        self.assertFalse(data["charts"]["specialties"]["rated"])
        for row in data["charts"]["specialties"]["rows"]:
            self.assertNotIn("avg_score", row)
        self.assertEqual(data["tables"]["watch"], {"access": False})
        self.assertEqual(data["tables"]["documents"], {"access": False})
        self.assertEqual(data["tables"]["unresolved"], {"access": False})
        self.assertFalse(data["tables"]["top"]["finance"])
        for row in data["tables"]["top"]["rows"]:
            self.assertNotIn("value", row)
        self.assertFalse({e["kind"] for e in data["recent"]} & {"evaluation", "document"})
        # An editor (KH-KD) sees scores and documents but not the leaders' watch / unresolved tables.
        editor = self.dash(self.editor)
        self.assertTrue(editor["charts"]["specialties"]["rated"])
        self.assertTrue(editor["tables"]["documents"]["access"])
        self.assertEqual(editor["tables"]["watch"], {"access": False})
        self.assertEqual(editor["tables"]["unresolved"], {"access": False})

    def test_contract_value_only_with_financial_grant(self):
        self.project_a.sudo().write({"partner_id": self.client.id})
        # reader: reads project A, no financial grant; finance_a: financial.read on project A.
        for user, finance in ((self.finance_a, True), (self.reader, False)):
            top = self.dash(user)["tables"]["top"]
            self.assertEqual(top["finance"], finance, user.login)
            rows = self.mine(top["rows"])
            self.assertTrue(rows, user.login)
            self.assertEqual("value" in rows[0], finance, user.login)

    # ------------------------------------------------------------------ tables
    def test_watch_and_document_tables(self):
        data = self.dash(self.leader)
        watch = {r["id"]: r for r in data["tables"]["watch"]["rows"]}
        total = data["tables"]["watch"]["total"]
        self.assertGreaterEqual(total, 2)
        if total <= 5:
            self.assertIn(self.weak.id, watch)
            self.assertIn(self.banned.id, watch)
            self.assertNotIn(self.good.id, watch)
            self.assertEqual(watch[self.banned.id]["reason"], "PT3 vi phạm an toàn")
            self.assertAlmostEqual(watch[self.weak.id]["score"], 2.25)
        action = self.env["res.partner"].with_user(self.leader).action_tp_partner_open_segment("watch", False, {})
        found = self.env["res.partner"].with_user(self.leader).search(action["domain"])
        self.assertEqual(len(found), total)
        self.assertTrue((self.weak | self.banned) <= found)
        self.assertNotIn(self.good, found)
        with self.assertRaises(AccessError):
            self.env["res.partner"].with_user(self.editor).action_tp_partner_open_segment("watch", False, {})

        docs = data["tables"]["documents"]
        self.assertEqual(docs["total"], self.env["tp.partner.document"].with_user(self.leader).search_count(
            [("partner_id", "any", directory_domain()), ("expiry_date", "!=", False),
             ("expiry_date", "<=", fields.Date.today() + timedelta(days=30))]))
        self.assertLessEqual(len(docs["rows"]), 5)

    def test_recent_activity(self):
        self.weak.with_user(self.leader).tp_cooperation_state = "suspended"
        self.env.flush_all()
        self.cr.flush()  # runs the tracking that writes the chatter line
        recent = self.dash(self.leader)["recent"]
        self.assertLessEqual(len(recent), 10)
        state = [e for e in recent if e["kind"] == "state" and e["partner_id"] == self.weak.id]
        self.assertTrue(state, recent)
        self.assertIn("Tạm ngưng", state[0]["text"])
        self.assertEqual(state[0]["user"], self.leader.name)
        for event in recent:
            self.assertTrue(event["date"])
        # The viewer sees state changes and new partners, never evaluations or documents.
        viewer = self.dash(self.viewer)["recent"]
        self.assertTrue(any(e["kind"] == "state" and e["partner_id"] == self.weak.id for e in viewer))

    # ------------------------------------------------------------------ drill-down
    def test_segments_open_the_counted_domain(self):
        Partner = self.env["res.partner"].with_user(self.leader)
        data = self.dash(self.leader)
        cases = [("role", self.role["subcontractor"].id,
                  {p["id"]: p["value"] for p in data["charts"]["roles"]["parts"]}[self.role["subcontractor"].id]),
                 ("specialty", self.design.id,
                  {r["id"]: r["value"] for r in data["charts"]["specialties"]["rows"]}[self.design.id]),
                 ("province", self.province.id,
                  {r["id"]: r["value"] for r in data["charts"]["provinces"]["rows"]}[self.province.id])]
        for kind, value, count in cases:
            action = Partner.action_tp_partner_open_segment(kind, value, {})
            self.assertEqual(action["res_model"], "res.partner", kind)
            self.assertEqual(Partner.search_count(action["domain"]), count, kind)
        with self.assertRaises(UserError):
            Partner.action_tp_partner_open_segment("pipeline", 1, {})
        record = Partner.action_tp_partner_open_record(self.good.id)
        self.assertEqual(record["res_id"], self.good.id)
        with self.assertRaises(UserError):
            Partner.action_tp_partner_open_record(self.leader.partner_id.id)

    # ------------------------------------------------------------------ reports
    def test_report_menus_and_measures(self):
        group = self.env.ref("tp_partner.group_partner_manager")
        for xmlid in ("menu_group_reports", "menu_report_partners", "menu_report_evaluations"):
            self.assertEqual(self.env.ref(f"tp_partner.{xmlid}").group_ids, group, xmlid)
        evaluation = self.good.tp_evaluation_ids
        self.assertEqual((evaluation.value_quality, evaluation.value_schedule, evaluation.value_safety,
                          evaluation.value_cooperation), (5.0, 4.0, 4.0, 5.0))
        rows = self.env["tp.partner.evaluation"].with_user(self.leader)._read_group(
            [("partner_id", "in", (self.good | self.weak).ids)], [], ["score:avg", "value_quality:avg"])
        self.assertAlmostEqual(rows[0][0], (4.5 + 2.25) / 2)
        self.assertAlmostEqual(rows[0][1], 3.5)
        # Grouping the directory by its many2many dimensions works for the pivot.
        self.env["res.partner"].with_user(self.leader)._read_group(
            directory_domain(), ["tp_partner_role_ids", "tp_specialty_ids"], ["__count"])
        for xmlid in ("action_report_partners", "action_report_evaluations"):
            action = self.env.ref(f"tp_partner.{xmlid}")
            self.assertTrue(action.view_mode.startswith("pivot,graph"), xmlid)

    # ------------------------------------------------------------------ Home card removed
    def test_home_card_removed_from_top_kpi_strip(self):
        """Top Home KPI strip must not inject the 'Đối tác' card; directory stays in Apps/Sidebar."""
        Users = self.env["res.users"]
        for user in (self.viewer, self.editor, self.leader):
            cards = Users.with_user(user)._tp_home_extra_cards(user, self.company)
            self.assertFalse([c for c in cards if c["key"] == "partners"], user.login)
        root_menu = self.env.ref("crm.crm_menu_root")
        self.assertEqual(root_menu.action, self.env.ref("tp_partner.action_dashboard"))
