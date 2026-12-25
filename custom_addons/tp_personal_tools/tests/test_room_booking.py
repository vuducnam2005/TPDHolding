# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""OFFICE-ROOM-002 — Đặt phòng họp: overlap rule, every write path, privacy, lifecycle, board.

The two-connection concurrency proof (real commits, two sessions) lives in
`scripts/tests/room_booking_concurrency.py`; a TransactionCase shares one connection.
"""

from datetime import datetime

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

DAY = "2027-03-15"  # a Monday in the future, Asia/Ho_Chi_Minh (no DST)
NEXT = "2027-03-16"


@tagged("post_install", "-at_install", "tp_personal_tools")
class TestRoomBooking(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        group_user = cls.env.ref("base.group_user")

        def mk(login, name):
            return Users.create(
                {
                    "name": name,
                    "login": login,
                    "email": login,
                    "tz": "Asia/Ho_Chi_Minh",
                    "group_ids": [Command.set([group_user.id])],
                },
            )

        cls.user_a = mk("rb.a@tanphat.test", "Người Đặt A")
        cls.user_b = mk("rb.b@tanphat.test", "Người Đặt B")
        cls.user_c = mk("rb.c@tanphat.test", "Người Xem C")
        Room = cls.env["tp.meeting.room"].sudo()
        cls.room1 = Room.create({"code": "RB-01", "name": "Phòng thử 1", "capacity": 10, "location": "Tầng 2"})
        cls.room2 = Room.create({"code": "RB-02", "name": "Phòng thử 2", "capacity": 30, "location": "Tầng 5"})

    # ------------------------------------------------------------------ helpers
    def _room(self, user):
        return self.env["tp.meeting.room"].with_user(user)

    def _book(self, user, start, minutes, room=None, day=DAY, title="Họp thử", token="", **extra):
        vals = {
            "room_id": (room or self.room1).id,
            "date": day,
            "start_time": start,
            "duration_minutes": minutes,
            "title": title,
        }
        vals.update(extra)
        return self._room(user).tp_room_book(vals, token)

    def _ok(self, res):
        self.assertTrue(res.get("ok"), res)
        return self.env["calendar.event"].browse(res["event"]["id"])

    def _conflict(self, res):
        self.assertFalse(res.get("ok"), res)
        self.assertTrue(res.get("conflict"), res)
        return res["conflict"]

    def _confirmed(self, room=None):
        return self.env["calendar.event"].sudo().search_count(
            [("tp_room_id", "=", (room or self.room1).id), ("tp_room_booking_state", "=", "confirmed")],
        )

    # ------------------------------------------------------------------ 1. overlap rule
    def test_01_overlap_matrix_adjacent_allowed_other_room_free(self):
        self._ok(self._book(self.user_a, "09:00", 60))
        for start, minutes in (("09:30", 60), ("08:30", 60), ("09:15", 30), ("08:00", 180), ("09:00", 60)):
            with self.subTest(start=start, minutes=minutes):
                c = self._conflict(self._book(self.user_b, start, minutes))
                self.assertEqual(c["room_id"], self.room1.id)
                self.assertIn("15/03/2027 09:00 – 10:00", c["slot_label"])
        # Touching slots are free: [08:00, 09:00) and [10:00, 11:00).
        self._ok(self._book(self.user_b, "10:00", 60))
        self._ok(self._book(self.user_b, "08:00", 60))
        # Same time in another room is free.
        self._ok(self._book(self.user_b, "09:00", 60, room=self.room2))
        self.assertEqual(self._confirmed(), 3)

    def test_02_end_time_duration_and_cross_midnight(self):
        res = self._room(self.user_a).tp_room_check_slot(
            {"room_id": self.room1.id, "date": DAY, "start_time": "09:00", "duration_minutes": 90},
        )
        self.assertTrue(res["available"])
        self.assertEqual(res["summary"]["stop_time"], "10:30")
        self.assertEqual(res["summary"]["end_label"], "Kết thúc lúc 10:30")
        self.assertFalse(res["summary"]["crosses_midnight"])

        res = self._room(self.user_a).tp_room_check_slot(
            {"room_id": self.room1.id, "date": DAY, "start_time": "23:30", "duration_minutes": 90},
        )
        self.assertTrue(res["summary"]["crosses_midnight"])
        self.assertEqual(res["summary"]["end_label"], "Kết thúc lúc 01:00 ngày 16/03/2027")
        ev = self._ok(self._book(self.user_a, "23:30", 90))
        # Stored in UTC: 23:30 +07 = 16:30 UTC, 90 minutes later.
        self.assertEqual(ev.start, datetime(2027, 3, 15, 16, 30))
        self.assertEqual(ev.stop, datetime(2027, 3, 15, 18, 0))
        # The next day's 00:30 is inside that meeting.
        self._conflict(self._book(self.user_b, "00:30", 30, day=NEXT))

        for bad in (0, -15, 1441, "abc"):
            with self.subTest(duration=bad), self.assertRaises(ValidationError):
                self._book(self.user_b, "14:00", bad)
        with self.assertRaises(ValidationError):
            self._book(self.user_b, "25:00", 30)
        with self.assertRaises(ValidationError):
            self._book(self.user_b, "14:00", 30, title="   ")

    # ------------------------------------------------------------------ 2. every write path
    def test_03_self_edit_room_change_and_time_change(self):
        mine = self._ok(self._book(self.user_a, "09:00", 60))
        other = self._ok(self._book(self.user_b, "11:00", 60))
        self._ok(self._book(self.user_b, "09:00", 60, room=self.room2))

        # Extending my own booking never conflicts with itself.
        res = self._book(self.user_a, "09:00", 90, event_id=mine.id)
        self._ok(res)
        self.assertEqual(mine.stop, datetime(2027, 3, 15, 3, 30))
        # Moving it onto B's 11:00 slot is refused and nothing changes.
        self._conflict(self._book(self.user_a, "10:30", 60, event_id=mine.id))
        self.assertEqual(mine.stop, datetime(2027, 3, 15, 3, 30))
        # Changing only the room onto a busy room is refused too.
        self._conflict(self._book(self.user_a, "09:00", 60, room=self.room2, event_id=mine.id))
        self.assertEqual(mine.tp_room_id, self.room1)

        # Drag / resize in "Lịch làm việc" go through write(): same guard.
        with self.assertRaises(ValidationError):
            mine.with_user(self.user_a).write({"stop": datetime(2027, 3, 15, 4, 30)})
        with self.assertRaises(ValidationError):
            mine.with_user(self.user_a).write({"tp_room_id": self.room2.id})
        mine.with_user(self.user_a).write({"start": datetime(2027, 3, 15, 1, 0), "stop": datetime(2027, 3, 15, 2, 0)})
        self.assertEqual(other.tp_room_booking_state, "confirmed")

    def test_04_copy_and_recurrence_are_checked(self):
        ev = self._ok(self._book(self.user_a, "09:00", 60))
        with self.assertRaises(ValidationError):
            ev.with_user(self.user_a).copy()

        # A booking on day 3 makes a daily series over it fail as a whole (atomic).
        self._ok(self._book(self.user_b, "14:00", 60, day="2027-03-17"))
        Event = self.env["calendar.event"].with_user(self.user_a)
        before = self.env["calendar.event"].sudo().search_count([("tp_room_id", "=", self.room1.id)])
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            Event.create(
                {
                    "name": "Giao ban hằng ngày",
                    "start": datetime(2027, 3, 15, 7, 0),
                    "stop": datetime(2027, 3, 15, 8, 0),
                    "tp_room_id": self.room1.id,
                    "recurrency": True,
                    "rrule_type": "daily",
                    "interval": 1,
                    "end_type": "count",
                    "count": 3,
                },
            )
        after = self.env["calendar.event"].sudo().search_count([("tp_room_id", "=", self.room1.id)])
        self.assertEqual(before, after)

        # A free series books every occurrence; another user can not take one of them.
        series = Event.create(
            {
                "name": "Giao ban sáng",
                "start": datetime(2027, 3, 22, 1, 0),
                "stop": datetime(2027, 3, 22, 1, 30),
                "tp_room_id": self.room2.id,
                "recurrency": True,
                "rrule_type": "daily",
                "interval": 1,
                "end_type": "count",
                "count": 3,
            },
        )
        occurrences = series.recurrence_id.calendar_event_ids
        self.assertEqual(len(occurrences), 3)
        self.assertTrue(all(o.tp_room_booking_state == "confirmed" for o in occurrences))
        self._conflict(self._book(self.user_b, "08:15", 30, room=self.room2, day="2027-03-23"))

    def test_05_allday_booking_blocks_the_local_day_only(self):
        Event = self.env["calendar.event"].with_user(self.user_a)
        ev = Event.create(
            {
                "name": "Hội thảo cả ngày",
                "allday": True,
                "start_date": DAY,
                "stop_date": DAY,
                "start": datetime(2027, 3, 15, 8, 0),
                "stop": datetime(2027, 3, 15, 18, 0),
                "tp_room_id": self.room1.id,
            },
        )
        # Local midnight +07 → 17:00 UTC the day before.
        self.assertEqual(ev.tp_booking_start, datetime(2027, 3, 14, 17, 0))
        self.assertEqual(ev.tp_booking_stop, datetime(2027, 3, 15, 17, 0))
        self._conflict(self._book(self.user_b, "06:00", 30))
        self._conflict(self._book(self.user_b, "23:00", 30))
        self._ok(self._book(self.user_b, "00:00", 30, day=NEXT))

    # ------------------------------------------------------------------ 3. lifecycle
    def test_06_cancel_releases_slot_keeps_history_and_rebook(self):
        ev = self._ok(self._book(self.user_a, "09:00", 60, partner_ids=[self.user_b.partner_id.id]))
        self._conflict(self._book(self.user_b, "09:00", 60))
        res = self._room(self.user_a).tp_room_cancel_booking(ev.id, "")
        self.assertTrue(res["ok"])
        ev.invalidate_recordset()
        self.assertFalse(ev.active)
        self.assertEqual(ev.tp_room_booking_state, "cancelled")
        self._ok(self._book(self.user_b, "09:00", 60))
        mine = self._room(self.user_a).tp_room_my_bookings({"scope": "cancelled"})
        self.assertIn(ev.id, [i["id"] for i in mine["items"]])
        self.assertEqual(mine["counts"]["cancelled"], 1)
        # The room keeps its history: it can be archived, never deleted.
        with self.assertRaises(ValidationError):
            self.room1.sudo().unlink()
        spare = self.env["tp.meeting.room"].sudo().create({"code": "RB-09", "name": "Phòng trống", "capacity": 4})
        spare.unlink()
        self.assertFalse(spare.exists())

    def test_07_repeated_request_with_same_token_books_once(self):
        first = self._book(self.user_a, "15:00", 30, token="rb-token-001")
        again = self._book(self.user_a, "15:00", 30, token="rb-token-001")
        self.assertTrue(first["ok"])
        self.assertEqual(first["event"]["id"], (again.get("event") or {}).get("id"), again)
        self.assertEqual(self._confirmed(), 1)

    def test_cancelled_event_cannot_be_silently_edited(self):
        ev = self._ok(self._book(self.user_a, "09:00", 60))
        self._room(self.user_a).tp_room_cancel_booking(ev.id)
        with self.assertRaises(ValidationError):
            self._book(self.user_a, "10:00", 60, event_id=ev.id, title="Stale form")
        ev.invalidate_recordset()
        self.assertFalse(ev.active)
        self.assertEqual(ev.name, "Họp thử")

    def test_failed_booking_does_not_create_attendees_or_notifications(self):
        self._ok(self._book(self.user_a, "09:00", 60))
        models = ["calendar.event", "calendar.attendee", "mail.message", "mail.notification", "mail.mail"]
        counts = {model: self.env[model].sudo().search_count([]) for model in models}
        self._conflict(self._book(self.user_b, "09:30", 60, partner_ids=[self.user_a.partner_id.id]))
        self.assertEqual({model: self.env[model].sudo().search_count([]) for model in models}, counts)

    def test_replay_cannot_ignore_changed_room_or_notes(self):
        self._ok(self._book(self.user_a, "15:00", 60, token="rb-replay-content", notes="Original"))
        for changed in ({"room": self.room2, "notes": "Original"}, {"notes": "Different agenda"}):
            with self.assertRaises(ValidationError):
                self._book(self.user_a, "15:00", 60, token="rb-replay-content", **changed)
        self.assertEqual(self._confirmed(), 1)

    def test_replay_summary_matches_the_actual_current_booking(self):
        ev = self._ok(self._book(self.user_a, "15:00", 60, token="rb-replay-summary"))
        self._ok(self._book(self.user_a, "16:00", 60, room=self.room2, event_id=ev.id))
        replay = self._book(self.user_a, "15:00", 60, token="rb-replay-summary")
        self.assertEqual(replay["event"]["id"], ev.id)
        self.assertEqual(replay["summary"]["room_id"], self.room2.id)
        self.assertEqual(replay["summary"]["start_time"], "16:00")

    def test_pre_upgrade_token_still_recovers_its_existing_event(self):
        ev = self._ok(self._book(self.user_a, "15:00", 60, token="rb-legacy-token"))
        Log = self.env["tp.personal.operation.log"].sudo()
        log = Log.search([("actor_id", "=", self.user_a.id), ("token", "=", "rb-legacy-token")])
        legacy = {"name": ev.name, "allday": False, "start": str(ev.start), "stop": str(ev.stop),
                  "partners": sorted(ev.partner_ids.ids), "res_model": "", "res_id": 0}
        log.write({"fingerprint": Log.compute_fingerprint(legacy)})
        replay = self._book(self.user_a, "15:00", 60, token="rb-legacy-token")
        self.assertEqual(replay["event"]["id"], ev.id)
        self.assertEqual(self._confirmed(), 1)

    def test_replay_after_calendar_removes_the_room_requires_reconciliation(self):
        ev = self._ok(self._book(self.user_a, "15:00", 60, token="rb-detached-room"))
        ev.with_user(self.user_a).write({"tp_room_id": False, "tp_room_booking_state": "none"})
        with self.assertRaises(ValidationError):
            self._book(self.user_a, "15:00", 60, token="rb-detached-room")
        self.assertEqual(self.env["calendar.event"].search_count([("id", "=", ev.id)]), 1)

    # ------------------------------------------------------------------ 4. permissions & privacy
    def test_08_invitee_can_not_edit_move_or_cancel_organizer_booking(self):
        ev = self._ok(self._book(self.user_a, "09:00", 60, partner_ids=[self.user_b.partner_id.id]))
        with self.assertRaises(AccessError):
            self._book(self.user_b, "13:00", 60, event_id=ev.id)
        with self.assertRaises(AccessError):
            self._room(self.user_b).tp_room_cancel_booking(ev.id, "")
        with self.assertRaises(AccessError):
            ev.with_user(self.user_b).write({"stop": datetime(2027, 3, 15, 3, 30)})
        with self.assertRaises(AccessError):
            ev.with_user(self.user_b).unlink()
        board = self._room(self.user_b).tp_room_board({"date": DAY})
        item = next(b for b in board["bookings"] if b["id"] == ev.id)
        self.assertFalse(item["can_edit"])
        self.assertTrue(item["is_invited"])
        self.assertFalse(item["write_date"])

    def test_09_private_booking_leaks_nothing(self):
        secret = "Đàm phán BíMật-7781"
        ev = self._ok(
            self._book(self.user_a, "09:00", 60, title=secret, privacy="private", notes="ghi chú mật", partner_ids=[]),
        )
        self.assertEqual(ev.privacy, "private")
        board = self._room(self.user_c).tp_room_board({"date": DAY})
        item = next(b for b in board["bookings"] if b["id"] == ev.id)
        self.assertEqual(item["title"], "Khung giờ bận")
        self.assertEqual(item["organizer"], "")
        self.assertIsNone(item["attendee_count"])
        self.assertTrue(item["is_private"])
        self.assertNotIn(secret, str(board))
        check = self._room(self.user_c).tp_room_check_slot(
            {"room_id": self.room1.id, "date": DAY, "start_time": "09:30", "duration_minutes": 30},
        )
        self.assertFalse(check["available"])
        self.assertNotIn(secret, str(check))
        res = self._book(self.user_c, "09:30", 30)
        self.assertNotIn(secret, str(res))
        self.assertEqual(res["conflict"]["title"], "Khung giờ bận")
        with self.assertRaises(ValidationError) as ctx:
            self.env["calendar.event"].with_user(self.user_c).create(
                {
                    "name": "Họp chen",
                    "start": datetime(2027, 3, 15, 2, 15),
                    "stop": datetime(2027, 3, 15, 2, 45),
                    "tp_room_id": self.room1.id,
                },
            )
        self.assertNotIn(secret, str(ctx.exception))
        self.assertIn("Khung giờ bận", str(ctx.exception))
        form = self._room(self.user_c).tp_room_booking_form_data(ev.id)
        self.assertNotIn(secret, str(form))
        # The organizer still sees the real title, even after other users' reads in the same
        # transaction (native calendar masks private fields in the transaction-wide cache).
        own = self._room(self.user_a).tp_room_board({"date": DAY})
        self.assertEqual(next(b for b in own["bookings"] if b["id"] == ev.id)["title"], secret)

    # ------------------------------------------------------------------ 5. board & realtime
    def test_10_board_payload_filters_and_postcommit_signal(self):
        ev = self._ok(self._book(self.user_a, "09:00", 90))
        data = self.env.cr.postcommit.data.get("tp_room_board_changes")
        self.assertTrue(data and self.room1.id in data["rooms"] and DAY in data["dates"])
        board = self._room(self.user_b).tp_room_board({"date": DAY})
        self.assertEqual(board["date"], DAY)
        item = next(b for b in board["bookings"] if b["id"] == ev.id)
        self.assertEqual((item["start_label"], item["stop_label"]), ("09:00", "10:30"))
        self.assertEqual(item["duration_minutes"], 90)
        self.assertFalse(item["is_mine"])
        self.assertIn("Tầng 2", board["locations"])
        # People pick a room by its name: every room stays in the list while one is shown.
        self.assertIn({"id": self.room2.id, "name": "Phòng thử 2"}, board["room_options"])
        one = self._room(self.user_b).tp_room_board({"date": DAY, "room_id": self.room1.id})
        self.assertEqual([r["id"] for r in one["rooms"]], self.room1.ids)
        self.assertEqual(one["room_options"], board["room_options"])
        self.assertIn(ev.id, [b["id"] for b in one["bookings"]])
        big = self._room(self.user_b).tp_room_board({"date": DAY, "min_capacity": 20})
        self.assertEqual([r["id"] for r in big["rooms"] if r["id"] in (self.room1.id, self.room2.id)], [self.room2.id])
        self.assertFalse([b for b in big["bookings"] if b["room_id"] == self.room1.id])
        other_day = self._room(self.user_b).tp_room_board({"date": NEXT})
        self.assertFalse([b for b in other_day["bookings"] if b["id"] == ev.id])
        mine = self._room(self.user_a).tp_room_my_bookings({"scope": "upcoming"})
        self.assertIn(ev.id, [i["id"] for i in mine["items"]])

    def test_11_public_titles_survive_private_neighbours(self):
        """A private booking on the same board must not turn other people's public titles into
        "Bận" (native masking writes into the transaction-wide cache during batch fetches)."""
        secret = "Phỏng vấn BíMật-55"
        priv = self._ok(self._book(self.user_a, "08:00", 60, title=secret, privacy="private", partner_ids=[]))
        pub_a = self._ok(self._book(self.user_a, "10:00", 60, title="Giao ban kỹ thuật", privacy="public"))
        pub_b = self._ok(self._book(self.user_b, "13:00", 60, title="Họp khách hàng cầu", privacy="public"))
        pub_r2 = self._ok(
            self._book(self.user_b, "08:00", 60, room=self.room2, title="Đào tạo an toàn", privacy="public"),
        )
        # cold cache, like a fresh RPC, then the caller-side reads of a third user
        self.env.invalidate_all()
        board = self._room(self.user_c).tp_room_board({"date": DAY})
        titles = {b["id"]: b["title"] for b in board["bookings"]}
        self.assertEqual(titles[priv.id], "Khung giờ bận")
        self.assertEqual(titles[pub_a.id], "Giao ban kỹ thuật")
        self.assertEqual(titles[pub_b.id], "Họp khách hàng cầu")
        self.assertEqual(titles[pub_r2.id], "Đào tạo an toàn")
        self.assertNotIn(secret, str(board))
        # the conflict payload follows the same rule
        res = self._book(self.user_c, "13:30", 30)
        self.assertEqual(self._conflict(res)["title"], "Họp khách hàng cầu")
        res = self._book(self.user_c, "08:30", 30)
        self.assertNotIn(secret, str(res))
