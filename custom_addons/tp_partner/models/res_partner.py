"""CRM-002: res.partner as the TPD customer / partner / subcontractor directory.

No parallel partner model: the directory is the set of top-level, external partners that
carry a ``tp_partner_code`` (assigned once, when a partner is registered from the app or
gets a role). Internal users, employees and company partners can never be registered.
Project and contract figures are computed from project.project and tp.contract
with the current user's rights; nothing is typed by hand.
"""
from collections import defaultdict
from decimal import Decimal
import re
import unicodedata

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Domain

from .partner_role import (
    ROLE_CUSTOMER,
    ROLE_GENERAL_CONTRACTOR,
    ROLE_SUBCONTRACTOR,
)

COOPERATION_STATES = [
    ("potential", "Tiềm năng"),
    ("active", "Đang hợp tác"),
    ("suspended", "Tạm ngưng"),
    ("blacklisted", "Ngừng hợp tác (danh sách đen)"),
]
ENTITY_KINDS = [
    ("company", "Tổ chức"),
    ("person", "Cá nhân"),
]
PROFILE_STATUSES = [
    ("complete", "Đủ thông tin cơ bản"),
    ("incomplete", "Cần bổ sung"),
]
# Fields only leaders / admins may change (Q1).
MANAGER_FIELDS = frozenset({"tp_blacklist_reason"})
APP_LABEL = "CRM"
# Context key set by every directory action: records created there join the directory.
DIRECTORY_CONTEXT = "tp_partner_directory"

CONTRACT_ROLE = {
    "owner": ROLE_CUSTOMER,
    "general_contractor": ROLE_GENERAL_CONTRACTOR,
    "subcontractor": ROLE_SUBCONTRACTOR,
}


def _fold_search_text(value):
    """Fold Vietnamese text into diacritic-free lowercase for accent-insensitive search."""
    if not value:
        return ""
    cleaned = re.sub(r"\s+", " ", str(value).strip()).casefold().replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", cleaned)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def directory_domain():
    """Top-level external partners registered in the directory."""
    return Domain([("tp_partner_code", "!=", False), ("parent_id", "=", False), ("tp_is_internal", "=", False)])


def contact_domain():
    """Contact persons of directory partners."""
    return Domain([("parent_id.tp_partner_code", "!=", False), ("tp_is_internal", "=", False)])


