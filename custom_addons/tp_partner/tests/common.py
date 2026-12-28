"""Synthetic CRM-002 actors. Rights come from implied groups, never from real accounts."""
from odoo.tests.common import new_test_user

from odoo.addons.tp_contract.tests.common import TpContractCommon

DIRECTORY = {"tp_partner_directory": True}


class PartnerCommon(TpContractCommon):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.company.id
        # Q1: every internal user reads the directory; CRM editors / sales edit; leaders also evaluate and blacklist.
        cls.non_crm_staff = new_test_user(cls.env, login="pt_non_crm_staff", groups="base.group_user", company_id=company)
        cls.viewer = new_test_user(
            cls.env, login="pt_viewer", groups="base.group_user,tp_partner.group_partner_viewer", company_id=company)
        cls.editor = new_test_user(
            cls.env, login="pt_editor", groups="base.group_user,sales_team.group_sale_salesman", company_id=company)
        cls.kd_staff = new_test_user(
            cls.env, login="pt_kd_staff", groups="base.group_user,tp_partner.group_partner_editor", company_id=company)
        cls.leader = new_test_user(
            cls.env, login="pt_leader", groups="base.group_user,sales_team.group_sale_manager", company_id=company)
        cls.Role = cls.env["tp.partner.role"]
        cls.role = {code: cls.env.ref(f"tp_partner.role_{code}") for code in (
            "customer", "investor", "general_contractor", "consortium", "subcontractor", "supplier", "consultant")}

    @classmethod
    def _partner(cls, name, roles=("customer",), user=None, **vals):
        Partner = cls.env["res.partner"].with_context(**DIRECTORY)
        if user:
            Partner = Partner.with_user(user)
        return Partner.create({
            "name": name,
            "tp_partner_role_ids": [(6, 0, [cls.role[c].id for c in roles])],
            **vals,
        })
