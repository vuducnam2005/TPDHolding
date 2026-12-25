"""Unified backend services for the 5-page Kho thiết bị redesign (EQUIP-REDESIGN-001).

Extends ``tp.equipment.dashboard`` so every read automatically respects ``check_admin`` and
``tp_admin_delegation`` scoped access without introducing duplicate models or bypassing workflows.
"""
from datetime import date

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError

from .common import (
    AVAILABILITY,
    CUSTODY,
    HOLDING_CUSTODY,
    TECH_STATE,
    VERIFICATION,
    WARRANTY_STATE,
    check_admin,
    fold_text,
    is_admin,
    is_system_admin,
)
from .dashboard import IN_STOCK, PHYS_ACTIVE, SHARED_HELD, USER_HELD
from .import_batch import PENDING as IMPORT_PENDING
from .inventory import INVENTORY_STATES, RESULTS as INV_RESULTS, SCOPES as INV_SCOPES
from .move import MOVE_STATES, MOVE_TYPES
from .proposal import APPROVAL_STATES, PROGRESS, REVIEW_STATES
from .receipt import RECEIPT_SOURCE, RECEIPT_STATES
from .repair import TP_OPEN_STATES, TP_REQUEST_KIND, TP_REQUEST_STATE, TP_RESULT

EQUIPMENT_REQUEST_KINDS = ("equipment_assign", "equipment_swap", "equipment_repair", "equipment_purchase")
HANDOVER_MOVE_TYPES = ("assign", "transfer", "loan", "send_repair", "retire", "lost", "adjust", "reversal")
RETURN_MOVE_TYPES = ("return", "loan_return", "repair_return", "rental_return")

REPORT_DEFS = [
    ("by_department", "Thiết bị theo phòng ban", "Tổng hợp số lượng cá nhân, dùng chung và hiện trạng theo từng phòng ban HR."),
    ("by_holder", "Thiết bị theo người giữ", "Danh sách nhân viên đang quản lý thiết bị (gồm cảnh báo nhân viên đã nghỉ)."),
    ("in_stock_ready", "Thiết bị trong kho và sẵn sàng cấp", "Phân tách máy sẵn sàng cấp phát, máy chờ kiểm tra thực tế và máy đang hỏng/sửa."),
    ("handover_history", "Lịch sử bàn giao và thu hồi", "Nhật ký bàn giao, điều chuyển, cho mượn, thu hồi theo thiết bị và thời gian."),
    ("repairs_warranty", "Sửa chữa và bảo hành", "Tổng hợp phiếu sửa chữa/bảo trì và tình trạng hạn bảo hành thực tế."),
    ("inventory_discrepancies", "Kết quả kiểm kê và chênh lệch", "Các dòng chênh lệch thiếu, sai người giữ/vị trí, khác tình trạng và thiết bị thừa."),
]


def _fmt_date(val):
    if not val:
        return ""
    if isinstance(val, str):
        val = fields.Date.to_date(val)
    return val.strftime("%d/%m/%Y") if val else ""


def _fmt_dt(env, val):
    if not val:
        return ""
    if isinstance(val, str):
        val = fields.Datetime.from_string(val)
    if not val:
        return ""
    tz_name = env.context.get("tz") or env.user.tz or "Asia/Ho_Chi_Minh"
    local_dt = fields.Datetime.context_timestamp(env.user.with_context(tz=tz_name), val)
    return local_dt.strftime("%H:%M %d/%m/%Y")


def _safe_int(val):
    if val in (None, False, "", 0, "0"):
        return 0
    try:
        return int(val)
    except (TypeError, ValueError) as exc:
        raise ValidationError(_("Tham số lọc không hợp lệ.")) from exc


def _safe_date(val):
    if not val:
        return None
    try:
        return fields.Date.to_date(val)
    except (TypeError, ValueError) as exc:
        raise ValidationError(_("Định dạng ngày lọc không hợp lệ.")) from exc


