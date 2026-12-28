"""Neutral shared synchronization primitives for TPD direct attendance device gateway.

Extracted from legacy ENTI sync modules so ``device_gateway.py``, ``enti_day.py``,
and ``face_data.py`` share locking, payload hashing, time parsing, and realtime bus
notifications with zero dependency on ENTI cloud clients.
"""
import hashlib
import json
import logging
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from odoo import api, fields, models

from .attendance_common import DEFAULT_TZ

_logger = logging.getLogger(__name__)

ADVISORY_KEY_SOURCE_SYNC = 761129
BUS_TYPE = "tp_hr_attendance/updated"
FACE_BUS_TYPE = "tp_hr_attendance/face_updated"
LEGACY_ENTI_CRON_XMLID = "tp_hr_attendance.ir_cron_enti_attendance_sync"

DAY_KEYS = (
    "caLV",
    "vaoDau",
    "raCuoi",
    "diMuon",
    "veSom",
    "lamChinh",
    "lamThem",
    "congLam",
    "kyHieu",
    "dayOfWeek",
    "thuTrongTuan",
)


def digest_day_payload(day_obj):
    """Stable SHA-1 digest of daily machine attendance fields (change detection)."""
    payload = {key: (day_obj or {}).get(key) for key in DAY_KEYS}
    return hashlib.sha1(json.dumps(payload, sort_keys=True, default=str).encode()).hexdigest()


def parse_time_str(time_val, work_date, tz_name=DEFAULT_TZ):
    """Parse '08:15', '08:15:30', or ISO '2026-11-16T08:15:00' -> ('HH:MM', naive UTC datetime)."""
    if not time_val:
        return "", False
    time_str = str(time_val).strip()
    if not time_str or time_str in ("null", "None", "-"):
        return "", False

    zone = ZoneInfo(tz_name or DEFAULT_TZ)

    if "T" in time_str or " " in time_str:
        clean = time_str.replace("T", " ").split(".")[0]
        try:
            dt = datetime.strptime(clean, "%Y-%m-%d %H:%M:%S").replace(tzinfo=zone)
            utc_dt = dt.astimezone(UTC).replace(tzinfo=None)
            return dt.strftime("%H:%M"), utc_dt
        except ValueError:
            pass

    parts = time_str.split(":")
    if len(parts) >= 2:
        try:
            hour = int(parts[0])
            minute = int(parts[1])
            second = int(parts[2]) if len(parts) > 2 else 0
            local_dt = datetime.combine(work_date, datetime.min.time()).replace(
                hour=hour,
                minute=minute,
                second=second,
                tzinfo=zone,
            )
            utc_dt = local_dt.astimezone(UTC).replace(tzinfo=None)
            return f"{hour:02d}:{minute:02d}", utc_dt
        except (ValueError, TypeError):
            pass

    return time_str[:5], False


class AttendanceSourceSyncBase(models.Model):
    """Neutral synchronization, locking, mapping and bus helpers on ``tp.hr.attendance.source``."""

    _inherit = "tp.hr.attendance.source"

    def _lock_source_sync(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM tp_nguon_cham_cong WHERE id=%s FOR UPDATE", [self.id])
        self.invalidate_recordset()
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [ADVISORY_KEY_SOURCE_SYNC, self.id])

    # Backward-compatible alias for callers still referencing the legacy lock method name.
    def _lock_enti_sync(self):
        return self._lock_source_sync()

    def _tp_try_lock_source_sync(self, nowait=False):
        self.ensure_one()
        from psycopg2.errors import LockNotAvailable, SerializationFailure  # noqa: PLC0415

        self.env.cr.execute("SELECT pg_try_advisory_xact_lock(%s, %s)", [ADVISORY_KEY_SOURCE_SYNC, self.id])
        if not self.env.cr.fetchone()[0]:
            return False
        sql = "SELECT id FROM tp_nguon_cham_cong WHERE id=%s FOR UPDATE NOWAIT" if nowait else "SELECT id FROM tp_nguon_cham_cong WHERE id=%s FOR UPDATE"
        try:
            with self.env.cr.savepoint():
                self.env.cr.execute(sql, [self.id])
        except (LockNotAvailable, SerializationFailure):
            return False
        self.invalidate_recordset()
        return True

    def _tp_code_employees(self):
        """External PIN/code -> active employee, strictly from declared source codes (never by name)."""
        self.ensure_one()
        return {code.external_code: code.employee_id for code in self.sudo().code_ids if code.employee_id.active}

    def _tp_notify_attendance_updated(
        self,
        dates=(),
        health=None,
        employee_ids=(),
        change_type=None,
        received_clock=None,
        queue_depth=None,
        pending_map_count=None,
    ):
        """Broadcast non-sensitive attendance refresh hint to internal users via Odoo bus."""
        group = self.env.ref("base.group_user", raise_if_not_found=False)
        if not group:
            return
        changed = sorted({d.isoformat() for d in dates})
        emp_ids = sorted({int(eid) for eid in (employee_ids or ())})[:100]
        payload = {
            "source_id": self.id,
            "source_kind": self.kind,
            "at": fields.Datetime.now().isoformat(),
            "dates": changed if len(changed) <= 62 else [],
        }
        if len(changed) == 1:
            payload["work_date"] = changed[0]
        if emp_ids:
            payload["employee_ids"] = emp_ids
            if len(emp_ids) == 1:
                payload["employee_id"] = emp_ids[0]
        if health:
            payload["health"] = health
        if change_type:
            payload["change_type"] = str(change_type)
        if received_clock:
            payload["received_clock"] = str(received_clock)
        if queue_depth is not None:
            payload["queue_depth"] = max(0, int(queue_depth))
        if pending_map_count is not None:
            payload["pending_map_count"] = max(0, int(pending_map_count))
        try:
            self.env["bus.bus"].sudo()._sendone(group, BUS_TYPE, payload)
        except Exception as exc:  # noqa: BLE001 - bus hiccup must not roll back attendance
            _logger.warning("Could not broadcast attendance update: %s", exc)

    # Backward-compatible alias.
    def _tp_enti_notify(self, *args, **kwargs):
        return self._tp_notify_attendance_updated(*args, **kwargs)

    def _tp_notify_face_updated(self, profile_ids=(), task_id=None, sync_state=None, event="updated"):
        """Broadcast metadata-only face sync update to admin browsers (ZERO biometric data or PII)."""
        group = self.env.ref("base.group_system", raise_if_not_found=False)
        if not group:
            return
        payload = {
            "source_id": self.id if len(self) == 1 else False,
            "event": str(event or "updated"),
            "profile_ids": sorted({int(pid) for pid in (profile_ids or ())})[:100],
            "task_id": int(task_id) if task_id else False,
            "sync_state": str(sync_state or ""),
            "at": fields.Datetime.now().isoformat(),
        }
        try:
            self.env["bus.bus"].sudo()._sendone(group, FACE_BUS_TYPE, payload)
        except Exception as exc:  # noqa: BLE001
            _logger.warning("Could not broadcast face data update: %s", exc)

    @api.model
    def _tp_cron_enti_sync(self):
        """Retired ENTI cloud cron no-op kept solely to prevent errors if a legacy cron fires during upgrade."""
        cron = self.env.ref(LEGACY_ENTI_CRON_XMLID, raise_if_not_found=False)
        if cron and cron.sudo().active:
            cron.sudo().write({"active": False})
        _logger.info("Retired ENTI cloud attendance cron invoked; ignored and ensured inactive.")
