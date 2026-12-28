# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""MEETING-SCHEDULE-GOV-001 — "Đặt lịch họp và công tác" on the single source `calendar.event`.

Two scopes share the same records, the same privacy rules and the same realtime channel:

- ``internal`` (Trong công ty): always holds a room, protected by the unchanged room lock
  (`_tp_lock_and_check_room_conflicts`);
- ``external`` (Ngoài công ty): never holds a room; several trips may run at the same time.

This class is loaded last, so its ``create``/``write``/``unlink`` wrap every other override of the
module. Whatever path changes a schedule (form, drag in "Lịch làm việc", recurrence, RPC, archive),
the linked member tasks and the inbox notices follow exactly once, in the same transaction.
"""

import json
import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from markupsafe import Markup

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.fields import Domain

from .personal_calendar import _fmt_slot, _user_tz

_logger = logging.getLogger(__name__)

SCHEDULE_BUS_TYPE = "tp_personal_tools/schedule_updated"
SCHEDULE_NOTICE_TYPE = "tp_personal_tools/schedule_notice"
SCHEDULE_URL = "/app/van-phong-so/lich-hop-cong-tac"

SCOPE_LABELS = {"internal": "Trong công ty", "external": "Ngoài công ty"}
CATEGORIES = {
    "internal_briefing": ("internal", "Họp giao ban / Điều hành"),
    "internal_professional": ("internal", "Họp chuyên môn / Phòng ban / Dự án"),
    "internal_reception": ("internal", "Tiếp & làm việc với khách tại công ty"),
    "internal_training": ("internal", "Đào tạo / Họp nội bộ khác"),
    "external_client": ("external", "Họp Khách hàng / Chủ đầu tư / Đối tác"),
    "external_mission": ("external", "Đi công tác / Làm việc Cơ quan - Địa phương"),
    "external_conference": ("external", "Hội nghị / Hội thảo / Sự kiện"),
    "external_site": ("external", "Khảo sát hiện trường / Kiểm tra dự án"),
}
DEFAULT_CATEGORY = {"internal": "internal_professional", "external": "external_client"}
EXTERNAL_EVENT_KIND = {
    "external_client": "meeting",
    "external_mission": "field_trip",
    "external_conference": "meeting",
    "external_site": "field_trip",
}
NOTICE_PREFIX = {"internal": "Lịch họp nội bộ", "external": "Lịch công tác ngoài công ty"}
TASK_PREFIX = {"internal": "[Họp tại CT]", "external": "[Công tác / Ngoài CT]"}
NO_PLACE_LABEL = "Ngoài công ty (Chưa ghi địa điểm cụ thể)"
STATUS_LABELS = {
    "upcoming": "Sắp diễn ra",
    "ongoing": "Đang họp",
    "completed": "Đã hoàn thành",
    "cancelled": "Đã hủy",
}

MAX_TITLE = 250
MAX_EXTERNAL_DAYS = 92
# A recurring series can hold hundreds of occurrences: only the near ones become member tasks, the
# rest are topped up when the member opens "Việc cá nhân" (`_tp_sched_top_up_my_tasks`).
SERIES_TASK_HORIZON_DAYS = 14

SLOT_FIELDS = frozenset({"start", "stop", "start_date", "stop_date", "allday"})
SCHEDULE_WATCH_FIELDS = SLOT_FIELDS | {
    "name", "active", "user_id", "partner_ids", "privacy", "location", "tp_room_id", "tp_room_booking_state",
    "tp_schedule_scope", "tp_schedule_category", "tp_external_location", "tp_host_employee_id",
    "tp_manual_completed_at", "tp_preparation_note", "tp_partner_unit_id", "tp_partner_unit_name", "notes",
}


def _to_local(dt_utc, tz):
    return dt_utc.replace(tzinfo=ZoneInfo("UTC")).astimezone(tz)


def _clean_text(value, limit, label, env):
    text = str(value or "").strip()
    if len(text) > limit:
        raise ValidationError(env._("%(label)s tối đa %(limit)s ký tự.", label=label, limit=limit))
    return text

# "This write is part of a larger schedule operation": an object, so no RPC caller can claim it.
_NESTED = object()
# In-memory sentinel carrying pre-validated attachments from `tp_schedule_save` into `create()`.
_PENDING_ATTS = object()


class CalendarEventSchedule(models.Model):
    _inherit = "calendar.event"

    tp_schedule_scope = fields.Selection(
        [("internal", "Trong công ty"), ("external", "Ngoài công ty")],
        string="Phạm vi lịch",
        index=True,
        export_string_translation=False,
    )
    tp_schedule_category = fields.Selection(
        [(key, label) for key, (_scope, label) in CATEGORIES.items()],
        string="Loại hình lịch",
        index=True,
        export_string_translation=False,
    )
    tp_external_location = fields.Char(
        string="Địa điểm / Cơ quan - Đơn vị đến làm việc",
        help="Không bắt buộc. Để trống thì lịch hiển thị “Ngoài công ty”.",
        export_string_translation=False,
    )
    tp_partner_unit_id = fields.Many2one(
        "res.partner",
        string="Đơn vị / Đối tác (CRM)",
        ondelete="set null",
        index="btree_not_null",
        export_string_translation=False,
    )
    tp_partner_unit_name = fields.Char(string="Tên đơn vị / đối tác", export_string_translation=False)
    tp_host_employee_id = fields.Many2one(
        "hr.employee",
        string="Chủ trì / Trưởng đoàn",
        ondelete="set null",
        index="btree_not_null",
        export_string_translation=False,
    )
    tp_preparation_note = fields.Text(string="Chuẩn bị", export_string_translation=False)
    tp_manual_completed_at = fields.Datetime(
        string="Kết thúc sớm lúc", copy=False, export_string_translation=False,
    )
    tp_schedule_cancelled = fields.Boolean(
        string="Đã hủy lịch",
        compute="_compute_tp_schedule_cancelled",
        store=True,
        index=True,
        export_string_translation=False,
    )

    _tp_schedule_scope_room = models.Constraint(
        "CHECK (tp_schedule_scope IS NULL"
        " OR (tp_schedule_scope = 'internal' AND tp_room_id IS NOT NULL)"
        " OR (tp_schedule_scope = 'external' AND tp_room_id IS NULL))",
        "Lịch trong công ty phải có phòng họp; lịch ngoài công ty không giữ phòng họp.",
    )
    _tp_schedule_slot_idx = models.Index(
        "(tp_booking_start, tp_booking_stop) WHERE tp_schedule_scope IS NOT NULL",
    )

    @api.depends("active", "tp_schedule_scope", "tp_room_booking_state")
    def _compute_tp_schedule_cancelled(self):
        for ev in self:
            ev.tp_schedule_cancelled = bool(
                ev.tp_schedule_scope and (not ev.active or ev.tp_room_booking_state == "cancelled"),
            )

    @api.model
    def _get_public_fields(self):
        """Scope and state are busy/free information; category, place, host and notes stay private."""
        return super()._get_public_fields() | {
            "tp_schedule_scope", "tp_schedule_cancelled", "tp_manual_completed_at",
        }

    # ------------------------------------------------------------------
    # Consistency of scope / room / category / location on every write path
    # ------------------------------------------------------------------
    @api.model
    def _tp_sched_normalize_create(self, vals):
        scope = vals.get("tp_schedule_scope")
        if vals.get("tp_room_id"):
            if scope == "external":
                raise ValidationError(self.env._("Lịch ngoài công ty không được giữ phòng họp."))
            scope = "internal"
        elif scope == "internal":
            raise ValidationError(self.env._("Vui lòng chọn phòng họp cho lịch trong công ty."))
        if not scope:
            return vals
        vals["tp_schedule_scope"] = scope
        if CATEGORIES.get(vals.get("tp_schedule_category"), ("",))[0] != scope:
            vals["tp_schedule_category"] = DEFAULT_CATEGORY[scope]
        vals["tp_in_app_meeting"] = True
        if scope == "external":
            place = vals.get("tp_external_location") or vals.get("location") or False
            vals.update(tp_external_location=place, location=place, tp_room_booking_state="none")
        else:
            vals.update(tp_external_location=False)
        return vals

    def _tp_sched_fix_after_write(self, vals):
        """Keep dependent values in step after a write that only knew part of them."""
        for ev in self.sudo().exists():
            fix = {}
            scope = ev.tp_schedule_scope
            if ev.tp_room_id and scope != "internal":
                scope = fix["tp_schedule_scope"] = "internal"
            if scope and CATEGORIES.get(ev.tp_schedule_category, ("",))[0] != scope:
                fix["tp_schedule_category"] = DEFAULT_CATEGORY[scope]
            if scope and not ev.tp_in_app_meeting:
                fix["tp_in_app_meeting"] = True
            if scope == "external" and (ev.tp_external_location or False) != (ev.location or False):
                if "location" in vals and "tp_external_location" not in vals:
                    fix["tp_external_location"] = ev.location or False
                else:
                    fix["location"] = ev.tp_external_location or False
            elif scope == "internal" and ev.tp_external_location:
                fix["tp_external_location"] = False
            if fix:
                ev.with_context(tp_sched_nested=_NESTED, dont_notify=True).write(fix)

    # ------------------------------------------------------------------
    # CRUD wrappers: one snapshot before, one after, then tasks + notices
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        prepared = [self._tp_sched_normalize_create(dict(vals)) for vals in vals_list]
        if self.env.context.get("tp_sched_nested") is _NESTED:
            return super().create(prepared)
        pending_ctx = self.env.context.get("tp_sched_pending_atts")
        pending_files = (
            pending_ctx[1]
            if isinstance(pending_ctx, tuple) and len(pending_ctx) == 2 and pending_ctx[0] is _PENDING_ATTS
            else None
        )
        nested = self.with_context(tp_sched_nested=_NESTED, tp_sched_pending_atts=None)
        events = super(CalendarEventSchedule, nested).create(prepared).with_env(self.env)
        # Values may also arrive through `default_*` context keys, unseen by the normalization.
        events.filtered("tp_room_id")._tp_sched_fix_after_write({})
        if pending_files and events:
            events[:1]._tp_sched_attach_validated(pending_files)
        family = events._tp_sched_family()
        family._tp_sched_after_change({})
        return events

    def write(self, vals):
        if self.env.context.get("tp_sched_nested") is _NESTED or not (SCHEDULE_WATCH_FIELDS & set(vals)):
            return super().write(vals)
        vals = dict(vals)
        if "tp_room_id" in vals and "tp_schedule_scope" not in vals:
            if vals["tp_room_id"]:
                vals["tp_schedule_scope"] = "internal"
            else:
                # Removing the room turns a booking into an ordinary calendar entry.
                losing = self.sudo().filtered(lambda e: e.tp_schedule_scope == "internal").with_env(self.env)
                if losing and losing != self:
                    return losing.write(vals) and (self - losing).write(vals)
                if losing:
                    vals.update(tp_schedule_scope=False, tp_schedule_category=False)
        if vals.get("tp_schedule_scope") == "external":
            vals.update(tp_room_id=False, tp_room_booking_state="none")
        family = self._tp_sched_family()
        before = family._tp_sched_snapshot()
        res = super(CalendarEventSchedule, self.with_context(tp_sched_nested=_NESTED)).write(vals)
        self._tp_sched_fix_after_write(vals)
        (family | self)._tp_sched_family()._tp_sched_after_change(before)
        return res

    def unlink(self):
        if self.env.context.get("tp_sched_nested") is _NESTED:
            self._tp_sched_archive_tasks()
            return super().unlink()
        before = self._tp_sched_snapshot()
        self._tp_sched_archive_tasks()
        res = super(CalendarEventSchedule, self.with_context(tp_sched_nested=_NESTED)).unlink()
        self._tp_sched_send_notices(before, {eid: dict(snap, on=False, gone=True) for eid, snap in before.items()})
        if any(snap["scope"] for snap in before.values()):
            self._tp_sched_queue_board_bus()
        return res

    def action_mass_deletion(self, recurrence_update_setting):
        """Deleting (part of) a series detaches its rows first: compare as a whole, tell people once."""
        if self.env.context.get("tp_sched_nested") is _NESTED:
            return super().action_mass_deletion(recurrence_update_setting)
        before = self._tp_sched_family()._tp_sched_snapshot()
        res = super(CalendarEventSchedule, self.with_context(tp_sched_nested=_NESTED)).action_mass_deletion(
            recurrence_update_setting,
        )
        kept = set(self.browse(before).exists().ids)
        before = {eid: snap for eid, snap in before.items() if eid not in kept}
        self._tp_sched_send_notices(before, {eid: dict(snap, on=False, gone=True) for eid, snap in before.items()})
        if any(snap["scope"] for snap in before.values()):
            self._tp_sched_queue_board_bus()
        return res

    # ------------------------------------------------------------------
    # Snapshots
    # ------------------------------------------------------------------
    _TP_SCHED_READ_FIELDS = (
        "name", "privacy", "user_id", "create_uid", "partner_ids", "calendar_id", "allday", "active",
        "recurrency", "recurrence_id", "write_date", "tp_room_id", "tp_room_booking_state",
        "tp_booking_start", "tp_booking_stop", "location", "notes",
        "tp_schedule_scope", "tp_schedule_category", "tp_external_location", "tp_partner_unit_id",
        "tp_partner_unit_name", "tp_host_employee_id", "tp_preparation_note", "tp_manual_completed_at",
        "tp_schedule_cancelled", "tp_invited_employee_ids", "tp_invite_selection_json", "attendee_ids",
        "tp_gcal_event_id", "tp_gcal_sync_state", "tp_gcal_last_sync", "tp_gcal_last_error", "tp_gcal_recipient_count",
    )

    def _tp_sched_prefetch(self):
        """Superuser records with every schedule field already cached (see `_tp_sudo_prefetch`)."""
        recs = self.sudo()
        fnames = list(self._TP_SCHED_READ_FIELDS)
        recs.flush_recordset(fnames)
        recs.invalidate_recordset(fnames)
        recs.fetch(fnames)
        return recs

    def _tp_sched_family(self):
        """These events plus the other occurrences of their series (a series write replaces rows)."""
        alive = self.exists()
        series = alive.sudo().recurrence_id
        if not series:
            return alive
        siblings = self.sudo().with_context(active_test=False).search([("recurrence_id", "in", series.ids)])
        return alive | siblings.with_env(self.env)

    def _tp_sched_host_user(self):
        self.ensure_one()
        user = self.tp_host_employee_id.user_id
        return user if user and user.active and not user.share else self.env["res.users"]

    def _tp_sched_member_users(self):
        """Active internal accounts taking part (participants + host), one per person."""
        self.ensure_one()
        users = self.env["res.users"]
        for partner in self.partner_ids:
            users |= partner.user_ids.filtered(lambda u: u.active and not u.share)[:1]
        return users | self._tp_sched_host_user()

    def _tp_sched_place(self):
        """Room or place text for people allowed to see the event."""
        self.ensure_one()
        if self.tp_schedule_scope == "internal":
            room = self.tp_room_id
            return f"{room.name} ({room.location})" if room.location else (room.name or "")
        return self.tp_external_location or NO_PLACE_LABEL

    def _tp_sched_host_name(self):
        self.ensure_one()
        return self.tp_host_employee_id.name or self.user_id.name or self.create_uid.name or ""

    def _tp_sched_snapshot(self):
        out = {}
        prefetched = self.with_context(active_test=False)._tp_sched_prefetch()
        att_map = prefetched._tp_sched_attachments_map(include_rows=False) if prefetched else {}
        for ev in prefetched:
            scope = ev.tp_schedule_scope
            snap = {"scope": scope, "on": False, "active": bool(ev.active), "members": {}, "tasks": set(), "series": 0}
            out[ev.id] = snap
            if not scope or not ev.tp_booking_start or not ev.tp_booking_stop:
                continue
            members = ev._tp_sched_member_users()
            declined = ev.attendee_ids.filtered(lambda a: a.state == "declined").partner_id
            att_counts = att_map.get(ev.id) or {}
            snap.update(
                on=bool(ev.active and not ev.tp_schedule_cancelled),
                start=ev.tp_booking_start,
                stop=ev.tp_booking_stop,
                allday=bool(ev.allday),
                members={u.id: u.partner_id.id for u in members},
                tasks={u.id for u in members if u.partner_id not in declined},
                series=ev.recurrence_id.id if ev.recurrency else 0,
                title=ev.name or "",
                private=ev.effective_privacy == "private",
                place=ev._tp_sched_place(),
                host=ev._tp_sched_host_name(),
                creator=(ev.user_id or ev.create_uid).name or "",
                organizer=(ev.user_id or ev.create_uid).id,
                pre_att_count=att_counts.get("pre_count", 0),
                post_att_count=att_counts.get("post_count", 0),
            )
        return out

    def _tp_sched_after_change(self, before):
        """Bring tasks, notices and open screens in line with the committed state of these events."""
        alive = self.exists()
        after = alive._tp_sched_snapshot()
        moved = alive.filtered(
            lambda e: e.id in before and after[e.id]["on"] and before[e.id].get("start")
            and (before[e.id]["start"], before[e.id]["stop"]) != (after[e.id]["start"], after[e.id]["stop"]),
        ).sudo()
        reopened = moved.filtered("tp_manual_completed_at")
        if reopened:
            reopened.with_context(tp_sched_nested=_NESTED, dont_notify=True).write({"tp_manual_completed_at": False})
        if not any(s["scope"] for s in after.values()) and not any(s["scope"] for s in before.values()):
            return
        alive._tp_sync_schedule_member_tasks(before, after)
        self._tp_sched_send_notices(before, after)
        self._tp_sched_queue_board_bus()

    # ------------------------------------------------------------------
    # Member tasks (Việc cá nhân)
    # ------------------------------------------------------------------
    @api.model
    def _tp_sched_task_env(self):
        """Superuser task env without inherited defaults, tracking, followers or assignment mails.

        The superuser matters: native `create` of a private task adds the current user to
        `user_ids`, which would put the organizer on every member's task.
        """
        ctx = {
            "lang": self.env.context.get("lang"),
            "tz": self.env.context.get("tz"),
            "active_test": False,
            "tracking_disable": True,
            "mail_create_nolog": True,
            "mail_create_nosubscribe": True,
            "mail_auto_subscribe_no_notify": True,
            "mail_notrack": True,
        }
        return self.env(user=SUPERUSER_ID, su=True, context=ctx)["project.task"]

    def _tp_sched_archive_tasks(self):
        if not self.ids:
            return
        tasks = self._tp_sched_task_env().search([("tp_calendar_event_id", "in", self.ids), ("active", "=", True)])
        if tasks:
            tasks.write({"active": False})

    def _tp_sync_schedule_member_tasks(self, before=None, after=None):
        """Exactly one personal task per joined account; header follows the event, content is the member's.

        Only title, deadline and assigner are written on an existing task, so notes, checklist,
        files, stage and completion of the member are never touched.
        """
        before = before or {}
        after = after if after is not None else self._tp_sched_snapshot()
        if not after:
            return
        Task = self._tp_sched_task_env()
        by_event = {}
        for task in Task.search([("tp_calendar_event_id", "in", list(after))]):
            by_event.setdefault(task.tp_calendar_event_id.id, {})[task.tp_schedule_member_uid.id] = task
        now = fields.Datetime.now()
        horizon = now + timedelta(days=SERIES_TASK_HORIZON_DAYS)
        to_create = []
        for eid, snap in after.items():
            tasks = by_event.get(eid, {})
            wanted = snap["tasks"] if snap["on"] else set()
            stale = Task.browse([t.id for uid, t in tasks.items() if uid not in wanted and t.active])
            if stale:
                stale.write({"active": False})
            if not wanted:
                continue
            header = {
                "name": f"{TASK_PREFIX[snap['scope']]} {snap['title']}".strip(),
                "date_deadline": snap["stop"],
                "tp_assigner_user_id": snap["organizer"],
            }
            linked = Task.browse([tasks[uid].id for uid in wanted if uid in tasks])
            outdated = linked.filtered(
                lambda t, h=header: (t.name, t.date_deadline, t.tp_assigner_user_id.id)
                != (h["name"], h["date_deadline"], h["tp_assigner_user_id"]),
            )
            if outdated:
                outdated.write(header)
            prev = before.get(eid) or {}
            already = prev["tasks"] if prev.get("on") else set()
            # Restore only for people who (re)join: a task the member archived stays archived.
            back = linked.filtered(lambda t, done=already: not t.active and t.tp_schedule_member_uid.id not in done)
            if back:
                back.write({"active": True})
            if snap["stop"] <= now or (snap["series"] and snap["start"] > horizon):
                continue
            to_create += [
                dict(
                    header,
                    user_ids=[fields.Command.set([uid])],
                    project_id=False,
                    tp_source_kind="meeting",
                    tp_calendar_event_id=eid,
                    tp_schedule_member_uid=uid,
                )
                for uid in sorted(wanted - set(tasks))
            ]
        if to_create:
            Task.create(to_create)

    @api.model
    def _tp_sched_top_up_my_tasks(self):
        """Create my missing tasks for series occurrences that just entered the horizon."""
        now = fields.Datetime.now()
        events = self.sudo().search(
            [
                ("tp_schedule_scope", "!=", False),
                ("tp_schedule_cancelled", "=", False),
                ("recurrency", "=", True),
                ("partner_ids", "in", [self.env.user.partner_id.id]),
                ("tp_booking_stop", ">", now),
                ("tp_booking_start", "<=", now + timedelta(days=SERIES_TASK_HORIZON_DAYS)),
            ],
        )
        if not events:
            return
        have = self._tp_sched_task_env().search(
            [("tp_calendar_event_id", "in", events.ids), ("tp_schedule_member_uid", "=", self.env.uid)],
        ).tp_calendar_event_id
        missing = events - have.with_env(events.env)
        if missing:
            snapshot = missing._tp_sched_snapshot()
            missing._tp_sync_schedule_member_tasks(snapshot, snapshot)

    # ------------------------------------------------------------------
    # Inbox notices + realtime
    # ------------------------------------------------------------------
    def _tp_sched_send_notices(self, before, after):
        """Invite / change / removed / cancelled notices, once per series, never to the actor."""
        if self.env.uid == SUPERUSER_ID:
            return  # migrations, crons and data scripts do not speak for a person
        now = fields.Datetime.now()
        me = self.env.user.partner_id.id
        done = set()
        # A series rewrite replaces its occurrences: compare the new rows with the former series.
        series = {s["series"]: s for s in before.values() if s["on"] and s["series"]}
        for eid in sorted(after, key=lambda i: (after[i].get("start") or now, i)):
            new = after[eid]
            old = before.get(eid) or series.get(new["series"]) or {"on": False, "members": {}}
            groups = []
            if new["on"] and not old["on"]:
                groups.append(("invite", set(new["members"].values()), new))
            elif new["on"]:
                joined = set(new["members"].values())
                known = set(old["members"].values())
                groups.append(("invite", joined - known, new))
                groups.append(("removed", known - joined, new))
                if (old["start"], old["stop"], old["place"]) != (new["start"], new["stop"], new["place"]):
                    groups.append(("update", joined & known, new))
            elif old["on"] and not (new.get("active") and not new["scope"]):
                # Losing the room keeps the meeting alive as a normal calendar entry: not a cancellation.
                groups.append(("cancel", set(old["members"].values()), old))
            for kind, pids, snap in groups:
                pids.discard(me)
                if not pids or max(snap["stop"], old.get("stop") or snap["stop"]) <= now:
                    continue
                if snap["series"]:
                    key = (snap["series"], kind)
                    if key in done:
                        continue
                    done.add(key)
                self._tp_sched_notify(eid, kind, sorted(pids), snap, old if kind == "update" else None)

    @api.model
    def _tp_sched_notify(self, event_id, kind, partner_ids, snap, old=None):
        tz = _user_tz(self.env)
        scope = snap["scope"]
        prefix = f"[{NOTICE_PREFIX[scope]}]"
        # Content of a private meeting stays in the calendar; the notice only tells when.
        title = "Lịch riêng tư" if snap["private"] else snap["title"]
        lead = {
            "invite": "",
            "update": "Thay đổi thời gian/địa điểm: ",
            "removed": "Cập nhật thành phần: ",
            "cancel": "Đã hủy: ",
        }[kind]
        who = self.env.user.name
        intro = {
            "invite": self.env._("%(who)s mời bạn tham gia “%(name)s”.", who=who, name=title),
            "update": self.env._("%(who)s đã thay đổi lịch “%(name)s”.", who=who, name=title),
            "removed": self.env._("%(who)s đã cập nhật thành phần, bạn không còn trong lịch “%(name)s”.", who=who, name=title),
            "cancel": self.env._("%(who)s đã hủy lịch “%(name)s”.", who=who, name=title),
        }[kind]
        slot = _fmt_slot(snap["start"], snap["stop"], tz, snap["allday"])
        rows = [("Thời gian", slot)]
        if not snap["private"]:
            rows.append(("Phòng họp" if scope == "internal" else "Địa điểm", snap["place"]))
            rows.append(("Chủ trì" if scope == "internal" else "Chủ trì / Trưởng đoàn", snap["host"]))
            rows.append(("Người tạo", snap["creator"]))
        if old and (old["start"], old["stop"]) != (snap["start"], snap["stop"]):
            rows.insert(1, ("Thời gian cũ", _fmt_slot(old["start"], old["stop"], tz, old["allday"])))
        if old and old["place"] != snap["place"] and not snap["private"]:
            rows.append(("Địa điểm cũ", old["place"]))
        if snap["series"]:
            rows.append(("Lặp lại", "Lịch lặp theo chuỗi, xem các buổi trong Lịch làm việc"))
        pre_att_count = int(snap.get("pre_att_count") or 0)
        if kind == "invite" and pre_att_count and not snap["private"]:
            rows.append(("Tài liệu", f"📎 Đính kèm {pre_att_count} tài liệu chuẩn bị cuộc họp"))
        url = f"{SCHEDULE_URL}/{event_id}"
        body = Markup("<p>%s</p>") % intro
        body += Markup("").join(Markup("<p>%s: <strong>%s</strong></p>") % row for row in rows if row[1])
        if kind != "removed":
            body += Markup('<p><a href="%s">Xem lịch</a></p>') % url
        self.env.user.partner_id.sudo().with_context(
            tp_force_inbox=True,
            no_mail_to_attendees=True,
            mail_notify_force_send=False,
            mail_create_nosubscribe=True,
        ).message_notify(
            partner_ids=partner_ids,
            subject=f"{prefix} {lead}{title}",
            body=body,
            subtype_xmlid="mail.mt_comment",
        )
        self._tp_sched_queue_toast(
            partner_ids,
            {
                "event_id": event_id if kind != "removed" else 0,
                "kind": kind,
                "scope": scope,
                "title": f"{prefix} {lead}{title}",
                "message": " · ".join(filter(None, [slot, "" if snap["private"] else snap["place"]])),
            },
        )

    def _tp_sched_postcommit(self, key, factory, send):
        """Collect data for one realtime message, sent on its own cursor after the commit."""
        store = self.env.cr.postcommit.data
        if key in store:
            return store[key]
        data = store[key] = factory()
        registry = self.env.registry

        def _flush():
            try:
                with registry.cursor() as cr:
                    send(api.Environment(cr, SUPERUSER_ID, {}), data)
            except Exception:  # noqa: BLE001 - the save is committed; screens still poll
                _logger.warning("Schedule realtime message %s not sent", key, exc_info=True)

        self.env.cr.postcommit.add(_flush)
        return data

    @api.model
    def _tp_sched_queue_toast(self, partner_ids, payload):
        def send(benv, items):
            for pids, data in items:
                for partner in benv["res.partner"].browse(pids).exists():
                    partner._bus_send(SCHEDULE_NOTICE_TYPE, data)

        self._tp_sched_postcommit("tp_sched_toasts", list, send).append((list(partner_ids), payload))

    @api.model
    def _tp_sched_queue_board_bus(self):
        """Ask every open schedule screen to refresh; carries no content, so nothing private leaks."""

        def send(benv, _data):
            group = benv.ref("base.group_user", raise_if_not_found=False)
            if group:
                benv["bus.bus"]._sendone(group, SCHEDULE_BUS_TYPE, {"at": fields.Datetime.now().isoformat()})

        self._tp_sched_postcommit("tp_sched_board", dict, send)

    # ------------------------------------------------------------------
    # Status
    # ------------------------------------------------------------------
    def _tp_sched_status(self, now=None):
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.tp_schedule_cancelled or not self.active:
            return "cancelled"
        if self.tp_manual_completed_at or self.tp_booking_stop <= now:
            return "completed"
        return "upcoming" if now < self.tp_booking_start else "ongoing"

    @api.model
    def _tp_sched_status_label(self, scope, status):
        if status == "ongoing" and scope == "external":
            return "Đang công tác · Đang họp"
        return STATUS_LABELS[status]

    @api.model
    def _tp_sched_status_domain(self, status, now):
        base = Domain("tp_schedule_scope", "!=", False)
        if status == "cancelled":
            return base & Domain("tp_schedule_cancelled", "=", True)
        base &= Domain("active", "=", True) & Domain("tp_schedule_cancelled", "=", False)
        manual = Domain("tp_manual_completed_at", "!=", False)
        if status == "completed":
            return base & (manual | Domain("tp_booking_stop", "<=", now))
        base &= ~manual
        if status == "upcoming":
            return base & Domain("tp_booking_start", ">", now)
        return base & Domain("tp_booking_start", "<=", now) & Domain("tp_booking_stop", ">", now)

    # ------------------------------------------------------------------
    # Form payload shared by both scopes (used by `tp_save_calendar_event`)
    # ------------------------------------------------------------------
    @api.model
    def _tp_sched_parse_form(self, raw, existing):
        """Validate the ``schedule`` part of a save.

        Returns (values, host partner id, host employee id). Without that part (dialog of
        "Lịch làm việc") the stored values stay and the current host remains a participant.
        """
        if not isinstance(raw, dict):
            host = existing.sudo().tp_host_employee_id if existing else self.env["hr.employee"].sudo()
            return {}, self._tp_sched_host_partner_id(host), host.id or 0
        env = self.env
        scope = raw.get("scope")
        if scope not in SCOPE_LABELS:
            raise ValidationError(env._("Vui lòng chọn lịch trong công ty hoặc ngoài công ty."))
        category = raw.get("category") or DEFAULT_CATEGORY[scope]
        if CATEGORIES.get(category, ("",))[0] != scope:
            raise ValidationError(env._("Loại hình lịch không khớp với phạm vi đã chọn."))
        host = env["hr.employee"].sudo()
        host_id = int(raw.get("host_employee_id") or 0)
        if host_id:
            host = host.browse(host_id).exists()
            if not host or not host.active or host.company_id not in env.companies:
                raise ValidationError(env._("Người chủ trì đã chọn không còn làm việc hoặc không thuộc công ty."))
        values = {
            "tp_schedule_scope": scope,
            "tp_schedule_category": category,
            "tp_host_employee_id": host.id or False,
            "tp_preparation_note": _clean_text(raw.get("preparation_note"), 4000, "Nội dung chuẩn bị", env) or False,
            "tp_external_location": False,
            "tp_partner_unit_id": False,
            "tp_partner_unit_name": False,
        }
        if scope == "external":
            unit = env["res.partner"]
            unit_id = int(raw.get("partner_unit_id") or 0)
            if unit_id:
                unit = unit.browse(unit_id).exists()
                if not unit:
                    raise ValidationError(env._("Đơn vị / đối tác đã chọn không còn tồn tại."))
                unit.check_access("read")
            values.update(
                tp_external_location=_clean_text(raw.get("external_location"), 250, "Địa điểm", env) or False,
                tp_partner_unit_id=unit.id or False,
                tp_partner_unit_name=(
                    unit.display_name if unit else _clean_text(raw.get("partner_unit_name"), 250, "Tên đơn vị", env)
                ) or False,
            )
        return values, self._tp_sched_host_partner_id(host), host.id or 0

    @api.model
    def _tp_sched_host_partner_id(self, host):
        return self._tp_serialize_participant_employee(host)["partner_id"] if host else 0

    @api.model
    def _tp_sched_my_employee(self):
        return self.env["hr.employee"].sudo().search(
            [("user_id", "=", self.env.uid), ("active", "=", True), ("company_id", "in", self.env.companies.ids)],
            order="id asc", limit=1,
        )

    # ------------------------------------------------------------------
    # Public RPCs: save / cancel / complete
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_save(self, vals, operation_token=""):
        """Save one schedule of either scope. Internal goes through the locked room booking."""
        self.env["res.users"]._tp_require_internal_caller()
        vals = dict(vals or {})
        raw_attachments = vals.pop("attachments", None)
        validated_atts = (
            self._tp_sched_validate_upload_batch(raw_attachments)
            if isinstance(raw_attachments, list) and raw_attachments
            else []
        )
        schedule = dict(vals.get("schedule") or {})
        scope = schedule.get("scope")
        event_id = int(vals.get("event_id") or 0)
        if scope == "internal":
            room_model = self.env["tp.meeting.room"]
            if not event_id and validated_atts:
                room_model = room_model.with_context(tp_sched_pending_atts=(_PENDING_ATTS, validated_atts))
            res = room_model.tp_room_book(vals, operation_token)
            if res.get("ok") and event_id and validated_atts:
                saved_in = self.browse(res["event"]["id"]).exists()
                if saved_in and saved_in._tp_can_manage_schedule_attachments():
                    saved_in._tp_sched_attach_validated(validated_atts)
                    post_names = [a["name"] for a in validated_atts if a["stage"] == "post_meeting"]
                    if post_names:
                        saved_in._tp_sched_notify_post_docs(post_names)
                    self._tp_sched_queue_board_bus()
            return res
        if scope != "external":
            raise ValidationError(self.env._("Vui lòng chọn lịch trong công ty hoặc ngoài công ty."))
        title = _clean_text(vals.get("title"), MAX_TITLE, "Tiêu đề", self.env)
        if not title:
            raise ValidationError(self.env._("Vui lòng nhập nội dung họp / công tác."))
        start_local, stop_local = self._tp_sched_parse_external_slot(vals)
        existing = self.browse(event_id).exists() if event_id else self
        if event_id and not existing:
            raise MissingError(self.env._("Lịch không còn tồn tại, có thể đã bị hủy."))
        if existing and not existing._tp_can_modify_event():
            raise AccessError(self.env._("Bạn không có quyền sửa lịch của người chủ trì."))
        category = schedule.get("category") or DEFAULT_CATEGORY["external"]
        fmt = "%Y-%m-%dT%H:%M"
        payload = {
            "name": title,
            "allday": False,
            "start_iso": start_local.strftime(fmt),
            "stop_iso": stop_local.strftime(fmt),
            "partner_ids": [int(p) for p in (vals.get("partner_ids") or []) if str(p).isdigit()],
            "notes": str(vals.get("notes") or ""),
            "privacy": str(vals.get("privacy") or (existing.privacy if existing else "") or "public"),
            "show_as": "busy",
            "alarm_ids": [int(a) for a in (vals.get("alarm_ids") or []) if str(a).isdigit()],
            "event_kind": EXTERNAL_EVENT_KIND.get(category, "meeting"),
            "location": str(schedule.get("external_location") or "").strip(),
            "room_id": 0,
            "in_app_meeting": True,
            "schedule": schedule,
        }
        if isinstance(vals.get("participant_selection"), dict):
            payload["participant_selection"] = vals["participant_selection"]
            payload["participant_digest"] = str(vals.get("participant_digest") or "")
        if existing:
            payload["expected_write_date"] = str(vals.get("expected_write_date") or "")
            payload["recurrence_update"] = "self_only"
        save_model = self.with_context(tp_sched_pending_atts=(_PENDING_ATTS, validated_atts)) if (not existing and validated_atts) else self
        card = save_model.tp_save_calendar_event(existing.id if existing else 0, payload, operation_token)
        saved = self.browse(card["id"])
        if not saved.active:
            raise ValidationError(self.env._("Lần đặt trước đã bị hủy. Vui lòng tải lại lịch trước khi đặt mới."))
        if existing and validated_atts and saved._tp_can_manage_schedule_attachments():
            saved._tp_sched_attach_validated(validated_atts)
            post_names = [a["name"] for a in validated_atts if a["stage"] == "post_meeting"]
            if post_names:
                saved._tp_sched_notify_post_docs(post_names)
            self._tp_sched_queue_board_bus()
        return {
            "ok": True,
            "event": card,
            "summary": {
                "date": start_local.date().isoformat(),
                "range_label": _fmt_slot(saved.tp_booking_start, saved.tp_booking_stop, _user_tz(self.env)),
                "place": saved.sudo()._tp_sched_place(),
            },
        }

    @api.model
    def _tp_sched_parse_external_slot(self, vals):
        tz = _user_tz(self.env)

        def parse(day, clock, label):
            try:
                return datetime.strptime(f"{str(day or '')[:10]} {str(clock or '')[:5]}", "%Y-%m-%d %H:%M")
            except ValueError as exc:
                raise ValidationError(self.env._("Vui lòng chọn ngày và giờ %s hợp lệ (24 giờ).", label)) from exc

        start = parse(vals.get("date"), vals.get("start_time"), "bắt đầu").replace(tzinfo=tz)
        if vals.get("stop_date"):
            stop = parse(vals.get("stop_date"), vals.get("stop_time"), "kết thúc").replace(tzinfo=tz)
        else:
            try:
                duration = int(vals.get("duration_minutes") or 0)
            except (TypeError, ValueError) as exc:
                raise ValidationError(self.env._("Thời lượng phải là số phút.")) from exc
            stop = (start.astimezone(ZoneInfo("UTC")) + timedelta(minutes=duration)).astimezone(tz)
        if stop <= start:
            raise ValidationError(self.env._("Thời gian kết thúc phải sau thời gian bắt đầu."))
        if stop - start > timedelta(days=MAX_EXTERNAL_DAYS):
            raise ValidationError(self.env._("Một lịch công tác kéo dài tối đa %s ngày.", MAX_EXTERNAL_DAYS))
        return start, stop

    def _tp_sched_editable(self, event_id, expected_write_date, denied):
        ev = self.with_context(active_test=False).browse(int(event_id or 0)).exists()
        if not ev:
            raise MissingError(self.env._("Lịch họp không còn tồn tại, có thể đã được hủy trước đó."))
        if not ev._tp_can_modify_event():
            raise AccessError(denied)
        current = ev._tp_write_date_token()
        if ev.active and expected_write_date and current and str(expected_write_date).strip() != current:
            raise ValidationError(self.env._("Lịch họp vừa được cập nhật ở nơi khác. Vui lòng tải lại trước khi thao tác."))
        return ev

    @api.model
    def tp_schedule_cancel(self, event_id, expected_write_date=""):
        """Archive the schedule: history kept, room released, members told, their tasks archived."""
        self.env["res.users"]._tp_require_internal_caller()
        ev = self._tp_sched_editable(
            event_id, expected_write_date, self.env._("Chỉ người chủ trì mới được hủy lịch họp này."),
        )
        if ev.active:
            ev.with_context(no_mail_to_attendees=True).write({"active": False})
        return {"ok": True, "event_id": ev.id}

    @api.model
    def tp_schedule_set_completed(self, event_id, done=True, expected_write_date=""):
        """Mark a running schedule as finished early, or reopen it before its planned end."""
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.browse(int(event_id or 0)).exists()
        host_user = ev.sudo()._tp_sched_host_user() if ev else self.env["res.users"]
        if ev and host_user != self.env.user:
            self._tp_sched_editable(
                event_id, expected_write_date, self.env._("Chỉ người chủ trì hoặc người tạo mới được kết thúc lịch này."),
            )
        if not ev or not ev.sudo().tp_schedule_scope or not ev.active:
            raise ValidationError(self.env._("Lịch này không còn hiệu lực."))
        ev_su = ev.sudo()
        if done and ev_su._tp_sched_status() == "upcoming":
            raise ValidationError(self.env._("Lịch chưa bắt đầu nên chưa thể ghi nhận hoàn thành."))
        if bool(ev_su.tp_manual_completed_at) != bool(done):
            # Only this one field, after the role check above: the host may not own the event.
            ev_su.with_context(dont_notify=True, no_mail_to_attendees=True).write(
                {"tp_manual_completed_at": fields.Datetime.now() if done else False},
            )
        return {"ok": True, "event_id": ev.id, "status": ev_su._tp_sched_status()}

    @api.model
    def _tp_sched_selection_label(self, event):
        """Official wording of who attends: whole company, departments, then named people."""
        try:
            sel = json.loads(event.tp_invite_selection_json or "{}")
        except ValueError:
            sel = {}
        if sel.get("mode") == "company":
            return ["Toàn thể công ty"]
        names = []
        if sel.get("department_ids"):
            names += [d.name for d in self.env["hr.department"].sudo().browse(sel["department_ids"]).exists()]
        if sel.get("employee_ids"):
            Emp = self.env["hr.employee"].sudo().with_context(active_test=False)
            names += [e.name for e in Emp.browse(sel["employee_ids"]).exists()]
        return names


class CalendarAttendeeSchedule(models.Model):
    _inherit = "calendar.attendee"

    def write(self, vals):
        """Declining an invitation archives my linked task; accepting again brings it back."""
        if "state" not in vals or self.env.context.get("tp_sched_nested") is _NESTED:
            return super().write(vals)
        events = self.event_id.sudo().filtered("tp_schedule_scope")
        before = events._tp_sched_snapshot()
        res = super().write(vals)
        if events:
            events._tp_sync_schedule_member_tasks(before)
        return res