class EquipmentHubService(models.AbstractModel):
    _inherit = "tp.equipment.dashboard"

    # ------------------------------------------------------------------ Sidebar badges & capabilities
    @api.model
    def get_sidebar_state(self):
        """Return permission-scoped meaningful badges & footer config rights."""
        check_admin(self.env, self)
        cids = self.env.companies.ids
        handover_badge = 0
        Move = self.env["tp.equipment.move"]
        if Move.has_access("read"):
            handover_badge += Move.search_count([
                ("company_id", "in", cids),
                ("state", "in", ("draft", "pending")),
            ])
        Receipt = self.env["tp.equipment.receipt"]
        if Receipt.has_access("read"):
            handover_badge += Receipt.search_count([
                ("company_id", "in", cids),
                ("state", "=", "draft"),
            ])

        work_badge = 0
        Repair = self.env["maintenance.request"]
        if Repair.has_access("read"):
            work_badge += Repair.search_count([
                ("company_id", "in", cids),
                ("tp_state", "in", list(TP_OPEN_STATES)),
            ])
        Proposal = self.env["tp.equipment.proposal"]
        if Proposal.has_access("read"):
            work_badge += Proposal.search_count([
                ("company_id", "in", cids),
                ("review_state", "in", ("draft", "review", "returned")),
                ("approval_state", "!=", "rejected"),
                ("progress", "not in", ("done", "cancel")),
            ])
        if "tp.request" in self.env:
            Req = self.env["tp.request"].sudo(False)
            if Req.has_access("read"):
                work_badge += Req.search_count([
                    ("company_id", "in", cids),
                    ("handler_kind", "in", list(EQUIPMENT_REQUEST_KINDS)),
                    "|",
                    ("approval_state", "in", ("submitted", "in_approval", "returned")),
                    "&", ("approval_state", "=", "approved"), ("execution_state", "in", ("waiting", "in_progress")),
                ])

        full_admin = is_admin(self.env)
        sys_admin = is_system_admin(self.env)
        return {
            "badges": {
                "handover": handover_badge,
                "requests_repairs": work_badge,
            },
            "can_config": full_admin,
            "can_system_config": sys_admin,
            "can_import": full_admin and self.env["tp.equipment.import.batch"].has_access("read"),
            "can_inventory": full_admin and self.env["tp.equipment.inventory"].has_access("read"),
            "is_delegated": not full_admin,
        }

    # ------------------------------------------------------------------ Reminder config wrappers
    @api.model
    def get_reminder_config(self):
        return self.env["tp.equipment.reminder.service"].get_config()

    @api.model
    def save_reminder_config(self, vals):
        return self.env["tp.equipment.reminder.service"].save_config(vals)

    @api.model
    def run_reminder_check_now(self):
        cids = list({*self.env.companies.ids, self.env.company.id})
        return self.env["tp.equipment.reminder.service"].run_reminders(company_ids=cids)

    # ------------------------------------------------------------------ Mục 1: Tổng quan v2
    def _v2_scope_domain(self, filters=None):
        check_admin(self.env, self)
        filters = filters or {}
        company_id = _safe_int(filters.get("company_id"))
        cids = [company_id] if (company_id and company_id in self.env.companies.ids) else list(self.env.companies.ids)
        domain = [("tp_code", "!=", False), ("company_id", "in", cids)]
        dept_id = _safe_int(filters.get("department_id"))
        cat_id = _safe_int(filters.get("category_id"))
        loc_id = _safe_int(filters.get("location_id"))
        if dept_id:
            domain.append(("tp_current_department_id", "=", dept_id))
        if cat_id:
            domain.append(("category_id", "=", cat_id))
        if loc_id:
            domain.append(("tp_location_id", "=", loc_id))
        return domain, cids

    @api.model
    def get_overview_v2(self, filters=None):
        """Mục 1 — Tổng quan kho: 4 KPIs, explicit stock breakdown, actionable queue, 2 charts & recent activity."""
        domain, cids = self._v2_scope_domain(filters)
        filters = filters or {}
        Equipment = self.env["maintenance.equipment"].with_context(active_test=False)
        phys_dom = domain + PHYS_ACTIVE

        managed_total = Equipment.search_count(phys_dom)
        emp_count = Equipment.search_count(phys_dom + USER_HELD)
        shared_count = Equipment.search_count(phys_dom + SHARED_HELD)
        in_use_total = emp_count + shared_count
        in_stock_total = Equipment.search_count(phys_dom + IN_STOCK)
        available_ready = Equipment.search_count(phys_dom + [("tp_availability", "=", "available")])
        stock_unverified = Equipment.search_count(phys_dom + IN_STOCK + [("tp_availability", "=", "check")])
        unverified_all = Equipment.search_count(phys_dom + [("tp_verification", "=", "source")])
        broken_count = Equipment.search_count(phys_dom + [("tp_technical_state", "=", "broken")])
        limited_count = Equipment.search_count(phys_dom + [("tp_technical_state", "=", "limited")])
        reserved_count = Equipment.search_count(phys_dom + [("tp_availability", "=", "reserved")])
        in_repair_count = Equipment.search_count(phys_dom + [("tp_availability", "=", "repair")])
        offboard_count = Equipment.search_count(phys_dom + [("tp_employee_archived", "=", True)])
        draft_count = Equipment.search_count(domain + [("tp_lifecycle", "=", "draft")])
        retired_count = Equipment.search_count(domain + [("tp_lifecycle", "=", "retired")])

        # Actionable work counts & items
        action_items = []
        Move = self.env["tp.equipment.move"]
        pending_moves_count = 0
        if Move.has_access("read"):
            pending_moves = Move.search([
                ("company_id", "in", cids),
                ("state", "in", ("draft", "pending")),
            ], order="date asc, id desc", limit=15)
            pending_moves_count = Move.search_count([("company_id", "in", cids), ("state", "in", ("draft", "pending"))])
            mtype_map = dict(MOVE_TYPES)
            for mv in pending_moves[:6]:
                target = mv.target_employee_id.name or mv.target_department_id.name or mv.target_location_id.name or ""
                action_items.append({
                    "id": f"move-{mv.id}",
                    "category": "handover",
                    "priority": "high" if mv.state == "pending" else "medium",
                    "priority_label": _("Ưu tiên") if mv.state == "pending" else _("Nháp"),
                    "title": _("Phiếu %s đang %s", mtype_map.get(mv.move_type, mv.move_type).lower(),
                               dict(MOVE_STATES).get(mv.state, mv.state).lower()),
                    "subject": f"{mv.name} · {target}" if target else mv.name,
                    "meta": _("%s thiết bị", mv.line_count),
                    "time_label": _fmt_date(mv.date),
                    "open_kind": "record",
                    "res_model": "tp.equipment.move",
                    "res_id": mv.id,
                    "action_label": _("Mở phiếu"),
                })

        # Open tp.request equipment requests
        open_eq_requests_count = 0
        if "tp.request" in self.env:
            Req = self.env["tp.request"].sudo(False)
            if Req.has_access("read"):
                req_dom = [
                    ("company_id", "in", cids),
                    ("handler_kind", "in", list(EQUIPMENT_REQUEST_KINDS)),
                    "|",
                    ("approval_state", "in", ("submitted", "in_approval", "returned")),
                    "&", ("approval_state", "=", "approved"), ("execution_state", "in", ("waiting", "in_progress")),
                ]
                open_eq_requests_count = Req.search_count(req_dom)
                recent_reqs = sorted(
                    Req.search(req_dom, order="id desc", limit=20),
                    key=lambda r: (not bool(r.is_overdue), -r.id),
                )[:6]
                for req in recent_reqs:
                    needs_exec = req.approval_state == "approved" and req.execution_state in ("waiting", "in_progress")
                    action_items.append({
                        "id": f"tpreq-{req.id}",
                        "category": "request",
                        "priority": "high" if (req.is_overdue or needs_exec) else "medium",
                        "priority_label": _("Quá hạn") if req.is_overdue else (_("Chờ cấp phát") if needs_exec else _("Chờ duyệt")),
                        "title": req.title or req.code,
                        "subject": f"{req.code} · {req.requester_name_snap or req.requester_user_id.name}",
                        "meta": req.department_name_snap or "",
                        "time_label": _fmt_date(req.needed_date or (req.submitted_at.date() if req.submitted_at else None)),
                        "open_kind": "tp_request",
                        "res_model": "tp.request",
                        "res_id": req.id,
                        "action_label": _("Mở yêu cầu"),
                    })

        # Open proposals
        Proposal = self.env["tp.equipment.proposal"]
        open_proposals_count = 0
        if Proposal.has_access("read"):
            prop_dom = [
                ("company_id", "in", cids),
                ("review_state", "in", ("draft", "review", "returned")),
                ("approval_state", "!=", "rejected"),
                ("progress", "not in", ("done", "cancel")),
            ]
            open_proposals_count = Proposal.search_count(prop_dom)
            for prop in Proposal.search(prop_dom, order="date desc, id desc", limit=4):
                action_items.append({
                    "id": f"prop-{prop.id}",
                    "category": "proposal",
                    "priority": "medium" if prop.review_state == "review" else "low",
                    "priority_label": dict(REVIEW_STATES).get(prop.review_state, ""),
                    "title": prop.title,
                    "subject": f"{prop.name} · {prop.requester_employee_id.name or prop.requester_department_id.name or _('Kho thiết bị')}",
                    "meta": _("%s dòng đề xuất", prop.line_count),
                    "time_label": _fmt_date(prop.date) if prop.date_known else _("Chưa rõ ngày"),
                    "open_kind": "record",
                    "res_model": "tp.equipment.proposal",
                    "res_id": prop.id,
                    "action_label": _("Xem đề xuất"),
                })

        # Open repairs
        Repair = self.env["maintenance.request"]
        open_repairs_count = 0
        if Repair.has_access("read"):
            eq_ids = Equipment.search(domain).ids
            rep_dom = [("company_id", "in", cids), ("equipment_id", "in", eq_ids), ("tp_state", "in", list(TP_OPEN_STATES))]
            open_repairs_count = Repair.search_count(rep_dom)
            for req in Repair.search(rep_dom, order="tp_deadline asc, id desc", limit=5):
                action_items.append({
                    "id": f"rep-{req.id}",
                    "category": "repair",
                    "priority": "high" if req.tp_overdue else "medium",
                    "priority_label": _("Quá hạn") if req.tp_overdue else dict(TP_REQUEST_STATE).get(req.tp_state, ""),
                    "title": req.name,
                    "subject": f"{req.tp_code or ''} · {req.equipment_id.display_name or ''}".strip(" ·"),
                    "meta": dict(TP_REQUEST_KIND).get(req.tp_kind, ""),
                    "time_label": _fmt_date(req.tp_deadline) or _fmt_date(req.tp_report_date),
                    "open_kind": "record",
                    "res_model": "maintenance.request",
                    "res_id": req.id,
                    "action_label": _("Mở sửa chữa"),
                })

        # Reminders: warranty expiring, repair due/overdue, overdue loans
        reminders = self.env["tp.equipment.reminder.service"].collect_alerts(company_ids=cids)
        for alert in reminders[:6]:
            if alert["kind"] in ("repair_due", "repair_overdue"):
                continue  # Already covered above with exact repair rows
            action_items.append({
                "id": f"rem-{alert['kind']}-{alert['res_id']}",
                "category": alert["kind"],
                "priority": alert["priority"],
                "priority_label": _("Cao") if alert["priority"] == "high" else _("Theo dõi"),
                "title": alert["title"],
                "subject": alert["target_label"],
                "meta": _("Hạn %s", alert["due_display"]),
                "time_label": alert["due_display"],
                "open_kind": "record",
                "res_model": alert["res_model"],
                "res_id": alert["res_id"],
                "action_label": alert["action_label"],
            })

        # Unresolved inventory discrepancies on closed inventories
        unresolved_inv_count = 0
        InvLine = self.env["tp.equipment.inventory.line"]
        if InvLine.has_access("read"):
            inv_dom = [
                ("inventory_id.company_id", "in", cids),
                ("inventory_id.state", "=", "closed"),
                ("adjust_move_id", "=", False),
                ("result", "in", ("missing", "wrong_place", "state_diff", "extra")),
            ]
            unresolved_inv_count = InvLine.search_count(inv_dom)
            if unresolved_inv_count:
                sample_inv = InvLine.search(inv_dom, order="id desc", limit=1).inventory_id
                action_items.append({
                    "id": f"inv-disc-{sample_inv.id}",
                    "category": "inventory",
                    "priority": "high",
                    "priority_label": _("Chênh lệch"),
                    "title": _("%s dòng chênh lệch kiểm kê chưa xử lý", unresolved_inv_count),
                    "subject": f"{sample_inv.name} · {sample_inv.title}",
                    "meta": _("Cần xem trước & lập phiếu điều chỉnh"),
                    "time_label": _fmt_date(sample_inv.date),
                    "open_kind": "record",
                    "res_model": "tp.equipment.inventory",
                    "res_id": sample_inv.id,
                    "action_label": _("Mở kiểm kê"),
                })

        # Offboarded employees still holding devices
        if offboard_count:
            for eq in Equipment.search(phys_dom + [("tp_employee_archived", "=", True)], limit=4):
                action_items.append({
                    "id": f"offboard-{eq.id}",
                    "category": "offboard",
                    "priority": "high",
                    "priority_label": _("Thu hồi"),
                    "title": _("Nhân viên đã nghỉ còn giữ thiết bị"),
                    "subject": f"{eq.display_name} · {eq.tp_employee_id.name}",
                    "meta": _("Cần lập phiếu thu hồi về kho"),
                    "time_label": "",
                    "open_kind": "record",
                    "res_model": "maintenance.equipment",
                    "res_id": eq.id,
                    "action_label": _("Mở hồ sơ"),
                })

        # Broken devices without an open repair
        if broken_count:
            for eq in Equipment.search(phys_dom + [("tp_technical_state", "=", "broken")], limit=3):
                if eq.tp_open_request_count == 0:
                    action_items.append({
                        "id": f"broken-{eq.id}",
                        "category": "broken",
                        "priority": "high",
                        "priority_label": _("Đang hỏng"),
                        "title": _("Thiết bị đang hỏng chưa có phiếu sửa"),
                        "subject": eq.display_name,
                        "meta": eq.tp_condition_note or _("Cần kiểm tra hoặc lập phiếu sửa chữa"),
                        "time_label": "",
                        "open_kind": "record",
                        "res_model": "maintenance.equipment",
                        "res_id": eq.id,
                        "action_label": _("Mở thiết bị"),
                    })

        # Pending import source lines (admin only)
        pending_import_count = 0
        ImpLine = self.env["tp.equipment.import.line"]
        if ImpLine.has_access("read"):
            pending_import_count = ImpLine.search_count([
                ("batch_id.company_id", "in", cids),
                ("disposition", "in", list(IMPORT_PENDING)),
                ("applied", "=", False),
            ])
            if pending_import_count:
                action_items.append({
                    "id": "import-pending",
                    "category": "reconciliation",
                    "priority": "low",
                    "priority_label": _("Đối chiếu"),
                    "title": _("%s dòng nhập nguồn chờ bổ sung thông tin", pending_import_count),
                    "subject": _("Dữ liệu nhập từ Excel chưa đủ ánh xạ"),
                    "meta": _("Không tự gộp; cần xác minh tay"),
                    "time_label": "",
                    "open_kind": "hub_tab",
                    "hub_action": "tp_equipment.action_inventory_reports_hub",
                    "hub_tab": "reconciliation",
                    "action_label": _("Đối chiếu"),
                })

        # Sort actionable items by priority
        prio_rank = {"high": 0, "medium": 1, "low": 2}
        action_items.sort(key=lambda r: (prio_rank.get(r["priority"], 3), r["id"]))

        need_action_total = (
            pending_moves_count + open_eq_requests_count + open_proposals_count + open_repairs_count
            + broken_count + offboard_count + unresolved_inv_count
        )

        # 4 clear KPI cards
        kpis = [
            {
                "key": "managed",
                "label": _("Thiết bị đang quản lý"),
                "value": managed_total,
                "sub": _("%s nháp · %s ngừng quản lý", draft_count, retired_count)
                if (draft_count or retired_count) else _("Thiết bị vật lý đang hoạt động"),
                "tone": "primary",
                "icon": "inventory_2",
                "drill": "managed",
            },
            {
                "key": "in_use",
                "label": _("Đang sử dụng"),
                "value": in_use_total,
                "sub": _("%s cá nhân · %s dùng chung / vị trí", emp_count, shared_count),
                "tone": "info",
                "icon": "person",
                "drill": "in_use",
            },
            {
                "key": "available",
                "label": _("Sẵn sàng cấp phát"),
                "value": available_ready,
                "sub": _("%s ở kho (%s chờ kiểm tra thực tế)", in_stock_total, stock_unverified)
                if in_stock_total else _("Hiện không có thiết bị trong kho"),
                "tone": "success" if available_ready else "warning",
                "icon": "check_circle",
                "drill": "available" if available_ready else "in_stock",
            },
            {
                "key": "attention",
                "label": _("Việc & thiết bị cần xử lý"),
                "value": need_action_total,
                "sub": _("%s phiếu chờ · %s yêu cầu · %s sửa chữa · %s hỏng",
                         pending_moves_count, open_eq_requests_count + open_proposals_count,
                         open_repairs_count, broken_count),
                "tone": "danger" if need_action_total else "success",
                "icon": "warning",
                "drill": "attention",
            },
        ]

        # Transparent 6-state breakdown (never confuses in-stock with ready-to-assign)
        stock_breakdown = [
            {"key": "in_stock", "label": _("Đang ở kho"), "count": in_stock_total, "tone": "teal", "drill": "in_stock"},
            {"key": "available", "label": _("Sẵn sàng cấp phát"), "count": available_ready, "tone": "success", "drill": "available"},
            {"key": "unverified", "label": _("Chưa kiểm tra thực tế"), "count": unverified_all, "tone": "warning", "drill": "unverified"},
            {"key": "reserved", "label": _("Đang có phiếu chờ"), "count": reserved_count, "tone": "info", "drill": "moves_pending"},
            {"key": "repair", "label": _("Đang gửi sửa"), "count": in_repair_count, "tone": "warning", "drill": "open_repairs"},
            {"key": "broken", "label": _("Đang hỏng / hạn chế"), "count": broken_count + limited_count, "tone": "danger", "drill": "faulty"},
        ]

        # Chart 1: Distribution by category & by department (no overlapping donut, no fake financials)
        cat_groups = Equipment._read_group(phys_dom, ["category_id"], ["__count"])
        cat_rows = sorted(
            [
                {
                    "key": cat.id if cat else 0,
                    "label": cat.name if cat else _("Chưa phân loại"),
                    "count": cnt,
                    "pct": round(cnt * 100.0 / managed_total, 1) if managed_total else 0.0,
                }
                for cat, cnt in cat_groups if cnt
            ],
            key=lambda r: (-r["count"], r["label"]),
        )[:10]

        departments = self.env["hr.department"].search([
            "|", ("company_id", "=", False), ("company_id", "in", cids),
        ], order="name")
        dept_rows = self._tp_department_rows(domain, departments, Equipment)[:10]
        dept_max = max((r["count"] for r in dept_rows), default=1) or 1
        for r in dept_rows:
            r["pct"] = round(r["count"] * 100.0 / dept_max, 1)

        # Chart 2: Handover & Return/Receipt monthly trend (last 6 months from real done moves)
        today = fields.Date.context_today(self)
        first_month = date(today.year, today.month, 1) - relativedelta(months=5)
        month_buckets = {}
        month_order = []
        for offset in range(6):
            mdate = first_month + relativedelta(months=offset)
            mkey = mdate.strftime("%Y-%m")
            month_order.append(mkey)
            month_buckets[mkey] = {
                "key": mkey,
                "label": mdate.strftime("%m/%Y"),
                "handover": 0,
                "return_in": 0,
            }
        if Move.has_access("read"):
            recent_done_moves = Move.search([
                ("company_id", "in", cids),
                ("state", "=", "done"),
                ("move_type", "not in", ("opening",)),
                ("date", ">=", fields.Date.to_string(first_month)),
            ])
            for mv in recent_done_moves:
                mkey = mv.date.strftime("%Y-%m") if mv.date else ""
                if mkey not in month_buckets:
                    continue
                if mv.move_type in ("assign", "transfer", "loan"):
                    month_buckets[mkey]["handover"] += mv.line_count or 1
                elif mv.move_type in ("return", "loan_return", "repair_return"):
                    month_buckets[mkey]["return_in"] += mv.line_count or 1
        Receipt = self.env["tp.equipment.receipt"]
        if Receipt.has_access("read"):
            recent_receipts = Receipt.search([
                ("company_id", "in", cids),
                ("state", "=", "done"),
                ("date", ">=", fields.Date.to_string(first_month)),
            ])
            for rc in recent_receipts:
                mkey = rc.date.strftime("%Y-%m") if rc.date else ""
                if mkey in month_buckets:
                    month_buckets[mkey]["return_in"] += rc.line_count or 1

        monthly_moves = [month_buckets[k] for k in month_order]
        has_monthly_data = any(m["handover"] or m["return_in"] for m in monthly_moves)

        # Recent activities (unified real events with permission-checked links)
        activities = []
        if Move.has_access("read"):
            mtype_map = dict(MOVE_TYPES)
            mv_list = Move.search([
                ("company_id", "in", cids),
                ("state", "in", ("pending", "done")),
                ("move_type", "!=", "opening"),
            ], order="date_done desc, date desc, id desc", limit=8)
            for mv in mv_list:
                target = mv.target_employee_id.name or mv.target_employee_name or mv.target_department_id.name or mv.target_location_id.name or ""
                activities.append({
                    "id": f"act-mv-{mv.id}",
                    "kind": "move",
                    "icon": "swap_horiz",
                    "tone": "info" if mv.move_type in ("assign", "transfer", "loan") else "teal",
                    "title": f"{mtype_map.get(mv.move_type, mv.move_type)} · {mv.name}",
                    "detail": _("%s thiết bị%s", mv.line_count, f" · {target}" if target else ""),
                    "actor": (mv.done_by_id or mv.responsible_id).name or "",
                    "timestamp": _fmt_dt(self.env, mv.date_done or mv.write_date),
                    "sort_key": str(mv.date_done or mv.write_date or ""),
                    "res_model": "tp.equipment.move",
                    "res_id": mv.id,
                })
        if Receipt.has_access("read"):
            for rc in Receipt.search([("company_id", "in", cids), ("state", "=", "done")], order="done_date desc, id desc", limit=4):
                activities.append({
                    "id": f"act-rc-{rc.id}",
                    "kind": "receipt",
                    "icon": "move_to_inbox",
                    "tone": "success",
                    "title": _("Nhập kho · %s", rc.name),
                    "detail": _("%s thiết bị · %s", rc.line_count, dict(RECEIPT_SOURCE).get(rc.source, "")),
                    "actor": (rc.done_by_id or rc.create_uid).name or "",
                    "timestamp": _fmt_dt(self.env, rc.done_date or rc.write_date),
                    "sort_key": str(rc.done_date or rc.write_date or ""),
                    "res_model": "tp.equipment.receipt",
                    "res_id": rc.id,
                })
        if Repair.has_access("read"):
            for rp in Repair.search([("company_id", "in", cids)], order="write_date desc, id desc", limit=4):
                activities.append({
                    "id": f"act-rp-{rp.id}",
                    "kind": "repair",
                    "icon": "build",
                    "tone": "warning",
                    "title": f"{dict(TP_REQUEST_KIND).get(rp.tp_kind, '')} · {rp.tp_code or rp.name}",
                    "detail": f"{rp.equipment_id.display_name or ''} · {dict(TP_REQUEST_STATE).get(rp.tp_state, '')}".strip(" ·"),
                    "actor": (rp.tp_done_by_id or rp.create_uid).name or "",
                    "timestamp": _fmt_dt(self.env, rp.tp_done_date or rp.write_date),
                    "sort_key": str(rp.tp_done_date or rp.write_date or ""),
                    "res_model": "maintenance.request",
                    "res_id": rp.id,
                })
        Inventory = self.env["tp.equipment.inventory"]
        if Inventory.has_access("read"):
            for inv in Inventory.search([("company_id", "in", cids), ("state", "in", ("counting", "closed"))], order="write_date desc, id desc", limit=3):
                activities.append({
                    "id": f"act-inv-{inv.id}",
                    "kind": "inventory",
                    "icon": "fact_check",
                    "tone": "primary",
                    "title": _("Kiểm kê · %s (%s)", inv.name, inv.title),
                    "detail": _("%s/%s có mặt · %s", inv.found_count, inv.expected_count, dict(INVENTORY_STATES).get(inv.state, "")),
                    "actor": (inv.closed_by_id or inv.responsible_id).name or "",
                    "timestamp": _fmt_dt(self.env, inv.closed_date or inv.snapshot_date or inv.write_date),
                    "sort_key": str(inv.closed_date or inv.snapshot_date or inv.write_date or ""),
                    "res_model": "tp.equipment.inventory",
                    "res_id": inv.id,
                })
        activities.sort(key=lambda r: r["sort_key"], reverse=True)

        # Filter dropdown options
        categories = self.env["maintenance.equipment.category"].search([("active", "=", True)], order="tp_sequence, name")
        locations = self.env["tp.equipment.location"].search([("company_id", "in", cids)], order="name")
        companies = [{"id": c.id, "name": c.name} for c in self.env.companies]
        dept_opts = [{"id": d.id, "name": d.display_name} for d in departments]
        if not is_admin(self.env) and hasattr(self.env.user, "_tp_delegation_departments"):
            own_ids = set(self.env.user._tp_delegation_departments().ids)
            dept_opts = [d for d in dept_opts if d["id"] not in own_ids]

        return {
            "updated_at": _fmt_dt(self.env, fields.Datetime.now()),
            "filters": {
                "company_id": _safe_int(filters.get("company_id")),
                "department_id": _safe_int(filters.get("department_id")),
                "category_id": _safe_int(filters.get("category_id")),
                "location_id": _safe_int(filters.get("location_id")),
            },
            "options": {
                "companies": companies,
                "departments": dept_opts,
                "categories": [{"id": c.id, "name": c.name} for c in categories],
                "locations": [{"id": loc.id, "name": loc.display_name} for loc in locations],
            },
            "kpis": kpis,
            "stock_breakdown": stock_breakdown,
            "action_items": action_items[:12],
            "action_items_total": len(action_items),
            "charts": {
                "by_category": cat_rows,
                "by_department": dept_rows,
                "monthly_moves": monthly_moves,
                "has_monthly_data": has_monthly_data,
            },
            "recent_activities": activities[:10],
            "permissions": {
                "can_create_move": is_admin(self.env) or self.env.user._tp_has_admin_delegation()
                if hasattr(self.env.user, "_tp_has_admin_delegation") else is_admin(self.env),
                "can_config": is_admin(self.env),
            },
        }

    # ------------------------------------------------------------------ Mục 3: Cấp phát và thu hồi
    @api.model
    def get_handover_hub(self, params=None):
        """Return tab counts & rows for Mục 3 (Bàn giao & điều chuyển | Thu hồi | Nhập thiết bị)."""
        check_admin(self.env, self)
        params = params or {}
        tab = params.get("tab") or "handover"
        state_filter = params.get("state") or ""
        type_filter = params.get("move_type") or ""
        query = (params.get("query") or "").strip()
        date_from = _safe_date(params.get("date_from"))
        date_to = _safe_date(params.get("date_to"))
        cids = self.env.companies.ids

        Move = self.env["tp.equipment.move"]
        Receipt = self.env["tp.equipment.receipt"]
        can_move = Move.has_access("read")
        can_receipt = Receipt.has_access("read")

        counts = {
            "handover": Move.search_count([("company_id", "in", cids), ("move_type", "in", list(HANDOVER_MOVE_TYPES))]) if can_move else 0,
            "return": Move.search_count([("company_id", "in", cids), ("move_type", "in", list(RETURN_MOVE_TYPES))]) if can_move else 0,
            "receipt": Receipt.search_count([("company_id", "in", cids)]) if can_receipt else 0,
            "pending": Move.search_count([("company_id", "in", cids), ("state", "in", ("draft", "pending"))]) if can_move else 0,
        }

        rows = []
        export_domain = [("company_id", "in", cids)]
        export_model = "tp.equipment.receipt" if tab == "receipt" else "tp.equipment.move"
        needle = fold_text(query)

        if tab == "receipt":
            if can_receipt:
                dom = [("company_id", "in", cids)]
                if state_filter:
                    dom.append(("state", "=", state_filter))
                if type_filter:
                    dom.append(("source", "=", type_filter))
                if date_from:
                    dom.append(("date", ">=", fields.Date.to_string(date_from)))
                if date_to:
                    dom.append(("date", "<=", fields.Date.to_string(date_to)))
                export_domain = dom
                src_map = dict(RECEIPT_SOURCE)
                st_map = dict(RECEIPT_STATES)
                for rc in Receipt.search(dom, order="date desc, id desc", limit=200):
                    supplier = rc.supplier_id.name or _("Nội bộ / không có NCC")
                    loc = rc.location_id.display_name if rc.location_id else _("Kho thiết bị")
                    hay = f"{rc.name} {rc.document_ref or ''} {supplier} {loc} {' '.join(rc.line_ids.mapped('name'))}"
                    if needle and needle not in fold_text(hay):
                        continue
                    rows.append({
                        "id": rc.id,
                        "res_model": "tp.equipment.receipt",
                        "code": rc.name,
                        "type_key": rc.source,
                        "type_label": src_map.get(rc.source, rc.source),
                        "from_text": supplier,
                        "to_text": loc,
                        "line_count": rc.line_count,
                        "date_display": _fmt_date(rc.date),
                        "done_display": _fmt_dt(self.env, rc.done_date),
                        "responsible": (rc.done_by_id or rc.create_uid).name or "",
                        "state": rc.state,
                        "state_label": st_map.get(rc.state, rc.state),
                        "can_print_pdf": False,
                        "next_action": "open",
                        "next_label": _("Mở phiếu nhập"),
                    })
        elif can_move:
            allowed_types = RETURN_MOVE_TYPES if tab == "return" else HANDOVER_MOVE_TYPES
            dom = [("company_id", "in", cids), ("move_type", "in", list(allowed_types))]
            if state_filter:
                dom.append(("state", "=", state_filter))
            if type_filter and type_filter in allowed_types:
                dom.append(("move_type", "=", type_filter))
            if date_from:
                dom.append(("date", ">=", fields.Date.to_string(date_from)))
            if date_to:
                dom.append(("date", "<=", fields.Date.to_string(date_to)))
            export_domain = dom
            mtype_map = dict(MOVE_TYPES)
            st_map = dict(MOVE_STATES)
            for mv in Move.search(dom, order="date desc, id desc", limit=200):
                first_line = mv.line_ids[:1]
                from_text = first_line.from_text if first_line else _("Kho thiết bị")
                if mv.line_count > 1 and len(set(mv.line_ids.mapped("from_text"))) > 1:
                    from_text = _("Nhiều nguồn (%s)", mv.line_count)
                if mv.target_employee_deleted and mv.target_employee_name:
                    to_text = f"{mv.target_employee_name} (Đã xóa)"
                elif mv.target_employee_id:
                    to_text = mv.target_employee_id.name
                elif mv.target_department_id:
                    to_text = mv.target_department_id.name
                elif mv.target_location_id:
                    to_text = mv.target_location_id.display_name
                elif mv.target_partner_id:
                    to_text = mv.target_partner_id.name
                elif first_line and first_line.to_text:
                    to_text = first_line.to_text
                else:
                    to_text = _("Kho thiết bị")
                eq_names = " ".join(mv.line_ids.equipment_id.mapped("display_name"))
                hay = f"{mv.name} {mtype_map.get(mv.move_type, '')} {from_text} {to_text} {eq_names} {mv.reason or ''}"
                if needle and needle not in fold_text(hay):
                    continue
                next_action = "open"
                next_label = _("Xem phiếu")
                if mv.state == "draft" and is_admin(self.env):
                    next_action = "confirm"
                    next_label = _("Xác nhận giữ chỗ")
                elif mv.state == "pending" and is_admin(self.env):
                    next_action = "done"
                    next_label = _("Hoàn tất bàn giao")
                rows.append({
                    "id": mv.id,
                    "res_model": "tp.equipment.move",
                    "code": mv.name,
                    "type_key": mv.move_type,
                    "type_label": mtype_map.get(mv.move_type, mv.move_type),
                    "from_text": from_text,
                    "to_text": to_text,
                    "line_count": mv.line_count,
                    "date_display": _fmt_date(mv.date),
                    "done_display": _fmt_dt(self.env, mv.date_done),
                    "responsible": (mv.done_by_id or mv.responsible_id).name or "",
                    "state": mv.state,
                    "state_label": st_map.get(mv.state, mv.state),
                    "reversed": bool(mv.reversed_by_id),
                    "can_print_pdf": mv.state in ("pending", "done"),
                    "pdf_url": f"/tp_equipment/move/{mv.id}/handover.pdf" if mv.state in ("pending", "done") else "",
                    "next_action": next_action,
                    "next_label": next_label,
                })

        type_options = (
            [{"key": k, "label": v} for k, v in RECEIPT_SOURCE]
            if tab == "receipt"
            else [{"key": k, "label": dict(MOVE_TYPES)[k]} for k in (RETURN_MOVE_TYPES if tab == "return" else HANDOVER_MOVE_TYPES)]
        )
        state_options = (
            [{"key": k, "label": v} for k, v in RECEIPT_STATES]
            if tab == "receipt"
            else [{"key": k, "label": v} for k, v in MOVE_STATES]
        )
        return {
            "tab": tab,
            "counts": counts,
            "rows": rows,
            "type_options": type_options,
            "state_options": state_options,
            "export_model": export_model,
            "export_domain": export_domain,
            "can_create_move": is_admin(self.env),
            "can_quick_handover": is_admin(self.env) or (
                hasattr(self.env.user, "_tp_has_admin_delegation") and self.env.user._tp_has_admin_delegation()
            ),
            "can_create_receipt": is_admin(self.env) and can_receipt,
        }

    @api.model
    def get_bulk_candidates(self, mode="assign", employee_id=0, query=""):
        """Return devices with explicit eligibility + blocking reason for multi-device handover modal (8.2)."""
        check_admin(self.env, self)
        if mode not in ("assign", "return", "swap"):
            raise ValidationError(_("Nghiệp vụ không hợp lệ."))
        emp_id = _safe_int(employee_id)
        cids = self.env.companies.ids

        # Employees list (for step 2 selector, respecting delegated admin scope)
        emp_dom = [("company_id", "in", cids)]
        if mode in ("assign", "swap"):
            emp_dom.append(("active", "=", True))
        if not is_admin(self.env) and hasattr(self.env.user, "_tp_delegation_departments"):
            own_ids = self.env.user._tp_delegation_departments().ids
            emp_dom += [("department_id", "!=", False), ("department_id", "not in", own_ids)]
        employees = self.env["hr.employee"].with_context(active_test=False).search(emp_dom, order="name")
        emp_opts = [
            {
                "id": e.id,
                "name": e.name,
                "code": e.tp_employee_code or "",
                "department": e.department_id.name if e.department_id else "",
                "active": bool(e.active),
            }
            for e in employees
        ]

        Equipment = self.env["maintenance.equipment"].with_context(active_test=False)
        base_dom = [
            ("company_id", "in", cids),
            ("tp_asset_class", "in", ("device", "component")),
            ("tp_parent_id", "=", False),
            ("tp_lifecycle", "=", "active"),
        ]
        if mode == "return":
            if emp_id:
                cand_dom = base_dom + [("tp_employee_id", "=", emp_id)]
            else:
                cand_dom = base_dom + [("tp_custody", "in", list(HOLDING_CUSTODY))]
        else:
            # Show in-stock items (both eligible and ineligible so user sees exact blocking reasons)
            cand_dom = base_dom + [("tp_custody", "=", "stock")]

        machines = Equipment.search(cand_dom, order="tp_code, id", limit=200)
        tech_map = dict(TECH_STATE)
        needle = fold_text(query)

        def serialize(eq, check_mode):
            if check_mode == "assign":
                problem = eq._tp_assign_problem()
            else:
                problem = False
                if eq.tp_lifecycle != "active":
                    problem = _("Thiết bị không còn đang quản lý.")
                elif eq.tp_custody not in HOLDING_CUSTODY:
                    problem = _("Thiết bị không ở trạng thái đang giao / sử dụng.")
                elif emp_id and eq.tp_employee_id.id != emp_id:
                    problem = _("Thiết bị thuộc người giữ khác.")
                elif eq._tp_has_pending():
                    problem = _("Đang chờ bàn giao ở phiếu %s.", eq.tp_pending_move_id.name or "")
            return {
                "id": eq.id,
                "code": eq.tp_code or "",
                "name": eq.name or "",
                "category": eq.category_id.name if eq.category_id else "",
                "holder_text": eq.tp_holder_display or eq.tp_holder_text or "",
                "location_text": eq.tp_location_id.display_name if eq.tp_location_id else _("Kho thiết bị"),
                "technical_state": eq.tp_technical_state,
                "technical_state_label": tech_map.get(eq.tp_technical_state, ""),
                "is_unverified": eq._tp_is_unverified(),
                "version": eq.tp_version,
                "eligible": not bool(problem),
                "blocking_reason": problem or "",
                "employee_id": eq.tp_employee_id.id or 0,
                "employee_name": eq.tp_employee_id.name if eq.tp_employee_id else "",
            }

        items = []
        for eq in machines:
            hay = f"{eq.tp_code or ''} {eq.name or ''} {eq.serial_no or ''} {eq.category_id.name or ''} {eq.tp_employee_id.name or ''}"
            if needle and needle not in fold_text(hay):
                continue
            items.append(serialize(eq, "return" if mode == "return" else "assign"))
        items.sort(key=lambda r: (not r["eligible"], r["code"], r["id"]))

        held_items = []
        if mode == "swap" and emp_id:
            for eq in Equipment.search(base_dom + [("tp_custody", "in", ("employee", "loan")), ("tp_employee_id", "=", emp_id)], order="tp_code, id"):
                held_items.append(serialize(eq, "return"))

        return {
            "mode": mode,
            "employees": emp_opts,
            "items": items,
            "held_items": held_items,
            "policy_notice": _(
                "Chính sách xử lý: Nguyên tử (toàn bộ). Hệ thống khóa và kiểm tra lại từng thiết bị khi xác nhận; "
                "nếu bất kỳ thiết bị nào thay đổi trạng thái hoặc không đủ điều kiện, toàn bộ thao tác sẽ dừng và không ghi một phần."
            ),
        }

    @api.model
    def run_move_transition(self, move_id, transition):
        check_admin(self.env)
        move = self.env["tp.equipment.move"].browse(_safe_int(move_id)).exists()
        if not move:
            raise UserError(_("Không tìm thấy phiếu bàn giao."))
        if transition == "confirm":
            move.action_confirm()
            return {"message": _("Đã xác nhận giữ chỗ cho phiếu %s.", move.name)}
        if transition == "done":
            move.action_done()
            return {"message": _("Đã hoàn tất bàn giao phiếu %s.", move.name)}
        raise ValidationError(_("Thao tác chuyển trạng thái không hợp lệ."))

    # ------------------------------------------------------------------ Mục 4: Yêu cầu và sửa chữa
    @api.model
    def get_requests_repairs_hub(self, params=None):
        """Return unified Mục 4 hub: Yêu cầu thiết bị (tp.request + tp.equipment.proposal) & Sửa chữa/bảo trì."""
        check_admin(self.env, self)
        params = params or {}
        tab = params.get("tab") or "requests"
        bucket = params.get("bucket") or "all"
        req_type = params.get("req_type") or ""
        query = (params.get("query") or "").strip()
        needle = fold_text(query)
        cids = self.env.companies.ids
        uid = self.env.uid

        # Tab 1: Unified Equipment Requests (tp.request + tp.equipment.proposal)
        request_rows = []
        req_bucket_counts = {"all": 0, "mine": 0, "in_progress": 0, "done": 0, "closed_neg": 0}
        if "tp.request" in self.env:
            Req = self.env["tp.request"].sudo(False)
            if Req.has_access("read"):
                app_map = dict(Req._fields["approval_state"]._description_selection(self.env))
                exec_map = dict(Req._fields["execution_state"]._description_selection(self.env))
                kind_map = {
                    "equipment_assign": _("Cấp mới"),
                    "equipment_swap": _("Đổi máy"),
                    "equipment_repair": _("Báo hỏng / sửa chữa"),
                    "equipment_purchase": _("Mua sắm thiết bị"),
                }
                reqs = Req.search([
                    ("company_id", "in", cids),
                    ("handler_kind", "in", list(EQUIPMENT_REQUEST_KINDS)),
                ], order="id desc", limit=200)
                for rec in reqs:
                    is_approver = uid in rec.current_approver_ids.ids and rec.approval_state in ("submitted", "in_approval")
                    is_executor = (
                        rec.approval_state == "approved"
                        and rec.execution_state in ("waiting", "in_progress")
                        and (uid in rec.executor_user_ids.ids or rec.assigned_executor_id.id == uid or is_admin(self.env))
                    )
                    if is_approver:
                        my_role, my_role_label = "approver", _("Tôi phê duyệt")
                    elif is_executor:
                        my_role, my_role_label = "executor", _("Tôi thực hiện sau duyệt")
                    else:
                        my_role, my_role_label = "follower", _("Theo dõi")

                    needs_mine = is_approver or is_executor
                    if rec.approval_state in ("rejected", "withdrawn", "invalidated") or rec.execution_state == "cancelled":
                        row_bucket = "closed_neg"
                        status_tone = "danger"
                    elif rec.approval_state == "approved" and rec.execution_state in ("done", "not_applicable"):
                        row_bucket = "done"
                        status_tone = "success"
                    else:
                        row_bucket = "in_progress"
                        status_tone = "info" if rec.approval_state in ("submitted", "in_approval") else "warning"

                    req_bucket_counts["all"] += 1
                    req_bucket_counts[row_bucket] += 1
                    if needs_mine:
                        req_bucket_counts["mine"] += 1

                    if req_type and rec.handler_kind != req_type:
                        continue
                    if bucket == "mine" and not needs_mine:
                        continue
                    if bucket not in ("all", "mine") and row_bucket != bucket:
                        continue

                    requester = rec.requester_name_snap or rec.requester_employee_id.name or rec.requester_user_id.name or ""
                    dept = rec.department_name_snap or rec.department_id.name or ""
                    eq_text = rec.equipment_id.display_name if rec.equipment_id else (
                        rec.equipment_name_snap or (rec.equipment_category_id.name if rec.equipment_category_id else "")
                    )
                    if rec.approval_state in ("submitted", "in_approval"):
                        handlers = ", ".join(rec.current_approver_ids.mapped("name")) or _("Chờ tuyến duyệt")
                    elif rec.approval_state == "approved" and rec.execution_state in ("waiting", "in_progress"):
                        handlers = rec.assigned_executor_id.name or ", ".join(rec.executor_user_ids.mapped("name")) or _("Quản trị Kho")
                    else:
                        handlers = rec.assigned_executor_id.name or "—"

                    hay = f"{rec.code} {rec.title} {requester} {dept} {eq_text} {handlers}"
                    if needle and needle not in fold_text(hay):
                        continue
                    due_dt = rec.execution_due_at if rec.approval_state == "approved" else rec.due_at
                    status_lbl = app_map.get(rec.approval_state, rec.approval_state)
                    exec_lbl = exec_map.get(rec.execution_state, "") if rec.execution_state != "not_applicable" else ""
                    request_rows.append({
                        "key": f"tpreq-{rec.id}",
                        "source": "tp_request",
                        "source_label": _("Đề nghị (Request)"),
                        "res_model": "tp.request",
                        "res_id": rec.id,
                        "code": rec.code,
                        "type_key": rec.handler_kind,
                        "type_label": kind_map.get(rec.handler_kind, rec.handler_kind),
                        "requester": requester,
                        "department": dept,
                        "summary": rec.title or rec.description or "",
                        "equipment_text": eq_text or _("Chưa gắn thiết bị cụ thể"),
                        "date_display": _fmt_date(rec.submitted_at.date() if rec.submitted_at else (rec.create_date.date() if rec.create_date else None)),
                        "deadline_display": _fmt_dt(self.env, due_dt) if due_dt else _fmt_date(rec.needed_date),
                        "overdue": bool(rec.is_overdue),
                        "status_label": status_lbl,
                        "execution_label": exec_lbl,
                        "status_tone": status_tone,
                        "handler_text": handlers,
                        "my_role": my_role,
                        "my_role_label": my_role_label,
                        "needs_my_action": needs_mine,
                        "sort_date": str(rec.submitted_at or rec.create_date or ""),
                    })

        Proposal = self.env["tp.equipment.proposal"]
        if Proposal.has_access("read"):
            rev_map = dict(REVIEW_STATES)
            app_map = dict(APPROVAL_STATES)
            prog_map = dict(PROGRESS)
            for prop in Proposal.search([("company_id", "in", cids)], order="date desc, id desc", limit=200):
                if prop.review_state == "cancel" or prop.approval_state == "rejected" or prop.progress == "cancel":
                    row_bucket = "closed_neg"
                    status_tone = "danger"
                elif prop.progress == "done":
                    row_bucket = "done"
                    status_tone = "success"
                else:
                    row_bucket = "in_progress"
                    status_tone = "info" if prop.review_state == "review" else "warning"
                needs_mine = row_bucket == "in_progress" and is_admin(self.env)
                req_bucket_counts["all"] += 1
                req_bucket_counts[row_bucket] += 1
                if needs_mine:
                    req_bucket_counts["mine"] += 1
                if req_type and req_type != "proposal":
                    continue
                if bucket == "mine" and not needs_mine:
                    continue
                if bucket not in ("all", "mine") and row_bucket != bucket:
                    continue
                requester = prop.requester_employee_id.name or prop.requester_text or _("Quản trị kho")
                dept = prop.requester_department_id.name or ""
                hay = f"{prop.name} {prop.title} {requester} {dept}"
                if needle and needle not in fold_text(hay):
                    continue
                request_rows.append({
                    "key": f"prop-{prop.id}",
                    "source": "proposal",
                    "source_label": _("Đề xuất kho"),
                    "res_model": "tp.equipment.proposal",
                    "res_id": prop.id,
                    "code": prop.name,
                    "type_key": "proposal",
                    "type_label": _("Đề xuất kho (%s dòng)", prop.line_count),
                    "requester": requester,
                    "department": dept,
                    "summary": prop.title,
                    "equipment_text": _("%s hạng mục", prop.line_count),
                    "date_display": _fmt_date(prop.date) if prop.date_known else _("Chưa rõ ngày"),
                    "deadline_display": "",
                    "overdue": False,
                    "status_label": rev_map.get(prop.review_state, prop.review_state),
                    "execution_label": f"{app_map.get(prop.approval_state, '')} · {prog_map.get(prop.progress, '')}",
                    "status_tone": status_tone,
                    "handler_text": prop.responsible_id.name or _("Quản trị kho"),
                    "my_role": "executor" if needs_mine else "follower",
                    "my_role_label": _("Rà soát & thực hiện") if needs_mine else _("Theo dõi"),
                    "needs_my_action": needs_mine,
                    "sort_date": str(prop.create_date or ""),
                })
        request_rows.sort(key=lambda r: (not r["needs_my_action"], r["sort_date"]), reverse=False)
        request_rows.sort(key=lambda r: r["sort_date"], reverse=True)
        request_rows.sort(key=lambda r: not r["needs_my_action"])

        # Tab 2: Repairs & Maintenance (maintenance.request)
        repair_rows = []
        repair_counts = {"all": 0, "open": 0, "overdue": 0, "done": 0, "cancel": 0}
        Repair = self.env["maintenance.request"]
        repair_export_domain = [("company_id", "in", cids)]
        if Repair.has_access("read"):
            all_rep = Repair.search([("company_id", "in", cids)], order="tp_report_date desc, id desc", limit=250)
            kind_map = dict(TP_REQUEST_KIND)
            st_map = dict(TP_REQUEST_STATE)
            res_map = dict(TP_RESULT)
            tech_map = dict(TECH_STATE)
            rep_state_filter = params.get("repair_state") or ""
            rep_kind_filter = params.get("repair_kind") or ""
            if rep_state_filter == "open":
                repair_export_domain.append(("tp_state", "in", list(TP_OPEN_STATES)))
            elif rep_state_filter == "overdue":
                repair_export_domain.append(("tp_overdue", "=", True))
            elif rep_state_filter in ("new", "in_progress", "vendor", "done", "cancel"):
                repair_export_domain.append(("tp_state", "=", rep_state_filter))
            if rep_kind_filter:
                repair_export_domain.append(("tp_kind", "=", rep_kind_filter))
            for rec in all_rep:
                repair_counts["all"] += 1
                if rec.tp_state in TP_OPEN_STATES:
                    repair_counts["open"] += 1
                if rec.tp_overdue:
                    repair_counts["overdue"] += 1
                elif rec.tp_state == "done":
                    repair_counts["done"] += 1
                elif rec.tp_state == "cancel":
                    repair_counts["cancel"] += 1

                if rep_state_filter == "open" and rec.tp_state not in TP_OPEN_STATES:
                    continue
                if rep_state_filter == "overdue" and not rec.tp_overdue:
                    continue
                if rep_state_filter in ("new", "in_progress", "vendor", "done", "cancel") and rec.tp_state != rep_state_filter:
                    continue
                if rep_kind_filter and rec.tp_kind != rep_kind_filter:
                    continue

                eq_label = rec.equipment_id.display_name if rec.equipment_id else _("Chưa chọn thiết bị")
                reporter = rec.tp_reporter_employee_id.name or rec.tp_reporter_employee_name or "—"
                handler = rec.tp_vendor_id.name or rec.tp_technician_text or _("Nội bộ")
                hay = f"{rec.tp_code or ''} {rec.name} {eq_label} {reporter} {handler} {rec.tp_symptom or ''}"
                if needle and needle not in fold_text(hay):
                    continue
                cost_display = ""
                if is_admin(self.env):
                    if rec.tp_cost_known == "known":
                        sym = rec.tp_currency_id.symbol or "₫"
                        cost_display = f"{round(rec.tp_cost or 0):,}".replace(",", ".") + f" {sym}"
                    elif rec.tp_cost_known == "free":
                        cost_display = _("Miễn phí (BH/nội bộ)")
                repair_rows.append({
                    "id": rec.id,
                    "code": rec.tp_code or f"#{rec.id}",
                    "name": rec.name,
                    "equipment_id": rec.equipment_id.id or 0,
                    "equipment_label": eq_label,
                    "kind": rec.tp_kind,
                    "kind_label": kind_map.get(rec.tp_kind, rec.tp_kind),
                    "symptom": (rec.tp_symptom or "")[:140],
                    "reporter": reporter,
                    "handler": handler,
                    "report_date": _fmt_date(rec.tp_report_date),
                    "deadline": _fmt_date(rec.tp_deadline),
                    "overdue": bool(rec.tp_overdue),
                    "state": rec.tp_state,
                    "state_label": st_map.get(rec.tp_state, rec.tp_state),
                    "result_label": res_map.get(rec.tp_result, "") if rec.tp_result else "",
                    "state_after_label": tech_map.get(rec.tp_state_after, "") if rec.tp_state_after else "",
                    "cost_display": cost_display,
                    "can_start": rec.tp_state == "new" and is_admin(self.env),
                })

        return {
            "tab": tab,
            "request_counts": req_bucket_counts,
            "request_rows": request_rows,
            "repair_counts": repair_counts,
            "repair_rows": repair_rows,
            "repair_export_domain": repair_export_domain,
            "can_create_proposal": is_admin(self.env) and Proposal.has_access("create"),
            "can_create_repair": Repair.has_access("create"),
        }

    @api.model
    def run_repair_transition(self, repair_id, transition):
        check_admin(self.env)
        rec = self.env["maintenance.request"].browse(_safe_int(repair_id)).exists()
        if not rec:
            raise UserError(_("Không tìm thấy phiếu sửa chữa."))
        if transition == "start":
            rec.action_tp_start()
            return {"message": _("Đã chuyển phiếu %s sang Đang xử lý.", rec.tp_code or rec.name)}
        raise ValidationError(_("Đóng phiếu sửa chữa bắt buộc ghi nhận kết quả và tình trạng thiết bị trong form chi tiết."))

    # ------------------------------------------------------------------ Mục 5: Kiểm kê, Báo cáo & Đối chiếu dữ liệu
    @api.model
    def get_inventory_hub(self, params=None):
        """Return Mục 5 sections: Đợt kiểm kê | Báo cáo (6 mẫu) | Đối chiếu dữ liệu."""
        check_admin(self.env, self)
        params = params or {}
        tab = params.get("tab") or "sessions"
        cids = self.env.companies.ids

        # Section 1: Inventory sessions
        sessions = []
        Inventory = self.env["tp.equipment.inventory"]
        can_inventory = Inventory.has_access("read")
        if can_inventory:
            scope_map = dict(INV_SCOPES)
            st_map = dict(INVENTORY_STATES)
            for inv in Inventory.search([("company_id", "in", cids)], order="date desc, id desc", limit=100):
                expected = inv.expected_count or 0
                counted = expected - (inv.pending_count or 0)
                pct = round(counted * 100.0 / expected, 1) if expected else 0.0
                discrepancy = (inv.missing_count or 0) + (inv.wrong_place_count or 0) + (inv.state_diff_count or 0) + (inv.extra_count or 0)
                sessions.append({
                    "id": inv.id,
                    "name": inv.name,
                    "title": inv.title,
                    "scope_label": scope_map.get(inv.scope, inv.scope),
                    "responsible": inv.team_text or inv.responsible_id.name or "",
                    "date_display": _fmt_date(inv.date),
                    "closed_display": _fmt_dt(self.env, inv.closed_date),
                    "state": inv.state,
                    "state_label": st_map.get(inv.state, inv.state),
                    "expected_count": expected,
                    "found_count": inv.found_count,
                    "pending_count": inv.pending_count,
                    "missing_count": inv.missing_count,
                    "wrong_place_count": inv.wrong_place_count,
                    "state_diff_count": inv.state_diff_count,
                    "extra_count": inv.extra_count,
                    "discrepancy_count": discrepancy,
                    "progress_pct": pct,
                    "adjust_count": inv.adjust_count,
                })

        # Filter options for reports
        departments = self.env["hr.department"].search(["|", ("company_id", "=", False), ("company_id", "in", cids)], order="name")
        categories = self.env["maintenance.equipment.category"].search([("active", "=", True)], order="tp_sequence, name")
        locations = self.env["tp.equipment.location"].search([("company_id", "in", cids)], order="name")

        # Reconciliation summary count
        reconcile = self.get_reconciliation_data({"category": params.get("recon_category") or "all",
                                                  "query": params.get("recon_query") or ""})

        return {
            "tab": tab,
            "can_inventory": can_inventory,
            "sessions": sessions,
            "report_defs": [{"key": k, "title": t, "description": d} for k, t, d in REPORT_DEFS],
            "report_options": {
                "departments": [{"id": d.id, "name": d.display_name} for d in departments],
                "categories": [{"id": c.id, "name": c.name} for c in categories],
                "locations": [{"id": loc.id, "name": loc.display_name} for loc in locations],
            },
            "reconciliation": reconcile,
        }

    @api.model
    def get_report_data(self, report_key="by_department", filters=None):
        """Server-scoped preview & export data for the 6 Mục 5 reports."""
        check_admin(self.env, self)
        filters = filters or {}
        valid_keys = {k for k, _t, _d in REPORT_DEFS}
        if report_key not in valid_keys:
            raise ValidationError(_("Mẫu báo cáo không hợp lệ."))
        cids = self.env.companies.ids
        dept_id = _safe_int(filters.get("department_id"))
        cat_id = _safe_int(filters.get("category_id"))
        loc_id = _safe_int(filters.get("location_id"))
        date_from = _safe_date(filters.get("date_from"))
        date_to = _safe_date(filters.get("date_to"))

        Equipment = self.env["maintenance.equipment"].with_context(active_test=False)
        eq_dom = [("company_id", "in", cids), ("tp_lifecycle", "=", "active"),
                  ("tp_asset_class", "in", ("device", "component")), ("tp_parent_id", "=", False)]
        if dept_id:
            eq_dom.append(("tp_current_department_id", "=", dept_id))
        if cat_id:
            eq_dom.append(("category_id", "=", cat_id))
        if loc_id:
            eq_dom.append(("tp_location_id", "=", loc_id))

        columns = []
        rows = []
        title = dict((k, t) for k, t, _d in REPORT_DEFS)[report_key]

        if report_key == "by_department":
            columns = [_("Phòng ban / nhóm"), _("Tổng thiết bị"), _("Giao nhân viên"), _("Dùng chung / vị trí"), _("Hỏng / hạn chế"), _("Chưa kiểm tra thực tế")]
            eqs = Equipment.search(eq_dom)
            buckets = {}
            for eq in eqs:
                if eq.tp_custody == "stock":
                    label = _("Trong kho")
                elif eq.tp_current_department_id:
                    label = eq.tp_current_department_id.display_name
                elif eq.tp_custody in ("department", "location"):
                    label = _("Dùng chung (chưa gắn phòng ban)")
                else:
                    label = _("Chưa xác định phòng ban")
                b = buckets.setdefault(label, [0, 0, 0, 0, 0])
                b[0] += 1
                if eq.tp_custody in ("employee", "loan") and eq.tp_employee_id:
                    b[1] += 1
                elif eq.tp_custody in ("department", "location"):
                    b[2] += 1
                if eq.tp_technical_state in ("broken", "limited"):
                    b[3] += 1
                if eq.tp_verification == "source":
                    b[4] += 1
            for label, vals in sorted(buckets.items(), key=lambda kv: (-kv[1][0], kv[0])):
                rows.append([label, vals[0], vals[1], vals[2], vals[3], vals[4]])

        elif report_key == "by_holder":
            columns = [_("Người đang giữ"), _("Mã NV"), _("Phòng ban"), _("Trạng thái HR"), _("Số thiết bị"), _("Danh sách mã TB")]
            eqs = Equipment.search(eq_dom + [("tp_employee_id", "!=", False)])
            holders = {}
            for eq in eqs:
                emp = eq.tp_employee_id
                h = holders.setdefault(emp.id, {
                    "name": emp.name,
                    "code": emp.tp_employee_code or "—",
                    "dept": emp.department_id.name if emp.department_id else "—",
                    "hr_state": _("Đang làm việc") if emp.active else _("Đã nghỉ / lưu trữ — cần thu hồi"),
                    "codes": [],
                })
                h["codes"].append(eq.tp_code or eq.name)
            for h in sorted(holders.values(), key=lambda r: (-len(r["codes"]), r["name"])):
                rows.append([h["name"], h["code"], h["dept"], h["hr_state"], len(h["codes"]), ", ".join(h["codes"])])

        elif report_key == "in_stock_ready":
            columns = [_("Mã TB"), _("Tên thiết bị"), _("Phân loại"), _("Vị trí kho"), _("Khả dụng"), _("Tình trạng kỹ thuật"), _("Mức xác minh")]
            avail_map = dict(AVAILABILITY)
            tech_map = dict(TECH_STATE)
            ver_map = dict(VERIFICATION)
            for eq in Equipment.search(eq_dom + [("tp_custody", "=", "stock")], order="tp_availability, tp_code"):
                rows.append([
                    eq.tp_code or "",
                    eq.name or "",
                    eq.category_id.name if eq.category_id else "",
                    eq.tp_location_id.display_name if eq.tp_location_id else _("Kho thiết bị"),
                    avail_map.get(eq.tp_availability, eq.tp_availability),
                    tech_map.get(eq.tp_technical_state, eq.tp_technical_state),
                    ver_map.get(eq.tp_verification, eq.tp_verification),
                ])

        elif report_key == "handover_history":
            columns = [_("Ngày hoàn tất"), _("Số phiếu"), _("Loại nghiệp vụ"), _("Thiết bị"), _("Từ"), _("Đến"), _("Tình trạng ghi nhận")]
            MoveLine = self.env["tp.equipment.move.line"]
            if MoveLine.has_access("read"):
                ml_dom = [("move_id.company_id", "in", cids), ("state", "=", "done"), ("move_type", "!=", "opening")]
                if date_from:
                    ml_dom.append(("move_id.date", ">=", fields.Date.to_string(date_from)))
                if date_to:
                    ml_dom.append(("move_id.date", "<=", fields.Date.to_string(date_to)))
                if cat_id:
                    ml_dom.append(("equipment_id.category_id", "=", cat_id))
                mtype_map = dict(MOVE_TYPES)
                tech_map = dict(TECH_STATE)
                for line in MoveLine.search(ml_dom, order="id desc", limit=300):
                    rows.append([
                        _fmt_dt(self.env, line.date_done) or _fmt_date(line.move_id.date),
                        line.move_id.name,
                        mtype_map.get(line.move_type, line.move_type),
                        line.equipment_id.display_name,
                        line.from_text or "",
                        line.to_text or "",
                        tech_map.get(line.condition, "") if line.condition else "—",
                    ])

        elif report_key == "repairs_warranty":
            columns = [_("Loại"), _("Mã / Thiết bị"), _("Nội dung / Trạng thái"), _("Mốc hạn / Ngày báo"), _("Đơn vị / Ghi chú"), _("Chi phí")]
            Repair = self.env["maintenance.request"]
            if Repair.has_access("read"):
                rdom = [("company_id", "in", cids)]
                if date_from:
                    rdom.append(("tp_report_date", ">=", fields.Date.to_string(date_from)))
                if date_to:
                    rdom.append(("tp_report_date", "<=", fields.Date.to_string(date_to)))
                if cat_id:
                    rdom.append(("equipment_id.category_id", "=", cat_id))
                st_map = dict(TP_REQUEST_STATE)
                for rep in Repair.search(rdom, order="tp_report_date desc, id desc", limit=200):
                    cost_txt = "—"
                    if is_admin(self.env) and rep.tp_cost_known == "known":
                        cost_txt = f"{round(rep.tp_cost or 0):,}".replace(",", ".") + f" {rep.tp_currency_id.symbol or '₫'}"
                    elif rep.tp_cost_known == "free":
                        cost_txt = _("Miễn phí")
                    rows.append([
                        _("Sửa chữa"),
                        f"{rep.tp_code or ''} · {rep.equipment_id.display_name or ''}".strip(" ·"),
                        f"{rep.name} ({st_map.get(rep.tp_state, '')})",
                        _fmt_date(rep.tp_deadline or rep.tp_report_date),
                        rep.tp_vendor_id.name or rep.tp_technician_text or "—",
                        cost_txt,
                    ])
            war_map = dict(WARRANTY_STATE)
            for eq in Equipment.search(eq_dom + [("tp_warranty_end", "!=", False)], order="tp_warranty_end asc", limit=150):
                rows.append([
                    _("Bảo hành"),
                    eq.display_name,
                    war_map.get(eq.tp_warranty_state, ""),
                    _fmt_date(eq.tp_warranty_end),
                    eq.tp_supplier_id.name or eq.tp_warranty_source or "—",
                    "—",
                ])

        elif report_key == "inventory_discrepancies":
            columns = [_("Kỳ kiểm kê"), _("Thiết bị"), _("Loại chênh lệch"), _("Theo sổ"), _("Thực tế"), _("Người kiểm"), _("Phiếu điều chỉnh")]
            InvLine = self.env["tp.equipment.inventory.line"]
            if InvLine.has_access("read"):
                idom = [("inventory_id.company_id", "in", cids), ("result", "in", ("missing", "wrong_place", "state_diff", "extra"))]
                if date_from:
                    idom.append(("inventory_id.date", ">=", fields.Date.to_string(date_from)))
                if date_to:
                    idom.append(("inventory_id.date", "<=", fields.Date.to_string(date_to)))
                res_map = dict(INV_RESULTS)
                for line in InvLine.search(idom, order="id desc", limit=250):
                    rows.append([
                        f"{line.inventory_id.name} ({_fmt_date(line.inventory_id.date)})",
                        line.equipment_id.display_name if line.equipment_id else (line.extra_description or _("Thiết bị thừa")),
                        res_map.get(line.result, line.result),
                        line.expected_text or "—",
                        line.actual_text or "—",
                        line.counted_by_id.name if line.counted_by_id else "—",
                        line.adjust_move_id.name if line.adjust_move_id else _("Chưa điều chỉnh"),
                    ])

        return {
            "report_key": report_key,
            "title": title,
            "columns": columns,
            "rows": rows,
            "total": len(rows),
        }

    @api.model
    def get_reconciliation_data(self, params=None):
        """Live real data reconciliation issues (never auto-guesses or mutates source data)."""
        check_admin(self.env, self)
        params = params or {}
        cat_filter = params.get("category") or "all"
        needle = fold_text(params.get("query") or "")
        cids = self.env.companies.ids
        issues = []
        counts = {"all": 0, "import_pending": 0, "custody_conflict": 0, "unverified": 0, "serial_issue": 0}

        # 1. Pending import lines
        ImpLine = self.env["tp.equipment.import.line"]
        if ImpLine.has_access("read"):
            for row in ImpLine.search([
                ("batch_id.company_id", "in", cids),
                ("disposition", "in", list(IMPORT_PENDING)),
                ("applied", "=", False),
            ], order="batch_id desc, row_number asc", limit=100):
                counts["import_pending"] += 1
                counts["all"] += 1
                issues.append({
                    "id": f"imp-{row.id}",
                    "category": "import_pending",
                    "category_label": _("Dòng nhập chờ bổ sung"),
                    "severity": "medium",
                    "description": f"{row.name or _('Dòng chưa rõ tên')} — {row.resolution_note or row.suggestion or _('Thiếu thông tin người giữ / phân loại')}",
                    "source_label": f"{row.batch_id.name} · {row.sheet_name or ''} dòng {row.row_number}".strip(),
                    "guidance": _("Mở dòng nhập, xác minh nhân sự/phòng ban và bấm Xác nhận ánh xạ."),
                    "status_label": _("Chưa xử lý"),
                    "res_model": "tp.equipment.import.line",
                    "res_id": row.id,
                    "record_label": f"Dòng {row.row_number}",
                })

        Equipment = self.env["maintenance.equipment"].with_context(active_test=False)
        active_eqs = Equipment.search([
            ("company_id", "in", cids),
            ("tp_lifecycle", "=", "active"),
            ("tp_asset_class", "in", ("device", "component")),
            ("tp_parent_id", "=", False),
        ], order="tp_code, id")

        # 2. Custody / holder conflicts (stock with holder, employee custody without holder, archived HR holder)
        for eq in active_eqs:
            conflict_desc = ""
            guide = ""
            if eq.tp_custody == "stock" and eq.tp_employee_id:
                conflict_desc = _("Ghi Trong kho nhưng vẫn còn tên người giữ: %s.", eq.tp_employee_id.name)
                guide = _("Xác minh thực tế ai đang giữ máy rồi lập phiếu bàn giao hoặc thu hồi để đồng bộ.")
            elif eq.tp_custody in ("employee", "loan") and not eq.tp_employee_id:
                conflict_desc = _("Trạng thái giao nhân viên/mượn nhưng trống người giữ.")
                guide = _("Mở hồ sơ, kiểm tra lịch sử bàn giao và điều chỉnh qua phiếu hợp lệ.")
            elif eq.tp_employee_archived:
                conflict_desc = _("Người giữ %s đã nghỉ việc / lưu trữ HR nhưng máy chưa thu hồi.", eq.tp_employee_id.name)
                guide = _("Lập phiếu thu hồi về kho hoặc điều chuyển sang người tiếp nhận mới.")
            if conflict_desc:
                counts["custody_conflict"] += 1
                counts["all"] += 1
                issues.append({
                    "id": f"conf-{eq.id}",
                    "category": "custody_conflict",
                    "category_label": _("Mâu thuẫn người giữ / nơi giữ"),
                    "severity": "high",
                    "description": f"{eq.display_name}: {conflict_desc}",
                    "source_label": eq.tp_source_ref or _("Hồ sơ thiết bị"),
                    "guidance": guide,
                    "status_label": _("Chưa xử lý"),
                    "res_model": "maintenance.equipment",
                    "res_id": eq.id,
                    "record_label": eq.tp_code or eq.name,
                })

        # 3. Duplicate serials & missing serials
        serial_map = {}
        for eq in active_eqs:
            s = (eq.serial_no or "").strip().lower()
            if s:
                serial_map.setdefault(s, []).append(eq)
        for _s, eq_list in serial_map.items():
            if len(eq_list) > 1:
                for eq in eq_list:
                    counts["serial_issue"] += 1
                    counts["all"] += 1
                    issues.append({
                        "id": f"serdup-{eq.id}",
                        "category": "serial_issue",
                        "category_label": _("Serial nghi trùng"),
                        "severity": "high",
                        "description": _("%s có serial '%s' trùng với %s hồ sơ khác.", eq.display_name, eq.serial_no, len(eq_list) - 1),
                        "source_label": eq.tp_source_ref or _("Hồ sơ thiết bị"),
                        "guidance": _("Đối chiếu tem serial thực tế trên máy và cập nhật đúng hồ sơ."),
                        "status_label": _("Chưa xử lý"),
                        "res_model": "maintenance.equipment",
                        "res_id": eq.id,
                        "record_label": eq.tp_code or eq.name,
                    })
        for eq in active_eqs:
            if eq.tp_asset_class == "device" and not (eq.serial_no or "").strip():
                counts["serial_issue"] += 1
                counts["all"] += 1
                issues.append({
                    "id": f"sermiss-{eq.id}",
                    "category": "serial_issue",
                    "category_label": _("Thiếu số Serial"),
                    "severity": "low",
                    "description": _("%s chưa có số Serial (không tự điền; cần đọc từ tem thiết bị).", eq.display_name),
                    "source_label": eq.tp_source_ref or _("Hồ sơ thiết bị"),
                    "guidance": _("Bổ sung số Serial khi kiểm tra thực tế hoặc kiểm kê."),
                    "status_label": _("Chưa xử lý"),
                    "res_model": "maintenance.equipment",
                    "res_id": eq.id,
                    "record_label": eq.tp_code or eq.name,
                })

        # 4. Unverified equipment
        for eq in active_eqs:
            if eq.tp_verification == "source":
                counts["unverified"] += 1
                counts["all"] += 1
                issues.append({
                    "id": f"unv-{eq.id}",
                    "category": "unverified",
                    "category_label": _("Chưa xác minh thực tế"),
                    "severity": "medium" if eq.tp_custody == "stock" else "low",
                    "description": _("%s (%s) mới ghi theo nguồn, chưa xác minh thực tế.",
                                     eq.display_name, dict(CUSTODY).get(eq.tp_custody, eq.tp_custody)),
                    "source_label": eq.tp_source_ref or _("Hồ sơ nguồn"),
                    "guidance": _("Kiểm tra trực tiếp thiết bị và bấm 'Xác nhận đã kiểm tra thực tế' để đủ điều kiện cấp phát."),
                    "status_label": _("Chưa xử lý"),
                    "res_model": "maintenance.equipment",
                    "res_id": eq.id,
                    "record_label": eq.tp_code or eq.name,
                })

        filtered = []
        for item in issues:
            if cat_filter != "all" and item["category"] != cat_filter:
                continue
            if needle and needle not in fold_text(f"{item['description']} {item['source_label']} {item['record_label']}"):
                continue
            filtered.append(item)
        sev_rank = {"high": 0, "medium": 1, "low": 2}
        filtered.sort(key=lambda r: (sev_rank.get(r["severity"], 3), r["category"], r["id"]))

        return {
            "counts": counts,
            "items": filtered[:120],
            "total_filtered": len(filtered),
        }