class ResPartner(models.Model):
    _inherit = "res.partner"

    tp_partner_code = fields.Char("Mã CRM", readonly=True, copy=False, index=True)
    tp_entity_kind = fields.Selection(
        ENTITY_KINDS, string="Loại đối tượng", compute="_compute_tp_entity_kind",
    )
    tp_search_folded = fields.Char(
        "Từ khóa không dấu", compute="_compute_tp_search_folded", store=True, index=True, readonly=True,
    )
    tp_search_query = fields.Char(
        "Tìm nhanh CRM", compute="_compute_tp_search_query", search="_search_tp_search_query", store=False,
    )
    tp_is_missing_info = fields.Boolean(
        "Thiếu thông tin", compute="_compute_tp_profile_quality", store=True, index=True,
        help="Thiếu kênh liên hệ cơ bản (điện thoại, email, liên hệ chính) hoặc nhà thầu phụ chưa gắn lĩnh vực.",
    )
    tp_profile_status = fields.Selection(
        PROFILE_STATUSES, string="Tình trạng hồ sơ", compute="_compute_tp_profile_status",
    )
    tp_capability_summary = fields.Text(
        "Mô tả năng lực", groups="tp_partner.group_partner_editor",
        help="Tóm tắt năng lực chuyên môn thực tế của đơn vị/cá nhân.",
    )
    tp_source_projects = fields.Text(
        "Dự án tham khảo (từ nguồn)", readonly=True,
        help="Ghi chú dự án đã tham gia đọc từ file Excel nguồn; chỉ để tham khảo, không tự tạo dự án/hợp đồng.",
    )
    tp_tax_note = fields.Text(
        "Ghi chú hóa đơn / thuế", groups="tp_partner.group_partner_editor",
        help="Ghi chú nội bộ về hóa đơn, thuế và đối soát; chỉ người có quyền biên tập/quản lý mới xem được.",
    )
    tp_partner_role_ids = fields.Many2many(
        "tp.partner.role", "tp_lk_doi_tac_vai_tro", "partner_id", "role_id", string="Vai trò",
        help="Một đối tác có thể giữ nhiều vai trò (Q2).",
    )
    tp_cooperation_state = fields.Selection(
        COOPERATION_STATES, string="Trạng thái hợp tác", default="potential", tracking=True, index=True,
    )
    tp_blacklist_reason = fields.Text("Lý do ngừng hợp tác", tracking=True)
    tp_owner_user_id = fields.Many2one(
        "res.users", string="Người phụ trách", tracking=True, index=True, ondelete="set null",
        domain=[("share", "=", False)],
    )
    tp_main_contact_id = fields.Many2one(
        "res.partner", string="Liên hệ chính", ondelete="set null",
        domain="[('parent_id', '=', id), ('type', '=', 'contact')]",
    )
    tp_main_contact_phone = fields.Char(related="tp_main_contact_id.phone", string="Điện thoại liên hệ")
    tp_is_internal = fields.Boolean(
        "Nội bộ", compute="_compute_tp_is_internal", search="_search_tp_is_internal",
        help="Tài khoản nội bộ, nhân viên hoặc pháp nhân của chính hệ thống: không thuộc danh bạ.",
    )
    tp_in_directory = fields.Boolean("Trong danh bạ", compute="_compute_tp_in_directory", store=True, index=True)

    # 360° — computed from real records with the current user's rights.
    tp_contract_ids = fields.One2many(
        "tp.contract", "partner_id", string="Hợp đồng", groups="tp_core.group_user",
    )
    tp_document_ids = fields.One2many(
        "tp.partner.document", "partner_id", string="Tài liệu năng lực", groups="tp_partner.group_partner_editor",
    )
    # P2 — specialty, region, evaluations.
    tp_specialty_ids = fields.Many2many(
        "tp.partner.specialty", "tp_lk_doi_tac_linh_vuc", "partner_id", "specialty_id", string="Lĩnh vực",
    )
    tp_region_state_ids = fields.Many2many(
        "res.country.state", "tp_lk_doi_tac_tinh_thanh", "partner_id", "state_id", string="Khu vực hoạt động",
    )
    tp_is_subcontractor = fields.Boolean(compute="_compute_tp_is_subcontractor")
    tp_evaluation_ids = fields.One2many(
        "tp.partner.evaluation", "partner_id", string="Đánh giá", groups="tp_partner.group_partner_editor",
    )
    tp_evaluation_score = fields.Float(
        "Điểm đánh giá", digits=(3, 2), compute="_compute_tp_evaluation", store=True,
        groups="tp_partner.group_partner_editor", help="Trung bình điểm các lần đánh giá nhà thầu phụ (1–5).",
    )
    tp_evaluation_count = fields.Integer(
        "Số lần đánh giá", compute="_compute_tp_evaluation", store=True, groups="tp_partner.group_partner_editor",
    )
    tp_evaluation_display = fields.Char(
        "Kết quả đánh giá", compute="_compute_tp_evaluation_display", groups="tp_partner.group_partner_editor",
    )
    tp_import_line_ids = fields.One2many(
        "tp.partner.import.line", "target_partner_id", string="Lịch sử nhập nguồn",
        groups="tp_partner.group_partner_manager",
    )
    tp_has_pending_reconcile = fields.Boolean(
        "Cần đối chiếu nguồn", compute="_compute_tp_has_pending_reconcile",
        search="_search_tp_has_pending_reconcile", groups="tp_partner.group_partner_manager",
    )
    tp_project_count = fields.Integer("Số dự án", compute="_compute_tp_relations", compute_sudo=False)
    tp_contract_count = fields.Integer("Số hợp đồng", compute="_compute_tp_relations", compute_sudo=False)
    tp_can_read_finance = fields.Boolean(compute="_compute_tp_finance", compute_sudo=False)
    tp_finance_currency_id = fields.Many2one("res.currency", compute="_compute_tp_finance", compute_sudo=False)
    tp_contract_value = fields.Monetary(
        "Tổng giá trị hợp đồng", currency_field="tp_finance_currency_id",
        compute="_compute_tp_finance", compute_sudo=False,
        help="Cộng giá trị đã xác nhận của phiên bản đang hiệu lực, chỉ các hợp đồng bạn có quyền tài chính.",
    )
    tp_can_edit_directory = fields.Boolean(compute="_compute_tp_rights")
    tp_can_manage_directory = fields.Boolean(compute="_compute_tp_rights")

    _tp_partner_code_unique = models.UniqueIndex(
        "(tp_partner_code) WHERE tp_partner_code IS NOT NULL", "Mã đối tác đã được dùng.",
    )

    # ------------------------------------------------------------------ directory membership
    @api.model
    def _tp_internal_partner_ids(self):
        """Partners of internal users, employees and companies (security metadata only)."""
        env = self.env
        users = env["res.users"].sudo().with_context(active_test=False).search([("share", "=", False)])
        ids = set(users.partner_id.ids)
        ids |= set(env["res.company"].sudo().with_context(active_test=False).search([]).partner_id.ids)
        if "hr.employee" in env:
            employees = env["hr.employee"].sudo().with_context(active_test=False).search([])
            if "work_contact_id" in employees._fields:
                ids |= set(employees.work_contact_id.ids)
        return ids

    def _compute_tp_is_internal(self):
        internal = self._tp_internal_partner_ids()
        for partner in self:
            partner.tp_is_internal = partner.id in internal

    def _search_tp_is_internal(self, operator, value):
        if operator not in ("in", "not in"):
            return NotImplemented
        ids = list(self._tp_internal_partner_ids())
        positive = (operator == "in") == (True in value)
        return Domain("id", "in", ids) if positive else Domain("id", "not in", ids)

    @api.depends("is_company")
    def _compute_tp_entity_kind(self):
        for partner in self:
            partner.tp_entity_kind = "company" if partner.is_company else "person"

    @api.depends("name", "tp_partner_code", "ref", "phone", "tp_main_contact_id.name")
    def _compute_tp_search_folded(self):
        for partner in self:
            parts = [
                partner.name,
                partner.tp_partner_code,
                partner.ref,
                partner.phone,
                partner.tp_main_contact_id.name if partner.tp_main_contact_id else "",
            ]
            partner.tp_search_folded = _fold_search_text(" ".join(p for p in parts if p))

    def _compute_tp_search_query(self):
        for partner in self:
            partner.tp_search_query = ""

    @api.model
    def _search_tp_search_query(self, operator, value):
        raw = (value or "").strip() if isinstance(value, str) else ""
        if not raw:
            return Domain.TRUE
        folded = _fold_search_text(raw)
        negate = operator in ("not ilike", "not like", "!=", "not in")
        op = "ilike"
        domain = (
            Domain("name", op, raw)
            | Domain("tp_partner_code", op, raw)
            | Domain("ref", op, raw)
            | Domain("phone", op, raw)
            | Domain("email", op, raw)
            | Domain("vat", op, raw)
        )
        if folded:
            domain |= Domain("tp_search_folded", op, folded)
        return ~domain if negate else domain

    @api.depends(
        "tp_in_directory", "phone", "email", "tp_main_contact_id",
        "tp_partner_role_ids.code", "tp_specialty_ids",
    )
    def _compute_tp_profile_quality(self):
        for partner in self:
            if not partner.tp_in_directory:
                partner.tp_is_missing_info = False
                continue
            has_contact = bool((partner.phone or "").strip() or (partner.email or "").strip() or partner.tp_main_contact_id)
            is_sub = ROLE_SUBCONTRACTOR in partner.tp_partner_role_ids.mapped("code")
            missing_specialty = is_sub and not partner.tp_specialty_ids
            partner.tp_is_missing_info = (not has_contact) or missing_specialty

    @api.depends("tp_is_missing_info")
    def _compute_tp_profile_status(self):
        for partner in self:
            partner.tp_profile_status = "incomplete" if partner.tp_is_missing_info else "complete"

    @api.depends("tp_evaluation_count", "tp_evaluation_score")
    def _compute_tp_evaluation_display(self):
        for partner in self:
            if not partner.tp_evaluation_count:
                partner.tp_evaluation_display = "Chưa đánh giá"
            else:
                score_txt = f"{partner.tp_evaluation_score:.2f}".replace(".", ",")
                partner.tp_evaluation_display = f"{score_txt} / 5 ({partner.tp_evaluation_count} lượt)"

    def _compute_tp_has_pending_reconcile(self):
        pending_ids = set()
        if self.ids and "tp.partner.import.line" in self.env and self._tp_is_manager():
            lines = self.env["tp.partner.import.line"].sudo().search([
                ("action", "=", "unresolved"),
                ("resolution_state", "=", "pending"),
                ("target_partner_id", "in", self.ids),
            ])
            pending_ids = set(lines.mapped("target_partner_id").ids)
        for partner in self:
            partner.tp_has_pending_reconcile = partner.id in pending_ids

    @api.model
    def _search_tp_has_pending_reconcile(self, operator, value):
        if not self._tp_is_manager() or "tp.partner.import.line" not in self.env:
            return Domain.FALSE
        if operator in ("in", "not in"):
            vals = value if isinstance(value, (list, tuple, set)) else [value]
            positive = (operator == "in") == (True in vals)
        elif operator in ("=", "!="):
            positive = (operator == "=") == bool(value)
        else:
            return NotImplemented
        lines = self.env["tp.partner.import.line"].sudo().search([
            ("action", "=", "unresolved"),
            ("resolution_state", "=", "pending"),
        ])
        ids = set(lines.mapped("target_partner_id").ids)
        pending_names = {_fold_search_text(l.source_name) for l in lines if l.source_name}
        if pending_names:
            for p in self.sudo().search(directory_domain()):
                if _fold_search_text(p.name) in pending_names:
                    ids.add(p.id)
        return Domain("id", "in", sorted(ids)) if positive else Domain("id", "not in", sorted(ids))

    @api.depends("tp_partner_role_ids")
    def _compute_tp_is_subcontractor(self):
        for partner in self:
            partner.tp_is_subcontractor = ROLE_SUBCONTRACTOR in partner.tp_partner_role_ids.mapped("code")

    @api.depends("tp_evaluation_ids.score")
    def _compute_tp_evaluation(self):
        for partner in self:
            scores = partner.tp_evaluation_ids.mapped("score")
            partner.tp_evaluation_count = len(scores)
            partner.tp_evaluation_score = sum(scores) / len(scores) if scores else 0.0

    @api.depends("tp_partner_code", "parent_id")
    def _compute_tp_in_directory(self):
        for partner in self:
            partner.tp_in_directory = bool(partner.tp_partner_code and not partner.parent_id)

    def _tp_directory_scope(self):
        """True for directory partners and their contact persons."""
        self.ensure_one()
        return bool(self.tp_partner_code or self.parent_id.tp_partner_code)

    @api.model
    def _tp_next_partner_code(self):
        return self.env["ir.sequence"].sudo().next_by_code("tp.partner.code")

    def _tp_check_external(self):
        internal = self._tp_internal_partner_ids()
        bad = self.filtered(lambda p: (p.tp_partner_code or p.tp_partner_role_ids) and p.id in internal)
        if bad:
            raise ValidationError(self.env._(
                "%(name)s là tài khoản nội bộ, nhân viên hoặc pháp nhân của hệ thống; danh bạ chỉ chứa đối tác bên ngoài.",
                name=bad[0].display_name))
        bad = self.filtered(lambda p: p.tp_partner_code and p.parent_id)
        if bad:
            raise ValidationError(self.env._(
                "%(name)s là người liên hệ của một đối tác; chỉ đối tác cấp trên mới có mã đối tác.",
                name=bad[0].display_name))

    @api.constrains("tp_cooperation_state", "tp_blacklist_reason")
    def _check_tp_blacklist_reason(self):
        for partner in self:
            if partner.tp_cooperation_state == "blacklisted" and not (partner.tp_blacklist_reason or "").strip():
                raise ValidationError(self.env._("Đưa vào danh sách đen phải nhập lý do ngừng hợp tác."))

    @api.constrains("tp_main_contact_id")
    def _check_tp_main_contact(self):
        for partner in self:
            if partner.tp_main_contact_id and partner.tp_main_contact_id.parent_id != partner:
                raise ValidationError(self.env._("Liên hệ chính phải là người liên hệ của chính đối tác này."))

    @api.constrains("vat", "tp_partner_code")
    def _check_tp_vat_unique(self):
        for partner in self.filtered(lambda p: p.tp_partner_code and (p.vat or "").strip()):
            other = self.sudo().search([
                ("id", "!=", partner.id), ("tp_partner_code", "!=", False),
                ("vat", "=ilike", partner.vat.strip())], limit=1)
            if other:
                raise ValidationError(self.env._(
                    "Mã số thuế %(vat)s đã có ở đối tác %(code)s.", vat=partner.vat.strip(), code=other.tp_partner_code))

    # ------------------------------------------------------------------ rights
    @api.model
    def _tp_is_viewer(self):
        return bool(
            self.env.su
            or self.env.user.has_group("tp_partner.group_partner_viewer")
            or self.env.user.has_group("base.group_system")
        )

    @api.model
    def _tp_require_crm_viewer(self):
        if not self._tp_is_viewer():
            raise AccessError(
                self.env._("Bạn không có quyền truy cập phân hệ CRM. Vui lòng liên hệ quản trị viên nếu cần cấp quyền.")
            )

    @api.model
    def get_views(self, views, options=None):
        ctx = self.env.context
        is_crm_view = bool(
            ctx.get(DIRECTORY_CONTEXT)
            or ctx.get("tp_filter_profile") in ("partner_directory", "partner_contacts")
            or str(ctx.get("tp_partner_leaf") or "").startswith("tp_partner.")
        )
        if not is_crm_view and views:
            crm_vids = {
                v.id
                for xid in (
                    "tp_partner.partner_directory_list",
                    "tp_partner.partner_directory_form",
                    "tp_partner.partner_contact_list",
                    "tp_partner.partner_contact_form",
                )
                if (v := self.env.ref(xid, raise_if_not_found=False))
            }
            is_crm_view = any(vid in crm_vids for vid, _vtype in views if vid)
        if is_crm_view:
            self._tp_require_crm_viewer()
        return super().get_views(views, options=options)

    @api.model
    def _tp_is_editor(self):
        return self.env.user.has_group("tp_partner.group_partner_editor")

    @api.model
    def _tp_is_manager(self):
        return self.env.user.has_group("tp_partner.group_partner_manager")

    @api.depends_context("uid")
    def _compute_tp_rights(self):
        editor, manager = self._tp_is_editor(), self._tp_is_manager()
        for partner in self:
            partner.tp_can_edit_directory = editor
            partner.tp_can_manage_directory = manager

    def _tp_check_manager_change(self, vals):
        if self.env.su or self._tp_is_manager():
            return
        if MANAGER_FIELDS & set(vals):
            raise AccessError(self.env._("Chỉ lãnh đạo hoặc quản trị được sửa lý do danh sách đen."))
        if "tp_cooperation_state" in vals:
            leaving = any(p.tp_cooperation_state == "blacklisted" for p in self)
            if vals["tp_cooperation_state"] == "blacklisted" or leaving:
                raise AccessError(self.env._("Chỉ lãnh đạo hoặc quản trị được đưa vào hoặc gỡ khỏi danh sách đen."))

    # ------------------------------------------------------------------ CRUD
    @api.model
    def default_get(self, fields_list):
        values = super().default_get(fields_list)
        codes = self.env.context.get("tp_partner_default_roles")
        if codes and "tp_partner_role_ids" in fields_list and not values.get("tp_partner_role_ids"):
            roles = self.env["tp.partner.role"].search([("code", "in", list(codes))], limit=len(codes))
            values["tp_partner_role_ids"] = [fields.Command.set(roles.ids)]
        return values

    @api.model_create_multi
    def create(self, vals_list):
        directory = self.env.context.get(DIRECTORY_CONTEXT)
        for vals in vals_list:
            joins = not vals.get("parent_id") and (directory or vals.get("tp_partner_role_ids"))
            if joins and not vals.get("tp_partner_code"):
                vals["tp_partner_code"] = self._tp_next_partner_code()
                if not vals.get("tp_owner_user_id"):  # the form sends False for an empty field
                    vals["tp_owner_user_id"] = self.env.uid
            if vals.get("tp_cooperation_state") == "blacklisted" and not (self.env.su or self._tp_is_manager()):
                raise AccessError(self.env._("Chỉ lãnh đạo hoặc quản trị được đưa vào danh sách đen."))
        partners = super().create(vals_list)
        partners.filtered(lambda p: p.tp_partner_code or p.tp_partner_role_ids)._tp_check_external()
        return partners

    def write(self, vals):
        self._tp_check_manager_change(vals)
        result = super().write(vals)
        if "tp_partner_role_ids" in vals:
            for partner in self.filtered(lambda p: not p.tp_partner_code and not p.parent_id and p.tp_partner_role_ids):
                partner.tp_partner_code = self._tp_next_partner_code()
        if {"tp_partner_code", "tp_partner_role_ids", "parent_id"} & set(vals):
            self.filtered(lambda p: p.tp_partner_code or p.tp_partner_role_ids)._tp_check_external()
        return result

    @api.ondelete(at_uninstall=False)
    def _unlink_tp_keep_history(self):
        """Partners with contracts or managed projects are archived, never deleted."""
        partners = self.sudo().with_context(active_test=False)
        used = set()
        for model, field in (("tp.contract", "partner_id"), ("project.project", "partner_id")):
            if model in self.env:
                rows = self.env[model].sudo().with_context(active_test=False).search_read(
                    [(field, "in", partners.ids)], [field])
                used |= {row[field][0] for row in rows if row[field]}
        if used:
            name = self.browse(sorted(used)[0]).sudo().display_name
            raise UserError(self.env._(
                "%(name)s đã có hợp đồng hoặc dự án liên kết: chỉ được lưu trữ, không xóa.", name=name))

    # ------------------------------------------------------------------ 360 figures
    @api.model
    def _tp_safe_search(self, model, domain):
        if model not in self.env:
            return self.env["res.partner"].browse()
        try:
            return self.env[model].search(domain)
        except AccessError:
            return self.env[model].browse()

    @api.depends_context("uid")
    def _compute_tp_relations(self):
        ids = [pid for pid in self.ids if pid]
        projects = defaultdict(set)
        contracts = defaultdict(set)
        if ids:
            for proj in self._tp_safe_search("project.project", [("partner_id", "in", ids)]):
                projects[proj.partner_id.id].add(proj.id)
            for contract in self._tp_safe_search("tp.contract", [("partner_id", "in", ids)]):
                projects[contract.partner_id.id].add(contract.project_id.id)
                contracts[contract.partner_id.id].add(contract.id)
        for partner in self:
            partner.tp_project_count = len(projects.get(partner.id, ()))
            partner.tp_contract_count = len(contracts.get(partner.id, ()))

    @api.model
    def _tp_user_can_read_finance(self):
        """Existing financial right: an active financial.read grant on at least one project."""
        try:
            return bool(self.env["project.project"].search_count([("tp_financial_read_granted", "=", True)], limit=1))
        except AccessError:
            return False

    @api.model
    def _tp_contract_values(self, contracts):
        """{contract_id: Decimal} of confirmed values readable by the user, in each contract's currency."""
        values = {}
        today = fields.Date.context_today(self)
        for contract in contracts:
            revision, _warnings = contract._effective_revision(today)
            if not revision:
                continue
            try:
                summary = revision._amount_summary()
            except AccessError:
                continue
            if summary["value"] is not None:
                values[contract.id] = summary["value"]
        return values

    @api.depends_context("uid")
    def _compute_tp_finance(self):
        can = self._tp_user_can_read_finance()
        company_currency = self.env.company.currency_id
        today = fields.Date.context_today(self)
        by_partner = defaultdict(lambda: defaultdict(Decimal))  # partner -> currency -> total
        ids = [pid for pid in self.ids if pid]
        if can and ids:
            contracts = self._tp_safe_search("tp.contract", [("partner_id", "in", ids)])
            values = self._tp_contract_values(contracts)
            for contract in contracts:
                if contract.id in values:
                    by_partner[contract.partner_id.id][contract.currency_id] += values[contract.id]
        for partner in self:
            totals = by_partner.get(partner.id, {})
            if len(totals) == 1:
                [(currency, amount)] = totals.items()
            else:  # none, or several currencies: company currency at today's rate
                currency = company_currency
                amount = sum(cur._convert(float(val), company_currency, self.env.company, today)
                             for cur, val in totals.items()) if totals else 0.0
            partner.tp_can_read_finance = can
            partner.tp_finance_currency_id = currency
            partner.tp_contract_value = float(amount) if can else 0.0

    # ------------------------------------------------------------------ actions
    def action_tp_partner_archive(self):
        self.check_access("write")
        self.action_archive()
        return True

    def action_tp_partner_unarchive(self):
        self.check_access("write")
        self.action_unarchive()
        return True

    # ------------------------------------------------------------------ install / migration
    @api.model
    def _tp_partner_apply_labels(self):
        """App name in every installed language (called from data XML on install/upgrade)."""
        menu = self.env.ref("crm.crm_menu_root", raise_if_not_found=False)
        if menu:
            langs = [code for code, _name in self.env["res.lang"].get_installed()] or ["en_US"]
            for lang in langs:
                menu.sudo().with_context(lang=lang).write({"name": APP_LABEL})
        return True

    @api.model
    def _tp_partner_register_existing(self):
        """Register external partners already used in contracts, project roles and subcontracts.

        Idempotent; adds missing roles, never removes one. Runs as superuser at install.
        """
        env = self.env
        Role = env["tp.partner.role"].sudo().with_context(active_test=False)
        role_by_code = {role.code: role for role in Role.search([])}
        wanted = defaultdict(set)
        with_contract = set()

        def add(partner, code):
            commercial = partner.commercial_partner_id
            if commercial and code in role_by_code:
                wanted[commercial.id].add(code)

        if "tp.contract" in env:
            for contract in env["tp.contract"].sudo().with_context(active_test=False).search([("partner_id", "!=", False)]):
                add(contract.partner_id, CONTRACT_ROLE.get(contract.contract_type))
                with_contract.add(contract.partner_id.commercial_partner_id.id)
        internal = self._tp_internal_partner_ids()
        registered = self.browse()
        for partner in self.sudo().with_context(active_test=False).browse(list(wanted)):
            if partner.id in internal or partner.parent_id:
                continue
            roles = Role.browse([role_by_code[c].id for c in wanted[partner.id]])
            vals = {"tp_partner_role_ids": [fields.Command.link(r.id) for r in roles - partner.tp_partner_role_ids]}
            if not partner.tp_partner_code:
                vals["tp_partner_code"] = self._tp_next_partner_code()
                vals["tp_cooperation_state"] = "active" if partner.id in with_contract else "potential"
            partner.write(vals)
            registered |= partner
        return registered.ids
