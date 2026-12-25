# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""MEETING-SCHEDULE-GOV-001 — "Cài đặt": who may open it, rooms, information fields, their values."""

from odoo import Command
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged("post_install", "-at_install", "tp_personal_tools")
class TestRoomSettings(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        ref = cls.env.ref
        system, marker = ref("base.group_system"), ref("tp_admin_delegation.group_original_admin")

        def mk(login, *groups):
            return cls.env["res.users"].with_context(no_reset_password=True).create({
                "name": login, "login": f"{login}@tanphat.test", "tz": "Asia/Ho_Chi_Minh",
                "group_ids": [Command.set([ref("base.group_user").id, *(g.id for g in groups)])],
            })

        cls.supreme = mk("set.supreme", system, marker, ref("tp_admin_delegation.group_supreme_admin"))
        cls.sysadmin = mk("set.system", system, marker)
        cls.admin = mk("set.admin", ref("tp_admin_delegation.group_full_admin"))
        cls.staff = mk("set.staff")
        cls.env.company.sudo().tp_room_properties_definition = []
        cls.room = cls.env["tp.meeting.room"].sudo().create({"code": "SET-A", "name": "Phòng SET A", "capacity": 8})

    def _room(self, user):
        return self.env["tp.meeting.room"].with_user(user)

    def _row(self, room=None):
        room = room or self.room
        return next(r for r in self._room(self.sysadmin).tp_room_settings()["rooms"] if r["id"] == room.id)

    def _field(self, label, kind="char", key="", user=None, **vals):
        return self._room(user or self.sysadmin).tp_room_field_save(key, {"label": label, "type": kind, **vals})

    def _fill(self, values, room=None, **vals):
        room = room or self.room
        base = {"code": room.code, "name": room.name, "capacity": room.capacity}
        return self._room(self.sysadmin).tp_room_settings_save(room.id, {**base, **vals, "values": values})

    def test_s1_only_supreme_and_system_admin(self):
        menu = self.env.ref("tp_personal_tools.menu_meeting_room_settings")
        for user, allowed in ((self.supreme, True), (self.sysadmin, True), (self.admin, False), (self.staff, False)):
            Room = self._room(user)
            with self.subTest(user=user.login):
                self.assertEqual(self.env["calendar.event"].with_user(user).tp_schedule_form_defaults()["can_configure"], allowed)
                self.assertEqual(menu.id in self.env["ir.ui.menu"].with_user(user)._visible_menu_ids(), allowed)
                if allowed:
                    self.assertTrue(Room.tp_room_settings()["types"])
                    continue
                for method, args in (
                    ("tp_room_settings", ()),
                    ("tp_room_settings_save", (self.room.id, {"name": "x", "code": "x"})),
                    ("tp_room_settings_move", (self.room.id, 1)),
                    ("tp_room_field_save", ("", {"label": "x", "type": "char"})),
                    ("tp_room_field_move", ("x", 1)),
                    ("tp_room_field_delete", ("x",)),
                ):
                    with self.assertRaises(AccessError, msg=method):
                        getattr(Room, method)(*args)
                with self.assertRaises(AccessError):
                    self.env.company.with_user(user).write({"tp_room_properties_definition": []})

    def test_s2_every_type_is_saved_and_shown_to_people_who_book(self):
        keys = {
            "char": self._field("Người phụ trách"),
            "text": self._field("Hướng dẫn", "text"),
            "float": self._field("Diện tích (m²)", "float"),
            "boolean": self._field("Có camera", "boolean"),
            "date": self._field("Ngày bảo trì", "date"),
        }
        pick = self._field("Kiểu bàn", "selection", options=[{"label": "Chữ U"}, {"label": "Lớp học"}])
        options = next(f for f in self._room(self.sysadmin).tp_room_settings()["fields"] if f["key"] == pick)["options"]
        self._fill({
            keys["char"]: " Chị Lan ", keys["text"]: "Dòng 1\nDòng 2", keys["float"]: "1234,5",
            keys["boolean"]: True, keys["date"]: "2027-01-31", pick: options[1]["key"],
        })
        expected = {
            "Người phụ trách": "Chị Lan", "Hướng dẫn": "Dòng 1\nDòng 2", "Diện tích (m²)": "1.234,5",
            "Có camera": "Có", "Ngày bảo trì": "31/01/2027", "Kiểu bàn": "Lớp học",
        }
        self.assertEqual({d["label"]: d["value"] for d in self._row()["details"]}, expected)
        board = self._room(self.staff).tp_room_board({"date": "2027-05-12"})
        room = next(r for r in board["rooms"] if r["id"] == self.room.id)
        self.assertEqual({d["label"]: d["value"] for d in room["details"]}, expected)
        self.assertNotIn("values", room)
        # Not shown to people who book, then out of use: gone from the board, kept on the room.
        self._field("Người phụ trách", key=keys["char"], shown=False)
        self._field("Hướng dẫn", "text", key=keys["text"], active=False)
        labels = [d["label"] for d in self.room.with_user(self.staff)._tp_serialize_room()["details"]]
        self.assertFalse({"Người phụ trách", "Hướng dẫn"} & set(labels))
        self.assertIn("Người phụ trách", [d["label"] for d in self._row()["details"]])
        self._fill({keys["float"]: "0"})
        row = self._row()
        self.assertEqual(row["values"][keys["text"]], "Dòng 1\nDòng 2", "a hidden field keeps its value")
        self.assertEqual(row["values"][keys["float"]], 0)
        self.assertIn({"key": keys["float"], "label": "Diện tích (m²)", "value": "0"}, row["details"])

    def test_s3_wrong_values_are_refused(self):
        number, day = self._field("Số ổ cắm", "float"), self._field("Ngày kiểm tra", "date")
        pick = self._field("Tầng", "selection", options=[{"label": "1"}])
        short = self._field("Ghi chú")
        for values in ({number: "ba"}, {number: "nan"}, {day: "31/12/2026"}, {pick: "lạ"}, {short: "x" * 201}, {"khongco": "1"}):
            with self.subTest(values=values), self.assertRaises(ValidationError):
                self._fill(values)

    def test_s4_field_rules(self):
        pick = self._field("Màn hình", "selection", options=[{"label": "LED"}, {"label": "Máy chiếu"}])
        led, projector = next(f for f in self._room(self.sysadmin).tp_room_settings()["fields"] if f["key"] == pick)["options"]
        self._fill({pick: led["key"]})
        for args, kw in (
            (("  ",), {}), (("màn hình",), {}), (("Lạ", "many2one"), {}), (("x" * 61,), {}),
            (("Rỗng", "selection"), {"options": [{"label": " "}]}),
            (("Trùng", "selection"), {"options": [{"label": "A"}, {"label": "a"}]}),
            (("Màn hình", "char"), {"key": pick}),
            (("Màn hình", "selection"), {"key": pick, "options": [projector]}),
        ):
            with self.subTest(args=args), self.assertRaises(ValidationError):
                self._field(*args, **kw)
        # A renamed option follows the rooms that chose it; an unused one may go.
        self._field("Màn hình", "selection", key=pick, options=[{**led, "label": "Màn LED"}])
        self.assertEqual(self._row()["details"], [{"key": pick, "label": "Màn hình", "value": "Màn LED"}])
        with self.assertRaises(MissingError):
            self._field("Khác", key="khongco")

    def test_s5_order_and_delete(self):
        a, b, c = (self._field(label) for label in ("A", "B", "C"))
        Room = self._room(self.sysadmin)
        keys = lambda: [f["key"] for f in Room.tp_room_settings()["fields"]]  # noqa: E731
        Room.tp_room_field_move(c, -1)
        Room.tp_room_field_move(a, -1)
        self.assertEqual(keys(), [a, c, b])
        self._fill({a: "một", c: "ba"})
        self.assertEqual([f["used"] for f in Room.tp_room_settings()["fields"]], [1, 1, 0])
        Room.tp_room_field_delete(a)
        self.assertEqual(keys(), [c, b])
        self.assertEqual(self._row()["values"], {c: "ba", b: None})

    def test_s6_rooms_create_order_and_stop_using(self):
        Room = self._room(self.sysadmin)
        extra = self._field("Người phụ trách")
        vals = {"code": "set-n", "name": "Phòng SET mới", "capacity": 4, "values": {extra: "Anh Minh"}}
        new = Room.browse(Room.tp_room_settings_save(0, vals, "tok-set-1")["id"])
        self.assertEqual(Room.tp_room_settings_save(0, vals, "tok-set-1")["id"], new.id, "a retried save adds one room")
        self.assertEqual((new.code, self._row(new)["values"]), ("SET-N", {extra: "Anh Minh"}))
        order = lambda: [r["id"] for r in Room.tp_room_settings()["rooms"] if r["active"]]  # noqa: E731
        before = order()
        self.assertEqual(before[-1], new.id, "a new room goes last")
        Room.tp_room_settings_move(new.id, -1)
        self.assertEqual(order(), before[:-2] + [new.id, before[-2]])
        self.assertEqual([r["id"] for r in self._room(self.staff).tp_list_available_rooms()], order())
        self._fill({}, room=new, active=False)
        self.assertNotIn(new.id, [r["id"] for r in self._room(self.staff).tp_list_available_rooms()])
        self.assertEqual(self._row(new)["values"], {extra: "Anh Minh"})
        with self.assertRaises(MissingError):
            Room.tp_room_settings_move(new.id, 1)
