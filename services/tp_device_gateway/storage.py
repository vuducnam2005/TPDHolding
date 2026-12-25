"""Durable local SQLite WAL queue, bidirectional command queue, device telemetry and redacted logs."""
from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
from datetime import UTC, datetime, timedelta

from .adms import TRANSIENT_DEVICE_ERROR_CODES, CommandAck, DeviceDataRecord, NormalizedEvent
from .security import redact_mapping, redact_text


def _utc_now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _utc_iso(dt: datetime | None = None) -> str:
    val = dt or _utc_now()
    if val.tzinfo is None:
        val = val.replace(tzinfo=UTC)
    return val.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class EphemeralPhotoStore:
    """Short-lived in-memory JPEG token store for device-pull BIOPHOTO commands (never persisted/logged)."""

    def __init__(self, default_ttl_sec: int = 120):
        self._ttl = max(15, int(default_ttl_sec))
        self._lock = threading.Lock()
        self._items: dict[str, dict] = {}

    def put(self, device_serial: str, jpeg_bytes: bytes, *, ttl_sec: int | None = None, max_uses: int = 2) -> str:
        token = secrets.token_urlsafe(24)
        exp = time.monotonic() + max(15, int(ttl_sec or self._ttl))
        with self._lock:
            self._prune_locked()
            self._items[token] = {
                "serial": str(device_serial).strip(),
                "data": bytes(jpeg_bytes),
                "expires_at": exp,
                "uses_left": max(1, int(max_uses)),
            }
        return token

    def fetch(self, token: str, *, expected_serial: str = "") -> bytes | None:
        now = time.monotonic()
        with self._lock:
            self._prune_locked(now)
            item = self._items.get(token)
            if not item:
                return None
            if expected_serial and item["serial"] != expected_serial:
                return None
            if item["expires_at"] <= now or item["uses_left"] <= 0:
                self._items.pop(token, None)
                return None
            item["uses_left"] -= 1
            data = item["data"]
            if item["uses_left"] <= 0:
                self._items.pop(token, None)
            return data

    def revoke(self, token: str) -> None:
        with self._lock:
            self._items.pop(token, None)

    def _prune_locked(self, now: float | None = None) -> None:
        ts = time.monotonic() if now is None else now
        expired = [k for k, v in self._items.items() if v["expires_at"] <= ts or v["uses_left"] <= 0]
        for k in expired:
            self._items.pop(k, None)


