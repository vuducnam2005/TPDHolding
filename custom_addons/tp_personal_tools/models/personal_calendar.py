# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Backend for Lịch làm việc (Work Calendar) in TANPHAT ONE.

Reuses native `calendar.event`, `calendar.attendee`, `calendar.recurrence`,
`calendar.calendar`, `calendar.user`, and `calendar.alarm`.

Key guarantees enforced at ORM/backend level:
1. View-only / invited attendees do NOT automatically gain permission to edit,
   drag/resize, or delete the organizer's event (`_tp_can_modify_event`, `write`, `unlink`).
2. Invited attendees retain full permission to respond (`accepted`/`declined`/`tentative`)
   for their own invitation only.
3. Private events of other users never leak title, description, notes, location,
   videocall link, or participant list through `_fetch_query`, `_search` side-channels,
   conflict checks, or Agenda/Popover RPCs — showing strictly `'Bận'` for busy slots.
"""

import base64
import html
import json
import logging
from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

from markupsafe import Markup

from odoo import SUPERUSER_ID, Command, api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.fields import Domain
from odoo.tools import SQL, html2plaintext, html_sanitize

from odoo.addons.tp_branding.release_registry import is_feature_released

_logger = logging.getLogger(__name__)

MAX_EVENT_ATTACHMENT_BYTES = 25 * 1024 * 1024  # 25 MB
ROOM_BUS_TYPE = "tp_personal_tools/room_booking_updated"
ROOM_TOUCH_FIELDS = frozenset(
    {"tp_room_id", "tp_room_booking_state", "start", "stop", "start_date", "stop_date", "allday", "active"},
)

PRIVATE_SEARCH_SENSITIVE_ROOTS = frozenset(
    {
        "name",
        "description",
        "notes",
        "location",
        "videocall_location",
        "categ_ids",
        "res_model",
        "res_id",
        "tp_project_id",
        "tp_schedule_category",
        "tp_external_location",
        "tp_partner_unit_id",
        "tp_partner_unit_name",
        "tp_host_employee_id",
        "tp_preparation_note",
        "tp_invited_employee_ids",
        "tp_invite_selection_json",
    }
)

EVENT_KIND_LABELS = {
    "personal": "Cá nhân",
    "meeting": "Họp",
    "field_trip": "Công tác / Hiện trường",
    "department": "Lịch phòng / Công ty",
    "task_block": "Khối thời gian công việc",
}

ROOM_BOOKING_LABELS = {
    "none": "Không đặt phòng",
    "confirmed": "Đã xác nhận phòng",
    "cancelled": "Đã hủy đặt phòng",
}

ATTENDEE_STATE_LABELS = {
    "accepted": "Đã chấp nhận",
    "declined": "Đã từ chối",
    "tentative": "Chưa chắc chắn",
    "needsAction": "Chờ phản hồi",
}

PRIVACY_LABELS = {
    "public": "Công khai nội bộ",
    "confidential": "Chỉ nội bộ công ty",
    "members_only": "Chỉ thành viên lịch",
    "private": "Riêng tư (chỉ hiện Bận)",
}


def _user_tz(env):
    tz_name = env.user.tz or env.company.partner_id.tz or "Asia/Ho_Chi_Minh"
    try:
        return ZoneInfo(tz_name)
    except Exception:
        return ZoneInfo("Asia/Ho_Chi_Minh")


def _parse_local_iso_to_utc(env, iso_str):
    raw = str(iso_str or "").strip()
    if not raw:
        return False
    tz = _user_tz(env)
    try:
        if "T" in raw:
            dt_local = datetime.strptime(raw[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=tz)
        else:
            dt_local = datetime.strptime(raw[:16], "%Y-%m-%d %H:%M").replace(tzinfo=tz)
    except ValueError as exc:
        raise ValidationError(env._("Định dạng ngày giờ sự kiện chưa hợp lệ.")) from exc
    return dt_local.astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def _booking_tz(env):
    """Business timezone used to turn all-day room bookings into real UTC intervals."""
    tz_name = env.company.partner_id.tz or env.user.tz or "Asia/Ho_Chi_Minh"
    try:
        return ZoneInfo(tz_name)
    except (ValueError, KeyError, OSError):  # unknown / malformed tz name
        return ZoneInfo("Asia/Ho_Chi_Minh")


def _local_midnight_utc(day, tz):
    return datetime.combine(day, time.min, tzinfo=tz).astimezone(ZoneInfo("UTC")).replace(tzinfo=None)


def _local_dates_between(start_utc, stop_utc, tz, limit=62):
    """Local calendar dates touched by [start_utc, stop_utc) (bounded for long/odd events)."""
    if not start_utc or not stop_utc:
        return []
    first = start_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz).date()
    last_moment = (stop_utc - timedelta(seconds=1)) if stop_utc > start_utc else stop_utc
    last = last_moment.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz).date()
    out = []
    day = first
    while day <= last and len(out) < limit:
        out.append(day.isoformat())
        day += timedelta(days=1)
    return out


def _fmt_slot(start_utc, stop_utc, tz, allday=False):
    """'09/12/2026 09:00 - 10:30' label (end date shown when the slot crosses midnight)."""
    st = start_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    en = stop_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
    if allday:
        last = (en - timedelta(seconds=1)).date()
        if last == st.date():
            return f"{st.strftime('%d/%m/%Y')} (cả ngày)"
        return f"{st.strftime('%d/%m/%Y')} – {last.strftime('%d/%m/%Y')} (cả ngày)"
    if en.date() == st.date():
        return f"{st.strftime('%d/%m/%Y %H:%M')} – {en.strftime('%H:%M')}"
    return f"{st.strftime('%d/%m/%Y %H:%M')} – {en.strftime('%d/%m/%Y %H:%M')}"


class RoomConflictError(ValidationError):
    """Business error raised when a room slot is already taken (message safe for any viewer)."""

    def __init__(self, env, room, conflict, tz):
        self.room_id = room.id
        self.room_name = room.name or ""
        self.conflict = conflict
        self.slot_label = _fmt_slot(conflict["start"], conflict["stop"], tz, conflict.get("allday"))
        super().__init__(
            env._(
                "Phòng họp '%(room)s' đã có lịch xác nhận trùng giờ (%(slot)s — %(title)s). "
                "Vui lòng chọn phòng khác hoặc đổi khung giờ.",
                room=self.room_name,
                slot=self.slot_label,
                title=conflict["title"],
            ),
        )


class PersonalCalendarAttendee(models.Model):
    _inherit = "calendar.attendee"

    def _tp_assert_attendee_mutation(self):
        if self.env.su:
            return
        my_partner = self.env.user.partner_id
        for att in self:
            if att.partner_id == my_partner:
                continue
            if att.event_id and att.event_id._tp_can_modify_event():
                continue
            raise AccessError(
                self.env._(
                    "Bạn chỉ được phản hồi trạng thái tham gia của chính mình hoặc khi là người chủ trì cuộc họp."
                )
            )

    def write(self, vals):
        self._tp_assert_attendee_mutation()
        return super().write(vals)

    def unlink(self):
        self._tp_assert_attendee_mutation()
        return super().unlink()


class PersonalCalendarEvent(models.Model):
    _inherit = "calendar.event"

    tp_event_kind = fields.Selection(
        [
            ("personal", "Cá nhân"),
            ("meeting", "Họp"),
            ("field_trip", "Công tác / Hiện trường"),
            ("department", "Lịch phòng / Công ty"),
            ("task_block", "Khối thời gian công việc"),
        ],
        string="Loại lịch",
        default="personal",
        required=True,
        index=True,
        export_string_translation=False,
    )
    tp_project_id = fields.Many2one(
        "project.project",
        string="Dự án liên quan",
        ondelete="set null",
        index=True,
        export_string_translation=False,
    )
    tp_room_id = fields.Many2one(
        "tp.meeting.room",
        string="Phòng họp nội bộ",
        ondelete="restrict",
        index=True,
        export_string_translation=False,
    )
    tp_room_booking_state = fields.Selection(
        [
            ("none", "Không đặt phòng"),
            ("confirmed", "Đã xác nhận phòng"),
            ("cancelled", "Đã hủy đặt phòng"),
        ],
        string="Trạng thái đặt phòng",
        default="none",
        index=True,
        export_string_translation=False,
    )

    tp_booking_start = fields.Datetime(
        string="Bắt đầu chiếm phòng",
        compute="_compute_tp_booking_interval",
        store=True,
        export_string_translation=False,
        help="Mốc UTC thực tế phòng bị chiếm. Lịch cả ngày được quy đổi từ 00:00 theo múi giờ công ty.",
    )
    tp_booking_stop = fields.Datetime(
        string="Kết thúc chiếm phòng",
        compute="_compute_tp_booking_interval",
        store=True,
        export_string_translation=False,
    )

    # OFFICE-ROOM-002: the overlap query (room + interval, confirmed & active only) is the hot path of
    # every booking write and of the day board; one partial composite index serves both.
    _tp_room_slot_idx = models.Index(
        "(tp_room_id, tp_booking_start, tp_booking_stop) "
        "WHERE tp_room_booking_state = 'confirmed' AND active IS TRUE",
    )

    @api.model
    def _get_public_fields(self):
        """The occupied room interval is busy/free information, like start/stop.

        Native calendar masks every non-public field of someone else's private event by writing
        False into the shared record cache; the overlap guard and the board read these fields
        (also with sudo) right after such a read, so they must stay readable. Title, notes and
        attendees stay private.
        """
        return super()._get_public_fields() | {
            "tp_booking_start",
            "tp_booking_stop",
            "tp_room_id",
            "tp_room_booking_state",
        }

    @api.depends("allday", "start", "stop", "start_date", "stop_date")
    def _compute_tp_booking_interval(self):
        """Real occupied interval in UTC.

        Native all-day events store ``start``/``stop`` as 08:00/18:00 of the *date* (not UTC), so
        comparing them with timed bookings is wrong. All-day bookings occupy the whole local days
        in the company timezone; timed bookings use ``start``/``stop`` unchanged.
        """
        tz = _booking_tz(self.env)
        for ev in self:
            if ev.allday:
                d_start = ev.start_date or (ev.start and ev.start.date())
                d_stop = ev.stop_date or (ev.stop and ev.stop.date()) or d_start
                if not d_start:
                    ev.tp_booking_start = ev.tp_booking_stop = False
                    continue
                d_stop = max(d_stop, d_start)
                ev.tp_booking_start = _local_midnight_utc(d_start, tz)
                ev.tp_booking_stop = _local_midnight_utc(d_stop + timedelta(days=1), tz)
            else:
                ev.tp_booking_start = ev.start or False
                ev.tp_booking_stop = ev.stop or False

    @api.model
    def _tp_acquire_room_locks(self, room_ids):
        """Lock the rooms (`FOR UPDATE`, ascending id) and bump their row version.

        Must be called BEFORE inserting/updating `calendar_event` rows so PostgreSQL never
        takes a foreign-key `FOR KEY SHARE` lock on `tp_phong_hop` first and deadlocks
        when two transactions simultaneously upgrade `FOR KEY SHARE` -> `FOR UPDATE`.

        Fresh data after the lock (OFFICE-ROOM-002): Odoo runs every request in REPEATABLE READ,
        so a booking committed by the transaction we waited for is invisible to our snapshot.
        The no-op ``UPDATE`` gives the room row a new version inside the lock; a transaction that
        queued on the same room then fails `FOR UPDATE` with a serialization error once we
        commit, and Odoo retries its whole request on a new snapshot that sees our booking (the
        overlap check then reports a normal business conflict). Same room → strictly serialized;
        different rooms never wait for each other. Taking the same lock twice is a no-op.
        """
        clean_ids = sorted({int(r) for r in (room_ids or []) if r})
        for rid in clean_ids:
            self.env.cr.execute(
                SQL("SELECT id FROM tp_phong_hop WHERE id = %s FOR UPDATE", rid)
            )
            self.env.cr.execute(
                SQL("UPDATE tp_phong_hop SET write_date = write_date WHERE id = %s", rid),
            )

    @api.model
    def _tp_room_overlap_domain(self, room_id, start_utc, stop_utc, exclude_ids=()):
        """existing.start < proposed.stop AND existing.stop > proposed.start (touching slots allowed)."""
        dom = [
            ("active", "=", True),
            ("tp_room_id", "=", int(room_id)),
            ("tp_room_booking_state", "=", "confirmed"),
            ("tp_booking_start", "<", stop_utc),
            ("tp_booking_stop", ">", start_utc),
        ]
        ids = [int(i) for i in (exclude_ids or ()) if i]
        if ids:
            dom.append(("id", "not in", ids))
        return dom

    _TP_BOOKING_READ_FIELDS = (
        "name", "privacy", "user_id", "create_uid", "partner_ids", "calendar_id", "allday",
        "recurrency", "write_date", "tp_room_id", "tp_booking_start", "tp_booking_stop",
    )

    def _tp_sudo_prefetch(self):
        """Load, as superuser and in one query, every field the booking payloads and the
        caller-side privacy checks read.

        Native ``_fetch_query`` writes "Bận"/False into the transaction-wide cache when the
        caller's env fetches events that are private to them, and its nested check can also
        hit public events of the same prefetch batch. With these fields already cached by the
        superuser, the caller-env checks read the cache and never fetch, so a public title is
        never replaced by "Bận" and a private one is still hidden by the explicit check.
        """
        recs = self.sudo()
        fnames = list(self._TP_BOOKING_READ_FIELDS)
        recs.flush_recordset(fnames)
        recs.invalidate_recordset(fnames)
        recs.fetch(fnames)
        return recs

    def _tp_room_conflict_payload(self, caller_env):
        """Privacy-safe description of a blocking booking (title hidden for private events)."""
        self.ensure_one()
        self._tp_sudo_prefetch()
        is_priv = self.with_env(caller_env)._check_private_event_conditions()
        return {
            "event_id": self.id,
            "start": self.tp_booking_start,
            "stop": self.tp_booking_stop,
            "allday": bool(self.allday),
            "title": "Khung giờ bận" if is_priv else (self.name or "Cuộc họp đã xác nhận"),
            "is_private": bool(is_priv),
        }

    @api.model
    def _tp_find_room_conflict(self, room_id, start_utc, stop_utc, exclude_ids=()):
        """First confirmed booking overlapping the slot, as seen by this transaction.

        Under the room lock this snapshot is current: a concurrent booking of the same room
        forces a serialization retry (see `_tp_acquire_room_locks`), so no second cursor is
        needed — and our own uncommitted moves/deletes (recurrence rewrites) are respected.
        """
        dom = self._tp_room_overlap_domain(room_id, start_utc, stop_utc, exclude_ids)
        hit = self.sudo().search(dom, order="tp_booking_start asc, id asc", limit=1)
        return hit._tp_room_conflict_payload(self.env) if hit else None

    def _tp_lock_and_check_room_conflicts(self):
        """Serialize room bookings via PostgreSQL `FOR UPDATE` on `tp_phong_hop` + fresh snapshot read.

        Guarantees:
        1. Two simultaneous transactions booking the same room for overlapping times
           cannot both commit; the second waits on `_tp_acquire_room_locks`, is retried by Odoo
           on a fresh snapshot and then sees the first booking (`_tp_find_room_conflict`).
        2. Cancelled bookings (`tp_room_booking_state != 'confirmed'`) or archived
           events (`active = False`) immediately release the slot; adjacent slots never conflict.
        3. Private event titles are masked as `'Khung giờ bận'` in conflict errors.
        """
        confirmed_events = self.filtered(
            lambda ev: ev.active
            and ev.tp_room_id
            and ev.tp_room_booking_state == "confirmed"
            and ev.start
            and ev.stop
        )
        if not confirmed_events:
            return

        self._tp_acquire_room_locks(confirmed_events.mapped("tp_room_id").ids)
        self.env.flush_all()

        tz = _user_tz(self.env)
        for ev in confirmed_events:
            room = ev.tp_room_id.sudo()
            if not room.active:
                raise ValidationError(
                    self.env._(
                        "Phòng họp '%(room)s' hiện đang ngưng sử dụng, không thể đặt mới.",
                        room=room.name,
                    )
                )
            start_utc, stop_utc = ev.tp_booking_start, ev.tp_booking_stop
            if not start_utc or not stop_utc or stop_utc <= start_utc:
                raise ValidationError(self.env._("Thời lượng họp phải lớn hơn 0."))
            conflict = self._tp_find_room_conflict(room.id, start_utc, stop_utc, exclude_ids=[ev.id])
            if conflict:
                raise RoomConflictError(self.env, room, conflict, tz)

    def _tp_room_touch_snapshot(self):
        """(room ids, local dates) currently occupied by these events — for realtime refresh."""
        rooms, dates = set(), set()
        tz = _booking_tz(self.env)
        for ev in self:
            if not ev.tp_room_id or ev.tp_room_booking_state != "confirmed":
                continue
            rooms.add(ev.tp_room_id.id)
            dates.update(_local_dates_between(ev.tp_booking_start, ev.tp_booking_stop, tz))
        return rooms, dates

    @api.model
    def _tp_room_notify_changed(self, room_ids, dates):
        """Tell open booking boards to refresh — only after the transaction committed.

        Payload carries room ids and dates only (no title/organizer), so private bookings never leak
        through the bus. One message per transaction to every internal user (group channel).
        """
        if not room_ids:
            return
        data = self.env.cr.postcommit.data.setdefault(
            "tp_room_board_changes", {"rooms": set(), "dates": set(), "queued": False},
        )
        data["rooms"].update(int(r) for r in room_ids)
        data["dates"].update(str(d) for d in dates)
        if data["queued"]:
            return
        data["queued"] = True
        dbname = self.env.cr.dbname
        registry = self.env.registry

        def _send():
            payload = {
                "room_ids": sorted(data["rooms"]),
                "dates": sorted(data["dates"]),
                "at": fields.Datetime.now().isoformat(),
            }
            try:
                with registry.cursor() as cr:
                    benv = api.Environment(cr, SUPERUSER_ID, {})
                    group = benv.ref("base.group_user", raise_if_not_found=False)
                    if group:
                        benv["bus.bus"]._sendone(group, ROOM_BUS_TYPE, payload)
            except Exception:
                _logger.warning("Room board refresh not sent for %s", dbname, exc_info=True)

        self.env.cr.postcommit.add(_send)

    @api.model_create_multi
    def create(self, vals_list):
        prepared = []
        lock_rids = []
        for vals in vals_list:
            v = dict(vals)
            if v.get("tp_room_id") and not v.get("tp_room_booking_state"):
                v["tp_room_booking_state"] = "confirmed"
            elif not v.get("tp_room_id"):
                v.setdefault("tp_room_booking_state", "none")
            if v.get("tp_room_id") and v.get("tp_room_booking_state") == "confirmed":
                lock_rids.append(int(v["tp_room_id"]))
            prepared.append(v)
        if lock_rids:
            self._tp_acquire_room_locks(lock_rids)
        events = super().create(prepared)
        events._tp_lock_and_check_room_conflicts()
        rooms, dates = events._tp_room_touch_snapshot()
        self._tp_room_notify_changed(rooms, dates)
        return events

    def _tp_is_admin_actor(self):
        return bool(
            self.env.user.has_group("base.group_system")
            or self.env.user.has_group("tp_admin_delegation.group_full_admin")
        )

    def _tp_write_date_token(self):
        """Preserve subsecond transaction timestamps for optimistic form concurrency."""
        self.ensure_one()
        return self.write_date.isoformat(sep=" ", timespec="microseconds") if self.write_date else ""

    def _tp_can_modify_event(self):
        """Return True ONLY for organizer, creator (without organizer), calendar owner/writer, or admin on non-private events.

        Being an invited attendee (`partner_ids`) does NOT grant event edit/drag/delete rights.
        """
        self.ensure_one()
        if self.env.su:
            return True
        user = self.env.user
        if not user.active or not user._is_internal():
            return False
        if self.user_id and self.user_id == user:
            return True
        if not self.user_id and self.create_uid == user:
            return True
        if self.calendar_id:
            if self.calendar_id.owner_id == user:
                return True
            if (
                self.calendar_id.id in user.writable_calendar_ids.ids
                and self.effective_privacy != "private"
            ):
                return True
        if self._tp_is_admin_actor() and self.effective_privacy != "private":
            return True
        return False

    @api.depends("partner_ids", "calendar_id", "user_id", "privacy")
    @api.depends_context("uid")
    def _compute_user_can_edit(self):
        for event in self:
            if not event.id:
                event.user_can_edit = True
            else:
                event.user_can_edit = event._tp_can_modify_event()

    @api.depends("privacy", "user_id")
    @api.depends_context("uid")
    def _compute_display_name(self):
        hidden = self.filtered(lambda ev: ev._check_private_event_conditions())
        hidden.display_name = "Bận"
        super(PersonalCalendarEvent, self - hidden)._compute_display_name()

    def _fetch_query(self, query, fields):
        events = super()._fetch_query(query, fields)
        if self.env.su:
            return events
        others_private = events.filtered(lambda ev: ev._check_private_event_conditions())
        if others_private and self._fields["name"] in fields:
            replacement = self._fields["name"].convert_to_cache("Bận", others_private)
            self._fields["name"]._update_cache(others_private, replacement)
        return events

    def read(self, fields=None, load="_classic_read"):
        rows = super().read(fields=fields, load=load)
        if self.env.su or not rows:
            return rows
        public_fnames = set(self._get_public_fields()) | {"id"}
        by_id = {ev.id: ev for ev in self}
        for row in rows:
            ev = by_id.get(row.get("id"))
            if ev and ev._check_private_event_conditions():
                for fname in list(row.keys()):
                    if fname in ("name", "display_name"):
                        row[fname] = "Bận"
                    elif fname not in public_fnames:
                        fld = self._fields.get(fname)
                        row[fname] = [] if (fld and fld.type in ("many2many", "one2many")) else False
        return rows

    def _tp_private_visible_domain_for_caller(self):
        """Domain matching events whose full details (not just 'Bận') are visible to current user."""
        uid = self.env.uid
        pid = self.env.user.partner_id.id
        return (
            Domain("effective_privacy", "in", ["public", "confidential"])
            | Domain("user_id", "=", uid)
            | Domain("create_uid", "=", uid)
            | Domain("partner_ids", "in", [pid])
            | Domain(
                "calendar_id.calendar_user_ids",
                "any",
                [("user_id", "=", uid), ("access_role", "=", "owner")],
            )
            | (
                Domain("effective_privacy", "=", "members_only")
                & Domain(
                    "calendar_id.calendar_user_ids",
                    "any",
                    [("user_id", "=", uid), ("access_role", "in", ["owner", "writer"])],
                )
            )
        )

    @api.model
    def _search(self, domain, offset=0, limit=None, order=None, *, active_test=True, bypass_access=False):
        """Prevent search side-channel leaks on private events when querying text/private fields."""
        dom = Domain(domain)
        if not self.env.su and not bypass_access and not dom.is_true() and not dom.is_false():
            touches_sensitive = False
            for cond in dom.iter_conditions():
                root_field = (cond.field_expr or "").split(".", 1)[0]
                if root_field in PRIVATE_SEARCH_SENSITIVE_ROOTS:
                    touches_sensitive = True
                    break
            if touches_sensitive:
                dom = dom & self._tp_private_visible_domain_for_caller()
        return super()._search(
            dom,
            offset=offset,
            limit=limit,
            order=order,
            active_test=active_test,
            bypass_access=bypass_access,
        )

    def write(self, vals):
        if not self.env.su and vals:
            # Allow internal videocall channel attachment only if permitted; block non-editors on business fields
            for event in self:
                if not event._tp_can_modify_event():
                    raise AccessError(
                        self.env._(
                            "Bạn không có quyền sửa lịch của người chủ trì. Bạn vẫn có thể phản hồi lời mời tham gia."
                        )
                    )
        write_vals = dict(vals)
        if "tp_room_id" in write_vals:
            if not write_vals.get("tp_room_id"):
                write_vals.setdefault("tp_room_booking_state", "none")
            elif "tp_room_booking_state" not in write_vals:
                write_vals["tp_room_booking_state"] = "confirmed"
        room_touch = bool(ROOM_TOUCH_FIELDS & set(write_vals))
        before_rooms, before_dates = self._tp_room_touch_snapshot() if room_touch else (set(), set())

        if write_vals.get("active") is False and "tp_room_booking_state" not in write_vals:
            # Archiving/cancelling an event releases any confirmed room slot cleanly
            booked = self.filtered(lambda e: e.tp_room_id and e.tp_room_booking_state == "confirmed")
            if booked:
                booked_vals = dict(write_vals, tp_room_booking_state="cancelled")
                others = self - booked
                res = super(PersonalCalendarEvent, booked).write(booked_vals)
                if others:
                    res = super(PersonalCalendarEvent, others).write(write_vals) and res
                self._tp_room_notify_changed(before_rooms, before_dates)
                return res

        if room_touch:
            pre_lock_rids = set(self.mapped("tp_room_id").ids)
            if write_vals.get("tp_room_id"):
                pre_lock_rids.add(int(write_vals["tp_room_id"]))
            if pre_lock_rids:
                self._tp_acquire_room_locks(pre_lock_rids)

        res = super().write(write_vals)
        if room_touch:
            # A recurrence rewrite may have replaced some of these records: check what still exists
            # (new occurrences went through create() and were checked there).
            alive = self.exists()
            alive._tp_lock_and_check_room_conflicts()
            after_rooms, after_dates = alive._tp_room_touch_snapshot()
            self._tp_room_notify_changed(before_rooms | after_rooms, before_dates | after_dates)
        return res

    def unlink(self):
        if not self.env.su:
            for event in self:
                if not event._tp_can_modify_event():
                    raise AccessError(
                        self.env._("Chỉ người chủ trì hoặc chủ sở hữu lịch mới có quyền xóa sự kiện này.")
                    )
        rooms, dates = self._tp_room_touch_snapshot()
        res = super().unlink()
        self._tp_room_notify_changed(rooms, dates)
        return res

    @api.model
    def tp_get_calendar_bootstrap(self):
        """Return user's owned/shared calendars, alarms, tags, and timezone info."""
        self.env["res.users"]._tp_require_internal_caller()
        user = self.env.user
        # Ensure primary calendar exists cleanly via native helper
        primary_cal = user._find_or_create_primary_calendar()

        cal_users = self.env["calendar.user"].search(
            [("user_id", "=", user.id)], order="is_primary desc, id asc"
        )
        my_calendars = []
        shared_calendars = []
        for cu in cal_users:
            cal = cu.calendar_id
            if not cal:
                continue
            item = {
                "calendar_user_id": cu.id,
                "id": cal.id,
                "name": cal.display_name or cal.name or "Lịch làm việc",
                "color": cu.filter_color or 1,
                "checked": bool(cu.is_filter_checked),
                "is_primary": bool(cu.is_primary),
                "access_role": cu.access_role,
                "owner_name": cal.owner_id.name if cal.owner_id else "",
                "can_write": cu.access_role in ("owner", "writer"),
            }
            if cu.access_role == "owner":
                my_calendars.append(item)
            else:
                shared_calendars.append(item)

        alarms = self.env["calendar.alarm"].search([("alarm_type", "=", "notification")], order="interval asc, duration asc", limit=30)
        tags = self.env["calendar.event.type"].search([], order="name asc", limit=50)

        partner_filters = self.env["calendar.filters"].search(
            [("user_id", "=", user.id)], order="id asc", limit=40
        )
        colleague_users = partner_filters.mapped("partner_id.user_ids").filtered(
            lambda u: u.active and not u.share
        )
        colleague_by_pid = {
            c["partner_id"]: c for c in self.env["res.users"]._tp_format_colleagues(colleague_users)
        }
        colleague_filters = []
        for pf in partner_filters:
            if pf.partner_id.id == user.partner_id.id:
                continue
            meta = colleague_by_pid.get(pf.partner_id.id)
            colleague_filters.append(
                {
                    "filter_id": pf.id,
                    "partner_id": pf.partner_id.id,
                    "name": pf.partner_id.name or "",
                    "department": meta["department"] if meta else "",
                    "active": bool(pf.active),
                    "avatar_url": pf.partner_id._tp_avatar_url() if hasattr(pf.partner_id, "_tp_avatar_url") else f"/web/image/res.partner/{pf.partner_id.id}/avatar_128",
                }
            )

        tz_name = user.tz or self.env.company.partner_id.tz or "Asia/Ho_Chi_Minh"
        rooms = self.env["tp.meeting.room"].tp_list_available_rooms()
        projects_released = is_feature_released(self.env, "enterprise_governance.workspace")
        projects = (
            self.env["project.project"].search([("active", "=", True)], order="name asc", limit=150)
            if projects_released
            else self.env["project.project"]
        )
        return {
            "primary_calendar_id": primary_cal.id if primary_cal else False,
            "my_calendars": my_calendars,
            "shared_calendars": shared_calendars,
            "colleague_filters": colleague_filters,
            "alarms": [{"id": a.id, "name": a.name} for a in alarms],
            "tags": [{"id": t.id, "name": t.name, "color": t.color or 0} for t in tags],
            "rooms": rooms,
            "can_manage_rooms": self.env["tp.meeting.room"]._tp_can_manage_rooms(),
            "projects": [
                {
                    "id": p.id,
                    "name": p.name or f"Dự án #{p.id}",
                    "code": getattr(p, "tp_code", "") or "",
                }
                for p in projects
            ],
            "event_kinds": [
                {"key": k, "label": lbl} for k, lbl in EVENT_KIND_LABELS.items()
            ],
            "tz": tz_name,
            "self_partner_id": user.partner_id.id,
            "self_user_id": user.id,
        }

    @api.model
    def tp_toggle_calendar_visibility(self, calendar_user_id, checked):
        self.env["res.users"]._tp_require_internal_caller()
        cu = self.env["calendar.user"].search(
            [("id", "=", int(calendar_user_id or 0)), ("user_id", "=", self.env.uid)], limit=1
        )
        if not cu:
            raise AccessError(self.env._("Không tìm thấy cấu hình hiển thị lịch của bạn."))
        cu.write({"is_filter_checked": bool(checked), "is_filter_active": True})
        return {"id": cu.calendar_id.id, "checked": bool(cu.is_filter_checked)}

    @api.model
    def tp_manage_colleague_filter(self, action, partner_id, active=True):
        """Add, toggle, or remove a colleague in the user's Calendar sidebar filter."""
        self.env["res.users"]._tp_require_internal_caller()
        pid = int(partner_id or 0)
        if not pid:
            raise ValidationError(self.env._("Đồng nghiệp không hợp lệ."))
        Filter = self.env["calendar.filters"]
        existing = Filter.search(
            [("user_id", "=", self.env.uid), ("partner_id", "=", pid)], limit=1
        )
        if action == "remove":
            if existing:
                existing.unlink()
            return {"removed": True}
        if existing:
            existing.write({"active": bool(active)})
            return {"filter_id": existing.id, "active": bool(existing.active)}
        created = Filter.create(
            {"user_id": self.env.uid, "partner_id": pid, "active": bool(active)}
        )
        return {"filter_id": created.id, "active": bool(created.active)}

    @api.model
    def tp_create_user_calendar(self, name, color=2, default_privacy="public", share_user_ids=None):
        """Allow user to create an additional personal/shared `calendar.calendar`."""
        self.env["res.users"]._tp_require_internal_caller()
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValidationError(self.env._("Vui lòng nhập tên lịch mới."))
        if default_privacy not in ("public", "private", "confidential", "members_only"):
            default_privacy = "public"
        cal = self.env["calendar.calendar"].create(
            {
                "name": clean_name,
                "calendar_default_privacy": default_privacy,
            }
        )
        if cal.calendar_user_id:
            cal.calendar_user_id.write(
                {
                    "name": clean_name,
                    "filter_color": max(1, min(int(color or 2), 11)),
                    "is_filter_checked": True,
                    "is_filter_active": True,
                }
            )
        extra_uids = [
            int(u)
            for u in (share_user_ids or [])
            if str(u).isdigit() and int(u) != self.env.uid
        ]
        if extra_uids:
            valid_users = self.env["res.users"].sudo().search(
                [("id", "in", extra_uids), ("active", "=", True), ("share", "=", False)]
            )
            if valid_users:
                cal.write({"share_user_ids": [Command.set(valid_users.ids)]})
        return self.tp_get_calendar_bootstrap()

    @api.model
    def tp_check_schedule_conflicts(
        self, start_iso, stop_iso, allday=False, partner_ids=None, exclude_event_id=0
    ):
        """Return permitted busy-time conflict warnings without leaking private event details."""
        self.env["res.users"]._tp_require_internal_caller()
        tz = _user_tz(self.env)
        if allday:
            try:
                d_start = datetime.strptime(str(start_iso)[:10], "%Y-%m-%d").date()
                d_stop = datetime.strptime(str(stop_iso or start_iso)[:10], "%Y-%m-%d").date()
            except ValueError:
                return []
            start_utc = (
                datetime.combine(d_start, time.min, tzinfo=tz)
                .astimezone(ZoneInfo("UTC"))
                .replace(tzinfo=None)
            )
            stop_utc = (
                datetime.combine(d_stop + timedelta(days=1), time.min, tzinfo=tz)
                .astimezone(ZoneInfo("UTC"))
                .replace(tzinfo=None)
            )
        else:
            start_utc = _parse_local_iso_to_utc(self.env, start_iso)
            stop_utc = _parse_local_iso_to_utc(self.env, stop_iso)
            if not start_utc or not stop_utc or stop_utc <= start_utc:
                return []

        pids = list(
            {
                self.env.user.partner_id.id,
                *[int(p) for p in (partner_ids or []) if str(p).isdigit()],
            }
        )
        dom = (
            Domain("active", "=", True)
            & Domain("show_as", "=", "busy")
            & Domain("start", "<", stop_utc)
            & Domain("stop", ">", start_utc)
            & Domain("partner_ids", "in", pids)
        )
        if exclude_event_id:
            dom &= Domain("id", "!=", int(exclude_event_id))

        # sudo search ONLY to check busy intervals of invited internal colleagues,
        # then strictly mask private fields via _check_private_event_conditions()!
        overlapping = self.sudo().search(dom, order="start asc", limit=30)._tp_sudo_prefetch()
        partner_names = {
            p.id: p.name for p in self.env["res.partner"].sudo().browse(pids).exists()
        }
        conflicts = []
        for ev_su in overlapping:
            ev_user = ev_su.with_env(self.env)
            is_private_to_caller = ev_user._check_private_event_conditions()
            # Ignore declined invitations
            active_att_pids = set(
                ev_su.attendee_ids.filtered(lambda a: a.state != "declined").mapped("partner_id").ids
            )
            if not active_att_pids:
                active_att_pids = set(ev_su.partner_ids.ids)
            matched_pids = [pid for pid in pids if pid in active_att_pids]
            if not matched_pids:
                continue

            if ev_su.allday:
                range_str = (
                    f"{ev_su.start_date.strftime('%d/%m')} (Cả ngày)"
                    if ev_su.start_date
                    else "Cả ngày"
                )
            else:
                st_loc = ev_su.start.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
                en_loc = ev_su.stop.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
                range_str = f"{st_loc.strftime('%H:%M')} – {en_loc.strftime('%H:%M')} ({st_loc.strftime('%d/%m')})"

            who_names = ", ".join(partner_names.get(pid, "") for pid in matched_pids if partner_names.get(pid))
            conflicts.append(
                {
                    "event_id": ev_su.id,
                    "who": who_names,
                    "time_label": range_str,
                    "title": "Bận" if is_private_to_caller else (ev_su.name or "Bận"),
                    "is_private": is_private_to_caller,
                }
            )
        return conflicts

    def _tp_serialize_event_card(self):
        self.ensure_one()
        tz = _user_tz(self.env)
        is_masked = self._check_private_event_conditions()

        if self.allday:
            s_date = self.start_date or (self.start.date() if self.start else date.today())
            e_date = self.stop_date or s_date
            start_iso = s_date.strftime("%Y-%m-%dT08:30")
            stop_iso = e_date.strftime("%Y-%m-%dT17:00")
            start_date_str = s_date.strftime("%Y-%m-%d")
            stop_date_str = e_date.strftime("%Y-%m-%d")
            if s_date == e_date:
                time_display = f"{s_date.strftime('%d/%m/%Y')} · Cả ngày"
                short_time = "Cả ngày"
            else:
                time_display = f"{s_date.strftime('%d/%m/%Y')} – {e_date.strftime('%d/%m/%Y')} · Cả ngày"
                short_time = "Cả ngày"
            day_key = s_date.isoformat()
        else:
            st_loc = self.start.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
            en_loc = self.stop.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
            start_iso = st_loc.strftime("%Y-%m-%dT%H:%M")
            stop_iso = en_loc.strftime("%Y-%m-%dT%H:%M")
            start_date_str = st_loc.strftime("%Y-%m-%d")
            stop_date_str = en_loc.strftime("%Y-%m-%d")
            if st_loc.date() == en_loc.date():
                time_display = f"{st_loc.strftime('%d/%m/%Y')} · {st_loc.strftime('%H:%M')} – {en_loc.strftime('%H:%M')}"
            else:
                time_display = f"{st_loc.strftime('%d/%m/%Y %H:%M')} – {en_loc.strftime('%d/%m/%Y %H:%M')}"
            short_time = f"{st_loc.strftime('%H:%M')} – {en_loc.strftime('%H:%M')}"
            day_key = st_loc.date().isoformat()

        if is_masked:
            # Strict privacy mask: expose ONLY time & busy status, zero metadata!
            return {
                "id": self.id,
                "name": "Bận",
                "is_masked_private": True,
                "allday": bool(self.allday),
                "start_iso": start_iso,
                "stop_iso": stop_iso,
                "start_date": start_date_str,
                "stop_date": stop_date_str,
                "day_key": day_key,
                "time_display": time_display,
                "short_time": short_time,
                "organizer": {"id": 0, "name": "", "avatar_url": ""},
                "attendees": [],
                "location": "",
                "videocall_location": "",
                "notes_text": "",
                "privacy": "private",
                "privacy_label": PRIVACY_LABELS["private"],
                "show_as": self.show_as or "busy",
                "calendar_id": False,
                "calendar_name": "",
                "calendar_color": 0,
                "user_can_edit": False,
                "is_attendee": False,
                "my_status": "",
                "my_status_label": "",
                "recurrency": False,
                "linked_task": None,
                "event_kind": "personal",
                "event_kind_label": "",
                "effective_kind": "personal",
                "effective_kind_label": "",
                "write_date": "",
                "project": None,
                "room": None,
                "room_booking_state": "none",
                "room_booking_label": "",
                "attachment_count": 0,
                "attachments": [],
                "alarm_ids": [],
                "categ_ids": [],
            }

        org_partner = self.sudo().user_id.partner_id
        organizer = {
            "user_id": self.user_id.id if self.user_id else 0,
            "partner_id": org_partner.id if org_partner else 0,
            "name": org_partner.name if org_partner else "",
            "avatar_url": (org_partner._tp_avatar_url() if hasattr(org_partner, "_tp_avatar_url") else f"/web/image/res.partner/{org_partner.id}/avatar_128") if org_partner else "",
        }

        my_pid = self.env.user.partner_id.id
        my_status = ""
        attendees = []
        for att in self.attendee_ids:
            p = att.partner_id
            st = att.state or "needsAction"
            if p.id == my_pid:
                my_status = st
            attendees.append(
                {
                    "attendee_id": att.id,
                    "partner_id": p.id,
                    "user_id": p.user_ids[:1].id if p.user_ids else 0,
                    "name": p.name or att.common_name or "",
                    "state": st,
                    "state_label": ATTENDEE_STATE_LABELS.get(st, "Chờ phản hồi"),
                    "is_organizer": bool(org_partner and p.id == org_partner.id),
                    "avatar_url": (p._tp_avatar_url() if hasattr(p, "_tp_avatar_url") else f"/web/image/res.partner/{p.id}/avatar_128") if p else "",
                }
            )

        linked_task = None
        if self.res_model == "project.task" and self.res_id:
            task = self.env["project.task"].browse(self.res_id).exists()
            if task and task.has_access("read"):
                dl_label = ""
                if task.date_deadline:
                    dl_loc = (
                        task.date_deadline.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)
                        if isinstance(task.date_deadline, datetime)
                        else None
                    )
                    if dl_loc:
                        dl_label = dl_loc.strftime("%d/%m/%Y %H:%M")
                linked_task = {
                    "id": task.id,
                    "name": task.name or f"Công việc #{task.id}",
                    "is_done": task.state == "1_done",
                    "deadline_label": dl_label,
                    "source_label": "Dự án" if task.project_id else "Việc cá nhân",
                    "url": f"/app/ca-nhan/cong-viec/{task.id}",
                }

        project_info = None
        if self.tp_project_id and self.tp_project_id.has_access("read"):
            project_info = {
                "id": self.tp_project_id.id,
                "name": self.tp_project_id.name or f"Dự án #{self.tp_project_id.id}",
                "code": getattr(self.tp_project_id, "tp_code", "") or "",
            }

        room_info = None
        if self.tp_room_id:
            r = self.tp_room_id.sudo()
            room_info = {
                "id": r.id,
                "code": r.code or "",
                "name": r.name or "",
                "capacity": r.capacity or 0,
                "location": r.location or "",
            }

        ev_attachments = self.env["ir.attachment"].search(
            [("res_model", "=", "calendar.event"), ("res_id", "=", self.id)],
            order="id desc",
            limit=30,
        )
        can_edit_ev = self._tp_can_modify_event()
        att_list = [
            {
                "id": a.id,
                "name": a.name or "Tài liệu cuộc họp",
                "mimetype": a.mimetype or "application/octet-stream",
                "file_size": a.file_size or 0,
                "download_url": f"/web/content/{a.id}?download=true",
                "can_delete": can_edit_ev,
            }
            for a in ev_attachments
        ]

        eff_priv = self.effective_privacy or "public"
        notes_plain = html2plaintext(self.notes or self.description or "").strip()
        ev_kind = self.tp_event_kind or "personal"
        effective_kind = (
            "task_block"
            if (ev_kind == "task_block" or (linked_task and ev_kind == "personal"))
            else ev_kind
        )
        room_state = self.tp_room_booking_state or ("confirmed" if self.tp_room_id else "none")

        ev_alarms = self.alarm_ids.filtered(lambda a: a.alarm_type == "notification") if self._is_tp_email_disabled_meeting() else self.alarm_ids
        p_selection, p_summary = self._tp_build_event_participant_summary()
        return {
            "id": self.id,
            "name": self.name or "(Chưa đặt tiêu đề)",
            "is_masked_private": False,
            "allday": bool(self.allday),
            "start_iso": start_iso,
            "stop_iso": stop_iso,
            "start_date": start_date_str,
            "stop_date": stop_date_str,
            "day_key": day_key,
            "time_display": time_display,
            "short_time": short_time,
            "organizer": organizer,
            "attendees": attendees,
            "participant_selection": p_selection,
            "participant_summary": p_summary,
            "in_app_meeting": bool(self._is_tp_email_disabled_meeting()),
            "location": self.location or "",
            "videocall_location": self.videocall_location or "",
            "videocall_source": self.videocall_source or "",
            "notes_text": notes_plain,
            "privacy": self.privacy or eff_priv,
            "effective_privacy": eff_priv,
            "privacy_label": PRIVACY_LABELS.get(eff_priv, "Công khai nội bộ"),
            "show_as": self.show_as or "busy",
            "calendar_id": self.calendar_id.id if self.calendar_id else False,
            "calendar_name": self.calendar_id.display_name if self.calendar_id else "Lịch cá nhân",
            "calendar_color": self.calendar_color or 1,
            "user_can_edit": can_edit_ev,
            "is_attendee": bool(my_status) and len(attendees) > 1,
            "my_status": my_status,
            "my_status_label": ATTENDEE_STATE_LABELS.get(my_status, ""),
            "recurrency": bool(self.recurrency),
            "rrule_type_ui": self.rrule_type_ui or "weekly",
            "interval": self.interval or 1,
            "end_type": self.end_type or "count",
            "count": self.count or 5,
            "until": self.until.isoformat() if self.until else "",
            "linked_task": linked_task,
            "event_kind": ev_kind,
            "event_kind_label": EVENT_KIND_LABELS.get(ev_kind, "Cá nhân"),
            "effective_kind": effective_kind,
            "effective_kind_label": EVENT_KIND_LABELS.get(
                effective_kind, EVENT_KIND_LABELS.get(ev_kind, "Cá nhân")
            ),
            "write_date": self._tp_write_date_token(),
            "project": project_info,
            "room": room_info,
            "room_booking_state": room_state,
            "room_booking_label": ROOM_BOOKING_LABELS.get(room_state, ""),
            "attachment_count": len(att_list),
            "attachments": att_list,
            "alarm_ids": ev_alarms.ids,
            "alarm_names": [a.name for a in ev_alarms],
            "categ_ids": [{"id": c.id, "name": c.name, "color": c.color or 0} for c in self.categ_ids],
        }

    @api.model
    def tp_get_event_detail_card(self, event_id):
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.browse(int(event_id or 0)).exists()
        if not ev:
            raise MissingError(self.env._("Sự kiện lịch không tồn tại hoặc đã bị xóa."))
        ev.check_access("read")
        return ev._tp_serialize_event_card()

    @api.model
    def tp_save_calendar_event(self, event_id, vals, operation_token=""):
        """Create or update a `calendar.event` with timezone accuracy, recurrence policy, and idempotency."""
        self.env["res.users"]._tp_require_internal_caller()
        vals = dict(vals or {})
        name = str(vals.get("name") or "").strip()
        if not name:
            raise ValidationError(self.env._("Vui lòng nhập tiêu đề lịch làm việc."))

        allday = bool(vals.get("allday"))
        if allday:
            s_date_raw = str(vals.get("start_date") or vals.get("start_iso") or "")[:10]
            e_date_raw = str(vals.get("stop_date") or vals.get("stop_iso") or s_date_raw)[:10]
            try:
                s_date = datetime.strptime(s_date_raw, "%Y-%m-%d").date()
                e_date = datetime.strptime(e_date_raw, "%Y-%m-%d").date()
            except ValueError as exc:
                raise ValidationError(self.env._("Vui lòng chọn ngày bắt đầu và kết thúc hợp lệ.")) from exc
            if e_date < s_date:
                raise ValidationError(self.env._("Ngày kết thúc không được trước ngày bắt đầu."))
            time_vals = {
                "allday": True,
                "start_date": s_date,
                "stop_date": e_date,
            }
        else:
            start_utc = _parse_local_iso_to_utc(self.env, vals.get("start_iso"))
            stop_utc = _parse_local_iso_to_utc(self.env, vals.get("stop_iso"))
            if not start_utc or not stop_utc:
                raise ValidationError(self.env._("Vui lòng chọn thời gian bắt đầu và kết thúc."))
            if stop_utc <= start_utc:
                raise ValidationError(self.env._("Giờ kết thúc phải sau giờ bắt đầu."))
            time_vals = {
                "allday": False,
                "start": start_utc,
                "stop": stop_utc,
            }

        existing_ev = self.browse(int(event_id)).exists() if event_id else self.browse()
        if event_id and not existing_ev:
            raise MissingError(self.env._("Sự kiện lịch không tồn tại."))
        if existing_ev and not existing_ev.active:
            raise ValidationError(self.env._("Lịch làm việc đã bị hủy. Vui lòng tải lại dữ liệu mới nhất."))
        target_room_id = int(vals["room_id"] or 0) if "room_id" in vals else (existing_ev.tp_room_id.id if existing_ev and existing_ev.tp_room_id else 0)
        in_app_meeting = bool(
            vals.get("in_app_meeting")
            or target_room_id > 0
            or isinstance(vals.get("participant_selection"), dict)
            or (existing_ev and existing_ev._is_tp_email_disabled_meeting())
        )

        my_pid = self.env.user.partner_id.id
        resolved_participants = None
        if isinstance(vals.get("participant_selection"), dict):
            resolved_participants = self._tp_resolve_meeting_participants(
                room_id=target_room_id,
                selection=vals.get("participant_selection"),
            )
            supplied_digest = str(vals.get("participant_digest") or "").strip()
            if supplied_digest and supplied_digest != resolved_participants["digest"]:
                raise ValidationError(
                    self.env._("Danh sách nhân sự theo phạm vi đã chọn vừa thay đổi. Vui lòng xem lại danh sách trước khi lưu.")
                )
            supplied_pids = list(resolved_participants["partner_ids"])
        else:
            supplied_pids = [int(p) for p in (vals.get("partner_ids") or []) if str(p).isdigit()]
        schedule_vals, host_pid, host_emp_id = self._tp_sched_parse_form(vals.get("schedule"), existing_ev)
        anchor_pid = my_pid
        if existing_ev and existing_ev.sudo().tp_schedule_scope:
            anchor_pid = existing_ev.sudo().user_id.partner_id.id or my_pid
        for pid in (host_pid, anchor_pid):
            if pid and pid not in supplied_pids:
                supplied_pids.insert(0, pid)
        valid_partners = self.env["res.partner"].sudo().search([("id", "in", supplied_pids)])

        privacy = vals.get("privacy") or "public"
        if privacy not in ("public", "private", "confidential", "members_only"):
            privacy = "public"
        show_as = vals.get("show_as") or "busy"
        if show_as not in ("busy", "free"):
            show_as = "busy"

        notes_raw = str(vals.get("notes") or "").strip()
        notes_html = (
            html_sanitize(
                "".join(
                    f"<p>{html.escape(line) if line.strip() else '<br/>'}</p>"
                    for line in notes_raw.splitlines()
                )
            )
            if notes_raw
            else False
        )

        alarm_ids = [int(a) for a in (vals.get("alarm_ids") or []) if str(a).isdigit()]
        if in_app_meeting:
            alarm_ids = self._strip_email_alarm_commands(alarm_ids)
        categ_ids = [int(c) for c in (vals.get("categ_ids") or []) if str(c).isdigit()]

        ev_kind = str(vals.get("event_kind") or "personal").strip()
        if ev_kind not in EVENT_KIND_LABELS:
            ev_kind = "personal"

        location_clean = str(vals.get("location") or "").strip()

        write_vals = {
            "name": name,
            **time_vals,
            "partner_ids": [Command.set(valid_partners.ids)],
            "location": location_clean or False,
            "notes": notes_html,
            "description": notes_html,
            "privacy": privacy,
            "show_as": show_as,
            "alarm_ids": [Command.set(alarm_ids)],
            "tp_event_kind": ev_kind,
            "tp_in_app_meeting": in_app_meeting,
        }
        invited_employee_ids = None
        if resolved_participants is not None:
            invited_employee_ids = list(resolved_participants["employee_ids"])
            if host_emp_id and host_emp_id not in invited_employee_ids:
                invited_employee_ids.append(host_emp_id)
            write_vals["tp_invite_selection_json"] = json.dumps(
                resolved_participants["selection"], ensure_ascii=False, sort_keys=True
            )
        if "project_id" in vals:
            proj_id = int(vals.get("project_id") or 0)
            if proj_id:
                proj = self.env["project.project"].browse(proj_id).exists()
                if not proj:
                    raise ValidationError(self.env._("Dự án liên kết không tồn tại."))
                proj.check_access("read")
                write_vals["tp_project_id"] = proj.id
            else:
                write_vals["tp_project_id"] = False

        if "room_id" in vals:
            room_id = int(vals.get("room_id") or 0)
            if room_id:
                room = self.env["tp.meeting.room"].browse(room_id).exists()
                if not room or not room.active:
                    raise ValidationError(self.env._("Phòng họp đã chọn không tồn tại hoặc đang ngưng sử dụng."))
                room.check_access("read")
                booking_st = str(vals.get("room_booking_state") or "confirmed")
                if booking_st not in ("confirmed", "cancelled"):
                    booking_st = "confirmed"
                write_vals["tp_room_id"] = room.id
                write_vals["tp_room_booking_state"] = booking_st
                if not location_clean and booking_st == "confirmed":
                    write_vals["location"] = (
                        f"{room.name} ({room.location})" if room.location else room.name
                    )
            else:
                write_vals["tp_room_id"] = False
                write_vals["tp_room_booking_state"] = "none"
        elif "room_booking_state" in vals:
            st = str(vals.get("room_booking_state") or "none")
            if st in ("none", "confirmed", "cancelled"):
                write_vals["tp_room_booking_state"] = st

        write_vals.update(schedule_vals)

        if categ_ids or "categ_ids" in vals:
            write_vals["categ_ids"] = [Command.set(categ_ids)]

        cal_id = int(vals.get("calendar_id") or 0)
        if cal_id:
            cal = self.env["calendar.calendar"].browse(cal_id).exists()
            if cal and (cal.owner_id == self.env.user or cal.id in self.env.user.writable_calendar_ids.ids):
                write_vals["calendar_id"] = cal.id

        # Video call link handling (Discuss room allowed ONLY when Discuss feature is released)
        discuss_released = is_feature_released(self.env, "personal_tools.discuss")
        use_discuss_call = bool(vals.get("use_discuss_videocall")) and discuss_released
        custom_video_url = str(vals.get("videocall_location") or "").strip()
        if custom_video_url and not use_discuss_call:
            write_vals["videocall_location"] = custom_video_url
        elif "videocall_location" in vals and not custom_video_url and not use_discuss_call:
            write_vals["videocall_location"] = False

        if "linked_task_id" in vals:
            lt_id = int(vals.get("linked_task_id") or 0)
            if lt_id > 0:
                linked_rec = (
                    self.env["project.task"].with_context(active_test=False).browse(lt_id).exists()
                )
                if not linked_rec:
                    raise MissingError(self.env._("Công việc liên kết không tồn tại."))
                linked_rec._tp_assert_personal_task_access(mode="read")
                write_vals["res_model_id"] = self.env["ir.model"]._get_id("project.task")
                write_vals["res_id"] = linked_rec.id
            else:
                write_vals["res_model_id"] = False
                write_vals["res_id"] = False

        # Recurrence fields
        recurrency = bool(vals.get("recurrency"))
        if "recurrency" in vals:
            write_vals["recurrency"] = recurrency
            if recurrency:
                rrule_ui = vals.get("rrule_type_ui") or "weekly"
                if rrule_ui not in ("daily", "weekly", "monthly", "yearly"):
                    rrule_ui = "weekly"
                write_vals["rrule_type_ui"] = rrule_ui
                write_vals["rrule_type"] = rrule_ui
                write_vals["interval"] = max(1, int(vals.get("interval") or 1))
                if rrule_ui == "weekly":
                    weekday_fields = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
                    if not any(bool(vals.get(wf)) for wf in weekday_fields):
                        local_d = (
                            s_date
                            if allday
                            else start_utc.replace(tzinfo=ZoneInfo("UTC"))
                            .astimezone(_user_tz(self.env))
                            .date()
                        )
                        write_vals[weekday_fields[local_d.weekday()]] = True
                end_type = vals.get("end_type") or "count"
                if end_type == "end_date" and vals.get("until"):
                    write_vals["end_type"] = "end_date"
                    write_vals["until"] = str(vals["until"])[:10]
                else:
                    write_vals["end_type"] = "count"
                    write_vals["count"] = max(1, min(int(vals.get("count") or 5), 365))

        if event_id:
            ev = existing_ev
            if not ev._tp_can_modify_event():
                raise AccessError(
                    self.env._("Bạn không có quyền sửa lịch của người chủ trì.")
                )
            expected_wd = str(vals.get("expected_write_date") or "").strip()
            current_wd = ev._tp_write_date_token()
            if expected_wd and current_wd and expected_wd != current_wd:
                raise ValidationError(
                    self.env._(
                        "Lịch làm việc vừa được cập nhật ở nơi khác. Vui lòng tải lại dữ liệu mới nhất trước khi lưu."
                    )
                )
            old_other_pids = {
                p.id
                for p in ev.partner_ids
                if p and p.id != my_pid and any(u.active and not u.share for u in p.user_ids)
            }
            old_slot = (ev.start, ev.stop, ev.tp_room_id.id)
            if ev.recurrency:
                rec_policy = vals.get("recurrence_update") or "self_only"
                if rec_policy not in ("self_only", "future_events", "all_events"):
                    rec_policy = "self_only"
                write_vals["recurrence_update"] = rec_policy
            ev.with_context(skip_attendee_notification=in_app_meeting, no_mail_to_attendees=in_app_meeting).write(write_vals)
            if use_discuss_call and not ev.videocall_location:
                ev.set_discuss_videocall_location()
            ev_latest = ev.exists() or self.search([("recurrence_id", "=", ev.recurrence_id.id)], limit=1)
            if ev_latest and invited_employee_ids is not None:
                # Non-HR organizers do not have direct ORM read ACL on hr.employee; resolution was validated server-side.
                ev_latest.sudo().write({"tp_invited_employee_ids": [Command.set(invited_employee_ids)]})
            # Schedules (rooms, trips) are announced by `_tp_sched_after_change` for every write path.
            if ev_latest and in_app_meeting and privacy != "private" and not ev_latest.tp_schedule_scope:
                new_other_pids = {
                    p.id
                    for p in ev_latest.partner_ids
                    if p and p.id != my_pid and any(u.active and not u.share for u in p.user_ids)
                }
                added_pids = sorted(new_other_pids - old_other_pids)
                removed_pids = sorted(old_other_pids - new_other_pids)
                kepts_pids = sorted(new_other_pids & old_other_pids)
                new_slot = (ev_latest.start, ev_latest.stop, ev_latest.tp_room_id.id)
                tz_loc = _user_tz(self.env)
                slot_txt = _fmt_slot(ev_latest.start, ev_latest.stop, tz_loc, ev_latest.allday)
                room_txt = f" tại {ev_latest.tp_room_id.sudo().name}" if ev_latest.tp_room_id else ""
                notify_sender = self.env.user.partner_id.sudo().with_context(
                    tp_force_inbox=True,
                    mail_notify_force_send=False,
                    mail_create_nosubscribe=True,
                )
                if added_pids:
                    notify_sender.message_notify(
                        partner_ids=added_pids,
                        subject=self.env._("Mời họp: %s", name),
                        body=Markup("<p>%s</p>") % html.escape(
                            self.env._("%(who)s mời bạn tham gia “%(name)s”%(room)s (%(slot)s).", who=self.env.user.name, name=name, room=room_txt, slot=slot_txt)
                        ),
                        subtype_xmlid="mail.mt_comment",
                    )
                if removed_pids:
                    notify_sender.message_notify(
                        partner_ids=removed_pids,
                        subject=self.env._("Cập nhật danh sách họp: %s", name),
                        body=Markup("<p>%s</p>") % html.escape(
                            self.env._("%(who)s đã cập nhật phạm vi mời, bạn không còn trong cuộc họp “%(name)s”.", who=self.env.user.name, name=name)
                        ),
                        subtype_xmlid="mail.mt_comment",
                    )
                if kepts_pids and old_slot != new_slot:
                    notify_sender.message_notify(
                        partner_ids=kepts_pids,
                        subject=self.env._("Cập nhật lịch họp: %s", name),
                        body=Markup("<p>%s</p>") % html.escape(
                            self.env._("%(who)s đã thay đổi thời gian/phòng họp “%(name)s”%(room)s thành %(slot)s.", who=self.env.user.name, name=name, room=room_txt, slot=slot_txt)
                        ),
                        subtype_xmlid="mail.mt_comment",
                    )
            return ev_latest._tp_serialize_event_card() if ev_latest else {"id": int(event_id)}

        # Create path (idempotent via operation_token)
        if not write_vals.get("res_id") and vals.get("res_model") and vals.get("res_id"):
            target_rec = self.env[vals["res_model"]].browse(int(vals["res_id"])).exists()
            if target_rec:
                target_rec.check_access("read")
                write_vals["res_model_id"] = self.env["ir.model"]._get_id(vals["res_model"])
                write_vals["res_id"] = target_rec.id

        op_payload = {
            "name": name,
            "allday": allday,
            "start": str(write_vals.get("start") or write_vals.get("start_date")),
            "stop": str(write_vals.get("stop") or write_vals.get("stop_date")),
            "partners": sorted(valid_partners.ids),
            "res_model": str(
                vals.get("res_model") or ("project.task" if write_vals.get("res_id") else "")
            ),
            "res_id": int(write_vals.get("res_id") or vals.get("res_id") or 0),
        }
        legacy_payload = dict(op_payload)
        op_payload.update(event_values=write_vals, invited_employee_ids=sorted(invited_employee_ids or []))
        op_log = self.env["tp.personal.operation.log"]
        existing, clean_token, fp = op_log.acquire_or_replay(
            "create_calendar_event", operation_token, op_payload, legacy_payload=legacy_payload
        )
        if existing:
            return existing._tp_serialize_event_card()

        ev = self.with_context(no_mail_to_attendees=in_app_meeting).create(write_vals)
        if invited_employee_ids is not None:
            ev.sudo().write({"tp_invited_employee_ids": [Command.set(invited_employee_ids)]})
        if use_discuss_call and not ev.videocall_location:
            ev.set_discuss_videocall_location()
        if in_app_meeting and privacy != "private" and not ev.tp_schedule_scope:
            invitee_pids = sorted(
                {
                    p.id
                    for p in ev.partner_ids
                    if p and p.id != my_pid and any(u.active and not u.share for u in p.user_ids)
                }
            )
            if invitee_pids:
                tz_loc = _user_tz(self.env)
                slot_txt = _fmt_slot(ev.start, ev.stop, tz_loc, ev.allday)
                room_txt = f" tại {ev.tp_room_id.sudo().name}" if ev.tp_room_id else ""
                self.env.user.partner_id.sudo().with_context(
                    tp_force_inbox=True,
                    mail_notify_force_send=False,
                    mail_create_nosubscribe=True,
                ).message_notify(
                    partner_ids=invitee_pids,
                    subject=self.env._("Mời họp: %s", name),
                    body=Markup("<p>%s</p>") % html.escape(
                        self.env._("%(who)s mời bạn tham gia “%(name)s”%(room)s (%(slot)s).", who=self.env.user.name, name=name, room=room_txt, slot=slot_txt)
                    ),
                    subtype_xmlid="mail.mt_comment",
                )
        op_log.record_success("create_calendar_event", clean_token, fp, ev)
        return ev._tp_serialize_event_card()

    @api.model
    def tp_get_calendar_agenda(self, params=None):
        """Paginated, privacy-safe Agenda / List view grouped by local day."""
        self.env["res.users"]._tp_require_internal_caller()
        params = dict(params or {})
        tz = _user_tz(self.env)
        today_loc = datetime.now(tz).date()

        date_from_raw = str(params.get("date_from") or "").strip()[:10]
        date_to_raw = str(params.get("date_to") or "").strip()[:10]
        if not date_from_raw:
            d_from = today_loc - timedelta(days=today_loc.weekday())
        else:
            d_from = datetime.strptime(date_from_raw, "%Y-%m-%d").date()
        if not date_to_raw:
            d_to = d_from + timedelta(days=30)
        else:
            d_to = datetime.strptime(date_to_raw, "%Y-%m-%d").date()
        if d_to < d_from:
            raise ValidationError(self.env._("Khoảng ngày lọc không hợp lệ (Từ ngày lớn hơn Đến ngày)."))

        start_utc = (
            datetime.combine(d_from, time.min, tzinfo=tz)
            .astimezone(ZoneInfo("UTC"))
            .replace(tzinfo=None)
        )
        stop_utc = (
            datetime.combine(d_to + timedelta(days=1), time.min, tzinfo=tz)
            .astimezone(ZoneInfo("UTC"))
            .replace(tzinfo=None)
        )

        dom = (
            Domain("active", "=", True)
            & Domain("start", "<", stop_utc)
            & Domain("stop", ">=", start_utc)
        )

        # Scope to checked calendars + user's own events + checked colleagues unless explicitly filtered
        cal_ids = [int(c) for c in (params.get("calendar_ids") or []) if str(c).isdigit()]
        partner_filter_ids = [int(p) for p in (params.get("partner_ids") or []) if str(p).isdigit()]
        my_pid = self.env.user.partner_id.id
        if cal_ids or partner_filter_ids:
            scope_or = Domain("partner_ids", "in", [my_pid] + partner_filter_ids)
            if cal_ids:
                scope_or |= Domain("calendar_id", "in", cal_ids)
            dom &= scope_or
        else:
            dom &= Domain("partner_ids", "in", [my_pid]) | Domain("user_id", "=", self.env.uid)

        q = str(params.get("q") or "").strip()
        if q:
            # Our `_search` override automatically restricts sensitive text search to visible non-private events!
            dom &= (
                Domain("name", "ilike", q)
                | Domain("location", "ilike", q)
                | Domain("description", "ilike", q)
            )

        organizer_id = int(params.get("organizer_id") or 0)
        if organizer_id:
            dom &= Domain("user_id", "=", organizer_id)

        attendee_pid = int(params.get("attendee_partner_id") or 0)
        if attendee_pid:
            dom &= Domain("partner_ids", "in", [attendee_pid])

        privacy_filter = str(params.get("privacy") or "").strip()
        if privacy_filter in ("public", "private", "confidential", "members_only"):
            dom &= Domain("effective_privacy", "in", [privacy_filter])

        event_kind_filter = str(params.get("event_kind") or "").strip()
        if event_kind_filter == "task_block":
            dom &= Domain("tp_event_kind", "=", "task_block") | (
                Domain("res_model", "=", "project.task") & Domain("tp_event_kind", "=", "personal")
            )
        elif event_kind_filter in EVENT_KIND_LABELS:
            dom &= Domain("tp_event_kind", "=", event_kind_filter)

        room_filter_id = int(params.get("room_id") or 0)
        if room_filter_id:
            dom &= Domain("tp_room_id", "=", room_filter_id) & Domain(
                "tp_room_booking_state", "=", "confirmed"
            )

        response_state = str(params.get("response_state") or "").strip()
        if response_state in ("accepted", "declined", "tentative", "needsAction"):
            dom &= Domain(
                "attendee_ids",
                "any",
                [("partner_id", "=", my_pid), ("state", "=", response_state)],
            )

        page = max(1, int(params.get("page") or 1))
        page_size = int(params.get("page_size") or 100)
        if page_size not in (10, 20, 50, 100):
            page_size = 100

        total_count = self.search_count(dom)
        offset = (page - 1) * page_size
        if offset >= total_count and total_count > 0:
            page = max(1, (total_count - 1) // page_size + 1)
            offset = (page - 1) * page_size

        events = self.search(dom, order="start asc, id asc", offset=offset, limit=page_size)
        cards = [ev._tp_serialize_event_card() for ev in events]

        weekday_names = [
            "Thứ hai",
            "Thứ ba",
            "Thứ tư",
            "Thứ năm",
            "Thứ sáu",
            "Thứ bảy",
            "Chủ nhật",
        ]
        groups = []
        group_map = {}
        for c in cards:
            dk = c["day_key"]
            if dk not in group_map:
                d_obj = datetime.strptime(dk, "%Y-%m-%d").date()
                wd = weekday_names[d_obj.weekday()]
                suffix = " · Hôm nay" if d_obj == today_loc else ""
                grp = {
                    "day_key": dk,
                    "day_label": f"{wd}, {d_obj.strftime('%d/%m/%Y')}{suffix}",
                    "is_today": d_obj == today_loc,
                    "events": [],
                }
                group_map[dk] = grp
                groups.append(grp)
            group_map[dk]["events"].append(c)

        return {
            "groups": groups,
            "total_count": total_count,
            "page": page,
            "page_size": page_size,
            "date_from": d_from.isoformat(),
            "date_to": d_to.isoformat(),
            "today_iso": today_loc.isoformat(),
        }

    @api.model
    def tp_upload_event_attachment(self, event_id, filename, base64_data, mimetype=""):
        """Attach a meeting document to `calendar.event` with `public=False`."""
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.browse(int(event_id or 0)).exists()
        if not ev:
            raise MissingError(self.env._("Sự kiện lịch không tồn tại."))
        if not ev._tp_can_modify_event():
            raise AccessError(self.env._("Chỉ người chủ trì mới có quyền đính kèm tài liệu cho lịch này."))
        clean_name = str(filename or "").strip() or "tai-lieu-hop"
        if not base64_data:
            raise ValidationError(self.env._("Nội dung tệp tải lên đang trống."))
        try:
            raw_bytes = base64.b64decode(base64_data, validate=False)
        except Exception as exc:
            raise ValidationError(self.env._("Không đọc được định dạng tệp tải lên.")) from exc
        if len(raw_bytes) > MAX_EVENT_ATTACHMENT_BYTES:
            raise ValidationError(self.env._("Dung lượng tệp vượt quá giới hạn 25 MB."))
        att_vals = {
            "name": clean_name,
            "raw": raw_bytes,
            "res_model": "calendar.event",
            "res_id": ev.id,
            "public": False,
            "company_id": self.env.company.id,
        }
        if mimetype:
            att_vals["mimetype"] = str(mimetype)
        att = self.env["ir.attachment"].create(att_vals)
        return {
            "id": att.id,
            "name": att.name,
            "mimetype": att.mimetype or "application/octet-stream",
            "file_size": att.file_size or len(raw_bytes),
            "download_url": f"/web/content/{att.id}?download=true",
            "can_delete": True,
        }

    @api.model
    def tp_delete_calendar_event(self, event_id, recurrence_scope="self_only"):
        """Delete a calendar event (or recurring slice) with strict organizer ACL check and attendee notice."""
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.browse(int(event_id or 0)).exists()
        if not ev:
            raise MissingError(self.env._("Sự kiện lịch không tồn tại hoặc đã bị xóa."))
        if not ev._tp_can_modify_event():
            raise AccessError(
                self.env._("Bạn không có quyền xóa lịch làm việc của người chủ trì.")
            )
        ev.check_access("unlink")

        scope = str(recurrence_scope or "self_only").strip()
        if ev.recurrency and ev.recurrence_id and scope not in (
            "self_only",
            "future_events",
            "all_events",
        ):
            raise ValidationError(self.env._("Phạm vi xóa sự kiện lặp lại chưa hợp lệ."))

        my_pid = self.env.user.partner_id.id
        other_pids = sorted(
            {
                p.id
                for p in ev.partner_ids
                if p and p.id != my_pid and any(u.active and not u.share for u in p.user_ids)
            }
        )
        ev_name = ev.name or "Lịch làm việc"
        is_priv = ev.effective_privacy == "private"
        is_in_app = ev._is_tp_email_disabled_meeting()
        is_schedule = bool(ev.tp_schedule_scope)
        if other_pids and not is_priv and not is_schedule:
            self.env.user.partner_id.sudo().with_context(
                tp_force_inbox=is_in_app,
                no_mail_to_attendees=is_in_app,
                mail_notify_force_send=False,
                mail_create_nosubscribe=True,
            ).message_notify(
                partner_ids=other_pids,
                subject=self.env._("Hủy lịch: %s", ev_name),
                body=Markup("<p>%s</p>")
                % html.escape(
                    self.env._(
                        "%s đã hủy lịch làm việc: %s.",
                        self.env.user.name,
                        ev_name,
                    )
                ),
                subtype_xmlid="mail.mt_comment",
            )

        deleted_id = ev.id
        if ev.recurrency and ev.recurrence_id:
            ev.action_mass_deletion(scope)
        elif is_schedule:
            self.tp_schedule_cancel(ev.id)  # kept as history under "Đã hủy"
        else:
            ev.unlink()
        return {"deleted": True, "event_id": deleted_id, "recurrence_scope": scope}

    @api.model
    def tp_delete_event_attachment(self, event_id, attachment_id):
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.browse(int(event_id or 0)).exists()
        if not ev:
            raise MissingError(self.env._("Sự kiện lịch không tồn tại."))
        if not ev._tp_can_modify_event():
            raise AccessError(self.env._("Chỉ người chủ trì mới có quyền xóa tài liệu đính kèm."))
        att = self.env["ir.attachment"].browse(int(attachment_id or 0)).exists()
        if not att or att.res_model != "calendar.event" or att.res_id != ev.id:
            raise MissingError(self.env._("Tài liệu đính kèm không tồn tại trên sự kiện này."))
        att.unlink()
        return {"deleted": True}


class IrAttachmentCalendarPrivacy(models.Model):
    """Prevent colleagues from enumerating or reading attachments of private calendar.event records."""

    _inherit = "ir.attachment"

    @api.model_create_multi
    def create(self, vals_list):
        cleaned = []
        for vals in vals_list:
            if vals.get("res_model") == "calendar.event":
                vals = dict(vals, public=False, access_token=False)
                res_id = int(vals.get("res_id") or 0)
                if res_id and not self.env.su:
                    ev = self.env["calendar.event"].browse(res_id).exists()
                    if ev and ev._check_private_event_conditions():
                        raise AccessError(self.env._("Không có quyền đính kèm tệp vào lịch riêng tư của người khác."))
            cleaned.append(vals)
        return super().create(cleaned)

    def write(self, vals):
        if not self.env.su:
            for att in self.sudo():
                eff_model = vals.get("res_model", att.res_model)
                eff_id = int(vals.get("res_id", att.res_id) or 0)
                if eff_model == "calendar.event":
                    if vals.get("public") or vals.get("access_token"):
                        raise AccessError(self.env._("Tệp đính kèm lịch làm việc không được phép công khai."))
                    if eff_id:
                        ev = self.env["calendar.event"].sudo().with_context(active_test=False).browse(eff_id).exists()
                        if ev and ev.with_env(self.env)._check_private_event_conditions():
                            raise AccessError(self.env._("Không có quyền thao tác tệp đính kèm của lịch riêng tư."))
        return super().write(vals)

    def _inaccessible_comodel_records(self, model_and_ids, operation):
        yield from super()._inaccessible_comodel_records(model_and_ids, operation)
        if self.env.su or "calendar.event" not in model_and_ids:
            return
        cal_ids = [int(i) for i in model_and_ids.get("calendar.event") or () if i]
        if not cal_ids:
            return
        evs = self.env["calendar.event"].sudo().with_context(active_test=False).browse(cal_ids).exists()
        for ev in evs:
            if ev.with_env(self.env)._check_private_event_conditions():
                yield ("calendar.event", ev.id)

    def _search_res_access(self, operation, domain_operator):
        res = super()._search_res_access(operation, domain_operator)
        if res is NotImplemented:
            return res
        caller_env = self.sudo(False).env
        cal_atts = self.sudo().with_context(active_test=False).search_fetch(
            Domain("res_model", "=", "calendar.event") & Domain("res_id", "!=", False),
            ["res_id"],
        )
        if cal_atts:
            ev_ids = list({a.res_id for a in cal_atts if a.res_id})
            evs = caller_env["calendar.event"].sudo().with_context(active_test=False).browse(ev_ids).exists()
            hidden_ids = [ev.id for ev in evs if ev.with_env(caller_env)._check_private_event_conditions()]
            if hidden_ids:
                res &= ~(Domain("res_model", "=", "calendar.event") & Domain("res_id", "in", hidden_ids))
        return res


class IrBinaryCalendarPrivacy(models.AbstractModel):
    """Ensure /web/content and /web/image reject attachment IDOR on private calendar events."""

    _inherit = "ir.binary"

    def _find_record(self, xmlid=None, res_model="ir.attachment", res_id=None, access_token=None, field=None):
        record = super()._find_record(
            xmlid=xmlid, res_model=res_model, res_id=res_id, access_token=access_token, field=field
        )
        if not self.env.su and record._name == "ir.attachment":
            att_su = record.sudo()
            if att_su.res_model == "calendar.event" and att_su.res_id:
                ev = self.env["calendar.event"].sudo().with_context(active_test=False).browse(att_su.res_id).exists()
                if ev and ev.with_env(self.env)._check_private_event_conditions():
                    raise AccessError(self.env._("Bạn không có quyền truy cập tệp đính kèm của lịch riêng tư."))
        elif not self.env.su and record._name == "calendar.event":
            if record._check_private_event_conditions():
                raise AccessError(self.env._("Bạn không có quyền truy cập dữ liệu của lịch riêng tư."))
        return record
