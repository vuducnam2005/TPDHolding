# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
import hashlib
import json
import logging
import unicodedata

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import UserError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL

_logger = logging.getLogger(__name__)

CALENDAR_BUS_TYPE = "tp_personal_tools/calendar_updated"
ALLOWED_MODES = frozenset({"department", "individual", "mixed", "company"})


def _fold_vi(value):
    text = str(value or "").strip().lower()
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFD", text).replace("đ", "d")
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _clean_int_ids(raw_ids):
    out = []
    seen = set()
    for val in (raw_ids or ()):
        if isinstance(val, bool):
            continue
        try:
            rid = int(val)
        except (TypeError, ValueError):
            continue
        if rid > 0 and rid not in seen:
            seen.add(rid)
            out.append(rid)
    return out


def _emp_avatar_url(emp):
    if hasattr(emp, "_tp_avatar_url"):
        return emp._tp_avatar_url()
    return f"/web/image/hr.employee/{emp.id}/avatar_128"


def _dept_display_label(dept):
    if not dept:
        return ""
    if hasattr(dept, "tp_qualified_name"):
        return dept.tp_qualified_name() or dept.name or ""
    return dept.name or ""


def _normalize_selection(raw_selection, company_id):
    sel = dict(raw_selection or {}) if isinstance(raw_selection, dict) else {}
    raw_mode = str(sel.get("mode") or "").strip().lower()
    mode_aliases = {
        "departments": "department",
        "department": "department",
        "employees": "individual",
        "individual": "individual",
        "mixed": "mixed",
        "company": "company",
    }
    mode = mode_aliases.get(raw_mode, "department")
    if mode == "company":
        return {
            "mode": "company",
            "department_ids": [],
            "employee_ids": [],
            "company_id": int(company_id or 0),
        }
    dept_ids = sorted(_clean_int_ids(sel.get("department_ids")))
    emp_ids = sorted(_clean_int_ids(sel.get("employee_ids")))
    if dept_ids and emp_ids:
        eff_mode = "mixed"
    elif dept_ids:
        eff_mode = "department"
    elif emp_ids:
        eff_mode = "individual"
    elif mode in ("individual", "department", "mixed"):
        eff_mode = mode
    else:
        eff_mode = "department"
    return {
        "mode": eff_mode,
        "department_ids": dept_ids,
        "employee_ids": emp_ids,
        "company_id": int(company_id or 0),
    }


def _selection_digest(payload):
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]