class GatewayStorage:
    """Persistent WAL-mode SQLite store guaranteeing zero event/command loss during outages."""

    def __init__(self, db_path: str, *, max_pending: int = 50000, warn_threshold: int = 100, log_ring_max: int = 500):
        self.db_path = db_path
        self.max_pending = max(10, int(max_pending))
        self.warn_threshold = max(1, int(warn_threshold))
        self.log_ring_max = max(50, int(log_ring_max))
        self._lock = threading.Lock()
        parent = os.path.dirname(os.path.abspath(db_path))
        if parent and db_path != ":memory:":
            os.makedirs(parent, exist_ok=True)
        self._conn = sqlite3.connect(db_path, check_same_thread=False, timeout=15.0)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def _init_schema(self) -> None:
        with self._lock:
            cur = self._conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL")
            cur.execute("PRAGMA synchronous=FULL")
            cur.execute("PRAGMA busy_timeout=5000")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS queued_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    dedupe_key TEXT NOT NULL UNIQUE,
                    raw_payload_hash TEXT NOT NULL,
                    device_id TEXT NOT NULL,
                    device_serial TEXT NOT NULL,
                    employee_code TEXT NOT NULL,
                    event_time_device TEXT NOT NULL,
                    event_time_device_utc TEXT NOT NULL,
                    event_time_server TEXT NOT NULL,
                    event_type TEXT NOT NULL,
                    punch_state TEXT NOT NULL,
                    verify_mode TEXT NOT NULL,
                    work_date TEXT NOT NULL,
                    transaction_id TEXT NOT NULL,
                    raw_line TEXT NOT NULL,
                    received_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT NOT NULL,
                    last_error TEXT NOT NULL DEFAULT '',
                    delivered_at TEXT NOT NULL DEFAULT '',
                    odoo_state TEXT NOT NULL DEFAULT '',
                    latency_ms INTEGER NOT NULL DEFAULT 0
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_qe_status_retry ON queued_events(status, next_retry_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_qe_raw_hash ON queued_events(device_serial, raw_payload_hash)")
            cur.execute("""
                CREATE TABLE IF NOT EXISTS device_state (
                    device_serial TEXT PRIMARY KEY,
                    device_id TEXT NOT NULL,
                    last_ip TEXT NOT NULL DEFAULT '',
                    last_user_agent TEXT NOT NULL DEFAULT '',
                    last_seen_at TEXT NOT NULL DEFAULT '',
                    last_handshake_at TEXT NOT NULL DEFAULT '',
                    last_attlog_at TEXT NOT NULL DEFAULT '',
                    last_attlog_stamp TEXT NOT NULL DEFAULT '0',
                    total_requests INTEGER NOT NULL DEFAULT 0,
                    total_events_received INTEGER NOT NULL DEFAULT 0
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS gateway_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS redacted_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts TEXT NOT NULL,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL
                )
            """)
            # Bidirectional device command queue
            cur.execute("""
                CREATE TABLE IF NOT EXISTS device_commands (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    command_uid TEXT NOT NULL UNIQUE,
                    device_serial TEXT NOT NULL,
                    pin TEXT NOT NULL DEFAULT '',
                    operation_type TEXT NOT NULL,
                    data_version INTEGER NOT NULL DEFAULT 0,
                    command_text TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    max_attempts INTEGER NOT NULL DEFAULT 3,
                    timeout_sec INTEGER NOT NULL DEFAULT 45,
                    next_retry_at TEXT NOT NULL,
                    timeout_at TEXT NOT NULL DEFAULT '',
                    return_code INTEGER,
                    response_cmd TEXT NOT NULL DEFAULT '',
                    response_meta_json TEXT NOT NULL DEFAULT '{}',
                    last_error TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    sent_at TEXT NOT NULL DEFAULT '',
                    acked_at TEXT NOT NULL DEFAULT '',
                    updated_at TEXT NOT NULL,
                    callback_status TEXT NOT NULL DEFAULT 'none',
                    callback_attempts INTEGER NOT NULL DEFAULT 0,
                    callback_next_retry_at TEXT NOT NULL DEFAULT '',
                    pending_photo_b64 TEXT NOT NULL DEFAULT ''
                )
            """)
            dc_cols = {r[1] for r in cur.execute("PRAGMA table_info(device_commands)").fetchall()}
            if "pending_photo_b64" not in dc_cols:
                cur.execute("ALTER TABLE device_commands ADD COLUMN pending_photo_b64 TEXT NOT NULL DEFAULT ''")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dc_serial_status ON device_commands(device_serial, status, next_retry_at)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dc_serial_pin ON device_commands(device_serial, pin, data_version)")
            cur.execute("CREATE INDEX IF NOT EXISTS idx_dc_cb ON device_commands(callback_status, callback_next_retry_at)")
            # Start integer ADMS CmdID at >= 1000 for clean positive numeric IDs
            seq_row = cur.execute("SELECT seq FROM sqlite_sequence WHERE name = 'device_commands'").fetchone()
            if seq_row is None:
                cur.execute("INSERT INTO sqlite_sequence(name, seq) VALUES('device_commands', 1000)")
            elif int(seq_row["seq"] or 0) < 1000:
                cur.execute("UPDATE sqlite_sequence SET seq = 1000 WHERE name = 'device_commands'")

            # Device firmware & capability telemetry
            cur.execute("""
                CREATE TABLE IF NOT EXISTS device_capabilities (
                    device_serial TEXT PRIMARY KEY,
                    device_name TEXT NOT NULL DEFAULT '',
                    firmware_version TEXT NOT NULL DEFAULT '',
                    push_version TEXT NOT NULL DEFAULT '',
                    platform TEXT NOT NULL DEFAULT '',
                    user_count INTEGER,
                    face_count INTEGER,
                    fp_count INTEGER,
                    options_json TEXT NOT NULL DEFAULT '{}',
                    info_json TEXT NOT NULL DEFAULT '{}',
                    updated_at TEXT NOT NULL DEFAULT ''
                )
            """)

            # Read-back per-PIN snapshots observed from device (metadata only)
            cur.execute("""
                CREATE TABLE IF NOT EXISTS device_snapshots (
                    device_serial TEXT NOT NULL,
                    pin TEXT NOT NULL,
                    user_exists INTEGER NOT NULL DEFAULT 0,
                    user_name TEXT NOT NULL DEFAULT '',
                    privilege TEXT NOT NULL DEFAULT '',
                    card_no TEXT NOT NULL DEFAULT '',
                    biophoto_count INTEGER NOT NULL DEFAULT 0,
                    biodata_face_count INTEGER NOT NULL DEFAULT 0,
                    fp_count INTEGER NOT NULL DEFAULT 0,
                    bio_major_ver TEXT NOT NULL DEFAULT '',
                    bio_minor_ver TEXT NOT NULL DEFAULT '',
                    last_content_sha256 TEXT NOT NULL DEFAULT '',
                    observed_at TEXT NOT NULL DEFAULT '',
                    user_seen_at TEXT NOT NULL DEFAULT '',
                    biodata_seen_at TEXT NOT NULL DEFAULT '',
                    biophoto_seen_at TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (device_serial, pin)
                )
            """)
            ds_cols = {r[1] for r in cur.execute("PRAGMA table_info(device_snapshots)").fetchall()}
            for col in ("user_seen_at", "biodata_seen_at", "biophoto_seen_at"):
                if col not in ds_cols:
                    cur.execute(f"ALTER TABLE device_snapshots ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")

            # Outbox for observed device data callbacks to Odoo
            cur.execute("""
                CREATE TABLE IF NOT EXISTS device_data_outbox (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    device_serial TEXT NOT NULL,
                    source_table TEXT NOT NULL,
                    payload_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    next_retry_at TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    delivered_at TEXT NOT NULL DEFAULT ''
                )
            """)
            cur.execute("CREATE INDEX IF NOT EXISTS idx_ddo_status ON device_data_outbox(status, next_retry_at)")
            self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------------ meta / logs
    def get_meta(self, key: str, default: str = "") -> str:
        with self._lock:
            row = self._conn.execute("SELECT value FROM gateway_meta WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row else default

    def set_meta(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO gateway_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, str(value)),
            )
            self._conn.commit()

    def is_intake_paused(self) -> bool:
        return self.get_meta("intake_paused", "0") == "1"

    def set_intake_paused(self, paused: bool) -> bool:
        val = "1" if paused else "0"
        self.set_meta("intake_paused", val)
        return paused

    def append_log(self, level: str, message: str) -> None:
        safe = redact_text(message)
        ts = _utc_iso()
        with self._lock:
            self._conn.execute("INSERT INTO redacted_logs(ts, level, message) VALUES(?, ?, ?)", (ts, level.upper(), safe))
            self._conn.execute(
                "DELETE FROM redacted_logs WHERE id <= (SELECT COALESCE(MAX(id), 0) - ? FROM redacted_logs)",
                (self.log_ring_max,),
            )
            self._conn.commit()

    def get_recent_logs(self, limit: int = 100) -> list[dict[str, str]]:
        lim = max(1, min(500, int(limit or 100)))
        with self._lock:
            rows = self._conn.execute(
                "SELECT ts, level, message FROM redacted_logs ORDER BY id DESC LIMIT ?",
                (lim,),
            ).fetchall()
            return [{"ts": r["ts"], "level": r["level"], "message": r["message"]} for r in reversed(rows)]

    # ------------------------------------------------------------------ device telemetry & capabilities
    def record_device_contact(
        self,
        *,
        device_serial: str,
        device_id: str,
        client_ip: str,
        user_agent: str,
        kind: str,
        attlog_stamp: str | None = None,
        events_count: int = 0,
    ) -> None:
        now = _utc_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM device_state WHERE device_serial = ?",
                (device_serial,),
            ).fetchone()
            if row is None:
                self._conn.execute(
                    """
                    INSERT INTO device_state(
                        device_serial, device_id, last_ip, last_user_agent, last_seen_at,
                        last_handshake_at, last_attlog_at, last_attlog_stamp, total_requests, total_events_received
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        device_serial,
                        device_id,
                        client_ip,
                        user_agent[:128],
                        now,
                        now if kind == "handshake" else "",
                        now if kind == "attlog" else "",
                        (attlog_stamp or "0").strip() or "0",
                        1,
                        max(0, int(events_count)),
                    ),
                )
            else:
                hs = now if kind == "handshake" else row["last_handshake_at"]
                att = now if kind == "attlog" else row["last_attlog_at"]
                stamp = (attlog_stamp.strip() if attlog_stamp and attlog_stamp.strip() else row["last_attlog_stamp"])
                self._conn.execute(
                    """
                    UPDATE device_state
                       SET device_id = ?,
                           last_ip = ?,
                           last_user_agent = ?,
                           last_seen_at = ?,
                           last_handshake_at = ?,
                           last_attlog_at = ?,
                           last_attlog_stamp = ?,
                           total_requests = total_requests + 1,
                           total_events_received = total_events_received + ?
                     WHERE device_serial = ?
                    """,
                    (device_id, client_ip, user_agent[:128], now, hs, att, stamp, max(0, int(events_count)), device_serial),
                )
            self._conn.commit()

    def get_device_stamp(self, device_serial: str) -> str:
        with self._lock:
            row = self._conn.execute(
                "SELECT last_attlog_stamp FROM device_state WHERE device_serial = ?",
                (device_serial,),
            ).fetchone()
            return (row["last_attlog_stamp"] or "0") if row else "0"

    def update_device_capabilities(
        self,
        device_serial: str,
        *,
        options: dict[str, str] | None = None,
        info: dict[str, str] | None = None,
    ) -> dict:
        now = _utc_iso()
        with self._lock:
            row = self._conn.execute(
                "SELECT * FROM device_capabilities WHERE device_serial = ?",
                (device_serial,),
            ).fetchone()
            cur_opts = json.loads(row["options_json"]) if row and row["options_json"] else {}
            cur_info = json.loads(row["info_json"]) if row and row["info_json"] else {}
            if options:
                cur_opts.update(redact_mapping(options))
            if info:
                cur_info.update(redact_mapping(info))
            merged = {**cur_opts, **cur_info}

            def _pick(*keys: str, default: str = "") -> str:
                for k in keys:
                    if merged.get(k):
                        return str(merged[k])[:128]
                return default

            def _pick_int(*keys: str, prev: int | None = None) -> int | None:
                for k in keys:
                    if k in merged and str(merged[k]).strip().isdigit():
                        return int(str(merged[k]).strip())
                return prev

            dev_name = _pick("~DeviceName", "DeviceName", default=(row["device_name"] if row else ""))
            fw_ver = _pick("FWVersion", "FirmVer", "~FirmwareVersion", default=(row["firmware_version"] if row else ""))
            push_ver = _pick("PushVersion", "pushver", default=(row["push_version"] if row else ""))
            platform = _pick("~Platform", "Platform", default=(row["platform"] if row else ""))
            user_cnt = _pick_int("UserCount", prev=(row["user_count"] if row else None))
            face_cnt = _pick_int("FaceCount", "BioPhotoCount", prev=(row["face_count"] if row else None))
            fp_cnt = _pick_int("FPCount", prev=(row["fp_count"] if row else None))

            # Fallback parsing of comma-separated positional INFO line:
            # e.g. Ver 6.60...,UserCount,FPCount,AttLogCount,IP,...
            raw_info = str(cur_info.get("raw_info_line") or "").strip()
            if raw_info and "," in raw_info:
                parts = [p.strip() for p in raw_info.split(",")]
                if not fw_ver and parts and parts[0]:
                    fw_ver = parts[0][:128]
                if user_cnt is None and len(parts) > 1 and parts[1].isdigit():
                    user_cnt = int(parts[1])
                if fp_cnt is None and len(parts) > 2 and parts[2].isdigit():
                    fp_cnt = int(parts[2])

            self._conn.execute(
                """
                INSERT INTO device_capabilities(
                    device_serial, device_name, firmware_version, push_version, platform,
                    user_count, face_count, fp_count, options_json, info_json, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(device_serial) DO UPDATE SET
                    device_name=excluded.device_name,
                    firmware_version=excluded.firmware_version,
                    push_version=excluded.push_version,
                    platform=excluded.platform,
                    user_count=excluded.user_count,
                    face_count=excluded.face_count,
                    fp_count=excluded.fp_count,
                    options_json=excluded.options_json,
                    info_json=excluded.info_json,
                    updated_at=excluded.updated_at
                """,
                (
                    device_serial,
                    dev_name,
                    fw_ver,
                    push_ver,
                    platform,
                    user_cnt,
                    face_cnt,
                    fp_cnt,
                    json.dumps(cur_opts, ensure_ascii=False, sort_keys=True),
                    json.dumps(cur_info, ensure_ascii=False, sort_keys=True),
                    now,
                ),
            )
            self._conn.commit()
            return self._get_capabilities_locked(device_serial)

    def _get_capabilities_locked(self, device_serial: str) -> dict:
        row = self._conn.execute(
            "SELECT * FROM device_capabilities WHERE device_serial = ?",
            (device_serial,),
        ).fetchone()
        if not row:
            return {"device_serial": device_serial, "options": {}, "info": {}}
        return {
            "device_serial": row["device_serial"],
            "device_name": row["device_name"],
            "firmware_version": row["firmware_version"],
            "push_version": row["push_version"],
            "platform": row["platform"],
            "user_count": row["user_count"],
            "face_count": row["face_count"],
            "fp_count": row["fp_count"],
            "options": json.loads(row["options_json"] or "{}"),
            "info": json.loads(row["info_json"] or "{}"),
            "updated_at": row["updated_at"],
        }

    def get_all_capabilities(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT device_serial FROM device_capabilities ORDER BY device_serial").fetchall()
            return [self._get_capabilities_locked(r["device_serial"]) for r in rows]

    def record_device_data_records(
        self,
        device_serial: str,
        source_table: str,
        records: list[DeviceDataRecord],
        *,
        queue_for_odoo: bool = True,
    ) -> dict:
        """Persist observed metadata per PIN into device_snapshots and queue metadata callback to Odoo."""
        now = _utc_iso()
        by_pin: dict[str, dict] = {}
        for rec in records:
            if not rec.pin or rec.record_type == "oplog":
                continue
            slot = by_pin.setdefault(rec.pin, {
                "pin": rec.pin,
                "user_seen": False,
                "user_name": "",
                "privilege": "",
                "card_no": "",
                "biophoto_seen": 0,
                "biodata_face_seen": 0,
                "fp_seen": 0,
                "bio_major_ver": "",
                "bio_minor_ver": "",
                "content_sha256": "",
                "records": [],
            })
            slot["records"].append(rec.to_meta_dict())
            if rec.record_type == "user":
                slot["user_seen"] = True
                if rec.name:
                    slot["user_name"] = rec.name
                if rec.privilege:
                    slot["privilege"] = rec.privilege
                if rec.card:
                    slot["card_no"] = rec.card
            elif rec.record_type == "biophoto":
                slot["biophoto_seen"] += 1
                if rec.content_sha256:
                    slot["content_sha256"] = rec.content_sha256
            elif rec.record_type in ("biodata", "face"):
                if rec.record_type == "face" or rec.bio_type in ("9", "2", ""):
                    slot["biodata_face_seen"] += 1
                if rec.major_ver:
                    slot["bio_major_ver"] = rec.major_ver
                if rec.minor_ver:
                    slot["bio_minor_ver"] = rec.minor_ver
                if rec.content_sha256:
                    slot["content_sha256"] = rec.content_sha256
            elif rec.record_type == "fp":
                slot["fp_seen"] += 1

        with self._lock:
            for pin, slot in by_pin.items():
                prev = self._conn.execute(
                    "SELECT * FROM device_snapshots WHERE device_serial = ? AND pin = ?",
                    (device_serial, pin),
                ).fetchone()
                user_exists = 1 if (slot["user_seen"] or (prev and prev["user_exists"])) else 0
                user_name = slot["user_name"] or (prev["user_name"] if prev else "")
                privilege = slot["privilege"] or (prev["privilege"] if prev else "")
                card_no = slot["card_no"] or (prev["card_no"] if prev else "")
                biophoto_cnt = slot["biophoto_seen"] if slot["biophoto_seen"] > 0 else (prev["biophoto_count"] if prev else 0)
                biodata_cnt = slot["biodata_face_seen"] if slot["biodata_face_seen"] > 0 else (prev["biodata_face_count"] if prev else 0)
                fp_cnt = slot["fp_seen"] if slot["fp_seen"] > 0 else (prev["fp_count"] if prev else 0)
                maj = slot["bio_major_ver"] or (prev["bio_major_ver"] if prev else "")
                minv = slot["bio_minor_ver"] or (prev["bio_minor_ver"] if prev else "")
                csha = slot["content_sha256"] or (prev["last_content_sha256"] if prev else "")
                user_seen_at = now if slot["user_seen"] else (prev["user_seen_at"] if prev else "")
                biodata_seen_at = now if slot["biodata_face_seen"] > 0 else (prev["biodata_seen_at"] if prev else "")
                biophoto_seen_at = now if slot["biophoto_seen"] > 0 else (prev["biophoto_seen_at"] if prev else "")
                self._conn.execute(
                    """
                    INSERT INTO device_snapshots(
                        device_serial, pin, user_exists, user_name, privilege, card_no,
                        biophoto_count, biodata_face_count, fp_count, bio_major_ver, bio_minor_ver,
                        last_content_sha256, observed_at, user_seen_at, biodata_seen_at, biophoto_seen_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(device_serial, pin) DO UPDATE SET
                        user_exists=excluded.user_exists,
                        user_name=excluded.user_name,
                        privilege=excluded.privilege,
                        card_no=excluded.card_no,
                        biophoto_count=excluded.biophoto_count,
                        biodata_face_count=excluded.biodata_face_count,
                        fp_count=excluded.fp_count,
                        bio_major_ver=excluded.bio_major_ver,
                        bio_minor_ver=excluded.bio_minor_ver,
                        last_content_sha256=excluded.last_content_sha256,
                        observed_at=excluded.observed_at,
                        user_seen_at=excluded.user_seen_at,
                        biodata_seen_at=excluded.biodata_seen_at,
                        biophoto_seen_at=excluded.biophoto_seen_at
                    """,
                    (
                        device_serial, pin, user_exists, user_name, privilege, card_no,
                        biophoto_cnt, biodata_cnt, fp_cnt, maj, minv, csha, now,
                        user_seen_at, biodata_seen_at, biophoto_seen_at,
                    ),
                )
            if queue_for_odoo and by_pin:
                outbox_payload = {
                    "device_serial": device_serial,
                    "table": source_table,
                    "observed_at": now,
                    "pins": [
                        {
                            "pin": pin,
                            "user_seen": s["user_seen"],
                            "user_name": s["user_name"],
                            "privilege": s["privilege"],
                            "card_no": s["card_no"],
                            "biophoto_count": s["biophoto_seen"],
                            "biodata_face_count": s["biodata_face_seen"],
                            "fp_count": s["fp_seen"],
                            "bio_major_ver": s["bio_major_ver"],
                            "bio_minor_ver": s["bio_minor_ver"],
                            "content_sha256": s["content_sha256"],
                        }
                        for pin, s in by_pin.items()
                    ],
                }
                self._conn.execute(
                    """
                    INSERT INTO device_data_outbox(device_serial, source_table, payload_json, status, attempts, next_retry_at, created_at)
                    VALUES (?, ?, ?, 'pending', 0, ?, ?)
                    """,
                    (device_serial, source_table, json.dumps(outbox_payload, ensure_ascii=False), now, now),
                )
            self._conn.commit()
        return {"pins_updated": len(by_pin), "records": len(records)}

    def get_device_snapshots(self, device_serial: str = "", pin: str = "") -> list[dict]:
        with self._lock:
            sql = "SELECT * FROM device_snapshots WHERE 1=1"
            params: list = []
            if device_serial:
                sql += " AND device_serial = ?"
                params.append(device_serial)
            if pin:
                sql += " AND pin = ?"
                params.append(pin)
            sql += " ORDER BY device_serial, length(pin), pin"
            return [dict(r) for r in self._conn.execute(sql, params).fetchall()]

    # ------------------------------------------------------------------ durable bidirectional command queue
    @staticmethod
    def _public_cmd_row(row: sqlite3.Row) -> dict:
        """Return safe redacted representation of a command (NEVER exposes raw command_text/biometrics)."""
        meta = {}
        try:
            meta = json.loads(row["response_meta_json"] or "{}")
        except ValueError:
            meta = {}
        return {
            "cmd_id": row["id"],
            "command_uid": row["command_uid"],
            "device_serial": row["device_serial"],
            "pin": row["pin"],
            "operation_type": row["operation_type"],
            "data_version": row["data_version"],
            "status": row["status"],
            "attempts": row["attempts"],
            "max_attempts": row["max_attempts"],
            "return_code": row["return_code"],
            "response_cmd": row["response_cmd"],
            "response_meta": meta,
            "last_error": row["last_error"],
            "created_at": row["created_at"],
            "sent_at": row["sent_at"],
            "acked_at": row["acked_at"],
            "updated_at": row["updated_at"],
            "callback_status": row["callback_status"],
        }

    def enqueue_command(
        self,
        *,
        command_uid: str,
        device_serial: str,
        operation_type: str,
        command_text: str,
        pin: str = "",
        data_version: int = 0,
        max_attempts: int = 3,
        timeout_sec: int = 45,
        pending_photo_b64: str = "",
    ) -> dict:
        """Atomically enqueue a device command with idempotency and version conflict superseding."""
        uid = str(command_uid or "").strip()
        sn = str(device_serial or "").strip()
        op = str(operation_type or "").strip()
        pin_s = str(pin or "").strip()
        ver = max(0, int(data_version or 0))
        now = _utc_iso()

        with self._lock:
            existing = self._conn.execute(
                "SELECT * FROM device_commands WHERE command_uid = ?",
                (uid,),
            ).fetchone()
            if existing:
                return {"created": False, "command": self._public_cmd_row(existing), "superseded_uids": []}

            superseded_uids: list[str] = []
            initial_status = "queued"
            initial_error = ""
            initial_cb = "none"

            if pin_s and ver > 0:
                # Reject stale older version if a strictly newer active/succeeded command already exists
                newer = self._conn.execute(
                    """
                    SELECT command_uid, data_version FROM device_commands
                     WHERE device_serial = ? AND pin = ? AND data_version > ?
                       AND status IN ('queued', 'sent', 'succeeded')
                     ORDER BY data_version DESC LIMIT 1
                    """,
                    (sn, pin_s, ver),
                ).fetchone()
                if newer:
                    initial_status = "superseded"
                    initial_error = f"superseded_by_version_{newer['data_version']}"
                    initial_cb = "pending"
                else:
                    # Supersede any still-queued older version commands for the same (device_serial, pin)
                    older_rows = self._conn.execute(
                        """
                        SELECT id, command_uid FROM device_commands
                         WHERE device_serial = ? AND pin = ? AND data_version > 0 AND data_version < ?
                           AND status = 'queued'
                        """,
                        (sn, pin_s, ver),
                    ).fetchall()
                    for old_r in older_rows:
                        superseded_uids.append(old_r["command_uid"])
                        self._conn.execute(
                            """
                            UPDATE device_commands
                               SET status = 'superseded',
                                   last_error = ?,
                                   updated_at = ?,
                                   callback_status = 'pending',
                                   callback_next_retry_at = ?,
                                   pending_photo_b64 = ''
                             WHERE id = ?
                            """,
                            (f"superseded_by_version_{ver}", now, now, old_r["id"]),
                        )

            cur = self._conn.execute(
                """
                INSERT INTO device_commands(
                    command_uid, device_serial, pin, operation_type, data_version, command_text,
                    status, attempts, max_attempts, timeout_sec, next_retry_at, last_error,
                    created_at, updated_at, callback_status, callback_next_retry_at, pending_photo_b64
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    uid,
                    sn,
                    pin_s,
                    op,
                    ver,
                    command_text,
                    initial_status,
                    max(1, int(max_attempts)),
                    max(5, int(timeout_sec)),
                    now,
                    initial_error,
                    now,
                    now,
                    initial_cb,
                    now if initial_cb == "pending" else "",
                    "" if initial_status != "queued" else str(pending_photo_b64 or ""),
                ),
            )
            new_row = self._conn.execute("SELECT * FROM device_commands WHERE id = ?", (cur.lastrowid,)).fetchone()
            self._conn.commit()
            return {"created": True, "command": self._public_cmd_row(new_row), "superseded_uids": superseded_uids}

    def cancel_command(self, command_uid: str) -> dict | None:
        now = _utc_iso()
        with self._lock:
            row = self._conn.execute("SELECT * FROM device_commands WHERE command_uid = ?", (command_uid,)).fetchone()
            if not row:
                return None
            if row["status"] == "queued":
                self._conn.execute(
                    """
                    UPDATE device_commands
                       SET status = 'cancelled',
                           last_error = 'cancelled_by_admin',
                           updated_at = ?,
                           callback_status = 'pending',
                           callback_next_retry_at = ?,
                           pending_photo_b64 = ''
                     WHERE id = ?
                    """,
                    (now, now, row["id"]),
                )
                self._conn.commit()
                row = self._conn.execute("SELECT * FROM device_commands WHERE id = ?", (row["id"],)).fetchone()
            return self._public_cmd_row(row)

    def expire_timed_out_commands(self, device_serial: str = "", *, now: datetime | None = None) -> int:
        """Retry or fail any 'sent' commands whose timeout_at has passed."""
        now_dt = now or _utc_now()
        now_iso = _utc_iso(now_dt)
        changed = 0
        with self._lock:
            sql = "SELECT * FROM device_commands WHERE status = 'sent' AND timeout_at != '' AND timeout_at <= ?"
            params: list = [now_iso]
            if device_serial:
                sql += " AND device_serial = ?"
                params.append(device_serial)
            rows = self._conn.execute(sql, params).fetchall()
            for r in rows:
                changed += 1
                if int(r["attempts"]) < int(r["max_attempts"]):
                    backoff = min(60, 5 * (2 ** max(0, int(r["attempts"]) - 1)))
                    next_try = _utc_iso(now_dt + timedelta(seconds=backoff))
                    self._conn.execute(
                        """
                        UPDATE device_commands
                           SET status = 'queued',
                               next_retry_at = ?,
                               timeout_at = '',
                               last_error = 'command_timeout_retrying',
                               updated_at = ?
                         WHERE id = ?
                        """,
                        (next_try, now_iso, r["id"]),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE device_commands
                           SET status = 'timeout',
                               timeout_at = '',
                               last_error = 'device_command_timeout',
                               updated_at = ?,
                               callback_status = 'pending',
                               callback_next_retry_at = ?,
                               pending_photo_b64 = ''
                         WHERE id = ?
                        """,
                        (now_iso, now_iso, r["id"]),
                    )
            if changed:
                self._conn.commit()
        return changed

    def dequeue_next_command(self, device_serial: str, *, now: datetime | None = None) -> dict | None:
        """Pick at most 1 due command for device_serial when no other command is in-flight."""
        now_dt = now or _utc_now()
        now_iso = _utc_iso(now_dt)
        self.expire_timed_out_commands(device_serial, now=now_dt)
        with self._lock:
            in_flight = self._conn.execute(
                "SELECT id FROM device_commands WHERE device_serial = ? AND status = 'sent' LIMIT 1",
                (device_serial,),
            ).fetchone()
            if in_flight:
                return None
            row = self._conn.execute(
                """
                SELECT * FROM device_commands
                 WHERE device_serial = ?
                   AND status = 'queued'
                   AND next_retry_at <= ?
                 ORDER BY id ASC
                 LIMIT 1
                """,
                (device_serial, now_iso),
            ).fetchone()
            if not row:
                return None
            timeout_at = _utc_iso(now_dt + timedelta(seconds=max(5, int(row["timeout_sec"] or 45))))
            self._conn.execute(
                """
                UPDATE device_commands
                   SET status = 'sent',
                       attempts = attempts + 1,
                       sent_at = ?,
                       timeout_at = ?,
                       updated_at = ?,
                       callback_status = 'pending',
                       callback_next_retry_at = ?
                 WHERE id = ?
                """,
                (now_iso, timeout_at, now_iso, now_iso, row["id"]),
            )
            # Clear fresh-observation markers at dequeue time so read-back verification is 100% race-free
            if row["pin"]:
                if row["operation_type"] in ("verify_biodata", "query_biodata"):
                    self._conn.execute(
                        "UPDATE device_snapshots SET biodata_seen_at = '' WHERE device_serial = ? AND pin = ?",
                        (device_serial, row["pin"]),
                    )
                elif row["operation_type"] in ("verify_userinfo", "query_userinfo"):
                    self._conn.execute(
                        "UPDATE device_snapshots SET user_seen_at = '', biodata_seen_at = '', biophoto_seen_at = '' "
                        "WHERE device_serial = ? AND pin = ?",
                        (device_serial, row["pin"]),
                    )
            updated = self._conn.execute("SELECT * FROM device_commands WHERE id = ?", (row["id"],)).fetchone()
            self._conn.commit()
            return {
                "cmd_id": updated["id"],
                "command_uid": updated["command_uid"],
                "operation_type": updated["operation_type"],
                "pin": updated["pin"],
                "command_text": updated["command_text"],
                "pending_photo_b64": updated["pending_photo_b64"] or "",
            }

    def record_command_ack(self, device_serial: str, ack: CommandAck, *, now: datetime | None = None) -> dict:
        """Process devicecmd ACK strictly verifying device_serial match and guarding against stale ACKs."""
        now_dt = now or _utc_now()
        now_iso = _utc_iso(now_dt)
        with self._lock:
            row = self._conn.execute("SELECT * FROM device_commands WHERE id = ?", (int(ack.cmd_id),)).fetchone()
            if not row:
                return {"accepted": False, "reason": "unknown_cmd_id"}
            if row["device_serial"] != device_serial:
                return {"accepted": False, "reason": "wrong_serial"}
            if row["status"] in ("succeeded", "failed", "timeout", "superseded", "cancelled"):
                return {"accepted": False, "reason": "stale_terminal_ack", "command_uid": row["command_uid"]}

            safe_extra = redact_mapping(ack.extra) if ack.extra else {}
            if ack.return_code == 0:
                new_status = "succeeded"
                last_err = ""
                cb_status = "pending"
                next_retry = now_iso
            elif ack.return_code in TRANSIENT_DEVICE_ERROR_CODES and int(row["attempts"]) < int(row["max_attempts"]):
                new_status = "queued"
                backoff = min(60, 5 * (2 ** max(0, int(row["attempts"]) - 1)))
                last_err = f"device_transient_return_{ack.return_code}"
                cb_status = "none"
                next_retry = _utc_iso(now_dt + timedelta(seconds=backoff))
            else:
                new_status = "failed"
                last_err = f"device_return_{ack.return_code}"
                cb_status = "pending"
                next_retry = now_iso

            self._conn.execute(
                """
                UPDATE device_commands
                   SET status = ?,
                       return_code = ?,
                       response_cmd = ?,
                       response_meta_json = ?,
                       last_error = ?,
                       acked_at = ?,
                       timeout_at = '',
                       next_retry_at = ?,
                       updated_at = ?,
                       callback_status = ?,
                       callback_next_retry_at = ?
                 WHERE id = ?
                """,
                (
                    new_status,
                    int(ack.return_code),
                    ack.cmd[:120],
                    json.dumps(safe_extra, ensure_ascii=False, sort_keys=True),
                    redact_text(last_err)[:240],
                    now_iso,
                    next_retry,
                    now_iso,
                    cb_status,
                    now_iso if cb_status == "pending" else "",
                    row["id"],
                ),
            )
            # Reconcile device_snapshots on confirmed delete or read-back verification commands
            if new_status == "succeeded" and row["pin"]:
                op = row["operation_type"]
                if op in ("delete_face", "delete_biophoto", "delete_biodata", "archive_remove_face"):
                    self._conn.execute(
                        """
                        UPDATE device_snapshots
                           SET biophoto_count = 0, biodata_face_count = 0,
                               bio_major_ver = '', bio_minor_ver = '', observed_at = ?
                         WHERE device_serial = ? AND pin = ?
                        """,
                        (now_iso, device_serial, row["pin"]),
                    )
                elif op in ("delete_user",):
                    self._conn.execute(
                        "DELETE FROM device_snapshots WHERE device_serial = ? AND pin = ?",
                        (device_serial, row["pin"]),
                    )
                elif op in ("verify_biodata", "query_biodata"):
                    snap = self._conn.execute(
                        "SELECT * FROM device_snapshots WHERE device_serial = ? AND pin = ?",
                        (device_serial, row["pin"]),
                    ).fetchone()
                    if not snap:
                        self._conn.execute(
                            """
                            INSERT INTO device_snapshots(
                                device_serial, pin, user_exists, biophoto_count, biodata_face_count, observed_at
                            ) VALUES (?, ?, 0, 0, 0, ?)
                            """,
                            (device_serial, row["pin"], now_iso),
                        )
                    elif not snap["biodata_seen_at"]:
                        self._conn.execute(
                            """
                            UPDATE device_snapshots
                               SET biodata_face_count = 0, bio_major_ver = '', bio_minor_ver = '', observed_at = ?
                             WHERE device_serial = ? AND pin = ?
                            """,
                            (now_iso, device_serial, row["pin"]),
                        )
                elif op in ("verify_userinfo", "query_userinfo"):
                    snap = self._conn.execute(
                        "SELECT * FROM device_snapshots WHERE device_serial = ? AND pin = ?",
                        (device_serial, row["pin"]),
                    ).fetchone()
                    if not snap:
                        self._conn.execute(
                            """
                            INSERT INTO device_snapshots(
                                device_serial, pin, user_exists, biophoto_count, biodata_face_count, observed_at
                            ) VALUES (?, ?, 0, 0, 0, ?)
                            """,
                            (device_serial, row["pin"], now_iso),
                        )
                    elif not snap["user_seen_at"]:
                        self._conn.execute(
                            """
                            UPDATE device_snapshots
                               SET user_exists = 0, biophoto_count = 0, biodata_face_count = 0,
                                   bio_major_ver = '', bio_minor_ver = '', observed_at = ?
                             WHERE device_serial = ? AND pin = ?
                            """,
                            (now_iso, device_serial, row["pin"]),
                        )
                    elif not snap["biodata_seen_at"]:
                        self._conn.execute(
                            """
                            UPDATE device_snapshots
                               SET biodata_face_count = 0, bio_major_ver = '', bio_minor_ver = '', observed_at = ?
                             WHERE device_serial = ? AND pin = ?
                            """,
                            (now_iso, device_serial, row["pin"]),
                        )

                # Attach verified snapshot metadata directly to response_meta for Odoo callback
                snap_after = self._conn.execute(
                    "SELECT * FROM device_snapshots WHERE device_serial = ? AND pin = ?",
                    (device_serial, row["pin"]),
                ).fetchone()
                if snap_after:
                    safe_extra["pin_snapshot"] = {
                        "pin": snap_after["pin"],
                        "user_exists": bool(snap_after["user_exists"]),
                        "user_name": snap_after["user_name"],
                        "biophoto_count": int(snap_after["biophoto_count"] or 0),
                        "biodata_face_count": int(snap_after["biodata_face_count"] or 0),
                        "bio_major_ver": snap_after["bio_major_ver"] or "",
                        "bio_minor_ver": snap_after["bio_minor_ver"] or "",
                        "observed_at": snap_after["observed_at"] or now_iso,
                    }
                    self._conn.execute(
                        "UPDATE device_commands SET response_meta_json = ? WHERE id = ?",
                        (json.dumps(safe_extra, ensure_ascii=False, sort_keys=True), row["id"]),
                    )

            # Wipe temporary pending photo bytes immediately upon any terminal command state
            if new_status in ("succeeded", "failed", "timeout", "superseded", "cancelled"):
                self._conn.execute(
                    "UPDATE device_commands SET pending_photo_b64 = '' WHERE id = ?",
                    (row["id"],),
                )
            updated = self._conn.execute("SELECT * FROM device_commands WHERE id = ?", (row["id"],)).fetchone()
            self._conn.commit()
            result = {"accepted": True, "command": self._public_cmd_row(updated)}

        # Update capabilities outside lock if INFO returned key-values
        if ack.return_code == 0 and ack.extra and (ack.cmd.upper() == "INFO" or updated["operation_type"] == "probe_info"):
            self.update_device_capabilities(device_serial, info=ack.extra)
        return result

    def list_commands(self, *, command_uid: str = "", device_serial: str = "", limit: int = 50) -> list[dict]:
        lim = max(1, min(200, int(limit or 50)))
        with self._lock:
            sql = "SELECT * FROM device_commands WHERE 1=1"
            params: list = []
            if command_uid:
                sql += " AND command_uid = ?"
                params.append(command_uid)
            if device_serial:
                sql += " AND device_serial = ?"
                params.append(device_serial)
            sql += " ORDER BY id DESC LIMIT ?"
            params.append(lim)
            rows = self._conn.execute(sql, params).fetchall()
            return [self._public_cmd_row(r) for r in rows]

    def fetch_due_command_callbacks(self, limit: int = 50) -> list[dict]:
        now_iso = _utc_iso()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM device_commands
                 WHERE callback_status IN ('pending', 'failed')
                   AND callback_next_retry_at <= ?
                 ORDER BY id ASC
                 LIMIT ?
                """,
                (now_iso, max(1, int(limit))),
            ).fetchall()
            return [self._public_cmd_row(r) for r in rows]

    def mark_command_callbacks_delivered(self, items: list[dict | str]) -> int:
        if not items:
            return 0
        with self._lock:
            count = 0
            for item in items:
                if isinstance(item, dict):
                    cur = self._conn.execute(
                        """
                        UPDATE device_commands
                           SET callback_status = 'delivered'
                         WHERE command_uid = ?
                           AND status = ?
                           AND attempts = ?
                           AND acked_at = ?
                           AND updated_at = ?
                           AND callback_status != 'none'
                        """,
                        (
                            item["command_uid"],
                            item["status"],
                            int(item.get("attempts") or 0),
                            item.get("acked_at") or "",
                            item.get("updated_at") or "",
                        ),
                    )
                else:
                    cur = self._conn.execute(
                        "UPDATE device_commands SET callback_status = 'delivered' WHERE command_uid = ? AND callback_status != 'none'",
                        (str(item),),
                    )
                count += int(cur.rowcount or 0)
            self._conn.commit()
            return count

    def mark_command_callbacks_retry(self, items: list[dict | str], backoff_sec: float) -> None:
        if not items:
            return
        next_try = _utc_iso(_utc_now() + timedelta(seconds=max(1.0, float(backoff_sec))))
        with self._lock:
            for item in items:
                if isinstance(item, dict):
                    self._conn.execute(
                        """
                        UPDATE device_commands
                           SET callback_status = 'failed',
                               callback_attempts = callback_attempts + 1,
                               callback_next_retry_at = ?
                         WHERE command_uid = ?
                           AND status = ?
                           AND attempts = ?
                           AND acked_at = ?
                           AND updated_at = ?
                           AND callback_status != 'delivered'
                        """,
                        (
                            next_try,
                            item["command_uid"],
                            item["status"],
                            int(item.get("attempts") or 0),
                            item.get("acked_at") or "",
                            item.get("updated_at") or "",
                        ),
                    )
                else:
                    self._conn.execute(
                        """
                        UPDATE device_commands
                           SET callback_status = 'failed',
                               callback_attempts = callback_attempts + 1,
                               callback_next_retry_at = ?
                         WHERE command_uid = ? AND callback_status != 'delivered'
                        """,
                        (next_try, str(item)),
                    )
            self._conn.commit()

    def fetch_due_device_data(self, limit: int = 20) -> list[dict]:
        now_iso = _utc_iso()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM device_data_outbox
                 WHERE status IN ('pending', 'failed')
                   AND next_retry_at <= ?
                 ORDER BY id ASC
                 LIMIT ?
                """,
                (now_iso, max(1, int(limit))),
            ).fetchall()
            out = []
            for r in rows:
                try:
                    payload = json.loads(r["payload_json"])
                except ValueError:
                    payload = {}
                out.append({"id": r["id"], "payload": payload})
            return out

    def mark_device_data_delivered(self, outbox_ids: list[int]) -> None:
        if not outbox_ids:
            return
        now_iso = _utc_iso()
        with self._lock:
            for oid in outbox_ids:
                self._conn.execute(
                    "UPDATE device_data_outbox SET status = 'delivered', delivered_at = ? WHERE id = ?",
                    (now_iso, oid),
                )
            self._conn.commit()

    def mark_device_data_retry(self, outbox_ids: list[int], backoff_sec: float) -> None:
        if not outbox_ids:
            return
        next_try = _utc_iso(_utc_now() + timedelta(seconds=max(1.0, float(backoff_sec))))
        with self._lock:
            for oid in outbox_ids:
                self._conn.execute(
                    """
                    UPDATE device_data_outbox
                       SET status = 'failed', attempts = attempts + 1, next_retry_at = ?
                     WHERE id = ? AND status != 'delivered'
                    """,
                    (next_try, oid),
                )
            self._conn.commit()

    # ------------------------------------------------------------------ durable attendance event queue
    def enqueue_events(self, events: list[NormalizedEvent]) -> dict[str, int]:
        """Atomically persist parsed events before ACKing the device."""
        created = 0
        duplicate = 0
        overflow = 0
        now_iso = _utc_iso()
        with self._lock:
            pending_count = int(
                self._conn.execute("SELECT COUNT(*) FROM queued_events WHERE status != 'delivered'").fetchone()[0],
            )
            for ev in events:
                exists = self._conn.execute(
                    "SELECT 1 FROM queued_events WHERE dedupe_key = ?",
                    (ev.dedupe_key,),
                ).fetchone()
                if exists:
                    duplicate += 1
                    continue
                if not ev.transaction_id:
                    raw_dup = self._conn.execute(
                        "SELECT 1 FROM queued_events WHERE device_serial = ? AND raw_payload_hash = ? AND transaction_id = ''",
                        (ev.device_serial, ev.raw_payload_hash),
                    ).fetchone()
                    if raw_dup:
                        duplicate += 1
                        continue
                if pending_count >= self.max_pending:
                    overflow += 1
                    continue
                self._conn.execute(
                    """
                    INSERT INTO queued_events(
                        dedupe_key, raw_payload_hash, device_id, device_serial, employee_code,
                        event_time_device, event_time_device_utc, event_time_server, event_type,
                        punch_state, verify_mode, work_date, transaction_id, raw_line,
                        received_at, status, attempts, next_retry_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 0, ?)
                    """,
                    (
                        ev.dedupe_key,
                        ev.raw_payload_hash,
                        ev.device_id,
                        ev.device_serial,
                        ev.employee_code,
                        ev.event_time_device,
                        ev.event_time_device_utc,
                        ev.event_time_server,
                        ev.event_type,
                        ev.punch_state,
                        ev.verify_mode,
                        ev.work_date,
                        ev.transaction_id,
                        ev.raw_line,
                        ev.received_at,
                        now_iso,
                    ),
                )
                created += 1
                pending_count += 1
            if created:
                self._conn.execute(
                    "INSERT INTO gateway_meta(key, value) VALUES('last_event_received_at', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (now_iso,),
                )
            self._conn.commit()
        return {"created": created, "duplicate": duplicate, "overflow": overflow, "pending": pending_count}

    def fetch_due_batch(self, limit: int = 50) -> list[dict]:
        now_iso = _utc_iso()
        with self._lock:
            rows = self._conn.execute(
                """
                SELECT * FROM queued_events
                 WHERE status IN ('pending', 'failed')
                   AND next_retry_at <= ?
                 ORDER BY id ASC
                 LIMIT ?
                """,
                (now_iso, max(1, int(limit))),
            ).fetchall()
            return [dict(r) for r in rows]

    def mark_delivered(self, results_by_key: dict[str, dict], *, now: datetime | None = None) -> int:
        delivered_dt = now or _utc_now()
        delivered_iso = _utc_iso(delivered_dt)
        count = 0
        with self._lock:
            for dedupe_key, info in results_by_key.items():
                row = self._conn.execute(
                    "SELECT id, received_at FROM queued_events WHERE dedupe_key = ?",
                    (dedupe_key,),
                ).fetchone()
                if not row:
                    continue
                latency_ms = 0
                try:
                    rec_dt = datetime.strptime(row["received_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
                    latency_ms = max(0, int((delivered_dt - rec_dt).total_seconds() * 1000))
                except ValueError:
                    latency_ms = 0
                odoo_state = str(info.get("processing_state") or info.get("status") or "applied")[:64]
                err_msg = redact_text(str(info.get("error_message") or ""))[:240]
                self._conn.execute(
                    """
                    UPDATE queued_events
                       SET status = 'delivered',
                           delivered_at = ?,
                           odoo_state = ?,
                           last_error = ?,
                           latency_ms = ?
                     WHERE id = ?
                    """,
                    (delivered_iso, odoo_state, err_msg, latency_ms, row["id"]),
                )
                count += 1
            if count:
                self._conn.execute(
                    "INSERT INTO gateway_meta(key, value) VALUES('last_event_processed_at', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (delivered_iso,),
                )
                self._conn.execute(
                    "INSERT INTO gateway_meta(key, value) VALUES('last_odoo_success_at', ?) "
                    "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                    (delivered_iso,),
                )
                self._conn.execute("DELETE FROM gateway_meta WHERE key = 'last_odoo_error'")
            self._conn.commit()
        return count

    def mark_retry(self, event_ids: list[int], error_msg: str, backoff_sec: float) -> None:
        now = _utc_now()
        next_retry = _utc_iso(now + timedelta(seconds=max(1.0, float(backoff_sec))))
        safe_err = redact_text(error_msg)[:240]
        with self._lock:
            for eid in event_ids:
                self._conn.execute(
                    """
                    UPDATE queued_events
                       SET status = 'failed',
                           attempts = attempts + 1,
                           next_retry_at = ?,
                           last_error = ?
                     WHERE id = ? AND status != 'delivered'
                    """,
                    (next_retry, safe_err, eid),
                )
            self._conn.execute(
                "INSERT INTO gateway_meta(key, value) VALUES('last_odoo_error_at', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (_utc_iso(now),),
            )
            self._conn.execute(
                "INSERT INTO gateway_meta(key, value) VALUES('last_odoo_error', ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (safe_err,),
            )
            self._conn.commit()

    def requeue_due_now(self) -> int:
        now_iso = _utc_iso()
        with self._lock:
            cur = self._conn.execute(
                "UPDATE queued_events SET next_retry_at = ? WHERE status IN ('pending', 'failed')",
                (now_iso,),
            )
            self._conn.execute(
                "UPDATE device_commands SET callback_next_retry_at = ? WHERE callback_status IN ('pending', 'failed')",
                (now_iso,),
            )
            self._conn.execute(
                "UPDATE device_data_outbox SET next_retry_at = ? WHERE status IN ('pending', 'failed')",
                (now_iso,),
            )
            self._conn.commit()
            return int(cur.rowcount or 0)

    def get_status_snapshot(self, *, device_offline_after_sec: int = 60) -> dict:
        now = _utc_now()
        with self._lock:
            pending = int(self._conn.execute("SELECT COUNT(*) FROM queued_events WHERE status = 'pending'").fetchone()[0])
            failed = int(self._conn.execute("SELECT COUNT(*) FROM queued_events WHERE status = 'failed'").fetchone()[0])
            delivered = int(self._conn.execute("SELECT COUNT(*) FROM queued_events WHERE status = 'delivered'").fetchone()[0])
            cmd_queued = int(self._conn.execute("SELECT COUNT(*) FROM device_commands WHERE status = 'queued'").fetchone()[0])
            cmd_sent = int(self._conn.execute("SELECT COUNT(*) FROM device_commands WHERE status = 'sent'").fetchone()[0])
            cmd_failed = int(self._conn.execute("SELECT COUNT(*) FROM device_commands WHERE status IN ('failed', 'timeout')").fetchone()[0])
            unmapped_hint = int(
                self._conn.execute(
                    "SELECT COUNT(*) FROM queued_events WHERE status = 'delivered' AND odoo_state = 'pending_map'",
                ).fetchone()[0],
            )
            avg_row = self._conn.execute(
                "SELECT AVG(latency_ms) AS avg_ms FROM (SELECT latency_ms FROM queued_events WHERE status = 'delivered' ORDER BY id DESC LIMIT 100)",
            ).fetchone()
            avg_ms = int(round(float(avg_row["avg_ms"] or 0.0))) if avg_row else 0
            devices = [dict(r) for r in self._conn.execute("SELECT * FROM device_state ORDER BY device_serial").fetchall()]
            caps = [self._get_capabilities_locked(r["device_serial"]) for r in self._conn.execute("SELECT device_serial FROM device_capabilities ORDER BY device_serial").fetchall()]
            meta = {
                r["key"]: r["value"]
                for r in self._conn.execute("SELECT key, value FROM gateway_meta").fetchall()
            }

        for dev in devices:
            online = False
            age_sec = None
            if dev.get("last_seen_at"):
                try:
                    seen_dt = datetime.strptime(dev["last_seen_at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
                    age_sec = max(0, int((now - seen_dt).total_seconds()))
                    online = age_sec <= device_offline_after_sec
                except ValueError:
                    online = False
            dev["online"] = online
            dev["last_seen_age_sec"] = age_sec

        queue_depth = pending + failed
        return {
            "status": "paused" if meta.get("intake_paused") == "1" else ("degraded" if failed > 0 or queue_depth >= self.warn_threshold else "ok"),
            "intake_paused": meta.get("intake_paused") == "1",
            "queue_pending": pending,
            "queue_failed": failed,
            "queue_depth": queue_depth,
            "queue_capacity": self.max_pending,
            "queue_warning": queue_depth >= self.warn_threshold,
            "delivered_total": delivered,
            "command_queued": cmd_queued,
            "command_sent": cmd_sent,
            "command_failed": cmd_failed,
            "unmapped_hint_count": unmapped_hint,
            "avg_latency_ms": avg_ms,
            "last_event_received_at": meta.get("last_event_received_at", ""),
            "last_event_processed_at": meta.get("last_event_processed_at", ""),
            "last_odoo_success_at": meta.get("last_odoo_success_at", ""),
            "last_odoo_error_at": meta.get("last_odoo_error_at", ""),
            "last_odoo_error": meta.get("last_odoo_error", ""),
            "devices": devices,
            "capabilities": caps,
            "server_time_utc": _utc_iso(now),
        }
