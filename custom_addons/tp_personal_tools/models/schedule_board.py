# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""MEETING-SCHEDULE-GOV-001 — read side: executive dashboard, official weekly schedule, lists, Excel.

Every payload is built from `_tp_sched_collect`, so the KPI cards, charts, tables and the exported
file always count the same records. Records are read as superuser once, then each one goes through
`_check_private_event_conditions()` with the caller's own identity: someone else's private schedule
only ever yields its time slot ("Khung giờ bận") and never feeds a department, host or text filter.
"""

import io
from calendar import monthrange
from datetime import datetime, timedelta

import xlsxwriter

from odoo import api, fields, models
from odoo.exceptions import MissingError, ValidationError
from odoo.fields import Domain
from odoo.tools import html2plaintext

from .meeting_participants import _fold_vi
from .personal_calendar import _fmt_slot, _local_midnight_utc, _user_tz
from .schedule import (
    CATEGORIES,
    DEFAULT_CATEGORY,
    NO_PLACE_LABEL,
    SCHEDULE_URL,
    SCOPE_LABELS,
    STATUS_LABELS,
    TASK_PREFIX,
    _to_local,
)

WEEKDAYS = ("Thứ hai", "Thứ ba", "Thứ tư", "Thứ năm", "Thứ sáu", "Thứ bảy", "Chủ nhật")
SESSIONS = (("morning", "Sáng"), ("afternoon", "Chiều"))
WORK_HOURS = (7, 19)  # room usage is measured on 07:00–19:00 of every day of the period
MAX_EVENTS = 2000
PAGE_SIZES = (10, 20, 50)
EPOCH = datetime(1970, 1, 1)
MINE_STATUSES = ("ongoing", "upcoming", "completed", "cancelled")
ROLE_LABELS = {"host": "Tôi chủ trì", "created": "Tôi tạo", "joined": "Tôi tham dự"}


def _int(value):
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _parse_day(value, default):
    try:
        return datetime.strptime(str(value or "")[:10], "%Y-%m-%d").date()
    except ValueError:
        return default


def _day_time_label(st, en, day, allday=False):
    """Time of one schedule as written on the row of ``day`` (multi-day trips span several rows)."""
    last = (en - timedelta(seconds=1)).date()
    if allday:
        return "Cả ngày" if st.date() == last else f"Cả ngày ({st:%d/%m} – {last:%d/%m})"
    if st.date() == last:
        return f"{st:%H:%M} – {en:%H:%M}" if en.date() == st.date() else f"{st:%H:%M} – 24:00"
    if day == st.date():
        return f"Từ {st:%H:%M} (đến {en:%H:%M %d/%m})"
    if day == last:
        return f"Đến {en:%H:%M} (từ {st:%d/%m})"
    return f"Cả ngày ({st:%d/%m} – {last:%d/%m})"


class CalendarEventScheduleBoard(models.Model):
    _inherit = "calendar.event"

    # ------------------------------------------------------------------
    # Periods and filters
    # ------------------------------------------------------------------
    @api.model
    def _tp_sched_period(self, params, allowed=("day", "week", "month")):
        tz = _user_tz(self.env)
        today = datetime.now(tz).date()
        kind = params.get("period") if params.get("period") in allowed else allowed[0]
        anchor = _parse_day(params.get("date"), today)
        if kind == "day":
            first, stop = anchor, anchor + timedelta(days=1)
            prev = first - timedelta(days=1)
            label = f"{WEEKDAYS[anchor.weekday()]}, {anchor:%d/%m/%Y}"
        elif kind == "week":
            first = anchor - timedelta(days=anchor.weekday())
            stop, prev = first + timedelta(days=7), first - timedelta(days=7)
            label = f"Tuần {first.isocalendar().week} · {first:%d/%m/%Y} – {stop - timedelta(days=1):%d/%m/%Y}"
        else:
            first = anchor.replace(day=1)
            stop = first + timedelta(days=monthrange(first.year, first.month)[1])
            prev = (first - timedelta(days=1)).replace(day=1)
            label = f"Tháng {first:%m/%Y}"
        return {
            "kind": kind,
            "first": first,
            "stop": stop,
            "prev": prev,
            "tz": tz,
            "today": today,
            "info": {
                "kind": kind,
                "date": anchor.isoformat(),
                "first": first.isoformat(),
                "last": (stop - timedelta(days=1)).isoformat(),
                "prev": prev.isoformat(),
                "next": stop.isoformat(),
                "label": label,
                "today": today.isoformat(),
                "is_current": first <= today < stop,
            },
        }

    @api.model
    def _tp_sched_filters(self, params):
        dept_id = _int(params.get("department_id"))
        departments = set()
        if dept_id:
            departments = set(self.env["hr.department"].sudo().search([("id", "child_of", dept_id)]).ids)
        return {
            "scope": params.get("scope") if params.get("scope") in SCOPE_LABELS else "",
            "category": params.get("category") if params.get("category") in CATEGORIES else "",
            "status": params.get("status") if params.get("status") in STATUS_LABELS else "",
            "room_id": _int(params.get("room_id")),
            "host_id": _int(params.get("host_id")),
            "department_id": dept_id,
            "departments": departments,
            "mine": bool(params.get("mine")),
            "q": _fold_vi(str(params.get("q") or "")[:100]),
        }

    # ------------------------------------------------------------------
    # Collection
    # ------------------------------------------------------------------
    @api.model
    def _tp_sched_company_domain(self):
        companies = self.env.companies.ids
        return Domain("tp_room_id.company_id", "in", companies) | (
            Domain("tp_schedule_scope", "=", "external") & Domain("user_id.company_id", "in", companies)
        )

    @api.model
    def _tp_sched_context(self, public=False):
        """`public`: the result is meant to be seen by anyone (lobby screen, printed week, Excel file),
        so private schedules are masked even when the caller takes part in them."""
        return {
            "public": bool(public),
            "tz": _user_tz(self.env),
            "now": fields.Datetime.now(),
            "uid": self.env.uid,
            "me": self.env.user.partner_id,
            "my_employee": self._tp_sched_my_employee(),
        }

    def _tp_sched_people(self):
        """{event id: ordered people}: host, invited employees, then other participants, no duplicates."""
        partners = self.partner_ids
        Emp = self.env["hr.employee"].sudo().with_context(active_test=False)
        emp_by_partner = {}
        if partners:
            for emp in Emp.search([("user_id.partner_id", "in", partners.ids)], order="active desc, id asc"):
                emp_by_partner.setdefault(emp.user_id.partner_id.id, emp)
        cards = {}

        def emp_card(emp):
            if emp.id not in cards:
                cards[emp.id] = {
                    "key": f"e{emp.id}",
                    "employee_id": emp.id,
                    "name": emp.name or "",
                    "department_id": emp.department_id.id or 0,
                    "department": emp.department_id.name or "",
                    "job": emp.job_title or emp.job_id.name or "",
                    "avatar_url": emp._tp_avatar_url(),
                }
            return cards[emp.id]

        out = {}
        for ev in self:
            people = {}
            for emp in ev.tp_host_employee_id | ev.tp_invited_employee_ids:
                card = emp_card(emp)
                people[card["key"]] = card
            for partner in ev.partner_ids:
                emp = emp_by_partner.get(partner.id)
                card = emp_card(emp) if emp else {
                    "key": f"p{partner.id}",
                    "employee_id": 0,
                    "name": partner.name or "",
                    "department_id": 0,
                    "department": "",
                    "job": "",
                    "avatar_url": partner._tp_avatar_url(),
                }
                people.setdefault(card["key"], card)
            out[ev.id] = list(people.values())
        return out

    def _tp_sched_item(self, ctx, people, full=False, att_info=None):
        """One schedule for the caller; a hidden private one keeps only its slot, scope and room."""
        self.ensure_one()
        tz, now = ctx["tz"], ctx["now"]
        caller = self.with_env(self.env(user=ctx["uid"], su=False))
        hidden = bool(caller._check_private_event_conditions()) or (
            ctx["public"] and self.effective_privacy not in ("public", "confidential")
        )
        st, en = _to_local(self.tp_booking_start, tz), _to_local(self.tp_booking_stop, tz)
        last = (en - timedelta(seconds=1)).date()
        scope = self.tp_schedule_scope
        status = self._tp_sched_status(now)
        room = self.tp_room_id
        item = {
            "id": self.id,
            "scope": scope,
            "scope_label": SCOPE_LABELS[scope],
            "status": status,
            "status_label": self._tp_sched_status_label(scope, status),
            "start": st.strftime("%Y-%m-%dT%H:%M"),
            "stop": en.strftime("%Y-%m-%dT%H:%M"),
            "start_ts": int((self.tp_booking_start - EPOCH).total_seconds()),
            "stop_ts": int((self.tp_booking_stop - EPOCH).total_seconds()),
            "allday": bool(self.allday),
            "multi_day": st.date() != last,
            "date_label": f"{st:%d/%m/%Y}" if st.date() == last else f"{st:%d/%m} – {last:%d/%m/%Y}",
            "time_label": _day_time_label(st, en, st.date(), self.allday) if st.date() == last else f"{st:%H:%M} → {en:%H:%M}",
            "range_label": _fmt_slot(self.tp_booking_start, self.tp_booking_stop, tz, self.allday),
            "room_id": room.id or 0,
            "room_name": room.name or "",
            "room_location": room.location or "",
            "is_private": hidden,
            "title": "Khung giờ bận",
            "category": "",
            "category_label": "",
            "place": self._tp_sched_place() if scope == "internal" else "",
            "has_place": scope == "internal",
            "partner_unit": "",
            "host": None,
            "organizer": "",
            "members": [],
            "member_count": 0,
            "attendance": [],
            "preparation": "",
            "notes": "",
            "is_mine": False,
            "can_edit": False,
            "can_complete": False,
            "can_manage_attachments": False,
            "pre_attachment_count": 0,
            "post_attachment_count": 0,
            "attachment_count": 0,
            "pre_attachments": [],
            "post_attachments": [],
            "gcal_sync": None,
            "recurrency": False,
            "write_date": "",
        }
        if hidden:
            return item
        can_edit = bool(caller._tp_can_modify_event())
        can_manage_atts = bool(caller._tp_can_manage_schedule_attachments())
        host = self.tp_host_employee_id
        host_card = next((p for p in people if host and p["employee_id"] == host.id), None)
        organizer = self.user_id or self.create_uid
        i_host = bool(host and host == ctx["my_employee"])
        att_bucket = att_info or {"pre": [], "post": [], "pre_count": 0, "post_count": 0}
        pre_count = int(att_bucket.get("pre_count", 0))
        post_count = int(att_bucket.get("post_count", 0))
        pre_list = [dict(r, can_delete=can_manage_atts) for r in att_bucket.get("pre", [])] if full else []
        post_list = [dict(r, can_delete=can_manage_atts) for r in att_bucket.get("post", [])] if full else []
        item.update(
            title=self.name or "",
            category=self.tp_schedule_category or "",
            category_label=CATEGORIES.get(self.tp_schedule_category, ("", ""))[1],
            place=self._tp_sched_place(),
            has_place=scope == "internal" or bool(self.tp_external_location),
            partner_unit=self.tp_partner_unit_name or "",
            host=host_card or {"employee_id": 0, "name": organizer.name or "", "avatar_url": organizer.partner_id._tp_avatar_url()},
            organizer=organizer.name or "",
            members=people if full else people[:5],
            member_count=len(people),
            attendance=self._tp_sched_selection_label(self) or [p["name"] for p in people],
            preparation=self.tp_preparation_note or "",
            notes=html2plaintext(self.notes or "").strip(),
            is_mine=ctx["uid"] in (organizer.id, self.create_uid.id) or i_host or ctx["me"] in self.partner_ids,
            can_edit=can_edit,
            can_complete=status == "ongoing" and (can_edit or i_host),
            can_manage_attachments=can_manage_atts,
            pre_attachment_count=pre_count,
            post_attachment_count=post_count,
            attachment_count=pre_count + post_count,
            pre_attachments=pre_list,
            post_attachments=post_list,
            gcal_sync=self._tp_gcal_detail_status() if full else None,
            recurrency=bool(self.recurrency),
            write_date=self._tp_write_date_token() if can_edit else "",
        )
        return item

    @api.model
    def _tp_sched_match(self, item, people, f):
        """Filters on private content only ever match what the caller may read."""
        needs_content = f["departments"] or f["department_id"] or f["host_id"] or f["mine"] or f["q"] or f["category"]
        if item["is_private"] and needs_content:
            return False
        if f["status"] and item["status"] != f["status"]:
            return False
        if f["category"] and item["category"] != f["category"]:
            return False
        if f["mine"] and not item["is_mine"]:
            return False
        if f["host_id"] and item["host"]["employee_id"] != f["host_id"]:
            return False
        if f["department_id"] and not any(p["department_id"] in f["departments"] for p in people):
            return False
        if f["q"]:
            text = " ".join(
                [item["title"], item["place"], item["partner_unit"], item["host"]["name"], item["organizer"]]
                + [p["name"] for p in people],
            )
            if f["q"] not in _fold_vi(text):
                return False
        return True

    @api.model
    def _tp_sched_collect(self, first, stop, filters, ctx=None):
        """[(item, people)] of the live schedules touching the local days [first, stop)."""
        ctx = ctx or self._tp_sched_context()
        dom = (
            self._tp_sched_company_domain()
            & Domain("active", "=", True)
            & Domain("tp_schedule_scope", "!=", False)
            & Domain("tp_schedule_cancelled", "=", False)
            & Domain("tp_booking_start", "<", _local_midnight_utc(stop, ctx["tz"]))
            & Domain("tp_booking_stop", ">", _local_midnight_utc(first, ctx["tz"]))
        )
        if filters["scope"]:
            dom &= Domain("tp_schedule_scope", "=", filters["scope"])
        if filters["room_id"]:
            dom &= Domain("tp_room_id", "=", filters["room_id"])
        events = self.sudo().search(dom, order="tp_booking_start asc, id asc", limit=MAX_EVENTS)._tp_sched_prefetch()
        people = events._tp_sched_people()
        att_map = events._tp_sched_attachments_map(include_rows=False)
        rows = [(ev._tp_sched_item(ctx, people[ev.id], att_info=att_map.get(ev.id)), people[ev.id]) for ev in events]
        return [(item, crowd) for item, crowd in rows if self._tp_sched_match(item, crowd, filters)]

    @api.model
    def _tp_sched_options(self):
        """Choices of the filter bars (names every internal user already sees in the directory)."""
        rooms = self.env["tp.meeting.room"].search(
            [("active", "=", True), ("company_id", "in", self.env.companies.ids)], order="sequence asc, name asc, id asc",
        )
        departments = self.env["hr.department"].sudo().search(
            [("active", "=", True), ("company_id", "in", self.env.companies.ids)], order="name asc, id asc",
        )
        return {
            "rooms": [r._tp_serialize_room() for r in rooms],
            "departments": [{"id": d.id, "name": d.name or ""} for d in departments],
            "categories": [
                {"key": key, "scope": scope, "label": label} for key, (scope, label) in CATEGORIES.items()
            ],
        }

    # ------------------------------------------------------------------
    # Tab 1 — Tổng quan & Điều hành
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_dashboard(self, params=None):
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        ctx = self._tp_sched_context(public=params.get("lobby"))
        period = self._tp_sched_period(params)
        # Scope, status and category are switched on the screen without a new request; the numbers
        # therefore always describe the whole period for the other filters.
        filters = dict(self._tp_sched_filters(params), scope="", status="", category="")
        rows = self._tp_sched_collect(period["first"], period["stop"], filters, ctx)
        prev_total = len(self._tp_sched_collect(period["prev"], period["first"], filters, ctx))
        items = [item for item, _people in rows]
        options = self._tp_sched_options()
        rooms = self._tp_sched_room_stats(options["rooms"], items, period, ctx, filters["room_id"])
        me = ctx["my_employee"]
        return {
            "period": period["info"],
            "public": ctx["public"],
            "now": _to_local(ctx["now"], ctx["tz"]).strftime("%Y-%m-%dT%H:%M"),
            "refresh_in": self._tp_sched_next_change(items, ctx),
            "kpi": self._tp_sched_kpi(rows, prev_total, rooms, ctx),
            "chart": self._tp_sched_chart(items, period),
            "categories": self._tp_sched_category_counts(items),
            "rooms": rooms,
            "departments": self._tp_sched_department_stats(rows),
            "items": items,
            "truncated": len(rows) >= MAX_EVENTS,
            "options": options,
            "my_employee": {"employee_id": me.id, "name": me.name, "avatar_url": me._tp_avatar_url()} if me else None,
            "can_manage_rooms": self.env["tp.meeting.room"]._tp_can_manage_rooms(),
        }

    @api.model
    def _tp_sched_next_change(self, items, ctx):
        """Seconds until the next start or end, when a status on the screen becomes stale."""
        now = _to_local(ctx["now"], ctx["tz"]).strftime("%Y-%m-%dT%H:%M")
        marks = [m for item in items if item["status"] in ("upcoming", "ongoing") for m in (item["start"], item["stop"]) if m > now]
        if not marks:
            return 0
        local_now = _to_local(ctx["now"], ctx["tz"]).replace(tzinfo=None)
        return max(1, int((datetime.strptime(min(marks), "%Y-%m-%dT%H:%M") - local_now).total_seconds()) + 1)

    @api.model
    def _tp_sched_kpi(self, rows, prev_total, rooms, ctx):
        items = [item for item, _people in rows]
        by_status = {key: [i for i in items if i["status"] == key] for key in ("ongoing", "upcoming", "completed")}
        internal = [i for i in items if i["scope"] == "internal"]
        total = len(items)
        nearest = min((i["start"] for i in by_status["upcoming"]), default="")
        minutes = None
        if nearest:
            local_now = _to_local(ctx["now"], ctx["tz"]).replace(tzinfo=None)
            minutes = max(0, int((datetime.strptime(nearest, "%Y-%m-%dT%H:%M") - local_now).total_seconds() // 60))
        usage = [r["usage"] for r in rooms]
        return {
            "total": total,
            "previous": prev_total,
            "delta": total - prev_total,
            "internal": len(internal),
            "external": total - len(internal),
            "room_usage": round(sum(usage) / len(usage), 1) if usage else 0,
            "external_turns": sum(i["member_count"] for i in items if i["scope"] == "external"),
            "ongoing": len(by_status["ongoing"]),
            "ongoing_internal": sum(1 for i in by_status["ongoing"] if i["scope"] == "internal"),
            "ongoing_external": sum(1 for i in by_status["ongoing"] if i["scope"] == "external"),
            "upcoming": len(by_status["upcoming"]),
            "nearest_minutes": minutes,
            "completed": len(by_status["completed"]),
            "completed_pct": round(100 * len(by_status["completed"]) / total) if total else 0,
        }

    @api.model
    def _tp_sched_chart(self, items, period):
        """Schedules in progress per hour (day) or per day (week, month), split by scope.

        A schedule counts in every column it covers: a three-day trip shows on three days.
        """
        fmt = "%Y-%m-%dT%H:%M"
        spans = [(datetime.strptime(i["start"], fmt), datetime.strptime(i["stop"], fmt), i["scope"]) for i in items]
        first = datetime.combine(period["first"], datetime.min.time())
        buckets = []
        if period["kind"] == "day":
            end = first + timedelta(days=1)
            inside = [(max(s, first), min(e, end)) for s, e, _scope in spans]
            lo = min([WORK_HOURS[0]] + [s.hour for s, _e in inside])
            hi = max([WORK_HOURS[1]] + [24 if e == end else e.hour + (1 if e.minute else 0) for _s, e in inside])
            for hour in range(lo, hi):
                start = first + timedelta(hours=hour)
                buckets.append((start, start + timedelta(hours=1), f"{hour:02d}h", f"{hour:02d}:00 – {hour + 1:02d}:00", False))
        else:
            for offset in range((period["stop"] - period["first"]).days):
                start = first + timedelta(days=offset)
                name = WEEKDAYS[start.weekday()]
                short = ("T" + str(start.weekday() + 2) if start.weekday() < 6 else "CN") + f" {start:%d/%m}"
                buckets.append((
                    start, start + timedelta(days=1), short if period["kind"] == "week" else f"{start.day}",
                    f"{name}, {start:%d/%m/%Y}", start.date() == period["today"],
                ))
        return [
            {
                "key": start.strftime(fmt),
                "date": start.date().isoformat(),
                "label": label,
                "title": title,
                "is_today": is_today,
                "internal": sum(1 for s, e, scope in spans if scope == "internal" and s < stop and e > start),
                "external": sum(1 for s, e, scope in spans if scope == "external" and s < stop and e > start),
            }
            for start, stop, label, title, is_today in buckets
        ]

    @api.model
    def _tp_sched_category_counts(self, items):
        counts = {}
        for item in items:
            key = item["category"] or f"private_{item['scope']}"
            counts[key] = counts.get(key, 0) + 1
        out = [
            {"key": key, "scope": scope, "label": label, "count": counts.get(key, 0)}
            for key, (scope, label) in CATEGORIES.items()
        ]
        out += [
            {"key": f"private_{scope}", "scope": scope, "label": "Khung giờ bận (lịch riêng tư)", "count": counts[f"private_{scope}"]}
            for scope in SCOPE_LABELS if counts.get(f"private_{scope}")
        ]
        return out

    @api.model
    def _tp_sched_room_stats(self, rooms, items, period, ctx, only_room=0):
        """Usage inside the period and the live state of each room right now."""
        tz, now = ctx["tz"], ctx["now"]
        room_ids = [r["id"] for r in rooms]
        end_of_today = _local_midnight_utc(_to_local(now, tz).date() + timedelta(days=1), tz)
        live = {}
        if room_ids:
            bookings = self.sudo().search(
                [
                    ("active", "=", True),
                    ("tp_room_id", "in", room_ids),
                    ("tp_room_booking_state", "=", "confirmed"),
                    ("tp_booking_start", "<", end_of_today),
                    ("tp_booking_stop", ">", now),
                ],
                order="tp_booking_start asc, id asc",
            )
            for ev in bookings:
                live.setdefault(ev.tp_room_id.id, []).append((ev.tp_booking_start, ev.tp_booking_stop, ev.id))
        fmt = "%Y-%m-%dT%H:%M"
        days = (period["stop"] - period["first"]).days
        capacity = days * (WORK_HOURS[1] - WORK_HOURS[0]) * 60
        first = datetime.combine(period["first"], datetime.min.time())
        end = first + timedelta(days=days)
        windows = [
            (first + timedelta(days=d, hours=WORK_HOURS[0]), first + timedelta(days=d, hours=WORK_HOURS[1]))
            for d in range(days)
        ]
        today = _to_local(now, tz).date()
        out = []
        for room in rooms:
            if only_room and room["id"] != only_room:
                continue
            count, minutes, in_window = 0, 0, 0
            for item in items:
                if item["room_id"] != room["id"]:
                    continue
                s, e = datetime.strptime(item["start"], fmt), datetime.strptime(item["stop"], fmt)
                count += 1
                minutes += max(0, (min(e, end) - max(s, first)).total_seconds() // 60)
                in_window += sum(max(0, (min(e, w1) - max(s, w0)).total_seconds() // 60) for w0, w1 in windows)
            slots = live.get(room["id"], [])
            current = next((s for s in slots if s[0] <= now), None)
            following = next((s for s in slots if s[0] > now), None)
            until = _to_local(current[1], tz) if current else None
            out.append({
                "id": room["id"],
                "name": room["name"],
                "location": room["location"],
                "capacity": room["capacity"],
                "count": count,
                "hours": round(minutes / 60, 1),
                "usage": round(100 * in_window / capacity, 1) if capacity else 0,
                "busy": bool(current),
                "event_id": current[2] if current else 0,
                "until": (f"{until:%H:%M}" if until.date() == today else f"{until:%H:%M %d/%m}") if until else "",
                "next": f"{_to_local(following[0], tz):%H:%M}" if following else "",
            })
        return out

    @api.model
    def _tp_sched_department_stats(self, rows):
        """Per department: internal meetings with at least one member, and staff turns outside."""
        stats = {}
        for item, people in rows:
            if item["is_private"]:
                continue
            seen = set()
            for person in people:
                dept_id = person["department_id"]
                if not dept_id:
                    continue
                stat = stats.setdefault(
                    dept_id, {"id": dept_id, "name": person["department"], "internal": 0, "external": 0},
                )
                if item["scope"] == "external":
                    stat["external"] += 1
                elif dept_id not in seen:
                    stat["internal"] += 1
                seen.add(dept_id)
        return sorted(stats.values(), key=lambda s: (-(s["internal"] + s["external"]), s["name"]))

    # ------------------------------------------------------------------
    # Tab 2 — Lịch công tác cơ quan (and its Excel file)
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_official(self, params=None):
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        ctx = self._tp_sched_context(public=True)  # posted, printed and exported as it is
        period = self._tp_sched_period(params, ("week", "day", "month"))
        filters = self._tp_sched_filters(params)
        host_id = filters["host_id"]
        rows = self._tp_sched_collect(period["first"], period["stop"], dict(filters, host_id=0), ctx)
        hosts = {
            i["host"]["employee_id"]: i["host"]["name"] for i, _p in rows if i["host"] and i["host"]["employee_id"]
        }
        items = [i for i, _p in rows if not host_id or (i["host"] and i["host"]["employee_id"] == host_id)]
        fmt = "%Y-%m-%dT%H:%M"
        days = []
        for offset in range((period["stop"] - period["first"]).days):
            day = period["first"] + timedelta(days=offset)
            sessions = {key: [] for key, _label in SESSIONS}
            for item in items:
                st, en = datetime.strptime(item["start"], fmt), datetime.strptime(item["stop"], fmt)
                if st.date() > day or en <= datetime.combine(day, datetime.min.time()):
                    continue
                part = "afternoon" if st.date() == day and st.hour >= 12 and not item["allday"] else "morning"
                sessions[part].append(dict(item, row_time=_day_time_label(st, en, day, item["allday"])))
            days.append({
                "date": day.isoformat(),
                "weekday": WEEKDAYS[day.weekday()],
                "label": f"{day:%d/%m/%Y}",
                "is_today": day == period["today"],
                "count": sum(len(v) for v in sessions.values()),
                "sessions": [{"key": key, "label": label, "rows": sessions[key]} for key, label in SESSIONS],
            })
        week = period["first"].isocalendar()
        return {
            "period": period["info"],
            "heading": {
                "week": f"LỊCH HỌP VÀ CÔNG TÁC TUẦN {week.week} NĂM {week.year}",
                "day": f"LỊCH HỌP VÀ CÔNG TÁC NGÀY {period['first']:%d/%m/%Y}",
                "month": f"LỊCH HỌP VÀ CÔNG TÁC THÁNG {period['first']:%m/%Y}",
            }[period["kind"]],
            "days": days,
            "total": len(items),
            "hosts": [{"id": hid, "name": name} for hid, name in sorted(hosts.items(), key=lambda h: h[1])],
            "options": self._tp_sched_options(),
        }

    @api.model
    def _tp_schedule_export_xlsx(self, params):
        """(file name, bytes) of the official schedule, from the same privacy-safe rows as the screen."""
        data = self.tp_schedule_official(params)
        buffer = io.BytesIO()
        book = xlsxwriter.Workbook(buffer, {"in_memory": True, "strings_to_formulas": False, "strings_to_urls": False})
        sheet = book.add_worksheet("Lịch công tác")
        base = {"font_name": "Times New Roman", "font_size": 11, "valign": "vcenter", "text_wrap": True}
        cell = book.add_format(dict(base, border=1))
        center = book.add_format(dict(base, border=1, align="center"))
        bold = book.add_format(dict(base, border=1, align="center", bold=True))
        head = book.add_format(dict(base, border=1, align="center", bold=True, bg_color="#1E3A8A", font_color="#FFFFFF"))
        title = book.add_format(dict(base, font_size=15, bold=True, align="center"))
        sub = book.add_format(dict(base, italic=True, align="center"))
        columns = [
            ("Thứ / Ngày", 13), ("Buổi", 8), ("Thời gian", 17), ("Phạm vi", 14), ("Nội dung họp & Công tác", 40),
            ("Chủ trì / Trưởng đoàn", 22), ("Thành phần tham dự", 36), ("Địa điểm / Phòng họp", 28),
            ("Chuẩn bị / Tài liệu / Ghi chú", 30), ("Trạng thái", 16),
        ]
        last = len(columns) - 1
        sheet.merge_range(0, 0, 0, last, f"TPD Holding — {data['heading']}", title)
        sheet.merge_range(1, 0, 1, last, data["period"]["label"], sub)
        for idx, (label, width) in enumerate(columns):
            sheet.set_column(idx, idx, width)
            sheet.write_string(3, idx, label, head)

        def block(first, final, col, text, fmt):
            if final > first:
                sheet.merge_range(first, col, final, col, text, fmt)
            else:
                sheet.write_string(first, col, text, fmt)

        row = 4
        for day in data["days"]:
            day_start = row
            for session in day["sessions"]:
                session_start = row
                for item in session["rows"]:
                    doc_note = ""
                    if item.get("attachment_count"):
                        parts = []
                        if item.get("pre_attachment_count"):
                            parts.append(f"{item['pre_attachment_count']} tài liệu chuẩn bị")
                        if item.get("post_attachment_count"):
                            parts.append(f"{item['post_attachment_count']} tài liệu sau họp")
                        doc_note = "Đính kèm: " + ", ".join(parts)
                    values = [
                        item["row_time"],
                        item["scope_label"],
                        item["title"] + (f"\n({item['category_label']})" if item["category_label"] else ""),
                        item["host"]["name"] if item["host"] else "",
                        ", ".join(item["attendance"]),
                        " · ".join(filter(None, [item["place"], item["partner_unit"]])),
                        "\n".join(filter(None, [item["preparation"], doc_note, item["notes"]])),
                        item["status_label"],
                    ]
                    for offset, value in enumerate(values):
                        sheet.write_string(row, 2 + offset, value, center if offset in (0, 1, 7) else cell)
                    row += 1
                if not session["rows"]:
                    sheet.merge_range(row, 2, row, last, "Không có lịch", center)
                    row += 1
                block(session_start, row - 1, 1, session["label"], bold)
            block(day_start, row - 1, 0, f"{day['weekday']}\n{day['label']}", bold)
        sheet.freeze_panes(4, 3)
        sheet.set_landscape()
        sheet.set_paper(9)
        sheet.fit_to_pages(1, 0)
        sheet.repeat_rows(3)
        sheet.set_margins(left=0.4, right=0.4, top=0.5, bottom=0.5)
        sheet.set_footer("&RTrang &P/&N")
        book.close()
        info = data["period"]
        return f"Lich-hop-va-cong-tac_{info['first']}_{info['last']}.xlsx", buffer.getvalue()

    # ------------------------------------------------------------------
    # Tab 4 — Lịch ngoài công ty & Công tác
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_external(self, params=None):
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        ctx = self._tp_sched_context()
        today = _to_local(ctx["now"], ctx["tz"]).date()
        first = _parse_day(params.get("date_from"), today.replace(day=1))
        last = _parse_day(params.get("date_to"), max(first, today) + timedelta(days=60))
        if last < first:
            raise ValidationError(self.env._("Khoảng ngày lọc không hợp lệ (Từ ngày lớn hơn Đến ngày)."))
        if last - first > timedelta(days=366):
            raise ValidationError(self.env._("Vui lòng lọc trong khoảng tối đa 12 tháng."))
        filters = dict(self._tp_sched_filters(params), scope="external", room_id=0)
        rows = self._tp_sched_collect(first, last + timedelta(days=1), dict(filters, status="", host_id=0), ctx)
        hosts = {
            i["host"]["employee_id"]: i["host"]["name"] for i, _p in rows if i["host"] and i["host"]["employee_id"]
        }
        items = [
            i for i, _p in rows
            if not filters["host_id"] or (i["host"] and i["host"]["employee_id"] == filters["host_id"])
        ]
        counts = {"all": len(items)}
        for item in items:
            counts[item["status"]] = counts.get(item["status"], 0) + 1
        if filters["status"]:
            items = [i for i in items if i["status"] == filters["status"]]
        rank = {"ongoing": 0, "upcoming": 1, "completed": 2}
        # Running and coming trips first in time order, then the finished ones, latest first.
        items.sort(key=lambda i: i["start"], reverse=True)
        done = [i for i in items if i["status"] == "completed"]
        live = sorted((i for i in items if i["status"] != "completed"), key=lambda i: (rank[i["status"]], i["start"]))
        items = live + done
        size = _int(params.get("page_size"))
        size = size if size in PAGE_SIZES else PAGE_SIZES[0]
        pages = max(1, -(-len(items) // size))
        page = min(max(1, _int(params.get("page"))), pages)
        return {
            "items": items[(page - 1) * size : page * size],
            "total": len(items),
            "counts": counts,
            "page": page,
            "page_size": size,
            "date_from": first.isoformat(),
            "date_to": last.isoformat(),
            "hosts": [{"id": hid, "name": name} for hid, name in sorted(hosts.items(), key=lambda h: h[1])],
            "options": self._tp_sched_options(),
        }

    # ------------------------------------------------------------------
    # Tab 5 — Lịch của tôi
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_mine(self, params=None):
        """Every schedule the caller created, hosts or joins, plus what the page shows around the list:
        the meeting to go to next and a week strip. All of it comes from the same `base` domain."""
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        ctx = self._tp_sched_context()
        me, uid, tz, now = ctx["my_employee"], self.env.uid, ctx["tz"], ctx["now"]
        status = params.get("status") if params.get("status") in MINE_STATUSES else "all"
        created = Domain("user_id", "=", uid) | Domain("create_uid", "=", uid)
        # Without a named host the organizer chairs the meeting, as every screen shows.
        hosting = Domain("tp_host_employee_id", "=", False) & Domain("user_id", "=", uid)
        if me:
            hosting |= Domain("tp_host_employee_id", "=", me.id)

        def is_host(ev):
            return ev.tp_host_employee_id == me if ev.tp_host_employee_id else ev.user_id.id == uid

        joined = Domain("partner_ids", "in", [ctx["me"].id])
        related = created | hosting | joined
        # Only the caller's own schedules match `related`, so reading them as superuser reveals nothing new.
        Event = self.sudo().with_context(active_test=False)

        def within(first, days):
            """Schedules touching the local days [first, first + days)."""
            return Domain("tp_booking_start", "<", _local_midnight_utc(first + timedelta(days=days), tz)) & Domain(
                "tp_booking_stop", ">", _local_midnight_utc(first, tz),
            )

        def cards(events):
            events = events._tp_sched_prefetch()
            people = events._tp_sched_people()
            att_map = events._tp_sched_attachments_map(include_rows=False)
            out = []
            for ev in events:
                role = "host" if is_host(ev) else "created" if uid in (ev.user_id.id, ev.create_uid.id) else "joined"
                out.append(
                    dict(
                        ev._tp_sched_item(ctx, people[ev.id], att_info=att_map.get(ev.id)),
                        my_role=role,
                        my_role_label=ROLE_LABELS[role],
                    )
                )
            return out

        # The week strip and its numbers ignore the list filters: they say what my week looks like.
        today = datetime.now(tz).date()
        anchor = _parse_day(params.get("week"), today)
        monday = anchor - timedelta(days=anchor.weekday())
        alive = related & Domain("tp_schedule_scope", "!=", False) & Domain("active", "=", True) & Domain(
            "tp_schedule_cancelled", "=", False,
        )
        week_events = Event.search(alive & within(monday, 7))._tp_sched_prefetch()
        days = []
        for offset in range(7):
            day = monday + timedelta(days=offset)
            lo, hi = _local_midnight_utc(day, tz), _local_midnight_utc(day + timedelta(days=1), tz)
            on_day = week_events.filtered(lambda e, lo=lo, hi=hi: e.tp_booking_start < hi and e.tp_booking_stop > lo)
            external = len(on_day.filtered(lambda e: e.tp_schedule_scope == "external"))
            days.append({
                "date": day.isoformat(),
                "weekday": WEEKDAYS[day.weekday()],
                "label": f"{day:%d/%m}",
                "internal": len(on_day) - external,
                "external": external,
                "is_today": day == today,
            })
        external = len(week_events.filtered(lambda e: e.tp_schedule_scope == "external"))
        week = {
            "days": days,
            "label": f"{monday:%d/%m} – {monday + timedelta(days=6):%d/%m/%Y}",
            "prev": (monday - timedelta(days=7)).isoformat(),
            "next": (monday + timedelta(days=7)).isoformat(),
            "is_current": monday <= today < monday + timedelta(days=7),
            "today": Event.search_count(alive & within(today, 1)),
            "total": len(week_events),
            "external": external,
            "hosting": len(week_events.filtered(is_host)),
        }
        # What needs me now: the running schedule that ends first, else the next one to start.
        focus = Event.search(related & self._tp_sched_status_domain("ongoing", now), order="tp_booking_stop asc, id asc", limit=1) or (
            Event.search(related & self._tp_sched_status_domain("upcoming", now), order="tp_booking_start asc, id asc", limit=1)
        )

        base = {"host": hosting, "created": created, "joined": joined}.get(params.get("role"), related)
        if params.get("scope") in SCOPE_LABELS:
            base &= Domain("tp_schedule_scope", "=", params["scope"])
        query = str(params.get("q") or "").strip()[:100]
        if query:
            base &= Domain("name", "ilike", query) | Domain("tp_external_location", "ilike", query) | Domain(
                "tp_room_id.name", "ilike", query,
            )
        day = _parse_day(params.get("day"), None)
        if day:
            base &= within(day, 1)
        domains = {key: base & self._tp_sched_status_domain(key, now) for key in MINE_STATUSES}
        counts = {key: Event.search_count(domain) for key, domain in domains.items()}
        counts["all"] = sum(counts.values())
        size = _int(params.get("page_size"))
        size = size if size in PAGE_SIZES else PAGE_SIZES[0]
        pages = max(1, -(-counts[status] // size))
        page = min(max(1, _int(params.get("page"))), pages)
        # "Tất cả" reads like an agenda: running, then coming (nearest first), then past (latest first).
        offset, room, events = (page - 1) * size, size, Event.browse()
        for key in MINE_STATUSES if status == "all" else (status,):
            if room and offset < counts[key]:
                direction = "asc" if key in ("upcoming", "ongoing") else "desc"
                part = Event.search(
                    domains[key], order=f"tp_booking_start {direction}, id {direction}", offset=offset, limit=room,
                )
                events += part
                room -= len(part)
            offset = max(0, offset - counts[key])
        return {
            "status": status,
            "items": cards(events),
            "counts": counts,
            "total": counts[status],
            "page": page,
            "page_size": size,
            "today": today.isoformat(),
            "now_ts": int((now - EPOCH).total_seconds()),
            "week": week,
            "focus": cards(focus)[0] if focus else None,
        }

    # ------------------------------------------------------------------
    # Detail and form helpers
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_detail(self, event_id):
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.with_context(active_test=False).browse(_int(event_id)).exists()
        if not ev or not ev.sudo().tp_schedule_scope:
            raise MissingError(self.env._("Lịch họp / công tác không còn tồn tại."))
        ev = ev._tp_sched_prefetch()
        people = ev._tp_sched_people()[ev.id]
        att_info = ev._tp_sched_attachments_map(include_rows=True).get(ev.id)
        return ev._tp_sched_item(self._tp_sched_context(), people, full=True, att_info=att_info)

    @api.model
    def tp_schedule_form_defaults(self):
        """What the booking form starts from: my profile as host, categories, reminders, today."""
        self.env["res.users"]._tp_require_internal_caller()
        now = datetime.now(_user_tz(self.env))
        me = self._tp_sched_my_employee()
        half_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(minutes=30 * (now.minute // 30 + 1))
        alarms = self.env["calendar.alarm"].search([("alarm_type", "=", "notification")], order="duration_minutes asc, id asc")
        return {
            "today": now.date().isoformat(),
            "now_ts": int(now.timestamp()),
            "tz": _user_tz(self.env).key,
            "next_start": f"{half_hour:%H:%M}" if half_hour.date() == now.date() else "23:30",
            "my_employee": self._tp_serialize_participant_employee(me) if me else None,
            "can_configure": self.env["tp.meeting.room"]._tp_can_configure_rooms(),
            "default_category": DEFAULT_CATEGORY,
            "categories": [{"key": k, "scope": scope, "label": label} for k, (scope, label) in CATEGORIES.items()],
            "alarms": [{"id": a.id, "name": a.name or ""} for a in alarms],
        }

    @api.model
    def tp_schedule_form_data(self, event_id):
        """Values to edit one schedule of either scope (only for people allowed to edit it)."""
        data = self.env["tp.meeting.room"].tp_room_booking_form_data(event_id)
        ev = self.browse(data["id"]).sudo()
        if data["is_private"] or not data["can_edit"]:
            return data
        tz = _user_tz(self.env)
        st, en = _to_local(ev.tp_booking_start, tz), _to_local(ev.tp_booking_stop, tz)
        if ev.allday:
            st, en = st.replace(hour=8), (en - timedelta(days=1)).replace(hour=17, minute=30)
        host = ev.tp_host_employee_id
        can_manage_atts = bool(ev.with_env(self.env)._tp_can_manage_schedule_attachments())
        att_info = ev._tp_sched_attachments_map(include_rows=True).get(ev.id) or {"pre": [], "post": []}
        data.update(
            date=st.date().isoformat(),
            start_time=f"{st:%H:%M}",
            stop_date=en.date().isoformat(),
            stop_time=f"{en:%H:%M}",
            duration_minutes=int((en - st).total_seconds() // 60),
            status=ev._tp_sched_status(),
            can_manage_attachments=can_manage_atts,
            pre_attachments=[dict(r, can_delete=can_manage_atts) for r in att_info["pre"]],
            post_attachments=[dict(r, can_delete=can_manage_atts) for r in att_info["post"]],
            schedule={
                "scope": ev.tp_schedule_scope or ("internal" if ev.tp_room_id else "external"),
                "category": ev.tp_schedule_category or "",
                "external_location": ev.tp_external_location or "",
                "partner_unit_id": ev.tp_partner_unit_id.id or 0,
                "partner_unit_name": ev.tp_partner_unit_name or "",
                "host": self._tp_serialize_participant_employee(host) if host else None,
                "preparation_note": ev.tp_preparation_note or "",
            },
        )
        return data

    @api.model
    def tp_schedule_form_check(self, vals):
        """Live hints while typing: room state for the slot and people already busy. Reserves nothing."""
        self.env["res.users"]._tp_require_internal_caller()
        vals = dict(vals or {})
        event_id = _int(vals.get("event_id"))
        start, stop = self._tp_sched_parse_external_slot(vals)
        fmt = "%Y-%m-%dT%H:%M"
        out = {"slot": None, "rooms": [], "people": []}
        if (vals.get("schedule") or {}).get("scope") == "internal":
            Room = self.env["tp.meeting.room"]
            if _int(vals.get("room_id")):
                out["slot"] = Room.tp_room_check_slot(vals)
            out["rooms"] = Room.tp_list_available_rooms(start.strftime(fmt), stop.strftime(fmt), False, event_id)
        partner_ids = []
        if isinstance(vals.get("participant_selection"), dict):
            try:
                partner_ids = list(self._tp_resolve_meeting_participants(0, vals["participant_selection"])["partner_ids"])
            except ValidationError:
                partner_ids = []  # the picker itself reports an invalid selection
        host_id = _int((vals.get("schedule") or {}).get("host_employee_id"))
        if host_id:
            host = self.env["hr.employee"].sudo().browse(host_id).exists()
            partner_ids.append(self._tp_sched_host_partner_id(host))
        out["people"] = self.tp_check_schedule_conflicts(
            start.strftime(fmt), stop.strftime(fmt), False, [p for p in partner_ids if p], event_id,
        )
        return out

    @api.model
    def tp_schedule_partner_options(self, query=""):
        """CRM organisations the caller may read, for the optional "đơn vị / đối tác" field."""
        self.env["res.users"]._tp_require_internal_caller()
        text = str(query or "").strip()[:100]
        Partner = self.env["res.partner"]
        if len(text) < 2 or not Partner.has_access("read"):
            return []
        found = Partner.search(
            [("is_company", "=", True), ("name", "ilike", text), ("id", "not in", self.env.companies.partner_id.ids)],
            limit=8, order="name asc, id asc",
        )
        return [{"id": p.id, "name": p.display_name or p.name or ""} for p in found]

    def _tp_sched_task_block(self, caller_env, att_info=None):
        """Facts of the schedule shown on the member's task (called on `_tp_sched_prefetch` records)."""
        self.ensure_one()
        scope = self.tp_schedule_scope
        now = fields.Datetime.now()
        if not scope:
            return {"event_id": 0, "status": "cancelled", "status_label": "Lịch không còn hiệu lực"}
        status = self._tp_sched_status(now)
        hidden = self.with_env(caller_env)._check_private_event_conditions()
        if hidden:
            pre_docs, post_docs, pre_cnt, post_cnt = [], [], 0, 0
        else:
            bucket = att_info or self._tp_sched_attachments_map(caller_env=caller_env, include_rows=True).get(self.id) or {}
            pre_docs = list(bucket.get("pre") or [])
            post_docs = list(bucket.get("post") or [])
            pre_cnt = int(bucket.get("pre_count", len(pre_docs)))
            post_cnt = int(bucket.get("post_count", len(post_docs)))
        return {
            "event_id": self.id,
            "scope": scope,
            "chip": TASK_PREFIX[scope].strip("[]"),
            "status": status,
            "status_label": self._tp_sched_status_label(scope, status),
            "when_label": _fmt_slot(self.tp_booking_start, self.tp_booking_stop, _user_tz(caller_env), self.allday),
            "place": "" if hidden else self._tp_sched_place(),
            "has_place": not hidden and self._tp_sched_place() != NO_PLACE_LABEL,
            "host": "" if hidden else self._tp_sched_host_name(),
            "url": f"{SCHEDULE_URL}/{self.id}",
            "pre_attachments": pre_docs,
            "post_attachments": post_docs,
            "pre_attachment_count": pre_cnt,
            "post_attachment_count": post_cnt,
            "attachment_count": pre_cnt + post_cnt,
        }