class CalendarEventMeetingParticipants(models.Model):
    _inherit = "calendar.event"

    tp_invited_employee_ids = fields.Many2many(
        "hr.employee",
        "tp_lk_lich_nhan_vien_duoc_moi",
        "event_id",
        "employee_id",
        string="Nhân sự được mời họp",
        copy=False,
    )
    tp_invite_selection_json = fields.Text(
        string="Tiêu chí chọn người tham dự (JSON)",
        copy=False,
    )
    tp_in_app_meeting = fields.Boolean(
        string="Cuộc họp nội bộ không gửi email",
        default=False,
        copy=True,
    )

    def _is_tp_email_disabled_meeting(self):
        self.ensure_one()
        return bool(self.tp_in_app_meeting or self.tp_room_id)

    def _skip_send_mail_status_update(self):
        if len(self) == 1 and self._is_tp_email_disabled_meeting():
            return True
        if self and all(ev._is_tp_email_disabled_meeting() for ev in self):
            return True
        return super()._skip_send_mail_status_update()

    def _get_trigger_alarm_types(self):
        if self and all(ev._is_tp_email_disabled_meeting() for ev in self):
            return []
        return super()._get_trigger_alarm_types()

    def _setup_alarms(self):
        email_disabled = self.filtered(lambda ev: ev._is_tp_email_disabled_meeting())
        other_events = self - email_disabled
        if email_disabled:
            notif_events = email_disabled.filtered(
                lambda ev: ev.stop
                and ev.stop >= fields.Datetime.now()
                and any(a.alarm_type == "notification" for a in ev.alarm_ids)
            )
            if notif_events:
                self.env["calendar.alarm_manager"]._notify_next_alarm(notif_events.partner_ids.ids)
        if other_events:
            return super(CalendarEventMeetingParticipants, other_events)._setup_alarms()
        return {}

    def _strip_email_alarm_commands(self, alarm_cmds):
        if not alarm_cmds:
            return alarm_cmds
        email_alarm_ids = set(
            self.env["calendar.alarm"].sudo().search([("alarm_type", "=", "email")]).ids
        )
        if not email_alarm_ids:
            return alarm_cmds
        # Handle plain integer list [id1, id2] or ORM Command tuples
        if isinstance(alarm_cmds, (list, tuple)) and alarm_cmds and isinstance(alarm_cmds[0], int):
            return [aid for aid in alarm_cmds if aid not in email_alarm_ids]
        cleaned = []
        for cmd in alarm_cmds:
            if not isinstance(cmd, (list, tuple)) or not cmd:
                cleaned.append(cmd)
                continue
            op = cmd[0]
            if op == 6 and len(cmd) >= 3:
                cleaned.append((6, cmd[1], [aid for aid in (cmd[2] or ()) if aid not in email_alarm_ids]))
            elif op == 4 and len(cmd) >= 2:
                if cmd[1] not in email_alarm_ids:
                    cleaned.append(cmd)
            else:
                cleaned.append(cmd)
        return cleaned

    def _filter_out_email_alarms(self):
        for ev in self:
            if not ev._is_tp_email_disabled_meeting():
                continue
            bad = ev.alarm_ids.filtered(lambda a: a.alarm_type == "email")
            if bad:
                ev.with_context(dont_notify=True).write({"alarm_ids": [(3, a.id) for a in bad]})

    def action_sendmail(self):
        disabled = self.filtered(lambda ev: ev._is_tp_email_disabled_meeting())
        allowed = self - disabled
        if allowed:
            super(CalendarEventMeetingParticipants, allowed).action_sendmail()
        return True

    def action_open_composer(self):
        if any(ev._is_tp_email_disabled_meeting() for ev in self):
            raise UserError(
                self.env._("Cuộc họp nội bộ không gửi email; vui lòng dùng thông báo ngay trên hệ thống.")
            )
        return super().action_open_composer()

    def _notify_get_recipients(self, message, **kwargs):
        recipients = super()._notify_get_recipients(message, **kwargs)
        if not self or not all(ev._is_tp_email_disabled_meeting() for ev in self):
            return recipients
        filtered = []
        for r in recipients:
            # External share partners or contacts without an internal user never receive meeting emails
            if r.get("share") or not r.get("uid"):
                continue
            r = dict(r)
            if r.get("notif") == "email":
                r["notif"] = "inbox"
            if r.get("notif") == "inbox":
                filtered.append(r)
        return filtered

    @api.model
    def _tp_queue_calendar_bus_update(self, partner_ids=(), event_ids=(), room_id=0, action="updated"):
        pids = {int(pid) for pid in (partner_ids or ()) if pid}
        eids = {int(eid) for eid in (event_ids or ()) if eid}
        if not pids and not eids:
            return
        slot = self.env.cr.postcommit.data.setdefault(
            "tp_calendar_bus_updates",
            {"partners": set(), "events": set(), "room_ids": set(), "action": action, "scheduled": False},
        )
        slot["partners"].update(pids)
        slot["events"].update(eids)
        if room_id:
            slot["room_ids"].add(int(room_id))
        slot["action"] = action
        if slot["scheduled"]:
            return
        slot["scheduled"] = True
        registry = self.env.registry
        dbname = self.env.cr.dbname

        def _flush():
            try:
                with registry.cursor() as cr:
                    benv = api.Environment(cr, SUPERUSER_ID, {})
                    partners = benv["res.partner"].browse(sorted(slot["partners"])).exists()
                    payload = {
                        "event_ids": sorted(slot["events"]),
                        "room_ids": sorted(slot["room_ids"]),
                        "action": slot["action"],
                        "at": fields.Datetime.now().isoformat(),
                    }
                    for partner in partners:
                        if partner.user_ids:
                            partner._bus_send(CALENDAR_BUS_TYPE, payload)
            except Exception:
                _logger.warning("Calendar live sync bus failed for %s", dbname, exc_info=True)

        self.env.cr.postcommit.add(_flush)

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        for vals in vals_list:
            v = dict(vals)
            if v.get("tp_room_id") or v.get("tp_invite_selection_json"):
                v["tp_in_app_meeting"] = True
            if v.get("tp_in_app_meeting") or v.get("tp_room_id"):
                if "alarm_ids" in v:
                    v["alarm_ids"] = self._strip_email_alarm_commands(v["alarm_ids"])
            prepared.append(v)
        events = super().create(prepared)
        events._filter_out_email_alarms()
        pids = set()
        for ev in events:
            if ev.user_id and ev.user_id.partner_id:
                pids.add(ev.user_id.partner_id.id)
            pids.update(ev.partner_ids.ids)
            if pids:
                self._tp_queue_calendar_bus_update(
                    partner_ids=pids,
                    event_ids=[ev.id],
                    room_id=ev.tp_room_id.id if ev.tp_room_id else 0,
                    action="created",
                )
        return events

    def write(self, vals):
        before_pids = set(self.mapped("partner_ids").ids) | set(self.mapped("user_id.partner_id").ids)
        v = dict(vals)
        if v.get("tp_room_id") or v.get("tp_invite_selection_json"):
            v["tp_in_app_meeting"] = True
        if "alarm_ids" in v and any(
            bool(v.get("tp_in_app_meeting") or v.get("tp_room_id") or ev._is_tp_email_disabled_meeting())
            for ev in self
        ):
            if all(bool(v.get("tp_in_app_meeting") or v.get("tp_room_id") or ev._is_tp_email_disabled_meeting()) for ev in self):
                v["alarm_ids"] = self._strip_email_alarm_commands(v["alarm_ids"])
        result = super().write(v)
        self._filter_out_email_alarms()
        if set(v) <= {
            "tp_gcal_event_id",
            "tp_gcal_sync_state",
            "tp_gcal_last_sync",
            "tp_gcal_last_error",
            "tp_gcal_recipient_count",
        }:
            return result
        after_pids = set(self.mapped("partner_ids").ids) | set(self.mapped("user_id.partner_id").ids)
        affected_pids = before_pids | after_pids
        if affected_pids:
            room_ids = self.mapped("tp_room_id").ids
            self._tp_queue_calendar_bus_update(
                partner_ids=affected_pids,
                event_ids=self.ids,
                room_id=room_ids[0] if room_ids else 0,
                action="archived" if v.get("active") is False else "updated",
            )
        return result

    def unlink(self):
        affected_pids = set(self.mapped("partner_ids").ids) | set(self.mapped("user_id.partner_id").ids)
        event_ids = list(self.ids)
        room_ids = self.mapped("tp_room_id").ids
        res = super().unlink()
        if affected_pids:
            self._tp_queue_calendar_bus_update(
                partner_ids=affected_pids,
                event_ids=event_ids,
                room_id=room_ids[0] if room_ids else 0,
                action="deleted",
            )
        return res

    # ------------------------------------------------------------------
    # Participant selection backend (Phòng ban / Cá nhân / Toàn công ty)
    # ------------------------------------------------------------------
    @api.model
    def _tp_participant_company(self, room_id=0):
        rid = int(room_id or 0)
        if rid:
            room = self.env["tp.meeting.room"].browse(rid).exists()
            if not room or not room.active:
                raise ValidationError(self.env._("Phòng họp đã chọn không tồn tại hoặc đang ngưng sử dụng."))
            room.check_access("read")
            if room.company_id and room.company_id.id not in self.env.companies.ids:
                raise ValidationError(self.env._("Không có quyền sử dụng phòng họp thuộc công ty khác."))
            return room.company_id or self.env.company, room
        return self.env.company, self.env["tp.meeting.room"]

    @api.model
    def _tp_serialize_participant_employee(self, emp):
        user = emp.user_id if (emp.user_id and emp.user_id.active and not emp.user_id.share) else self.env["res.users"]
        partner = user.partner_id if user and user.partner_id else self.env["res.partner"]
        if partner and (len(partner.user_ids.filtered(lambda u: u.active and not u.share)) > 1):
            partner = self.env["res.partner"]
        if emp.work_contact_id and partner and emp.work_contact_id != partner:
            # Strict identity integrity: do not guess partner across mismatched identities
            has_account = False
            partner = self.env["res.partner"]
        else:
            has_account = bool(user and partner)
        return {
            "employee_id": emp.id,
            "user_id": user.id if has_account else 0,
            "partner_id": partner.id if has_account else 0,
            "name": emp.name or "",
            "employee_code": emp.tp_employee_code or "",
            "department_id": emp.department_id.id if emp.department_id else 0,
            "department_name": _dept_display_label(emp.department_id) if emp.department_id else "Chưa xếp phòng ban",
            "job_title": emp.job_title or (emp.job_id.name if emp.job_id else ""),
            "has_account": has_account,
            "avatar_url": _emp_avatar_url(emp),
        }

    @api.model
    def tp_meeting_participant_options(self, room_id=0, kind="departments", query="", limit=30):
        """Return company-scoped participant options (departments, bounded internal employees, or company stats)."""
        self.env["res.users"]._tp_require_internal_caller()
        company, _room = self._tp_participant_company(room_id)
        kind_clean = str(kind or "departments").strip().lower()
        q_fold = _fold_vi(query)
        safe_limit = max(1, min(int(limit or 25), 50))
        Emp = self.env["hr.employee"].sudo()

        if kind_clean == "company":
            emps = Emp.search([("company_id", "=", company.id), ("active", "=", True)], order="sequence asc, name asc, id asc")
            with_account = 0
            without_account = 0
            for emp in emps:
                u = emp.user_id
                valid_acc = bool(
                    u
                    and u.active
                    and not u.share
                    and u.partner_id
                    and (not emp.work_contact_id or emp.work_contact_id == u.partner_id)
                )
                if valid_acc:
                    with_account += 1
                else:
                    without_account += 1
            return {
                "company": {
                    "id": company.id,
                    "name": company.name,
                    "employee_count": len(emps),
                    "with_account_count": with_account,
                    "without_account_count": without_account,
                },
            }

        if kind_clean == "departments":
            depts = self.env["hr.department"].sudo().search(
                [("company_id", "=", company.id), ("active", "=", True)],
                order="name asc, id asc",
            )
            grouped = Emp._read_group(
                [("company_id", "=", company.id), ("active", "=", True), ("department_id", "in", depts.ids)],
                groupby=["department_id"],
                aggregates=["__count"],
            )
            counts = {dept.id: count for dept, count in grouped if dept}
            items = []
            for d in depts:
                label = _dept_display_label(d)
                if q_fold and q_fold not in _fold_vi(label) and q_fold not in _fold_vi(d.name) and q_fold not in _fold_vi(getattr(d, "tp_code", "")):
                    continue
                items.append({
                    "id": d.id,
                    "name": label,
                    "code": getattr(d, "tp_code", "") or "",
                    "subsidiary_name": d.tp_subsidiary_id.name if getattr(d, "tp_subsidiary_id", False) else "",
                    "employee_count": int(counts.get(d.id, 0)),
                    "company_id": company.id,
                })
            return {"company_id": company.id, "company_name": company.name, "departments": items}

        # kind == "employees": strictly active company employees (never external customers or resigned staff)
        base_dom = Domain("company_id", "=", company.id) & Domain("active", "=", True)
        if query and str(query).strip():
            raw_q = str(query).strip()
            sql_dom = base_dom & (Domain("name", "ilike", raw_q) | Domain("tp_employee_code", "ilike", raw_q))
            candidates = Emp.search(sql_dom, order="name asc, id asc", limit=safe_limit)
            if len(candidates) < safe_limit and q_fold:
                extra = Emp.search(base_dom, order="name asc, id asc", limit=300)
                matched = [
                    e for e in extra
                    if q_fold in _fold_vi(e.name)
                    or q_fold in _fold_vi(e.tp_employee_code)
                    or q_fold in _fold_vi(_dept_display_label(e.department_id))
                ]
                seen = set(candidates.ids)
                for e in matched:
                    if e.id not in seen:
                        candidates |= e
                        seen.add(e.id)
                        if len(candidates) >= safe_limit:
                            break
        else:
            candidates = Emp.search(base_dom, order="sequence asc, name asc, id asc", limit=min(safe_limit, 20))

        return {
            "company_id": company.id,
            "company_name": company.name,
            "employees": [self._tp_serialize_participant_employee(emp) for emp in candidates],
        }

    @api.model
    def _tp_resolve_meeting_participants(self, room_id=0, selection=None, include_roster=False):
        """Authoritatively resolve selection criteria -> deduplicated company employees + calendar partner IDs."""
        company, room = self._tp_participant_company(room_id)
        norm = _normalize_selection(selection, company.id)
        Emp = self.env["hr.employee"].sudo().with_context(active_test=False)
        Dept = self.env["hr.department"].sudo().with_context(active_test=False)

        mode = norm["mode"]
        selected_depts = self.env["hr.department"]
        selected_individuals = self.env["hr.employee"]

        if mode == "company":
            employees = Emp.search(
                [("company_id", "=", company.id), ("active", "=", True)],
                order="department_id asc, sequence asc, name asc, id asc",
            )
            scope_label = f"Toàn thể công ty · {len(employees)} người"
        else:
            dept_ids = norm["department_ids"]
            emp_ids = norm["employee_ids"]
            if dept_ids:
                depts_found = Dept.browse(dept_ids).exists()
                if len(depts_found) != len(dept_ids):
                    raise ValidationError(self.env._("Có phòng ban không tồn tại hoặc không hợp lệ."))
                foreign_or_inactive = depts_found.filtered(lambda d: d.company_id.id != company.id or not d.active)
                if foreign_or_inactive:
                    raise ValidationError(
                        self.env._("Không thể mời phòng ban thuộc công ty khác hoặc đã ngưng hoạt động.")
                    )
                selected_depts = depts_found.sorted(key=lambda d: (d.name or "", d.id))
            if emp_ids:
                emps_found = Emp.browse(emp_ids).exists()
                if len(emps_found) != len(emp_ids):
                    raise ValidationError(self.env._("Có nhân sự được chọn không tồn tại."))
                invalid_emps = emps_found.filtered(lambda e: e.company_id.id != company.id or not e.active)
                if invalid_emps:
                    raise ValidationError(
                        self.env._("Không thể mời nhân sự thuộc công ty khác hoặc đã nghỉ việc.")
                    )
                selected_individuals = emps_found.sorted(key=lambda e: (e.name or "", e.id))

            dept_emps = (
                Emp.search(
                    [
                        ("company_id", "=", company.id),
                        ("active", "=", True),
                        ("department_id", "in", selected_depts.ids),
                    ],
                    order="department_id asc, sequence asc, name asc, id asc",
                )
                if selected_depts
                else Emp.browse()
            )
            # Deduplicated union of selected direct departments and selected individual employees
            union_ids = []
            seen_eids = set()
            for emp in (dept_emps | selected_individuals):
                if emp.id not in seen_eids:
                    seen_eids.add(emp.id)
                    union_ids.append(emp.id)
            employees = Emp.browse(union_ids).sorted(key=lambda e: (e.department_id.name or "", e.name or "", e.id))

            dept_parts = []
            for d in selected_depts:
                cnt = len(dept_emps.filtered(lambda e, did=d.id: e.department_id.id == did))
                dept_parts.append(f"{_dept_display_label(d)} · {cnt} người")
            if dept_parts and selected_individuals:
                scope_label = f"{', '.join(dept_parts)} + {len(selected_individuals)} cá nhân · {len(employees)} người"
            elif dept_parts:
                if len(dept_parts) == 1:
                    scope_label = dept_parts[0]
                else:
                    scope_label = f"{len(selected_depts)} phòng ban · {len(employees)} người"
            elif selected_individuals:
                scope_label = f"{len(employees)} cá nhân"
            else:
                scope_label = "Chưa chọn người tham dự"

        # Count exact per-department sizes
        dept_summaries = []
        if selected_depts:
            for d in selected_depts:
                cnt = len(employees.filtered(lambda e, did=d.id: e.department_id.id == did))
                dept_summaries.append({"id": d.id, "name": _dept_display_label(d), "employee_count": cnt})

        serialized_individuals = [self._tp_serialize_participant_employee(e) for e in selected_individuals]

        partner_ids = []
        seen_pids = set()
        with_account_count = 0
        without_account_count = 0
        roster = []
        for emp in employees:
            item = self._tp_serialize_participant_employee(emp)
            if item["has_account"] and item["partner_id"]:
                with_account_count += 1
                if item["partner_id"] not in seen_pids:
                    seen_pids.add(item["partner_id"])
                    partner_ids.append(item["partner_id"])
            else:
                without_account_count += 1
            if include_roster and len(roster) < 500:
                roster.append(item)

        total_count = len(employees)
        room_cap = int(room.capacity or 0) if room else 0
        over_capacity = bool(room and room_cap > 0 and total_count > room_cap)
        capacity_warning = (
            f"Tổng số người tham dự ({total_count}) vượt sức chứa phòng {room.name} ({room_cap} chỗ)."
            if over_capacity
            else ""
        )

        clean_sel = {
            "mode": mode,
            "department_ids": selected_depts.ids,
            "employee_ids": selected_individuals.ids,
            "company_id": company.id,
        }
        digest_input = {
            **clean_sel,
            "room_id": room.id if room else 0,
            "resolved_employee_ids": employees.ids,
            "resolved_partner_ids": sorted(partner_ids),
        }
        digest = _selection_digest(digest_input)

        return {
            "mode": mode,
            "scope_label": scope_label,
            "company_id": company.id,
            "company_name": company.name,
            "room_id": room.id if room else 0,
            "room_capacity": room_cap,
            "over_capacity": over_capacity,
            "capacity_warning": capacity_warning,
            "total_count": total_count,
            "with_account_count": with_account_count,
            "without_account_count": without_account_count,
            "departments": dept_summaries,
            "employees": serialized_individuals,
            "employee_ids": employees.ids,
            "partner_ids": partner_ids,
            "selection": clean_sel,
            "digest": digest,
            "roster": roster if include_roster else [],
        }

    @api.model
    def tp_preview_meeting_participants(self, room_id=0, selection=None, include_roster=False):
        """Return deduplicated count, account split, capacity warning, optional roster, and digest."""
        self.env["res.users"]._tp_require_internal_caller()
        return self._tp_resolve_meeting_participants(
            room_id=room_id,
            selection=selection,
            include_roster=bool(include_roster),
        )

    def _tp_build_event_participant_summary(self):
        """Build summary & selection from the snapshotted event roster/selection JSON without retroactive mutations."""
        self.ensure_one()
        company = self.tp_room_id.sudo().company_id if self.tp_room_id else self.env.company
        sel = None
        if self.tp_invite_selection_json:
            try:
                sel = json.loads(self.tp_invite_selection_json)
            except (ValueError, TypeError):
                sel = None
        # For display/edit consistency, keep the snapshotted invited employees rather than live re-expanding deleted staff
        snap_emps = self.sudo().with_context(active_test=False).tp_invited_employee_ids
        if not sel and not snap_emps:
            return None, None

        mode = str((sel or {}).get("mode") or ("individual" if snap_emps else "department"))
        dept_ids = _clean_int_ids((sel or {}).get("department_ids"))
        indiv_ids = _clean_int_ids((sel or {}).get("employee_ids"))
        if mode != "company" and not dept_ids and not indiv_ids and snap_emps:
            indiv_ids = snap_emps.ids

        Dept = self.env["hr.department"].sudo().with_context(active_test=False)
        depts = Dept.browse(dept_ids).exists() if dept_ids else Dept.browse()
        Emp = self.env["hr.employee"].sudo().with_context(active_test=False)
        indiv_emps = Emp.browse(indiv_ids).exists() if indiv_ids else Emp.browse()

        with_acc = 0
        without_acc = 0
        roster = []
        partner_ids = []
        for emp in snap_emps:
            item = self._tp_serialize_participant_employee(emp)
            if item["has_account"] and item["partner_id"]:
                with_acc += 1
                partner_ids.append(item["partner_id"])
            else:
                without_acc += 1
            if len(roster) < 500:
                roster.append(item)

        dept_summaries = []
        for d in depts:
            cnt = len(snap_emps.filtered(lambda e, did=d.id: e.department_id.id == did))
            dept_summaries.append({"id": d.id, "name": _dept_display_label(d), "employee_count": cnt})

        total = len(snap_emps)
        if mode == "company":
            scope_label = f"Toàn thể công ty · {total} người"
        elif dept_summaries and indiv_emps:
            if len(dept_summaries) == 1:
                scope_label = f"{dept_summaries[0]['name']} · {dept_summaries[0]['employee_count']} người + {len(indiv_emps)} cá nhân · {total} người"
            else:
                scope_label = f"{len(dept_summaries)} phòng ban + {len(indiv_emps)} cá nhân · {total} người"
        elif dept_summaries:
            if len(dept_summaries) == 1:
                scope_label = f"{dept_summaries[0]['name']} · {dept_summaries[0]['employee_count']} người"
            else:
                scope_label = f"{len(dept_summaries)} phòng ban · {total} người"
        elif total > 0:
            scope_label = f"{total} cá nhân"
        else:
            scope_label = "Chưa chọn người tham dự"

        room = self.tp_room_id.sudo() if self.tp_room_id else self.env["tp.meeting.room"]
        room_cap = int(room.capacity or 0) if room else 0
        over_cap = bool(room and room_cap > 0 and total > room_cap)
        norm_sel = {
            "mode": mode,
            "department_ids": depts.ids,
            "employee_ids": indiv_emps.ids,
            "company_id": company.id if company else 0,
        }
        summary = {
            "mode": mode,
            "scope_label": scope_label,
            "company_id": company.id if company else 0,
            "company_name": company.name if company else "",
            "room_id": room.id if room else 0,
            "room_capacity": room_cap,
            "over_capacity": over_cap,
            "capacity_warning": (
                f"Tổng số người tham dự ({total}) vượt sức chứa phòng {room.name} ({room_cap} chỗ)."
                if over_cap
                else ""
            ),
            "total_count": total,
            "with_account_count": with_acc,
            "without_account_count": without_acc,
            "departments": dept_summaries,
            "employees": [self._tp_serialize_participant_employee(e) for e in indiv_emps],
            "employee_ids": snap_emps.ids,
            "partner_ids": partner_ids,
            "selection": norm_sel,
            "roster": roster,
            "digest": "",
        }
        return norm_sel, summary


class CalendarAlarmManagerMeeting(models.AbstractModel):
    _inherit = "calendar.alarm_manager"

    @api.model
    def _get_notify_alert_extra_conditions(self, alarm_type=None):
        base = super()._get_notify_alert_extra_conditions(alarm_type=alarm_type)
        if alarm_type == "email":
            clause = SQL("AND event.tp_room_id IS NULL AND event.tp_in_app_meeting IS NOT TRUE")
            return SQL("%s %s", base, clause) if base else clause
        return base


class PartnerMeetingNotify(models.Model):
    _inherit = "res.partner"

    def _notify_get_recipients(self, message, **kwargs):
        recipients = super()._notify_get_recipients(message, **kwargs)
        if not self.env.context.get("tp_force_inbox"):
            return recipients
        filtered = []
        for r in recipients:
            if r.get("share") or not r.get("uid"):
                continue
            r = dict(r)
            if r.get("notif") == "email":
                r["notif"] = "inbox"
            if r.get("notif") == "inbox":
                filtered.append(r)
        return filtered
