"""CRM-002 dashboard "Tổng quan Khách hàng & Đối tác" (/app/doi-tac).

Every figure is read with the current user's rights (no sudo when counting). Cards a user may
not see are returned as ``{"access": False}`` without a number, and data reserved to leaders
(evaluations, subcontractors to watch) or to financial grants (contract values) is left out of
the JSON payload itself, not only hidden in the browser.
"""
import html
import re
from datetime import date, datetime, time, timedelta

from dateutil.relativedelta import relativedelta

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.tools.safe_eval import safe_eval

from .partner_document import DOCUMENT_TYPES, EXPIRY_WARNING_DAYS
from .partner_role import (
    PARTNER_GROUP_ROLES,
    ROLE_CUSTOMER,
    ROLE_INVESTOR,
    ROLE_SUBCONTRACTOR,
)
from .res_partner import COOPERATION_STATES, DIRECTORY_CONTEXT, directory_domain

PERIODS = ("month", "quarter", "year", "custom")
KPI_KEYS = ("total", "customer", "partner", "subcontractor", "investor", "attention", "documents", "activities")
SEGMENT_KINDS = ("role", "specialty", "province", "watch")
TABLE_ROWS = 5
RECENT_ROWS = 10
# Subcontractors to watch (leaders only): average score below this, or suspended / blacklisted.
WATCH_SCORE = 3.0


def _tracked_change(body, marker):
    """(old, new) from a chatter tracking body line ending with ``marker``, or None."""
    for chunk in re.split(r"<br\s*/?>", body):
        if marker not in chunk:
            continue
        text = html.unescape(re.sub(r"<[^>]+>", "", chunk)).replace(marker, "").strip()
        if "→" in text:
            old, new = text.split("→", 1)
            return old.strip(), new.strip()
    return None


