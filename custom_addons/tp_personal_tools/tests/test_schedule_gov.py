# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""MEETING-SCHEDULE-GOV-001 — two scopes, member tasks, notices, dashboard numbers, privacy, Excel.

Two real connections booking one room are covered by `scripts/tests/room_booking_concurrency.py`.
"""

import io
import zipfile
from datetime import datetime, timedelta

from psycopg2 import IntegrityError

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tools import mute_logger

DAY = "2027-05-12"  # Wednesday, ISO week 19 (10/05 - 16/05)
NEXT = "2027-05-13"


@tagged("post_install", "-at_install", "tp_personal_tools")
class TestScheduleGov(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        Dept = cls.env["hr.department"].sudo()
        cls.dept_a = Dept.create({"name": "Phòng GOV Kỹ thuật", "company_id": cls.company.id})
        cls.dept_b = Dept.create({"name": "Phòng GOV Kinh doanh", "company_id": cls.company.id})

        def mk(login, name, code, dept):
            user = Users.create({
                "name": name, "login": login, "email": login, "tz": "Asia/Ho_Chi_Minh", "notification_type": "email",
                "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
            })
            emp = cls.env["hr.employee"].sudo().create({
                "name": name, "tp_employee_code": code, "company_id": cls.company.id, "department_id": dept.id,
                "user_id": user.id, "work_contact_id": user.partner_id.id,
            })
            return user, emp

        cls.org, cls.org_emp = mk("gov.org@tanphat.test", "Thư ký GOV", "TP901", cls.dept_a)
        cls.host, cls.host_emp = mk("gov.host@tanphat.test", "Giám đốc GOV", "TP902", cls.dept_a)
        cls.m1, cls.m1_emp = mk("gov.m1@tanphat.test", "Thành viên GOV Một", "TP903", cls.dept_a)
        cls.m2, cls.m2_emp = mk("gov.m2@tanphat.test", "Thành viên GOV Hai", "TP904", cls.dept_b)
        cls.m3, cls.m3_emp = mk("gov.m3@tanphat.test", "Thành viên GOV Ba", "TP905", cls.dept_b)
        cls.outsider, cls.outsider_emp = mk("gov.out@tanphat.test", "Người ngoài GOV", "TP906", cls.dept_b)
        Room = cls.env["tp.meeting.room"].sudo()
        cls.room_a = Room.create({"code": "GOV-A", "name": "Phòng GOV A", "capacity": 10, "location": "Tầng 2"})
        cls.room_b = Room.create({"code": "GOV-B", "name": "Phòng GOV B", "capacity": 20, "location": "Tầng 3"})

    # ------------------------------------------------------------------ helpers
    def _event(self, user):
        return self.env["calendar.event"].with_user(user)

    def _save(self, scope, start="09:00", minutes=90, day=DAY, user=None, title="Lịch GOV", members=(), room=None,
              token="", host=None, **extra):
        schedule = {"scope": scope, "host_employee_id": host.id if host else 0}
        schedule.update(extra.pop("schedule", {}))
        vals = {"title": title, "date": day, "start_time": start, "duration_minutes": minutes, "schedule": schedule}
        if scope == "internal":
            vals["room_id"] = (room or self.room_a).id
        if members is not None:
            vals["participant_selection"] = {"mode": "individual", "employee_ids": [m.id for m in members]}
        vals.update(extra)
        return self._event(user or self.org).tp_schedule_save(vals, token)

    def _ok(self, res):
        self.assertTrue(res["ok"], res)
        return self.env["calendar.event"].browse(res["event"]["id"])

    def _tasks(self, event, active=None):
        dom = [("tp_calendar_event_id", "=", event.id)]
        if active is not None:
            dom.append(("active", "=", active))
        return self.env["project.task"].sudo().with_context(active_test=False).search(dom)

    def _inbox(self, user):
        return self.env["mail.notification"].sudo().search(
            [("res_partner_id", "=", user.partner_id.id), ("notification_type", "=", "inbox")],
        ).mail_message_id.sorted("id")

    def _dashboard(self, user, **params):
        return self._event(user).tp_schedule_dashboard(dict({"period": "day", "date": DAY}, **params))

    def _mine(self, data):
        return [i for i in data["items"] if "GOV" in i["title"]]

    # ------------------------------------------------------------------ T1 room lock
    def test_t1_internal_overlap_is_blocked_with_suggestions(self):
        first = self._ok(self._save("internal", "09:00", 90))
        self.assertEqual((first.tp_schedule_scope, first.tp_room_booking_state), ("internal", "confirmed"))
        res = self._save("internal", "09:30", 90, user=self.m1, title="Họp chen")
        self.assertFalse(res["ok"])
        self.assertEqual(res["conflict"]["room_id"], self.room_a.id)
        self.assertIn(self.room_b.id, [r["room_id"] for r in res["suggestions"]["other_rooms"]])
        self.assertTrue(res["suggestions"]["same_room"])
        self.assertFalse(self.env["calendar.event"].search_count([("name", "=", "Họp chen")]))
        # Touching slot and other room stay free; drag onto a busy slot is refused by the same guard.
        later = self._ok(self._save("internal", "10:30", 60, user=self.m1))
        with self.assertRaises(ValidationError):
            later.with_user(self.m1).write({"start": datetime(2027, 5, 12, 2, 30)})
        with self.assertRaises(ValidationError):
            self._save("internal", room_id=0)

    # ------------------------------------------------------------------ T2 external
    def test_t2_external_needs_no_place_and_never_takes_a_room(self):
        self._ok(self._save("internal", "09:00", 90))
        a = self._ok(self._save("external", "09:00", 90, title="Đi công tác GOV 1"))
        b = self._ok(self._save("external", "09:00", 90, title="Họp khách GOV 2", schedule={
            "external_location": "UBND Tỉnh", "category": "external_client", "partner_unit_name": "Ban QLDA"}))
        self.assertFalse(a.tp_room_id or b.tp_room_id)
        self.assertEqual(a.tp_room_booking_state, "none")
        self.assertFalse(a.tp_external_location or a.location)
        self.assertEqual((b.tp_external_location, b.location), ("UBND Tỉnh", "UBND Tỉnh"))
        self.assertTrue(a.tp_in_app_meeting and b.tp_in_app_meeting)
        items = {i["id"]: i for i in self._dashboard(self.m1)["items"]}
        self.assertEqual(items[a.id]["place"], "Ngoài công ty (Chưa ghi địa điểm cụ thể)")
        self.assertFalse(items[a.id]["has_place"])
        self.assertEqual((items[b.id]["place"], items[b.id]["partner_unit"]), ("UBND Tỉnh", "Ban QLDA"))
        official = self._event(self.m1).tp_schedule_official({"period": "week", "date": DAY})
        rows = [r for d in official["days"] for s in d["sessions"] for r in s["rows"]]
        self.assertIn("UBND Tỉnh", [r["place"] for r in rows])
        # Several days, and the database itself refuses a room on an external schedule.
        trip = self._ok(self._save("external", "08:00", 0, title="Đoàn GOV", stop_date="2027-05-14", stop_time="17:30"))
        self.assertEqual(trip.stop, datetime(2027, 5, 14, 10, 30))
        with self.assertRaises(ValidationError):
            self._save("external", "08:00", 0, stop_date="2027-05-11", stop_time="17:30")
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            self.env.cr.execute("UPDATE calendar_event SET tp_room_id=%s WHERE id=%s", [self.room_a.id, trip.id])

    def test_t2b_switching_scope_releases_and_takes_the_room(self):
        ev = self._ok(self._save("internal", "09:00", 60))
        self._ok(self._save("external", "09:00", 60, event_id=ev.id, schedule={"external_location": "Sở XD"}))
        self.assertFalse(ev.tp_room_id)
        self.assertEqual(ev.tp_schedule_category, "external_client")
        self._ok(self._save("internal", "09:00", 60, user=self.m1))
        self.assertFalse(self._save("internal", "09:00", 60, event_id=ev.id)["ok"])
        self.assertEqual(ev.tp_schedule_scope, "external")
        self._ok(self._save("internal", "09:00", 60, event_id=ev.id, room=self.room_b))
        self.assertEqual((ev.tp_schedule_scope, ev.tp_room_id, ev.tp_external_location), ("internal", self.room_b, False))

    def test_t2c_calendar_dialog_without_schedule_part_keeps_scope_and_host(self):
        """Editing from "Lịch làm việc" (no `schedule` key) must not lose scope, category or host."""
        ev = self._ok(self._save("external", "09:00", 60, host=self.host_emp, members=[self.m1_emp],
                                 schedule={"category": "external_site", "external_location": "Km12"}))
        self._event(self.org).tp_save_calendar_event(ev.id, {
            "name": "Lịch GOV sửa", "start_iso": f"{DAY}T14:00", "stop_iso": f"{DAY}T15:00", "location": "Km15",
            "partner_ids": [self.m1.partner_id.id], "event_kind": "field_trip"})
        self.assertEqual((ev.tp_schedule_scope, ev.tp_schedule_category), ("external", "external_site"))
        self.assertEqual((ev.tp_external_location, ev.tp_host_employee_id.id), ("Km15", self.host_emp.id))
        self.assertIn(self.host.partner_id, ev.partner_ids)

    # ------------------------------------------------------------------ T3 notices + tasks
    def test_t3_members_get_one_notice_and_one_task_each(self):
        Mail = self.env["mail.mail"].sudo()
        mails = Mail.search_count([])
        members = [self.m1_emp, self.m2_emp, self.m3_emp]
        ev = self._ok(self._save("external", "09:00", 90, title="Khảo sát GOV", members=members, host=self.host_emp,
                                 schedule={"external_location": "Cầu Rạch Miễu", "category": "external_site"}))
        for user in (self.m1, self.m2, self.m3, self.host):
            notes = self._inbox(user)
            self.assertEqual(len(notes), 1, user.name)
            self.assertEqual(notes.subject, "[Lịch công tác ngoài công ty] Khảo sát GOV")
            for text in ("Cầu Rạch Miễu", "12/05/2027 09:00 – 10:30", "Giám đốc GOV", "Thư ký GOV",
                         f"/app/van-phong-so/lich-hop-cong-tac/{ev.id}"):
                self.assertIn(text, notes.body)
        self.assertFalse(self._inbox(self.org), "the actor is not notified")
        tasks = self._tasks(ev, True)
        self.assertEqual(sorted(tasks.tp_schedule_member_uid.ids),
                         sorted((self.m1 | self.m2 | self.m3 | self.host | self.org).ids))
        for task in tasks:
            self.assertEqual(task.user_ids, task.tp_schedule_member_uid, "nobody else is added to the task")
            self.assertEqual(task.name, "[Công tác / Ngoài CT] Khảo sát GOV")
            self.assertEqual((task.tp_source_kind, task.tp_assigner_user_id, task.date_deadline),
                             ("meeting", self.org, ev.stop))
            self.assertFalse(task.project_id)

        # The member's own content survives any later change of the schedule.
        Task1 = self.env["project.task"].with_user(self.m1)
        mine = tasks.filtered(lambda t: t.tp_schedule_member_uid == self.m1)
        detail = Task1.tp_get_personal_task_detail(mine.id)
        self.assertEqual(detail["schedule_event"]["event_id"], ev.id)
        self.assertEqual(detail["schedule_event"]["place"], "Cầu Rạch Miễu")
        self.assertFalse(detail["requires_verification"])
        Task1.tp_save_personal_task(mine.id, {
            "note_text": "Mang máy toàn đạc", "checklist": [{"text": "In bản vẽ", "checked": True}, {"text": "Mũ bảo hộ"}],
            "name": "Tên khác", "deadline_iso": "2027-01-01T08:00", "user_ids": [self.m2.id]})
        self.assertEqual((mine.name, mine.date_deadline, mine.user_ids), (tasks[0].name, ev.stop, self.m1))
        # New time + one member removed.
        self._ok(self._save("external", "13:30", 60, title="Khảo sát GOV đổi giờ", event_id=ev.id, host=self.host_emp,
                            members=[self.m1_emp, self.m2_emp],
                            schedule={"external_location": "Cầu Rạch Miễu 2", "category": "external_site"}))
        self.assertEqual(len(self._tasks(ev)), 5, "no duplicates")
        self.assertEqual((mine.name, mine.date_deadline), ("[Công tác / Ngoài CT] Khảo sát GOV đổi giờ", ev.stop))
        detail = Task1.tp_get_personal_task_detail(mine.id)
        self.assertEqual(detail["note_text"], "Mang máy toàn đạc")
        self.assertEqual([(c["text"], c["checked"]) for c in detail["checklist"]], [("In bản vẽ", True), ("Mũ bảo hộ", False)])
        archived = self._tasks(ev, False)
        self.assertEqual(archived.tp_schedule_member_uid, self.m3)
        self.assertIn("Cập nhật thành phần", self._inbox(self.m3)[-1].subject)
        self.assertIn("Cầu Rạch Miễu 2", self._inbox(self.m1)[-1].body)
        self.assertIn("Thời gian cũ", self._inbox(self.m1)[-1].body)
        # One-step completion by the member; joining again restores the same row.
        Task1.tp_toggle_personal_task_done(mine.id, True)
        self.assertEqual((mine.state, mine.tp_exec_report_state), ("1_done", "verified"))
        self._ok(self._save("external", "13:30", 60, title="Khảo sát GOV đổi giờ", event_id=ev.id, host=self.host_emp,
                            members=members, schedule={"external_location": "Cầu Rạch Miễu 2", "category": "external_site"}))
        self.assertEqual((len(self._tasks(ev)), len(self._tasks(ev, True))), (5, 5))
        # Cancel: every task archived, everyone told, history kept.
        self._event(self.org).tp_schedule_cancel(ev.id)
        self.assertFalse(self._tasks(ev, True))
        self.assertFalse(ev.active)
        self.assertTrue(ev.tp_schedule_cancelled)
        for user in (self.m1, self.m2, self.m3, self.host):
            self.assertIn("Đã hủy: Khảo sát GOV", self._inbox(user)[-1].subject)
        self.assertNotIn(ev.id, [i["id"] for i in self._dashboard(self.m1)["items"]])
        cancelled = self._event(self.m1).tp_schedule_mine({"status": "cancelled"})
        self.assertIn(ev.id, [i["id"] for i in cancelled["items"]])
        self.assertEqual(Mail.search_count([]), mails, "no outgoing email at any step")

    def test_t3b_internal_notice_drag_and_resend_token(self):
        res = self._save("internal", "09:00", 60, members=[self.m1_emp], token="gov-token-1")
        ev = self._ok(res)
        self.assertEqual(self._ok(self._save("internal", "09:00", 60, members=[self.m1_emp], token="gov-token-1")), ev)
        note = self._inbox(self.m1)
        self.assertEqual(note.subject, "[Lịch họp nội bộ] Lịch GOV")
        self.assertIn("Phòng GOV A (Tầng 2)", note.body)
        self.assertEqual(self._tasks(ev).filtered(lambda t: t.tp_schedule_member_uid == self.m1).name, "[Họp tại CT] Lịch GOV")
        # Drag in "Lịch làm việc" is a plain write: same tasks, same notice.
        ev.with_user(self.org).write({"start": datetime(2027, 5, 12, 7, 0), "stop": datetime(2027, 5, 12, 8, 0)})
        self.assertIn("Thay đổi thời gian/địa điểm", self._inbox(self.m1)[-1].subject)
        self.assertEqual(set(self._tasks(ev).mapped("date_deadline")), {ev.stop})
        # Changing only the title or the notes tells nobody again.
        count = len(self._inbox(self.m1))
        ev.with_user(self.org).write({"name": "Lịch GOV tên mới"})
        self.assertEqual(len(self._inbox(self.m1)), count)
        self.assertEqual(set(self._tasks(ev).mapped("name")), {"[Họp tại CT] Lịch GOV tên mới"})
        with self.assertRaises(IntegrityError), mute_logger("odoo.sql_db"), self.env.cr.savepoint():
            self._tasks(ev)[:1].copy({"tp_calendar_event_id": ev.id, "tp_schedule_member_uid": self.m1.id})

    def test_t3c_organizer_list_shows_only_their_own_copy(self):
        ev = self._ok(self._save("internal", "09:00", 60, members=[self.m1_emp, self.m2_emp]))
        ws = self.env["project.task"].with_user(self.org).tp_get_personal_workspace({"source_kind": "meeting"})
        mine = [t for t in ws["tasks"] if (t["schedule_event"] or {}).get("event_id") == ev.id]
        self.assertEqual(len(mine), 1)
        self.assertEqual(mine[0]["schedule_event"]["chip"], "Họp tại CT")
        # A member who deletes the task does not get it back on the next edit; declining archives it.
        t1 = self._tasks(ev).filtered(lambda t: t.tp_schedule_member_uid == self.m1)
        self.env["project.task"].with_user(self.m1).tp_delete_personal_task(t1.id)
        ev.with_user(self.org).write({"name": "Đổi tên GOV"})
        self.assertTrue(t1.exists())
        self.assertFalse(t1.active)
        t2 = self._tasks(ev).filtered(lambda t: t.tp_schedule_member_uid == self.m2)
        att = ev.attendee_ids.filtered(lambda a: a.partner_id == self.m2.partner_id)
        att.with_user(self.m2).do_decline()
        self.assertFalse(t2.active)
        att.with_user(self.m2).do_accept()
        self.assertTrue(t2.active)

    def test_t3d_series_is_bounded_and_told_once(self):
        start = fields.Datetime.now().replace(minute=0, second=0, microsecond=0) + timedelta(days=1)
        ev = self._event(self.org).create({
            "name": "Giao ban GOV", "start": start, "stop": start + timedelta(minutes=30), "tp_room_id": self.room_b.id,
            "partner_ids": [Command.set((self.org | self.m1).partner_id.ids)],
            "recurrency": True, "rrule_type": "daily", "interval": 1, "end_type": "count", "count": 40})
        occurrences = ev.recurrence_id.calendar_event_ids
        self.assertEqual((len(occurrences), set(occurrences.mapped("tp_schedule_scope"))), (40, {"internal"}))
        mine = self.env["project.task"].sudo().search([
            ("tp_calendar_event_id", "in", occurrences.ids), ("tp_schedule_member_uid", "=", self.m1.id)])
        self.assertLessEqual(len(mine), 14)
        self.assertGreaterEqual(len(mine), 13)
        self.assertEqual(len(self._inbox(self.m1)), 1)
        mine[-1:].sudo().unlink()
        self.env["project.task"].with_user(self.m1).tp_get_personal_workspace({})
        self.assertEqual(self.env["project.task"].sudo().search_count([
            ("tp_calendar_event_id", "in", occurrences.ids), ("tp_schedule_member_uid", "=", self.m1.id)]), len(mine))
        self._event(self.org).tp_delete_calendar_event(ev.id, "all_events")
        self.assertEqual(len(self._inbox(self.m1)), 2, "one cancellation for the whole series")
        self.assertFalse(self.env["project.task"].sudo().search_count([
            ("tp_schedule_member_uid", "=", self.m1.id), ("active", "=", True)]))

    # ------------------------------------------------------------------ T4 dashboard + privacy
    def _seed_now(self):
        """Yesterday, running and future schedules around the real clock; returns today's ISO day."""
        now = fields.Datetime.now()
        Event = self._event(self.org).with_context(tp_sched_nested=False)
        base = {"tp_schedule_scope": "external", "partner_ids": [Command.set((self.org | self.m2).partner_id.ids)]}

        def mk(name, start, hours, **vals):
            return Event.create(dict(base, name=name, start=start, stop=start + timedelta(hours=hours), **vals))

        done = mk("GOV xong", now - timedelta(hours=5), 1)
        live = mk("GOV đang", now - timedelta(minutes=20), 2)
        room = mk("GOV họp phòng", now - timedelta(minutes=10), 1, tp_schedule_scope="internal", tp_room_id=self.room_a.id)
        soon = mk("GOV sắp", now + timedelta(minutes=30), 1)
        return done, live, room, soon

    def test_t4_numbers_match_the_records(self):
        done, live, room, soon = self._seed_now()
        for period in ("day", "week", "month"):
            data = self._event(self.m2).tp_schedule_dashboard({"period": period, "q": "GOV"})
            kpi, items = data["kpi"], data["items"]
            self.assertEqual(kpi["total"], len(items))
            self.assertEqual(kpi["total"], kpi["internal"] + kpi["external"])
            self.assertEqual(kpi["total"], kpi["ongoing"] + kpi["upcoming"] + kpi["completed"])
            self.assertEqual(sum(c["count"] for c in data["categories"]), kpi["total"])
            for key in ("ongoing", "upcoming", "completed"):
                self.assertEqual(kpi[key], len([i for i in items if i["status"] == key]), (period, key))
            self.assertEqual(kpi["external_turns"], sum(i["member_count"] for i in items if i["scope"] == "external"))
            size = {"day": None, "week": 7}.get(period)
            if size:
                self.assertEqual(len(data["chart"]), size)
            today = [b for b in data["chart"] if b["is_today"]]
            if today:
                self.assertGreaterEqual(today[0]["external"], 1)
        week = self._event(self.m2).tp_schedule_dashboard({"period": "week", "q": "GOV"})
        status = {i["id"]: i["status"] for i in week["items"]}
        self.assertEqual((status[live.id], status[room.id], status[soon.id]), ("ongoing", "ongoing", "upcoming"))
        self.assertEqual([i["status_label"] for i in week["items"] if i["id"] == live.id], ["Đang công tác · Đang họp"])
        strip = next(r for r in week["rooms"] if r["id"] == self.room_a.id)
        self.assertTrue(strip["busy"])
        self.assertEqual(strip["count"], 1)
        self.assertGreater(week["refresh_in"], 0)
        dept = {d["id"]: d for d in week["departments"]}
        self.assertEqual((dept[self.dept_b.id]["internal"], dept[self.dept_b.id]["external"]), (1, 3))
        # Finishing early changes the state without touching the reserved room slot.
        self._event(self.org).tp_schedule_set_completed(live.id, True)
        self.assertEqual(live._tp_sched_status(), "completed")
        with self.assertRaises(ValidationError):
            self._event(self.org).tp_schedule_set_completed(soon.id, True)
        with self.assertRaises(AccessError):
            self._event(self.outsider).tp_schedule_set_completed(room.id, True)
        self.assertEqual(done._tp_sched_status(), "completed")

    def test_t4b_filters_scope_department_host_mine(self):
        a = self._ok(self._save("internal", "09:00", 60, title="GOV A", members=[self.m2_emp], host=self.host_emp))
        b = self._ok(self._save("external", "14:00", 60, title="GOV B", members=[self.m3_emp]))
        ids = lambda data: {i["id"] for i in data["items"]} & {a.id, b.id}  # noqa: E731
        self.assertEqual(ids(self._dashboard(self.outsider)), {a.id, b.id})
        self.assertEqual(ids(self._dashboard(self.outsider, mine=True)), set())
        self.assertEqual(ids(self._dashboard(self.m2, mine=True)), {a.id})
        self.assertEqual(ids(self._dashboard(self.m2, department_id=self.dept_b.id)), {a.id, b.id})
        self.assertEqual(ids(self._dashboard(self.m2, room_id=self.room_a.id)), {a.id})
        self.assertEqual(ids(self._dashboard(self.m2, q="thanh vien gov ba")), {b.id})
        official = self._event(self.m2).tp_schedule_official({"period": "day", "date": DAY, "host_id": self.host_emp.id})
        self.assertEqual([r["id"] for s in official["days"][0]["sessions"] for r in s["rows"]], [a.id])
        ext = self._event(self.m2).tp_schedule_external({"date_from": DAY, "date_to": DAY, "category": "external_client"})
        self.assertEqual([i["id"] for i in ext["items"]], [b.id])
        self.assertEqual(ext["counts"], {"all": 1, "upcoming": 1})
        prev = self._dashboard(self.m2, date=NEXT, q="GOV")["kpi"]
        self.assertEqual((prev["total"], prev["previous"], prev["delta"]), (0, 2, -2))

    def test_t4c_private_schedule_shows_only_a_busy_slot(self):
        secret = "Đàm phán GOV-MẬT-9921"
        ev = self._ok(self._save("external", "09:00", 60, title=secret, privacy="private", members=[self.m1_emp],
                                 host=self.host_emp, notes="ghi chú mật 9921",
                                 schedule={"external_location": "Địa điểm mật 9921", "partner_unit_name": "Đối tác mật 9921",
                                           "preparation_note": "Chuẩn bị mật 9921"}))
        out = self._event(self.outsider)
        payloads = [
            self._dashboard(self.outsider),
            out.tp_schedule_official({"period": "week", "date": DAY}),
            out.tp_schedule_external({"date_from": DAY, "date_to": DAY}),
            out.tp_schedule_detail(ev.id),
            out.tp_schedule_form_data(ev.id),
            out.tp_schedule_form_check({"date": DAY, "start_time": "09:00", "duration_minutes": 60,
                                        "schedule": {"scope": "external"},
                                        "participant_selection": {"mode": "individual", "employee_ids": [self.m1_emp.id]}}),
        ]
        for payload in payloads:
            self.assertNotIn("9921", str(payload))
        item = next(i for i in payloads[0]["items"] if i["id"] == ev.id)
        self.assertEqual((item["title"], item["member_count"], item["host"], item["category"]), ("Khung giờ bận", 0, None, ""))
        self.assertTrue(payloads[-1]["people"], "the busy slot itself is still reported")
        # Filters can not be used to guess hidden content.
        for params in ({"department_id": self.dept_a.id}, {"q": "9921"}, {"mine": True}):
            self.assertNotIn(ev.id, [i["id"] for i in self._dashboard(self.outsider, **params)["items"]])
        for dom in ([("tp_external_location", "ilike", "9921")], [("tp_partner_unit_name", "ilike", "9921")],
                    [("tp_preparation_note", "ilike", "9921")], [("tp_host_employee_id", "=", self.host_emp.id)]):
            self.assertFalse(out.search([*dom, ("id", "=", ev.id)]), dom)
        row = out.browse(ev.id).read(["name", "tp_external_location", "tp_partner_unit_name", "tp_preparation_note"])[0]
        self.assertNotIn("9921", str(row))
        # The member sees everything, their notice keeps the content out of the message.
        self.assertIn("9921", str(self._dashboard(self.m1)))
        self.assertEqual(self._inbox(self.m1).subject, "[Lịch công tác ngoài công ty] Lịch riêng tư")
        self.assertNotIn("9921", self._inbox(self.m1).body)
        # What anyone may read (lobby screen, posted week, Excel file) stays masked for members too.
        for user in (self.outsider, self.m1, self.host):
            self.assertNotIn("9921", str(self._dashboard(user, lobby=True)))
            self.assertNotIn("9921", str(self._event(user).tp_schedule_official({"period": "week", "date": DAY})))
            _name, content = self._event(user)._tp_schedule_export_xlsx({"period": "week", "date": DAY})
            with zipfile.ZipFile(io.BytesIO(content)) as book:
                self.assertNotIn("9921", book.read("xl/sharedStrings.xml").decode())

    def test_t4e_caller_context_cannot_skip_the_schedule_rules(self):
        ev = self._ok(self._save("external", "09:00", 60, members=[self.m1_emp]))
        before = self._inbox(self.m1)
        ev.with_user(self.org).with_context(tp_sched_nested=True).write(
            {"name": "GOV đổi tên qua ngữ cảnh", "tp_external_location": "GOV nơi mới"},
        )
        self.assertNotEqual(self._inbox(self.m1), before, "members are still told")
        task = self.env["project.task"].search([("tp_calendar_event_id", "=", ev.id), ("tp_schedule_member_uid", "=", self.m1.id)])
        self.assertIn("GOV đổi tên qua ngữ cảnh", task.name)

    def test_t4f_my_page_shows_everything_that_concerns_me(self):
        hosted = self._ok(self._save("internal", "09:00", 60, title="GOV tôi chủ trì", host=self.m1_emp, members=[self.m1_emp]))
        joined = self._ok(self._save("external", "14:00", 60, title="GOV tôi dự", members=[self.m1_emp]))
        own = self._ok(self._save("external", "16:00", 60, user=self.m1, title="GOV tôi tạo", host=self.host_emp))
        other = self._ok(self._save("external", "10:00", 60, title="GOV việc người khác", members=[self.m2_emp]))
        gone = self._ok(self._save("external", "17:00", 60, title="GOV đã hủy", members=[self.m1_emp]))
        gone.with_user(self.org).tp_schedule_cancel(gone.id, "")
        mine = lambda **p: self._event(self.m1).tp_schedule_mine(dict({"q": "GOV", "week": DAY, "page_size": 50}, **p))  # noqa: E731
        ids = lambda data: [i["id"] for i in data["items"]]  # noqa: E731
        data = mine()
        self.assertEqual(ids(data), [hosted.id, joined.id, own.id, gone.id], "coming first, cancelled last")
        self.assertNotIn(other.id, ids(data))
        self.assertEqual({i["id"]: i["my_role"] for i in data["items"]}, {
            hosted.id: "host", joined.id: "joined", own.id: "created", gone.id: "joined"})
        self.assertEqual(data["counts"], {"all": 4, "ongoing": 0, "upcoming": 3, "completed": 0, "cancelled": 1})
        self.assertEqual(ids(mine(role="host")), [hosted.id])
        self.assertEqual(ids(mine(status="cancelled")), [gone.id])
        # The week strip counts the same schedules, cancelled ones excluded; a day narrows the list.
        day = next(d for d in data["week"]["days"] if d["date"] == DAY)
        self.assertEqual((day["internal"], day["external"], data["week"]["total"], data["week"]["hosting"]), (1, 2, 3, 1))
        self.assertEqual(len(ids(mine(day=DAY))), 4)
        self.assertFalse(ids(mine(day="2027-05-20")))
        # "Tất cả" pages through the buckets without losing or repeating a row.
        for n in range(9):
            self._ok(self._save("external", f"{8 + n:02d}:00", 30, title=f"GOV trang {n}", members=[self.m1_emp]))
        pages = [ids(mine(page=p, page_size=10)) for p in (1, 2)]
        self.assertEqual((len(pages[0]), len(pages[1]), len(set(pages[0] + pages[1]))), (10, 3, 13))
        self.assertEqual(pages[1][-1], gone.id)
        focus = self._event(self.m1).tp_schedule_mine({})["focus"]
        self.assertTrue(focus and focus["status"] in ("ongoing", "upcoming"))

    def test_t4d_form_defaults(self):
        data = self._event(self.m1).tp_schedule_form_defaults()
        self.assertEqual(data["my_employee"]["employee_id"], self.m1_emp.id)
        self.assertEqual({c["scope"] for c in data["categories"]}, {"internal", "external"})
        self.assertEqual(len(data["categories"]), 8)
        self.assertRegex(data["today"], r"^\d{4}-\d{2}-\d{2}$")
        # The live clock of the page: the server's time in the reader's time zone.
        self.assertAlmostEqual(data["now_ts"], datetime.now().timestamp(), delta=5)
        self.assertEqual(data["tz"], self.m1.tz or "Asia/Ho_Chi_Minh")

    def test_t5_permissions_and_validation(self):
        ev = self._ok(self._save("external", "09:00", 60, members=[self.m1_emp]))
        with self.assertRaises(AccessError):
            self._save("external", "10:00", 60, user=self.m1, event_id=ev.id)
        with self.assertRaises(AccessError):
            self._event(self.m1).tp_schedule_cancel(ev.id)
        for bad in ({"title": "  "}, {"title": "x" * 251}, {"start_time": "aa"}, {"minutes": 0},
                    {"schedule": {"category": "internal_briefing"}}, {"schedule": {"host_employee_id": 999999999}}):
            with self.subTest(bad=bad), self.assertRaises(ValidationError):
                self._save("external", **dict({"start": "09:00"}, **{("start" if k == "start_time" else k): v for k, v in bad.items()}))
        self._ok(self._save("external", "09:00", 60, title="y" * 250))
        stale = self._event(self.org).tp_schedule_form_data(ev.id)["write_date"]
        ev.flush_recordset()
        self.env.cr.execute("UPDATE calendar_event SET write_date = write_date + interval '5 seconds' WHERE id=%s", [ev.id])
        ev.invalidate_recordset()
        with self.assertRaises(ValidationError):
            self._save("external", "10:00", 60, event_id=ev.id, expected_write_date=stale)
        portal = self.env["res.users"].with_context(no_reset_password=True).create({
            "name": "Portal GOV", "login": "gov.portal@tanphat.test",
            "group_ids": [Command.set([self.env.ref("base.group_portal").id])]})
        with self.assertRaises(AccessError):
            self._event(portal).tp_schedule_dashboard({})
