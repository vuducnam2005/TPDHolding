"""CRM-002 P2: specialty, region, expiry reminder cron, evaluations, subcontracts, follow-up menus."""
from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import PartnerCommon


@tagged("post_install", "-at_install")
class TestPartnerP2(PartnerCommon):

    def _todo(self, partner, user):
        return self.env["mail.activity"].search([
            ("res_model", "=", "res.partner"), ("res_id", "=", partner.id), ("user_id", "=", user.id),
            ("activity_type_id", "=", self.env.ref("mail.mail_activity_data_todo").id),
        ])

    def test_specialty_catalogue_and_region(self):
        names = self.env["tp.partner.specialty"].search([]).mapped("name")
        for name in ("Khảo sát", "Thiết kế", "Thẩm tra", "Giám sát", "Tư vấn QLDA"):
            self.assertIn(name, names)
        design = self.env.ref("tp_partner.specialty_design")
        survey = self.env.ref("tp_partner.specialty_survey")
        hanoi = self.env["res.country.state"].search([("country_id.code", "=", "VN")], limit=2)
        partner = self._partner(
            "PT Specialist", roles=("subcontractor",), user=self.editor,
            tp_specialty_ids=[(6, 0, (design | survey).ids)], tp_region_state_ids=[(6, 0, hanoi.ids)])
        self.assertEqual(partner.tp_specialty_ids, design | survey)
        self.assertEqual(partner.tp_region_state_ids, hanoi)
        found = self.env["res.partner"].with_user(self.viewer).search([("tp_specialty_ids", "in", design.ids)])
        self.assertIn(partner, found)
        # The catalogue is admin configuration: KH-KD reads it, cannot add to it.
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env["tp.partner.specialty"].with_user(self.editor).create({"name": "PT Synthetic specialty"})

    def test_expiry_reminder_cron(self):
        today = fields.Date.today()
        partner = self._partner("PT Reminded", roles=("subcontractor",), user=self.editor)
        no_owner = self._partner("PT No owner", roles=("supplier",), user=self.editor)
        no_owner.tp_owner_user_id = False
        Doc = self.env["tp.partner.document"]
        soon = Doc.create({"partner_id": partner.id, "doc_type": "construction_capability", "number": "CC-01",
                           "expiry_date": today + timedelta(days=10)})
        expired = Doc.create({"partner_id": partner.id, "doc_type": "insurance", "expiry_date": today - timedelta(days=3)})
        later = Doc.create({"partner_id": partner.id, "doc_type": "iso", "expiry_date": today + timedelta(days=60)})
        orphan = Doc.create({"partner_id": no_owner.id, "doc_type": "iso", "expiry_date": today + timedelta(days=5)})
        Doc.create({"partner_id": partner.id, "doc_type": "other"})  # no expiry: never reminded

        mine = partner | no_owner  # the shared test database may hold other expiring documents

        def run():
            return Doc._cron_expiry_reminder().filtered(lambda d: d.partner_id in mine)

        self.assertEqual(run(), soon | expired)
        todos = self._todo(partner, self.editor)
        self.assertEqual(len(todos), 2)
        self.assertEqual(sorted(todos.mapped("date_deadline")), sorted([soon.expiry_date, expired.expiry_date]))
        self.assertTrue(any("CC-01" in summary for summary in todos.mapped("summary")))
        self.assertEqual(soon.reminder_expiry_date, soon.expiry_date)
        self.assertFalse(later.reminder_expiry_date)
        self.assertFalse(orphan.reminder_expiry_date)  # waits until the partner gets an owner

        # Idempotent: a second run schedules nothing new.
        self.assertFalse(Doc._cron_expiry_reminder())  # nothing left anywhere after the first run
        self.assertEqual(len(self._todo(partner, self.editor)), 2)

        # A renewed document entering the window again is reminded again; an owner set later gets the orphan.
        soon.expiry_date = today + timedelta(days=20)
        no_owner.tp_owner_user_id = self.leader
        self.assertEqual(run(), soon | orphan)
        self.assertEqual(len(self._todo(partner, self.editor)), 3)
        self.assertEqual(len(self._todo(no_owner, self.leader)), 1)

    def test_evaluation_average_and_rights(self):
        sub = self._partner("PT Evaluated sub", roles=("subcontractor",), user=self.editor)
        Evaluation = self.env["tp.partner.evaluation"]
        first = Evaluation.with_user(self.leader).create({
            "partner_id": sub.id, "project_id": self.project_a.id,
            "score_quality": "5", "score_schedule": "4", "score_safety": "3", "score_cooperation": "4"})
        self.assertEqual(first.evaluator_id, self.leader)
        self.assertAlmostEqual(first.score, 4.0)
        Evaluation.with_user(self.leader).create({
            "partner_id": sub.id, "score_quality": "2", "score_schedule": "2", "score_safety": "3", "score_cooperation": "3"})
        self.assertAlmostEqual(sub.tp_evaluation_score, 3.25)
        self.assertEqual(sub.tp_evaluation_count, 2)
        first.with_user(self.leader).score_quality = "1"
        self.assertAlmostEqual(sub.tp_evaluation_score, 2.75)

        for bad in ("0", "6"):  # outside the 1–5 selection
            with self.assertRaises(ValueError), self.cr.savepoint():
                Evaluation.with_user(self.leader).create({
                    "partner_id": sub.id, "score_quality": bad, "score_schedule": "3",
                    "score_safety": "3", "score_cooperation": "3"})
        customer = self._partner("PT Not a sub", roles=("customer",))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            Evaluation.with_user(self.leader).create({
                "partner_id": customer.id, "score_quality": "3", "score_schedule": "3",
                "score_safety": "3", "score_cooperation": "3"})

        # Q1: KH-KD reads evaluations but cannot write them; other users do not see them at all.
        self.assertEqual(Evaluation.with_user(self.editor).search([("partner_id", "=", sub.id)]).mapped("score"),
                         sub.tp_evaluation_ids.mapped("score"))
        self.assertAlmostEqual(sub.with_user(self.kd_staff).tp_evaluation_score, 2.75)
        with self.assertRaises(AccessError), self.cr.savepoint():
            Evaluation.with_user(self.editor).create({
                "partner_id": sub.id, "score_quality": "5", "score_schedule": "5", "score_safety": "5", "score_cooperation": "5"})
        with self.assertRaises(AccessError), self.cr.savepoint():
            first.with_user(self.kd_staff).write({"score_quality": "5"})
        with self.assertRaises(AccessError), self.cr.savepoint():
            Evaluation.with_user(self.viewer).search([])
        with self.assertRaises(AccessError), self.cr.savepoint():
            sub.with_user(self.viewer).read(["tp_evaluation_score"])

    def test_subcontractor_role_and_contract_counts(self):
        sub = self._partner("PT Khoán sub", roles=("subcontractor",))
        self.assertTrue(sub.tp_is_subcontractor)
        self.assertFalse(self._partner("PT Plain customer").tp_is_subcontractor)
        self.contract_a.partner_id = sub
        sub.invalidate_recordset()
        self.assertEqual(sub.tp_contract_count, 1)
        self.assertEqual(sub.tp_project_count, 1)
        # Read with the user's rights: someone outside project_a sees no contract.
        self.assertEqual(sub.with_user(self.outsider).tp_contract_count, 0)
        self.assertEqual(sub.with_user(self.reader).tp_contract_count, 1)

    def test_follow_up_and_config_menus(self):
        root = self.env.ref("crm.crm_menu_root")

        def visible(user):
            menus = self.env["ir.ui.menu"].with_user(user).search([("id", "child_of", root.id)])
            return set(menus._filter_visible_menus().mapped(lambda m: m.get_external_id()[m.id]))

        viewer, editor, admin = visible(self.viewer), visible(self.editor), visible(self.env.ref("base.user_admin"))
        follow = {"tp_partner.menu_partner_activities", "tp_partner.menu_documents", "tp_partner.menu_evaluations"}
        self.assertFalse(follow & viewer)
        self.assertLessEqual(follow, editor)
        self.assertNotIn("tp_partner.menu_specialties", editor)
        self.assertIn("tp_partner.menu_specialties", admin)