class PartnerDashboard(models.Model):
    _inherit = "res.partner"

    # ------------------------------------------------------------------ filters
    @api.model
    def _tp_dash_period(self, filters):
        today = fields.Date.context_today(self)
        period = filters.get("period") if filters.get("period") in PERIODS else "month"
        if period == "custom":
            try:
                start = fields.Date.to_date(filters.get("date_from")) or today.replace(day=1)
                end = fields.Date.to_date(filters.get("date_to")) or today
            except ValueError:
                raise UserError(self.env._("Ngày lọc không hợp lệ."))
            if end < start:
                raise UserError(self.env._("Đến ngày phải sau hoặc bằng Từ ngày."))
        elif period == "quarter":
            start = date(today.year, 3 * ((today.month - 1) // 3) + 1, 1)
            end = start + relativedelta(months=3, days=-1)
        elif period == "year":
            start, end = date(today.year, 1, 1), date(today.year, 12, 31)
        else:
            start = today.replace(day=1)
            end = start + relativedelta(months=1, days=-1)
        return period, start, end

    @api.model
    def _tp_dash_owner_mode(self, filters):
        """Viewers: whole directory (no owner filter). Editors: only "Tôi". Leaders: "Tôi" / "Tất cả"."""
        if self._tp_is_manager():
            return "me" if filters.get("owner") == "me" else "all"
        if self._tp_is_editor():
            return "me"
        return None

    @api.model
    def _tp_dash_scope(self, filters):
        domain = directory_domain()
        if filters.get("role_id"):
            domain &= Domain("tp_partner_role_ids", "in", [int(filters["role_id"])])
        if filters.get("state_id"):
            domain &= Domain("state_id", "=", int(filters["state_id"]))
        if filters.get("specialty_id"):
            domain &= Domain("tp_specialty_ids", "in", [int(filters["specialty_id"])])
        if self._tp_dash_owner_mode(filters) == "me":
            domain &= Domain("tp_owner_user_id", "=", self.env.uid)
        return domain

    @api.model
    def _tp_dash_kpi_domains(self, filters):
        """Model and domain behind each KPI card (shared by the count and the drill-down)."""
        scope = self._tp_dash_scope(filters)
        today = fields.Date.context_today(self)
        limit = today + timedelta(days=EXPIRY_WARNING_DAYS)
        doc_scope = Domain("partner_id", "any", scope) & Domain("expiry_date", "!=", False)
        return {
            "total": ("res.partner", scope),
            "customer": ("res.partner", scope & Domain("tp_partner_role_ids.code", "=", ROLE_CUSTOMER)),
            "partner": ("res.partner", scope & Domain("tp_partner_role_ids.code", "in", list(PARTNER_GROUP_ROLES))),
            "subcontractor": ("res.partner", scope & Domain("tp_partner_role_ids.code", "=", ROLE_SUBCONTRACTOR)),
            "investor": ("res.partner", scope & Domain("tp_partner_role_ids.code", "=", ROLE_INVESTOR)),
            "attention": ("res.partner", scope & Domain("tp_is_missing_info", "=", True)),
            "documents": ("tp.partner.document", doc_scope & Domain("expiry_date", "<=", limit)),
            "activities": ("mail.activity", Domain([
                ("res_model", "=", "res.partner"), ("date_deadline", "<=", today),
                ("res_id", "in", self.search(scope).ids),
            ])),
        }

    @api.model
    def _tp_dash_can(self, key):
        if key in ("documents", "activities"):
            return self._tp_is_editor()
        return True

    # ------------------------------------------------------------------ payload
    @api.model
    def get_tp_partner_dashboard(self, filters=None):
        self._tp_require_crm_viewer()
        filters = dict(filters or {})
        self.check_access("read")
        period, start, end = self._tp_dash_period(filters)
        domains = self._tp_dash_kpi_domains(filters)
        editor, manager = self._tp_is_editor(), self._tp_is_manager()
        start_dt = datetime.combine(start, time.min)
        end_dt = datetime.combine(end + timedelta(days=1), time.min)
        scope = self._tp_dash_scope(filters)
        finance = self._tp_user_can_read_finance()

        def count(key):
            model, domain = domains[key]
            try:
                return self.env[model].search_count(domain)
            except AccessError:
                return None

        cards = []
        today = fields.Date.context_today(self)
        unresolved_pending = 0
        if manager and "tp.partner.import.line" in self.env:
            unresolved_pending = self.env["tp.partner.import.line"].sudo().search_count([
                ("batch_id.state", "=", "applied"),
                ("action", "=", "unresolved"),
                ("resolution_state", "=", "pending"),
            ])
        for key in KPI_KEYS:
            if not self._tp_dash_can(key):
                cards.append({"key": key, "access": False})
                continue
            value = count(key)
            card = {"key": key, "access": value is not None, "value": value}
            if key == "total" and value is not None:
                card["new_in_period"] = self.search_count(
                    scope & Domain("create_date", ">=", start_dt) & Domain("create_date", "<", end_dt))
                card["active_count"] = self.search_count(scope & Domain("tp_cooperation_state", "=", "active"))
            if key == "subcontractor" and value is not None and editor:
                card["avg_score"] = self._tp_dash_avg_score(domains["subcontractor"][1])
            if key == "attention" and value is not None and manager:
                card["unresolved_pending"] = unresolved_pending
            if key == "documents" and value is not None:
                card["expired"] = self.env["tp.partner.document"].search_count(
                    domains["documents"][1] & Domain("expiry_date", "<", today))
            if key == "activities" and value is not None:
                card["overdue"] = self.env["mail.activity"].search_count(
                    domains["activities"][1] & Domain("date_deadline", "<", today))
            cards.append(card)

        total = self.search_count(directory_domain())
        roles = self.env["tp.partner.role"].search([])
        states = self.env["res.country.state"].search(
            [("id", "in", self.search(directory_domain() & Domain("state_id", "!=", False)).state_id.ids)])
        now = fields.Datetime.context_timestamp(self, fields.Datetime.now())
        return {
            "updated_at": now.strftime("%H:%M"),
            "period": {"key": period, "date_from": fields.Date.to_string(start), "date_to": fields.Date.to_string(end)},
            "owner_mode": self._tp_dash_owner_mode(filters),
            "cards": cards,
            "empty": total == 0,
            "rights": {"editor": editor, "manager": manager, "create": editor, "finance": finance},
            "options": {
                "roles": [{"id": r.id, "label": r.name, "color": r.color} for r in roles],
                "states": [{"id": s.id, "label": s.name} for s in states],
                "specialties": [{"id": sp.id, "label": sp.name, "color": sp.color}
                                for sp in self.env["tp.partner.specialty"].search([])],
            },
            "charts": {
                "monthly": self._tp_dash_monthly(scope, roles),
                "roles": self._tp_dash_role_share(scope, roles),
                "specialties": self._tp_dash_specialties(scope, editor),
                "provinces": self._tp_dash_provinces(scope),
            },
            "tables": {
                "missing": self._tp_dash_missing_table(domains["attention"][1]),
                "documents": self._tp_dash_documents_table(domains["documents"][1]) if editor else {"access": False},
                "unresolved": self._tp_dash_unresolved_table() if manager else {"access": False},
                "watch": self._tp_dash_watch_table(scope) if manager else {"access": False},
                "top": self._tp_dash_top_table(scope, finance),
            },
            "recent": self._tp_dash_recent(scope, editor),
        }

    # ------------------------------------------------------------------ charts (P3)
    @api.model
    def _tp_dash_avg_score(self, domain):
        """Average evaluation score of evaluated partners in ``domain`` (callers check editor rights)."""
        partners = self.search(domain & Domain("tp_evaluation_count", ">", 0))
        scores = partners.mapped("tp_evaluation_score")
        return round(sum(scores) / len(scores), 2) if scores else None

    @api.model
    def _tp_dash_monthly(self, scope, roles):
        """New partners per month over the last 12 months, one series per role.

        A partner with several roles counts once in each of its roles (stacked bars show roles,
        the total line shows distinct partners).
        """
        today = fields.Date.context_today(self)
        first = (today.replace(day=1) - relativedelta(months=11))
        months = [first + relativedelta(months=i) for i in range(12)]
        start = datetime.combine(first, time.min)
        window = scope & Domain("create_date", ">=", start)
        keys = [m.strftime("%Y-%m") for m in months]

        def per_month(domain):
            counts = dict.fromkeys(keys, 0)
            for month, count in self._read_group(domain, ["create_date:month"], ["__count"]):
                if month:
                    counts[month.strftime("%Y-%m")] = count
            return [counts[k] for k in keys]

        return {
            "months": [{"key": k, "label": f"T{m.month}/{m.strftime('%y')}"} for k, m in zip(keys, months)],
            "series": [{"id": r.id, "label": r.name, "color": r.color,
                        "values": per_month(window & Domain("tp_partner_role_ids", "in", r.ids))} for r in roles],
            "totals": per_month(window),
        }

    @api.model
    def _tp_dash_role_share(self, scope, roles):
        return {
            "total": self.search_count(scope),
            "parts": [{"id": r.id, "label": r.name, "color": r.color,
                       "value": self.search_count(scope & Domain("tp_partner_role_ids", "in", r.ids))} for r in roles],
        }

    @api.model
    def _tp_dash_specialties(self, scope, editor):
        """Subcontractors per specialty; the average score only for users who may read evaluations."""
        subs = scope & Domain("tp_partner_role_ids.code", "=", ROLE_SUBCONTRACTOR)
        rows = []
        for specialty in self.env["tp.partner.specialty"].search([]):
            domain = subs & Domain("tp_specialty_ids", "in", specialty.ids)
            count = self.search_count(domain)
            if not count:
                continue
            row = {"id": specialty.id, "label": specialty.name, "color": specialty.color, "value": count}
            if editor:
                row["avg_score"] = self._tp_dash_avg_score(domain)
            rows.append(row)
        rows.sort(key=lambda r: (-r["value"], r["label"]))
        return {"rows": rows, "rated": editor, "unclassified": self.search_count(subs & Domain("tp_specialty_ids", "=", False))}

    @api.model
    def _tp_dash_provinces(self, scope):
        rows = self._read_group(scope & Domain("state_id", "!=", False), ["state_id"], ["__count"])
        rows = sorted(((state, count) for state, count in rows), key=lambda r: (-r[1], r[0].name))
        return {
            "rows": [{"id": state.id, "label": state.name, "value": count} for state, count in rows[:10]],
            "more": max(len(rows) - 10, 0),
            "none": self.search_count(scope & Domain("state_id", "=", False)),
        }

    # ------------------------------------------------------------------ tables (P3 / CRM-003)
    @api.model
    def _tp_dash_missing_table(self, domain):
        partners = self.search(domain, order="write_date desc, id desc", limit=TABLE_ROWS)
        rows = []
        for p in partners:
            gaps = []
            if not (p.phone or "").strip() and not (p.email or "").strip() and not p.tp_main_contact_id:
                gaps.append("Thiếu liên hệ")
            if p.tp_is_subcontractor and not p.tp_specialty_ids:
                gaps.append("Thiếu lĩnh vực")
            rows.append({
                "id": p.id,
                "code": p.tp_partner_code or "",
                "name": p.display_name,
                "gap": ", ".join(gaps) or "Cần bổ sung",
            })
        return {"access": True, "total": self.search_count(domain), "rows": rows}

    @api.model
    def _tp_dash_unresolved_table(self):
        if "tp.partner.import.line" not in self.env:
            return {"access": True, "total": 0, "rows": []}
        Line = self.env["tp.partner.import.line"].sudo()
        domain = [("batch_id.state", "=", "applied"), ("action", "=", "unresolved"), ("resolution_state", "=", "pending")]
        lines = Line.search(domain, order="id asc", limit=TABLE_ROWS)
        return {
            "access": True,
            "total": Line.search_count(domain),
            "rows": [
                {
                    "id": l.id,
                    "batch_code": l.batch_id.batch_code,
                    "source_key": l.source_key or "",
                    "source_name": l.source_name or "",
                    "sheet_name": l.sheet_name or "",
                    "source_row": l.source_row or 0,
                }
                for l in lines
            ],
        }

    @api.model
    def _tp_dash_documents_table(self, domain):
        Doc = self.env["tp.partner.document"]
        labels = dict(DOCUMENT_TYPES)
        docs = Doc.search(domain, order="expiry_date asc, id asc", limit=TABLE_ROWS)
        return {
            "access": True,
            "total": Doc.search_count(domain),
            "rows": [{"id": d.id, "partner_id": d.partner_id.id, "partner": d.partner_id.display_name,
                      "type": labels.get(d.doc_type, ""), "number": d.number or "",
                      "expiry": fields.Date.to_string(d.expiry_date), "days_left": d.days_left} for d in docs],
        }

    @api.model
    def _tp_dash_watch_domain(self, scope):
        return scope & Domain("tp_partner_role_ids.code", "=", ROLE_SUBCONTRACTOR) & (
            Domain("tp_cooperation_state", "in", ["suspended", "blacklisted"])
            | (Domain("tp_evaluation_count", ">", 0) & Domain("tp_evaluation_score", "<", WATCH_SCORE))
        )

    @api.model
    def _tp_dash_watch_table(self, scope):
        domain = self._tp_dash_watch_domain(scope)
        states = dict(COOPERATION_STATES)
        partners = self.search(domain, order="tp_evaluation_score asc, name asc", limit=TABLE_ROWS)
        return {
            "access": True,
            "total": self.search_count(domain),
            "rows": [{"id": p.id, "name": p.display_name, "code": p.tp_partner_code,
                      "state": p.tp_cooperation_state, "state_label": states.get(p.tp_cooperation_state, ""),
                      "score": p.tp_evaluation_score if p.tp_evaluation_count else None,
                      "reason": (p.tp_blacklist_reason or "") if p.tp_cooperation_state == "blacklisted" else ""}
                     for p in partners],
        }

    @api.model
    def _tp_dash_top_table(self, scope, finance):
        """Partners with the most projects / contracts (computed from real records with the user's rights).

        The contract value key is absent from the payload when the user has no financial grant.
        """
        partners = self.search(scope)
        ranked = sorted(
            (p for p in partners if p.tp_project_count or p.tp_contract_count),
            key=lambda p: (-p.tp_project_count, -p.tp_contract_count, p.name or ""),
        )[:TABLE_ROWS]
        rows = []
        for p in ranked:
            row = {"id": p.id, "name": p.display_name, "code": p.tp_partner_code,
                   "projects": p.tp_project_count, "contracts": p.tp_contract_count}
            if finance:
                row["value"] = p.tp_contract_value
                row["currency"] = p.tp_finance_currency_id.symbol or ""
            rows.append(row)
        return {"access": True, "finance": finance, "rows": rows}

    # ------------------------------------------------------------------ recent activity (P3)
    @api.model
    def _tp_dash_recent(self, scope, editor):
        """Ten latest changes: partner created, cooperation state changed, evaluation, document.

        Partners, evaluations, documents and chatter messages are all searched with the user's rights.
        """
        events = []
        for p in self.search(scope, order="create_date desc, id desc", limit=RECENT_ROWS):
            events.append({"kind": "create", "date": p.create_date, "user": p.create_uid.name,
                           "partner_id": p.id, "partner": p.display_name, "text": "Thêm vào danh bạ"})
        partner_ids = self.search(scope).ids
        if partner_ids:
            # Odoo 20 (without mail_tracking) writes the change into the chatter message body:
            # "old → <b>new</b> <i>(label)</i>". Only messages the user can read are searched.
            label = self._fields["tp_cooperation_state"].get_description(self.env)["string"]
            marker = f"({label})"
            messages = self.env["mail.message"].search([
                ("model", "=", "res.partner"), ("res_id", "in", partner_ids),
                ("message_type", "=", "tracking"), ("body", "ilike", label),
            ], order="date desc, id desc", limit=RECENT_ROWS)
            names = {p.id: p.display_name for p in self.browse({m.res_id for m in messages})}
            for message in messages:
                change = _tracked_change(str(message.body or ""), marker)
                if change is None:
                    continue
                old, new = change
                events.append({"kind": "state", "date": message.date, "user": message.author_id.name or "",
                               "partner_id": message.res_id, "partner": names.get(message.res_id, ""),
                               "text": f"Trạng thái: {old or '—'} → {new or '—'}"})
        if editor:
            for e in self.env["tp.partner.evaluation"].search(
                    [("partner_id", "in", partner_ids)], order="create_date desc, id desc", limit=RECENT_ROWS):
                events.append({"kind": "evaluation", "date": e.create_date, "user": e.evaluator_id.name,
                               "partner_id": e.partner_id.id, "partner": e.partner_id.display_name,
                               "text": f"Đánh giá {e.score:.2f}/5".replace(".", ",")})
            labels = dict(DOCUMENT_TYPES)
            for d in self.env["tp.partner.document"].search(
                    [("partner_id", "in", partner_ids)], order="create_date desc, id desc", limit=RECENT_ROWS):
                events.append({"kind": "document", "date": d.create_date, "user": d.create_uid.name,
                               "partner_id": d.partner_id.id, "partner": d.partner_id.display_name,
                               "text": f"Thêm tài liệu: {labels.get(d.doc_type, '')} {d.number or ''}".strip()})
        events.sort(key=lambda e: e["date"], reverse=True)
        result = []
        for e in events[:RECENT_ROWS]:
            local = fields.Datetime.context_timestamp(self, e["date"])
            result.append({**e, "date": local.strftime("%d/%m/%Y %H:%M")})
        return result

    # ------------------------------------------------------------------ drill-down
    @api.model
    def action_tp_partner_open_kpi(self, key, filters=None):
        self._tp_require_crm_viewer()
        filters = dict(filters or {})
        if key not in KPI_KEYS:
            raise UserError(self.env._("Thẻ không hợp lệ."))
        if not self._tp_dash_can(key):
            raise AccessError(self.env._("Bạn không có quyền xem danh sách này."))
        _model, domain = self._tp_dash_kpi_domains(filters)[key]
        # Each card opens the screen of its sidebar leaf (same filters, role chips and URL),
        # narrowed to exactly the domain that was counted.
        xmlid = {
            "total": "tp_partner.action_partners",
            "customer": "tp_partner.action_partners_customer",
            "partner": "tp_partner.action_partners_collaborators",
            "subcontractor": "tp_partner.action_partners_subcontractor",
            "investor": "tp_partner.action_partners_investor",
            "attention": "tp_partner.action_partners",
            "documents": "tp_partner.action_documents",
            "activities": "tp_partner.action_partner_activities",
        }[key]
        action = self.env["ir.actions.actions"]._for_xml_id(xmlid)
        labels = {
            "total": "Tất cả hồ sơ CRM",
            "customer": "Khách hàng",
            "partner": "Đối tác",
            "subcontractor": "Nhà thầu phụ",
            "investor": "Chủ đầu tư",
            "attention": "Hồ sơ cần bổ sung thông tin",
            "documents": "Hồ sơ năng lực sắp / đã hết hạn",
            "activities": "Việc cần làm đến hạn / quá hạn",
        }
        context = safe_eval(action.get("context") or "{}", {"uid": self.env.uid})
        for name in list(context):
            if name.startswith("search_default_"):
                del context[name]  # the card domain is already exact
        context[DIRECTORY_CONTEXT] = context.get(DIRECTORY_CONTEXT, key not in ("documents", "activities"))
        action.update({
            "name": labels[key],
            "display_name": labels[key],
            "domain": list(domain),
            "context": context,
            "target": "current",
        })
        action.pop("path", None)
        return action

    @api.model
    def action_tp_partner_open_segment(self, kind, value=None, filters=None):
        """Open the directory narrowed to one chart segment (role slice, specialty, province) or the
        leaders' "subcontractors to watch" table, with the same filters as the dashboard."""
        self._tp_require_crm_viewer()
        filters = dict(filters or {})
        if kind not in SEGMENT_KINDS:
            raise UserError(self.env._("Phân đoạn không hợp lệ."))
        scope = self._tp_dash_scope(filters)
        xmlid, name = "tp_partner.action_partners", "Đối tác"
        if kind == "role":
            role = self.env["tp.partner.role"].browse(int(value)).exists()
            if not role:
                raise UserError(self.env._("Vai trò không còn tồn tại."))
            domain, name = scope & Domain("tp_partner_role_ids", "in", role.ids), role.name
        elif kind == "specialty":
            specialty = self.env["tp.partner.specialty"].browse(int(value)).exists()
            if not specialty:
                raise UserError(self.env._("Lĩnh vực không còn tồn tại."))
            xmlid = "tp_partner.action_partners_subcontractor"
            domain = scope & Domain("tp_partner_role_ids.code", "=", ROLE_SUBCONTRACTOR) & Domain(
                "tp_specialty_ids", "in", specialty.ids)
            name = f"Nhà thầu phụ — {specialty.name}"
        elif kind == "province":
            state = self.env["res.country.state"].browse(int(value)).exists()
            if not state:
                raise UserError(self.env._("Tỉnh / thành không còn tồn tại."))
            domain, name = scope & Domain("state_id", "=", state.id), f"Đối tác — {state.name}"
        else:
            if not self._tp_is_manager():
                raise AccessError(self.env._("Chỉ lãnh đạo xem danh sách nhà thầu phụ cần lưu ý."))
            xmlid, domain, name = ("tp_partner.action_partners_subcontractor",
                                   self._tp_dash_watch_domain(scope), "Nhà thầu phụ cần lưu ý")
        action = self.env["ir.actions.actions"]._for_xml_id(xmlid)
        context = safe_eval(action.get("context") or "{}", {"uid": self.env.uid})
        action.update({"name": name, "display_name": name, "domain": list(domain), "context": context,
                       "target": "current"})
        action.pop("path", None)
        return action

    @api.model
    def action_tp_partner_open_unresolved(self, line_id=None):
        """Open the unresolved Excel reconciliation list (or one specific line) for managers."""
        if not self._tp_is_manager():
            raise AccessError(self.env._("Chỉ lãnh đạo hoặc quản trị được mở danh sách dòng đối chiếu."))
        action = self.env["ir.actions.actions"]._for_xml_id("tp_partner.action_import_unresolved")
        if line_id:
            line = self.env["tp.partner.import.line"].browse(int(line_id)).exists()
            if line:
                form_id = self.env.ref("tp_partner.partner_import_line_form").id
                action.update({
                    "res_id": line.id,
                    "view_mode": "form",
                    "views": [[form_id, "form"]],
                    "target": "current",
                })
        return action

    @api.model
    def action_tp_partner_open_record(self, partner_id):
        """Open one directory partner in the profile form (/app/crm/<id>)."""
        self._tp_require_crm_viewer()
        partner = self.browse(int(partner_id)).exists()
        if not partner or not partner.tp_in_directory:
            raise UserError(self.env._("Đối tác không còn trong danh bạ."))
        partner.check_access("read")
        action = self.env["ir.actions.actions"]._for_xml_id("tp_partner.action_partners")
        form = self.env.ref("tp_partner.partner_directory_form").id
        action.update({"res_id": partner.id, "view_mode": "form", "views": [[form, "form"]], "target": "current"})
        return action

    @api.model
    def get_tp_partner_role_counts(self, domain=None):
        """Directory header chips: partners per role inside the action scope, read with the user's rights."""
        self._tp_require_crm_viewer()
        base = Domain(domain or []) & directory_domain()
        rows = []
        for role in self.env["tp.partner.role"].search([]):
            rows.append({
                "code": role.code, "label": role.name, "color": role.color,
                "count": self.search_count(base & Domain("tp_partner_role_ids", "in", role.ids)),
            })
        return rows
