# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""MEETING-SCHEDULE-GOV-001 — "Cài đặt": meeting rooms and the information fields added to them.

Native Odoo properties: the company holds the field definitions, each room holds its values, so a
new field needs no upgrade. Every method here asks `_tp_check_room_settings`: only Admin hệ thống
tối cao and Admin hệ thống pass. People who book read the fields marked `view_in_cards`.
"""

import math
from datetime import date
from uuid import uuid4

from odoo import api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError
from odoo.fields import Domain

FIELD_TYPES = {
    "char": "Chữ ngắn",
    "text": "Đoạn văn",
    "float": "Số",
    "boolean": "Có / Không",
    "selection": "Danh sách chọn",
    "date": "Ngày",
}
MAX_LENGTH = {"char": 200, "text": 2000}
MAX_FIELDS = 30
MAX_OPTIONS = 50
MAX_LABEL = 60


def _clean_label(value):
    return " ".join(str(value or "").split())


def _is_set(value):
    """0 is a value; an unticked box, an empty text and a missing value are not."""
    return value is not None and value is not False and value != ""


class ResCompany(models.Model):
    _inherit = "res.company"

    tp_room_properties_definition = fields.PropertiesDefinition(
        "Trường thông tin phòng họp",
        groups="tp_admin_delegation.group_original_admin",
    )


class TpMeetingRoomSettings(models.Model):
    _inherit = "tp.meeting.room"

    room_properties = fields.Properties(
        "Thông tin thêm",
        definition="company_id.tp_room_properties_definition",
    )

    # ------------------------------------------------------------------ rights and reading
    @api.model
    def _tp_can_configure_rooms(self):
        return bool(self.env.user._is_internal() and self.env.user._tp_is_system_admin(company=self.env.company))

    @api.model
    def _tp_check_room_settings(self):
        self.env["res.users"]._tp_require_internal_caller()
        if not self._tp_can_configure_rooms():
            raise AccessError(self.env._("Chỉ Admin tối cao và Admin hệ thống được mở phần Cài đặt phòng họp."))

    def _tp_room_properties(self):
        """Definitions merged with this room's values, as Odoo reads them (removed fields dropped)."""
        self.ensure_one()
        return self.read(["room_properties"], load=None)[0]["room_properties"] or []

    @api.model
    def _tp_property_text(self, prop):
        value = prop.get("value")
        if not _is_set(value):
            return ""
        kind = prop["type"]
        if kind == "boolean":
            return "Có"
        if kind == "selection":
            return dict(prop.get("selection") or []).get(value, "")
        if kind == "date":
            return fields.Date.to_date(value).strftime("%d/%m/%Y")
        if kind == "float":
            return f"{value:,.2f}".rstrip("0").rstrip(".").translate(str.maketrans(",.", ".,"))
        return str(value)

    def _tp_room_details(self, for_booking=True):
        """Label + text of the filled fields; people who book only get the ones shown to them."""
        return [
            {"key": prop["name"], "label": prop["string"], "value": text}
            for prop in self._tp_room_properties()
            if not prop.get("hidden") and (prop.get("view_in_cards") or not for_booking)
            and (text := self._tp_property_text(prop))
        ]

    def _tp_serialize_room(self, conflict_info=None):
        return {**super()._tp_serialize_room(conflict_info), "details": self._tp_room_details()}

    # ------------------------------------------------------------------ the settings page
    @api.model
    def _tp_settings_rooms(self):
        """Every room of the company in board order, the ones out of use last."""
        return self.with_context(active_test=False).search(
            [("company_id", "=", self.env.company.id)],
            order="active desc, sequence asc, name asc, id asc",
        )

    @api.model
    def tp_room_settings(self, params=None):
        self._tp_check_room_settings()
        rooms = self._tp_settings_rooms()
        values = {room.id: room._tp_room_properties() for room in rooms}
        upcoming = dict(
            self.env["calendar.event"].sudo()._read_group(
                Domain("tp_room_id", "in", rooms.ids)
                & Domain("tp_room_booking_state", "=", "confirmed")
                & Domain("tp_booking_stop", ">", fields.Datetime.now()),
                ["tp_room_id"],
                ["__count"],
            ),
        )
        used = {}
        for props in values.values():
            for prop in props:
                used[prop["name"]] = used.get(prop["name"], 0) + _is_set(prop.get("value"))
        return {
            "types": [{"key": key, "label": label} for key, label in FIELD_TYPES.items()],
            "fields": [
                {
                    "key": item["name"],
                    "label": item["string"],
                    "type": item["type"],
                    "type_label": FIELD_TYPES.get(item["type"], item["type"]),
                    "options": [{"key": key, "label": label} for key, label in item.get("selection") or []],
                    "shown": bool(item.get("view_in_cards")),
                    "active": not item.get("hidden"),
                    "used": used.get(item["name"], 0),
                }
                for item in self.env.company.tp_room_properties_definition
            ],
            "rooms": [
                {
                    **room._tp_serialize_room(),
                    "details": room._tp_room_details(for_booking=False),
                    "values": {p["name"]: p.get("value") for p in values[room.id]},
                    "upcoming": upcoming.get(room, 0),
                }
                for room in rooms
            ],
            "google_calendar": self.env["tp.google.calendar.outbox"].sudo()._get_status_summary(),
        }

    @api.model
    def tp_room_settings_gcal_test_retry(self):
        """Admin-only action: test Google Calendar OAuth connection and retry failed outbox jobs."""
        self._tp_check_room_settings()
        return self.env["tp.google.calendar.outbox"].sudo()._test_connection_and_retry()

    # ------------------------------------------------------------------ rooms
    @api.model
    def _tp_parse_property(self, item, raw):
        kind, label = item["type"], item["string"]
        if kind == "boolean":
            return bool(raw)
        text = str(raw if _is_set(raw) else "").strip()
        if not text:
            return False
        if kind in MAX_LENGTH:
            if len(text) > MAX_LENGTH[kind]:
                raise ValidationError(self.env._("“%(label)s” tối đa %(max)s ký tự.", label=label, max=MAX_LENGTH[kind]))
            return text
        if kind == "float":
            try:
                number = float(text.replace(" ", "").replace(",", "."))
            except ValueError:
                number = math.nan
            if not math.isfinite(number):
                raise ValidationError(self.env._("“%s” phải là một số.", label))
            return number
        if kind == "date":
            try:
                return date.fromisoformat(text).isoformat()
            except ValueError as exc:
                raise ValidationError(self.env._("“%s” phải là một ngày hợp lệ.", label)) from exc
        if text not in dict(item.get("selection") or []):
            raise ValidationError(self.env._("“%s”: lựa chọn này không còn trong danh sách.", label))
        return text

    @api.model
    def tp_room_settings_save(self, room_id, vals, operation_token=""):
        """Create or change one room with its extra information, in one transaction."""
        self._tp_check_room_settings()
        vals = dict(vals or {})
        extra = dict(vals.pop("values", None) or {})
        items = {item["name"]: item for item in self.env.company.tp_room_properties_definition}
        if not extra.keys() <= items.keys():
            raise ValidationError(self.env._("Các trường thông tin vừa được thay đổi. Vui lòng tải lại trang rồi nhập lại."))
        parsed = {key: self._tp_parse_property(items[key], raw) for key, raw in extra.items()}
        Room = self.with_context(active_test=False)
        if room_id and Room.browse(int(room_id)).exists().company_id != self.env.company:
            raise MissingError(self.env._("Phòng họp không tồn tại."))
        last = 0 if room_id else max(self._tp_settings_rooms().mapped("sequence"), default=0)
        room = Room.browse(self.tp_save_meeting_room(room_id, vals, operation_token)["id"])
        if not room_id:
            room.sequence = last + 10
        if parsed:
            # Fields the form did not send (hidden ones) keep their value.
            room.room_properties = {p["name"]: p.get("value") for p in room._tp_room_properties()} | parsed
        return room._tp_serialize_room()

    @api.model
    def tp_room_settings_move(self, room_id, step):
        """Move one room in use up (-1) or down (1) in the order of the board and the booking form."""
        self._tp_check_room_settings()
        rooms = self._tp_settings_rooms().filtered("active")
        order = rooms.ids
        if room_id not in order:
            raise MissingError(self.env._("Phòng họp không tồn tại hoặc đã ngừng dùng."))
        for index, moved in enumerate(self._tp_moved(order, room_id, step), start=1):
            self.browse(moved).sequence = index * 10
        return True

    @api.model
    def _tp_moved(self, order, key, step):
        at = order.index(key)
        to = min(max(at + (1 if step > 0 else -1), 0), len(order) - 1)
        order.insert(to, order.pop(at))
        return order

    # ------------------------------------------------------------------ information fields
    @api.model
    def _tp_locked_fields(self):
        """The definitions as last committed: two admins adding a field at once both keep theirs."""
        self._tp_check_room_settings()
        company = self.env.company
        self.env.cr.execute("SELECT 1 FROM res_company WHERE id = %s FOR NO KEY UPDATE", [company.id])
        company.invalidate_recordset(["tp_room_properties_definition"])
        return company.tp_room_properties_definition

    @api.model
    def _tp_find_field(self, items, key):
        item = next((i for i in items if i["name"] == key), None)
        if not item:
            raise MissingError(self.env._("Trường thông tin này đã bị xóa. Vui lòng tải lại trang."))
        return item

    @api.model
    def _tp_parse_options(self, item, raw_options):
        """Keep the key of an existing option (rooms store it), give new ones a key."""
        known = dict(item.get("selection") or [])
        options = []
        for raw in raw_options or []:
            label = _clean_label(raw.get("label"))
            if label:
                key = raw.get("key")
                options.append([key if key in known else uuid4().hex[:16], label])
        labels = [label.casefold() for _key, label in options]
        if not options:
            raise ValidationError(self.env._("Danh sách chọn cần ít nhất một lựa chọn."))
        if len(options) > MAX_OPTIONS:
            raise ValidationError(self.env._("Danh sách chọn tối đa %s lựa chọn.", MAX_OPTIONS))
        if len(set(labels)) != len(labels):
            raise ValidationError(self.env._("Các lựa chọn không được trùng nhau."))
        removed = known.keys() - {key for key, _label in options}
        for room in self._tp_settings_rooms() if removed else ():
            value = next((p.get("value") for p in room._tp_room_properties() if p["name"] == item["name"]), None)
            if value in removed:
                raise ValidationError(self.env._(
                    "Lựa chọn “%(option)s” đang dùng ở phòng “%(room)s”. Hãy đổi thông tin của phòng này trước khi xóa lựa chọn.",
                    option=known[value], room=room.name,
                ))
        return options

    @api.model
    def tp_room_field_save(self, key, vals):
        """Add a field (empty `key`) or change its label, options, visibility. The type never changes."""
        items = self._tp_locked_fields()
        vals = dict(vals or {})
        label = _clean_label(vals.get("label"))
        if not label:
            raise ValidationError(self.env._("Vui lòng nhập tên trường thông tin."))
        if len(label) > MAX_LABEL:
            raise ValidationError(self.env._("Tên trường thông tin tối đa %s ký tự.", MAX_LABEL))
        if any(i["string"].casefold() == label.casefold() and i["name"] != key for i in items):
            raise ValidationError(self.env._("Đã có trường thông tin tên “%s”.", label))
        if key:
            item = self._tp_find_field(items, key)
            if vals.get("type", item["type"]) != item["type"]:
                raise ValidationError(self.env._("Không đổi được loại của trường đã tạo. Hãy thêm một trường mới."))
        else:
            if vals.get("type") not in FIELD_TYPES:
                raise ValidationError(self.env._("Vui lòng chọn loại thông tin."))
            if len(items) >= MAX_FIELDS:
                raise ValidationError(self.env._("Mỗi công ty có tối đa %s trường thông tin.", MAX_FIELDS))
            item = {"name": uuid4().hex[:16], "type": vals["type"]}
            items.append(item)
        item.update(
            string=label,
            view_in_cards=bool(vals.get("shown", True)),
            hidden=not vals.get("active", True),
        )
        if item["type"] == "selection":
            item["selection"] = self._tp_parse_options(item, vals.get("options"))
        self.env.company.tp_room_properties_definition = items
        return item["name"]

    @api.model
    def tp_room_field_move(self, key, step):
        items = self._tp_locked_fields()
        self._tp_find_field(items, key)
        by_key = {item["name"]: item for item in items}
        self.env.company.tp_room_properties_definition = [
            by_key[name] for name in self._tp_moved(list(by_key), key, step)
        ]
        return True

    @api.model
    def tp_room_field_delete(self, key):
        """Remove a field and what the rooms stored in it (the page asks first)."""
        items = self._tp_locked_fields()
        self._tp_find_field(items, key)
        rooms = self._tp_settings_rooms()
        kept = {
            room: {p["name"]: p.get("value") for p in room._tp_room_properties() if p["name"] != key}
            for room in rooms
        }
        self.env.company.tp_room_properties_definition = [item for item in items if item["name"] != key]
        for room, values in kept.items():
            room.room_properties = values
        return True
