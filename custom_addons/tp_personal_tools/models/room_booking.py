# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""OFFICE-ROOM-002 — "Đặt phòng họp" board on top of the existing calendar data.

One source of truth: rooms are `tp.meeting.room`, bookings are `calendar.event` rows with
`tp_room_id` + `tp_room_booking_state = 'confirmed'`. The board, "Lịch làm việc" and every other
write path (drag/resize, copy, recurrence, RPC) share the same records and the same backend
overlap guard (`calendar.event._tp_lock_and_check_room_conflicts`). Nothing here holds a slot:
selecting a cell in the browser reserves nothing until `tp_room_book` commits.
"""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.fields import Domain

from .personal_calendar import (
    ROOM_BUS_TYPE,
    RoomConflictError,
    _fmt_slot,
    _local_midnight_utc,
    _user_tz,
)

MAX_TITLE = 250
MAX_DURATION_MINUTES = 24 * 60
SUGGEST_STEP_MINUTES = 15
SUGGEST_DAY_START = 7 * 60
SUGGEST_DAY_END = 21 * 60
MY_SCOPES = ("upcoming", "past", "cancelled")


def _to_utc(dt_local):
    return dt_local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def _to_local(dt_utc, tz):
    return dt_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)


def _duration_label(minutes):
    h, m = divmod(int(minutes), 60)
    if h and m:
        return f"{h} giờ {m} phút"
    if h:
        return f"{h} giờ"
    return f"{m} phút"


class TpMeetingRoomBooking(models.Model):
    _inherit = "tp.meeting.room"

    def unlink(self):
        """A room with booking history is archived, never deleted (keeps every past meeting)."""
        Event = self.env["calendar.event"].sudo().with_context(active_test=False)
        if self and Event.search_count([("tp_room_id", "in", self.ids)], limit=1):
            raise ValidationError(
                self.env._(
                    "Phòng họp đã có lịch sử đặt phòng nên không thể xóa. "
                    "Hãy chuyển sang “Ngưng sử dụng” để giữ lịch sử các cuộc họp.",
                ),
            )
        return super().unlink()

    # ------------------------------------------------------------------
    # Parsing (the server recomputes everything; browser values are hints)
    # ------------------------------------------------------------------
    @api.model
    def _tp_parse_slot(self, vals):
        """Return (room, start_local, stop_local, duration_min) or raise a business error."""
        tz = _user_tz(self.env)
        room_id = int((vals or {}).get("room_id") or 0)
        if not room_id:
            raise ValidationError(self.env._("Vui lòng chọn phòng họp."))
        room = self.browse(room_id).exists()
        if not room:
            raise ValidationError(self.env._("Phòng họp đã chọn không tồn tại hoặc đã bị gỡ."))
        room.check_access("read")
        if not room.active:
            raise ValidationError(self.env._("Phòng họp '%s' đang ngưng sử dụng, vui lòng chọn phòng khác.", room.name))
        raw_date = str(vals.get("date") or "").strip()[:10]
        raw_time = str(vals.get("start_time") or "").strip()[:5]
        try:
            day = datetime.strptime(raw_date, "%Y-%m-%d").date()
        except ValueError as exc:
            raise ValidationError(self.env._("Vui lòng chọn ngày họp hợp lệ.")) from exc
        try:
            hh, mm = (int(x) for x in raw_time.split(":"))
        except ValueError as exc:
            raise ValidationError(self.env._("Vui lòng chọn giờ bắt đầu hợp lệ (định dạng 24 giờ).")) from exc
        if not (0 <= hh <= 23 and 0 <= mm <= 59):
            raise ValidationError(self.env._("Vui lòng chọn giờ bắt đầu hợp lệ (định dạng 24 giờ)."))
        try:
            duration = int(vals.get("duration_minutes") or 0)
        except (TypeError, ValueError) as exc:
            raise ValidationError(self.env._("Thời lượng họp phải là số phút.")) from exc
        if duration <= 0:
            raise ValidationError(self.env._("Thời lượng họp phải lớn hơn 0."))
        if duration > MAX_DURATION_MINUTES:
            raise ValidationError(self.env._("Thời lượng họp tối đa 24 giờ cho một lần đặt."))
        start_local = datetime(day.year, day.month, day.day, hh, mm, tzinfo=tz)
        # Wall-clock arithmetic in UTC: correct across DST changes for any configured timezone.
        stop_local = _to_local(_to_utc(start_local) + timedelta(minutes=duration), tz)
        return room, start_local, stop_local, duration

    @api.model
    def _tp_slot_summary(self, room, start_local, stop_local, duration):
        same_day = start_local.date() == stop_local.date()
        end_label = (
            f"Kết thúc lúc {stop_local.strftime('%H:%M')}"
            if same_day
            else f"Kết thúc lúc {stop_local.strftime('%H:%M')} ngày {stop_local.strftime('%d/%m/%Y')}"
        )
        return {
            "room_id": room.id,
            "room_name": room.name,
            "room_location": room.location or "",
            "room_capacity": room.capacity or 0,
            "date": start_local.date().isoformat(),
            "date_label": start_local.strftime("%d/%m/%Y"),
            "start_time": start_local.strftime("%H:%M"),
            "stop_time": stop_local.strftime("%H:%M"),
            "stop_date": stop_local.date().isoformat(),
            "crosses_midnight": not same_day,
            "duration_minutes": duration,
            "duration_label": _duration_label(duration),
            "end_label": end_label,
            "range_label": _fmt_slot(_to_utc(start_local), _to_utc(stop_local), start_local.tzinfo),
        }

    # ------------------------------------------------------------------
    # Busy intervals & suggestions (read the freshest committed rows)
    # ------------------------------------------------------------------
    @api.model
    def _tp_busy_by_room(self, env, room_ids, start_utc, stop_utc, exclude_ids=()):
        dom = (
            Domain("active", "=", True)
            & Domain("tp_room_id", "in", list(room_ids))
            & Domain("tp_room_booking_state", "=", "confirmed")
            & Domain("tp_booking_start", "<", stop_utc)
            & Domain("tp_booking_stop", ">", start_utc)
        )
        ids = [int(i) for i in exclude_ids if i]
        if ids:
            dom &= Domain("id", "not in", ids)
        out = {}
        for row in env["calendar.event"].sudo().search_read(
            dom, ["tp_room_id", "tp_booking_start", "tp_booking_stop"], order="tp_booking_start asc",
        ):
            out.setdefault(row["tp_room_id"][0], []).append((row["tp_booking_start"], row["tp_booking_stop"]))
        return out

    @api.model
    def _tp_suggestions(self, room, start_local, duration, exclude_ids=()):
        tz = start_local.tzinfo
        day = start_local.date()
        day_start = datetime(day.year, day.month, day.day, tzinfo=tz)
        lo = min(SUGGEST_DAY_START, start_local.hour * 60 + start_local.minute)
        hi = max(SUGGEST_DAY_END, start_local.hour * 60 + start_local.minute + duration)
        win_start = _to_utc(day_start + timedelta(minutes=lo))
        win_stop = _to_utc(day_start + timedelta(minutes=hi))
        start_utc = _to_utc(start_local)
        stop_utc = start_utc + timedelta(minutes=duration)
        now_utc = fields.Datetime.now()

        rooms = self.search(
            [("active", "=", True), ("company_id", "in", self.env.companies.ids)],
            order="sequence asc, name asc, id asc",
        )
        busy = self._tp_busy_by_room(self.env, rooms.ids, win_start, win_stop, exclude_ids)

        def free(rid, s, e):
            return all(not (bs < e and be > s) for bs, be in busy.get(rid, []))

        slots = []
        step = timedelta(minutes=SUGGEST_STEP_MINUTES)
        dur = timedelta(minutes=duration)
        aligned = start_utc - timedelta(minutes=(start_local.minute % SUGGEST_STEP_MINUTES))
        after = aligned + step
        while after + dur <= win_stop:
            if free(room.id, after, after + dur):
                slots.append(after)
                break
            after += step
        before = aligned if aligned < start_utc else aligned - step
        while before >= win_start:
            if before >= now_utc and free(room.id, before, before + dur):
                slots.insert(0, before)
                break
            before -= step

        same_room = []
        for s in slots:
            s_loc, e_loc = _to_local(s, tz), _to_local(s + dur, tz)
            same_room.append(
                {
                    "room_id": room.id,
                    "date": s_loc.date().isoformat(),
                    "start_time": s_loc.strftime("%H:%M"),
                    "label": f"{s_loc.strftime('%H:%M')} – {e_loc.strftime('%H:%M')}",
                },
            )
        other_rooms = [
            {
                "room_id": r.id,
                "name": r.name,
                "location": r.location or "",
                "capacity": r.capacity or 0,
                "date": start_local.date().isoformat(),
                "start_time": start_local.strftime("%H:%M"),
            }
            for r in rooms
            if r.id != room.id and free(r.id, start_utc, stop_utc)
        ][:4]
        return {"same_room": same_room, "other_rooms": other_rooms}

    @api.model
    def _tp_conflict_response(self, err, room, start_local, duration, exclude_ids):
        return {
            "ok": False,
            "available": False,
            "conflict": {
                "room_id": err.room_id,
                "room_name": err.room_name,
                "slot_label": err.slot_label,
                "title": err.conflict.get("title") or "",
                "message": str(err.args[0]) if err.args else "",
            },
            "summary": self._tp_slot_summary(
                room, start_local, _to_local(_to_utc(start_local) + timedelta(minutes=duration), start_local.tzinfo), duration,
            ),
            "suggestions": self._tp_suggestions(room, start_local, duration, exclude_ids),
        }

    # ------------------------------------------------------------------
    # Public RPCs
    # ------------------------------------------------------------------
    @api.model
    def tp_room_check_slot(self, vals):
        """Availability preview for the booking form (never reserves anything)."""
        self.env["res.users"]._tp_require_internal_caller()
        vals = dict(vals or {})
        room, start_local, stop_local, duration = self._tp_parse_slot(vals)
        exclude = [int(vals.get("event_id") or 0)]
        Event = self.env["calendar.event"]
        conflict = Event._tp_find_room_conflict(room.id, _to_utc(start_local), _to_utc(stop_local), exclude)
        summary = self._tp_slot_summary(room, start_local, stop_local, duration)
        if conflict:
            tz = start_local.tzinfo
            return {
                "ok": True,
                "available": False,
                "summary": summary,
                "conflict": {
                    "room_id": room.id,
                    "room_name": room.name,
                    "slot_label": _fmt_slot(conflict["start"], conflict["stop"], tz, conflict.get("allday")),
                    "title": conflict["title"],
                },
                "suggestions": self._tp_suggestions(room, start_local, duration, exclude),
            }
        return {"ok": True, "available": True, "summary": summary, "conflict": None, "suggestions": None}

    @api.model
    def tp_room_book(self, vals, operation_token=""):
        """Create or update a room booking (a `calendar.event`) after a final in-transaction check.

        Returns ``{"ok": True, "event": card, "summary": ...}`` only once the row is written and
        checked under the room lock; a slot taken meanwhile returns ``{"ok": False, "conflict": ...,
        "suggestions": ...}`` and writes nothing (savepoint rolled back, room lock released).
        """
        self.env["res.users"]._tp_require_internal_caller()
        vals = dict(vals or {})
        room, start_local, stop_local, duration = self._tp_parse_slot(vals)
        title = str(vals.get("title") or "").strip()
        if not title:
            raise ValidationError(self.env._("Vui lòng nhập tiêu đề cuộc họp."))
        if len(title) > MAX_TITLE:
            raise ValidationError(self.env._("Tiêu đề cuộc họp tối đa %s ký tự.", MAX_TITLE))
        event_id = int(vals.get("event_id") or 0)
        Event = self.env["calendar.event"]
        existing = Event.browse(event_id).exists() if event_id else Event
        if event_id and not existing:
            raise MissingError(self.env._("Lịch họp không còn tồn tại, có thể đã bị hủy."))
        if existing and not existing._tp_can_modify_event():
            raise AccessError(self.env._("Bạn không có quyền sửa lịch họp của người chủ trì."))
        if existing and existing.allday:
            raise ValidationError(
                self.env._("Lịch cả ngày được chỉnh trong Lịch làm việc. Hãy mở lịch này từ Lịch làm việc để sửa."),
            )
        fmt = "%Y-%m-%dT%H:%M"
        privacy = str(vals.get("privacy") or (existing.privacy if existing else "") or "public")
        payload = {
            "name": title,
            "allday": False,
            "start_iso": start_local.strftime(fmt),
            "stop_iso": stop_local.strftime(fmt),
            "partner_ids": [int(p) for p in (vals.get("partner_ids") or []) if str(p).isdigit()],
            "notes": str(vals.get("notes") or ""),
            "privacy": privacy,
            "show_as": "busy",
            "alarm_ids": [int(a) for a in (vals.get("alarm_ids") or []) if str(a).isdigit()],
            "event_kind": (existing.tp_event_kind if existing else "") or "meeting",
            "location": (existing.location or "") if existing and existing.tp_room_id == room else "",
            "room_id": room.id,
            "room_booking_state": "confirmed",
            "in_app_meeting": True,
        }
        if isinstance(vals.get("participant_selection"), dict):
            payload["participant_selection"] = vals.get("participant_selection")
            payload["participant_digest"] = str(vals.get("participant_digest") or "")
        if isinstance(vals.get("schedule"), dict):
            payload["schedule"] = dict(vals["schedule"], scope="internal")
        if existing:
            payload["expected_write_date"] = str(vals.get("expected_write_date") or "")
            payload["recurrence_update"] = "self_only"
        exclude = [existing.id] if existing else []
        try:
            with self.env.cr.savepoint():
                card = Event.tp_save_calendar_event(existing.id if existing else 0, payload, operation_token)
        except RoomConflictError as err:
            return self._tp_conflict_response(err, room, start_local, duration, exclude)
        booked = Event.browse(card["id"])
        if not booked.active:
            raise ValidationError(self.env._("Lần đặt trước đã bị hủy. Vui lòng tải lại lịch trước khi đặt mới."))
        if not booked.tp_room_id or booked.tp_room_booking_state != "confirmed":
            raise ValidationError(self.env._("Lịch của lần đặt trước đã thay đổi phòng. Vui lòng tải lại và kiểm tra dữ liệu hiện tại."))
        tz = _user_tz(self.env)
        saved_start = _to_local(booked.tp_booking_start, tz)
        saved_stop = _to_local(booked.tp_booking_stop, tz)
        return {
            "ok": True,
            "event": card,
            "summary": self._tp_slot_summary(booked.tp_room_id, saved_start, saved_stop, int((saved_stop - saved_start).total_seconds() // 60)),
        }

    @api.model
    def tp_room_cancel_booking(self, event_id, expected_write_date=""):
        """Cancel a meeting from the board: archive it (history kept), release the slot, notify."""
        return self.env["calendar.event"].tp_schedule_cancel(event_id, expected_write_date)

    @api.model
    def _tp_stop_label(self, en, board_day):
        if en.date() == board_day:
            return en.strftime("%H:%M")
        if (en.date() - board_day).days == 1 and en.hour == 0 and en.minute == 0:
            return "24:00"
        return en.strftime("%d/%m %H:%M")

    @api.model
    def _tp_my_scope_domain(self, scope, uid, now):
        dom = Domain("tp_room_id", "!=", False) & (
            Domain("user_id", "=", uid) | (Domain("user_id", "=", False) & Domain("create_uid", "=", uid))
        )
        if scope == "cancelled":
            return dom & Domain("tp_room_booking_state", "=", "cancelled"), "tp_booking_start desc, id desc"
        dom &= Domain("active", "=", True) & Domain("tp_room_booking_state", "=", "confirmed")
        if scope == "upcoming":
            return dom & Domain("tp_booking_stop", ">", now), "tp_booking_start asc, id asc"
        return dom & Domain("tp_booking_stop", "<=", now), "tp_booking_start desc, id desc"

    @api.model
    def _tp_board_item(self, ev, tz, board_day):
        """One booking block, privacy-safe for the caller (busy + time only when not visible)."""
        caller_ev = ev.with_env(self.env)
        hidden = caller_ev._check_private_event_conditions()
        st = _to_local(ev.tp_booking_start, tz)
        en = _to_local(ev.tp_booking_stop, tz)
        uid = self.env.uid
        organizer = ev.user_id or ev.create_uid
        is_mine = bool(organizer and organizer.id == uid)
        can_edit = bool(caller_ev._tp_can_modify_event()) and not hidden
        return {
            "id": ev.id,
            "room_id": ev.tp_room_id.id,
            "allday": bool(ev.allday),
            "start": st.strftime("%Y-%m-%dT%H:%M"),
            "stop": en.strftime("%Y-%m-%dT%H:%M"),
            "start_label": st.strftime("%H:%M") if st.date() == board_day else st.strftime("%d/%m %H:%M"),
            "stop_label": self._tp_stop_label(en, board_day),
            "range_label": _fmt_slot(ev.tp_booking_start, ev.tp_booking_stop, tz, ev.allday),
            "duration_minutes": int((ev.tp_booking_stop - ev.tp_booking_start).total_seconds() // 60),
            "is_private": bool(hidden),
            "title": "Khung giờ bận" if hidden else (ev.name or "Cuộc họp"),
            "organizer": "" if hidden else (organizer.name or ""),
            "attendee_count": None if hidden else len(ev.partner_ids),
            "is_mine": is_mine and not hidden,
            "is_invited": (not hidden) and self.env.user.partner_id in ev.partner_ids and not is_mine,
            "can_edit": can_edit,
            "recurrency": bool(ev.recurrency) and not hidden,
            "write_date": ev._tp_write_date_token() if can_edit else "",
        }

    @api.model
    def tp_room_board(self, params=None):
        """Day board: rooms as rows, confirmed bookings of that local day (one query for all rooms)."""
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        tz = _user_tz(self.env)
        now_local = datetime.now(tz)
        raw = str(params.get("date") or "").strip()[:10]
        try:
            day = datetime.strptime(raw, "%Y-%m-%d").date() if raw else now_local.date()
        except ValueError:
            day = now_local.date()
        base_dom = [("active", "=", True), ("company_id", "in", self.env.companies.ids)]
        all_rooms = self.search(base_dom, order="sequence asc, name asc, id asc")
        rooms = all_rooms
        location = str(params.get("location") or "").strip()
        if location:
            rooms = rooms.filtered(lambda r: (r.location or "") == location)
        try:
            min_cap = int(params.get("min_capacity") or 0)
        except (TypeError, ValueError):
            min_cap = 0
        if min_cap > 0:
            rooms = rooms.filtered(lambda r: (r.capacity or 0) >= min_cap)
        room_filter = int(params.get("room_id") or 0)
        if room_filter:
            rooms = rooms.filtered(lambda r: r.id == room_filter)

        day_start = _local_midnight_utc(day, tz)
        day_stop = _local_midnight_utc(day + timedelta(days=1), tz)
        bookings = []
        if rooms:
            events = self.env["calendar.event"].sudo().search(
                [
                    ("active", "=", True),
                    ("tp_room_id", "in", rooms.ids),
                    ("tp_room_booking_state", "=", "confirmed"),
                    ("tp_booking_start", "<", day_stop),
                    ("tp_booking_stop", ">", day_start),
                ],
                order="tp_booking_start asc, id asc",
            )._tp_sudo_prefetch()
            bookings = [self._tp_board_item(ev, tz, day) for ev in events]
        locations = sorted({r.location for r in all_rooms if r.location})
        return {
            "date": day.isoformat(),
            "date_label": day.strftime("%d/%m/%Y"),
            "weekday": day.weekday(),
            "today": now_local.date().isoformat(),
            "now": now_local.strftime("%Y-%m-%dT%H:%M"),
            "tz": str(tz.key if hasattr(tz, "key") else tz),
            "server_time": fields.Datetime.now().isoformat(),
            "rooms": [r._tp_serialize_room() for r in rooms],
            "room_total": len(all_rooms),
            "bookings": bookings,
            "locations": locations,
            "room_options": [{"id": r.id, "name": r.name} for r in all_rooms],
            "capacities": sorted({r.capacity for r in all_rooms if r.capacity}),
            "can_manage_rooms": self._tp_can_manage_rooms(),
            "bus_type": ROOM_BUS_TYPE,
            "my_partner_id": self.env.user.partner_id.id,
        }

    @api.model
    def tp_room_my_bookings(self, params=None):
        """Bookings I organize: upcoming / past / cancelled (archived history kept)."""
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        scope = str(params.get("scope") or "upcoming")
        if scope not in MY_SCOPES:
            scope = "upcoming"
        page = max(1, int(params.get("page") or 1))
        size = int(params.get("page_size") or 10)
        size = size if size in (10, 20, 50) else 10
        tz = _user_tz(self.env)
        now = fields.Datetime.now()
        uid = self.env.uid
        dom, order = self._tp_my_scope_domain(scope, uid, now)
        Event = self.env["calendar.event"].with_context(active_test=False)
        total = Event.search_count(dom)
        events = Event.search(dom, order=order, offset=(page - 1) * size, limit=size)
        counts = {scope: total}
        for key in MY_SCOPES:
            if key != scope:
                counts[key] = Event.search_count(self._tp_my_scope_domain(key, uid, now)[0])
        items = []
        for ev in events:
            room = ev.tp_room_id.sudo()
            st = _to_local(ev.tp_booking_start, tz) if ev.tp_booking_start else None
            items.append(
                {
                    "id": ev.id,
                    "title": ev.name or "Cuộc họp",
                    "room_id": room.id,
                    "room_name": room.name or "",
                    "room_location": room.location or "",
                    "room_active": bool(room.active),
                    "date": st.date().isoformat() if st else "",
                    "range_label": _fmt_slot(ev.tp_booking_start, ev.tp_booking_stop, tz, ev.allday) if st else "",
                    "start_time": st.strftime("%H:%M") if st else "",
                    "duration_minutes": int((ev.tp_booking_stop - ev.tp_booking_start).total_seconds() // 60) if st else 0,
                    "attendee_count": len(ev.partner_ids),
                    "allday": bool(ev.allday),
                    "recurrency": bool(ev.recurrency),
                    "state": ev.tp_room_booking_state if ev.active else "cancelled",
                    "can_edit": scope == "upcoming" and ev._tp_can_modify_event() and not ev.allday,
                    "write_date": ev._tp_write_date_token(),
                },
            )
        return {"scope": scope, "items": items, "total": total, "page": page, "page_size": size, "counts": counts}

    @api.model
    def tp_room_booking_form_data(self, event_id):
        """Values to prefill the board form when editing (only for people allowed to edit)."""
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.env["calendar.event"].browse(int(event_id or 0)).exists()
        if not ev:
            raise MissingError(self.env._("Lịch họp không còn tồn tại, có thể đã bị hủy."))
        hidden = ev._check_private_event_conditions()
        can_edit = ev._tp_can_modify_event() and not hidden
        tz = _user_tz(self.env)
        card = ev._tp_serialize_event_card() if not hidden else None
        st = _to_local(ev.tp_booking_start, tz) if ev.tp_booking_start else None
        data = {
            "id": ev.id,
            "can_edit": bool(can_edit),
            "is_private": bool(hidden),
            "room_id": ev.tp_room_id.id,
            "room_name": ev.tp_room_id.sudo().name or "",
            "date": st.date().isoformat() if st else "",
            "start_time": st.strftime("%H:%M") if st else "",
            "duration_minutes": int((ev.tp_booking_stop - ev.tp_booking_start).total_seconds() // 60) if st else 0,
            "range_label": _fmt_slot(ev.tp_booking_start, ev.tp_booking_stop, tz, ev.allday) if st else "",
            "allday": bool(ev.allday),
            "recurrency": bool(ev.recurrency),
            "title": "Khung giờ bận" if hidden else (ev.name or ""),
        }
        if card:
            data.update(
                {
                    "notes": card.get("notes_text") or "",
                    "privacy": card.get("privacy") or "public",
                    "privacy_label": card.get("privacy_label") or "",
                    "alarm_ids": card.get("alarm_ids") or [],
                    "attendees": card.get("attendees") or [],
                    "participant_selection": card.get("participant_selection"),
                    "participant_summary": card.get("participant_summary"),
                    "in_app_meeting": bool(card.get("in_app_meeting", True)),
                    "organizer": card.get("organizer") or {},
                    "location": card.get("location") or "",
                    "write_date": card.get("write_date") or "",
                    "my_status_label": card.get("my_status_label") or "",
                },
            )
        return data
