# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""GOOGLE-CALENDAR-AUTO-SYNC-001 — Zero-action Google Calendar auto-sync for TPD Holding.

Architecture & invariants:
1. Employees only enter/update their email (`private_email` / `work_email`) in "Thông tin cá nhân".
   No employee OAuth flow, QR code, or per-user credential is ever needed.
2. One company representative Gmail OAuth2 secret JSON stored outside Git
   (`TP_GOOGLE_CALENDAR_OAUTH_FILE`, mounted `:ro` into Production `tp-prod-odoo`) drives
   Google Calendar REST API v3 with minimal scope `https://www.googleapis.com/auth/calendar.events`.
3. Hard DEV/Test neutralization (`DEC-077`): `_is_gcal_neutralized(env)` is ALWAYS True when
   `database.is_neutralized` is enabled, `tp_personal_tools.gcal_neutralized` is enabled, or
   `TP_ENV_MODE != 'production'` — zero outbound HTTP calls to Google can ever occur from DEV/Test.
4. Non-blocking async outbox (`tp.google.calendar.outbox` / `tp_hang_doi_google_calendar`):
   `calendar.event` CRUD commits immediately (<200ms) and coalesces pending sync jobs, dispatched
   after commit via a guarded daemon worker thread + 2-minute `ir.cron` safety net with backoff.
5. Absolute privacy & anti-tampering locks on every Google payload:
   - `guestsCanModify = False`
   - `guestsCanInviteOthers = False`
   - `guestsCanSeeOtherGuests = False` (PII protection: employees never see colleagues' Gmail)
   - `reminders`: popup 30 min & 10 min before start
   - Private events (`effective_privacy == 'private'`) set `visibility = 'private'` and include only
     explicitly permitted attendees; never leak personal email addresses in UI/RPC responses.
6. Preserves 0 internal Odoo SMTP emails (`tp_in_app_meeting = True`).
"""

import json
import logging
import os
import re
import threading
import time
from datetime import timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

import requests

from odoo import SUPERUSER_ID, api, fields, models
from odoo.fields import Domain
from odoo.tools import config, html2plaintext

from odoo.addons.tp_hr_workspace.models.my_profile import _tp_resolve_employee_calendar_email

from .schedule import CATEGORIES, SCHEDULE_URL, _to_local

_logger = logging.getLogger(__name__)

GCAL_API_BASE = "https://www.googleapis.com/calendar/v3"
GCAL_TOKEN_URI_DEFAULT = "https://oauth2.googleapis.com/token"
GCAL_PUBLIC_ORIGIN = "https://tpdholding.vn"
GCAL_TIMEZONE = "Asia/Ho_Chi_Minh"
GCAL_TIMEOUT_SECONDS = 15
GCAL_MAX_RETRIES = 5
GCAL_DONE_RETENTION_DAYS = 30

# Unforgeable in-memory sentinel so metadata updates on `calendar.event` never re-enter schedule hooks.
_GCAL_NESTED = object()

_TOKEN_LOCK = threading.Lock()
_TOKEN_CACHE = {}  # (client_id, mtime_ns) -> (access_token, monotonic_expiry)

_BG_LOCK = threading.Lock()
_BG_RUNNING_DBS = set()
_BG_DIRTY_DBS = set()

_SECRET_REDACT_RE = re.compile(
    r"(Bearer\s+\S+|ya29\.\S+|1//[0-9A-Za-z\-_]+|GOCSPX-[0-9A-Za-z\-_]+|"
    r'"(?:client_secret|refresh_token|access_token)"\s*:\s*"[^"]*")',
    re.IGNORECASE,
)


def _sanitize_error_text(raw):
    text = str(raw or "").strip()
    if not text:
        return ""
    text = _SECRET_REDACT_RE.sub("[REDACTED]", text)
    text = " ".join(text.split())
    return text[:240]


def _is_truthy(val):
    return str(val or "").strip().lower() in ("1", "true", "yes", "on")


def _is_gcal_neutralized(env):
    """Return True whenever outbound Google Calendar API calls MUST be hard-blocked (DEV/Test)."""
    env_mode = os.environ.get("TP_ENV_MODE", "").strip().lower()
    if env_mode != "production":
        return True
    Param = env["ir.config_parameter"].sudo()
    if _is_truthy(Param.get_str("database.is_neutralized")):
        return True
    if _is_truthy(Param.get_str("tp_personal_tools.gcal_neutralized")):
        return True
    return False


def _gcal_secret_paths():
    candidates = []
    explicit = os.environ.get("TP_GOOGLE_CALENDAR_OAUTH_FILE", "").strip()
    if explicit:
        candidates.append(Path(explicit))
    candidates.append(Path("/run/tp-secrets/google_calendar_oauth.json"))
    out = []
    seen = set()
    for path in candidates:
        sp = str(path)
        if sp not in seen:
            seen.add(sp)
            out.append(path)
    return out


def _gcal_read_secret():
    """Load OAuth2 secret JSON from server-local secret file outside Git. Never logs secrets."""
    for path in _gcal_secret_paths():
        try:
            if not path.is_file():
                continue
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                continue
            client_id = str(raw.get("client_id") or "").strip()
            client_secret = str(raw.get("client_secret") or "").strip()
            refresh_token = str(raw.get("refresh_token") or "").strip()
            if not (client_id and client_secret and refresh_token):
                continue
            stat = path.stat()
            return {
                "client_id": client_id,
                "client_secret": client_secret,
                "refresh_token": refresh_token,
                "token_uri": str(raw.get("token_uri") or GCAL_TOKEN_URI_DEFAULT).strip() or GCAL_TOKEN_URI_DEFAULT,
                "calendar_id": str(raw.get("calendar_id") or "primary").strip() or "primary",
                "account_email": str(raw.get("account_email") or "").strip(),
                "scope": str(raw.get("scope") or "").strip(),
                "mtime_ns": int(getattr(stat, "st_mtime_ns", 0) or 0),
                "path": str(path),
            }
        except (OSError, ValueError):
            continue
    return None


def _gcal_clear_token_cache():
    with _TOKEN_LOCK:
        _TOKEN_CACHE.clear()


def _gcal_get_access_token(secret, force_refresh=False):
    cache_key = (secret["client_id"], secret.get("mtime_ns", 0))
    now_mono = time.monotonic()
    if not force_refresh:
        with _TOKEN_LOCK:
            cached = _TOKEN_CACHE.get(cache_key)
            if cached and cached[1] > now_mono + 120:
                return cached[0]

    resp = requests.post(
        secret.get("token_uri") or GCAL_TOKEN_URI_DEFAULT,
        data={
            "client_id": secret["client_id"],
            "client_secret": secret["client_secret"],
            "refresh_token": secret["refresh_token"],
            "grant_type": "refresh_token",
        },
        timeout=GCAL_TIMEOUT_SECONDS,
    )
    if resp.status_code != 200:
        raise RuntimeError(f"OAuth2 token refresh failed (HTTP {resp.status_code}): {_sanitize_error_text(resp.text)}")
    body = resp.json()
    access_token = str(body.get("access_token") or "").strip()
    if not access_token:
        raise RuntimeError("OAuth2 token response missing access_token")
    expires_in = int(body.get("expires_in") or 3600)
    with _TOKEN_LOCK:
        _TOKEN_CACHE[cache_key] = (access_token, time.monotonic() + max(expires_in, 180))
    return access_token


def _gcal_api_request(method, path, secret, json_body=None, params=None):
    """Execute one Google Calendar API v3 HTTP call with single 401 token refresh retry."""
    url = f"{GCAL_API_BASE}{path}"
    token = _gcal_get_access_token(secret, force_refresh=False)
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if json_body is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    resp = requests.request(
        method,
        url,
        headers=headers,
        params=params,
        json=json_body,
        timeout=GCAL_TIMEOUT_SECONDS,
    )
    if resp.status_code == 401:
        token = _gcal_get_access_token(secret, force_refresh=True)
        headers["Authorization"] = f"Bearer {token}"
        resp = requests.request(
            method,
            url,
            headers=headers,
            params=params,
            json=json_body,
            timeout=GCAL_TIMEOUT_SECONDS,
        )
    return resp


def _gcal_spawn_bg_flush(registry, dbname):
    """Wake at most one lightweight daemon thread per DB to drain pending outbox rows after commit."""
    with _BG_LOCK:
        if dbname in _BG_RUNNING_DBS:
            _BG_DIRTY_DBS.add(dbname)
            return
        _BG_RUNNING_DBS.add(dbname)

    def _worker():
        try:
            while True:
                time.sleep(0.25)
                try:
                    with registry.cursor() as cr:
                        env = api.Environment(cr, SUPERUSER_ID, {})
                        env["tp.google.calendar.outbox"]._process_pending_jobs(limit=50)
                        cr.commit()
                except Exception:  # noqa: BLE001 - cron retries safely on transient failure
                    _logger.warning("Google Calendar background flush failed for %s", dbname, exc_info=True)
                with _BG_LOCK:
                    if dbname in _BG_DIRTY_DBS:
                        _BG_DIRTY_DBS.discard(dbname)
                        continue
                    _BG_RUNNING_DBS.discard(dbname)
                    return
        except Exception:  # noqa: BLE001
            with _BG_LOCK:
                _BG_DIRTY_DBS.discard(dbname)
                _BG_RUNNING_DBS.discard(dbname)

    t = threading.Thread(target=_worker, name=f"tp-gcal-sync-{dbname}", daemon=True)
    t.start()


class TpGoogleCalendarOutbox(models.Model):
    _name = "tp.google.calendar.outbox"
    _table = "tp_hang_doi_google_calendar"
    _description = "Hàng đợi đồng bộ Google Calendar tự động"
    _order = "id asc"

    event_id = fields.Many2one(
        "calendar.event",
        string="Lịch họp / công tác",
        ondelete="set null",
        index=True,
    )
    gcal_event_id = fields.Char(
        string="Mã sự kiện Google Calendar (snapshot)",
        index=True,
    )
    operation = fields.Selection(
        [("upsert", "Tạo / Cập nhật"), ("delete", "Xóa sự kiện")],
        string="Thao tác",
        required=True,
        default="upsert",
    )
    state = fields.Selection(
        [("pending", "Đang chờ"), ("done", "Hoàn tất"), ("failed", "Thất bại")],
        string="Trạng thái",
        required=True,
        default="pending",
        index=True,
    )
    retry_count = fields.Integer(string="Số lần thử lại", default=0)
    next_retry_at = fields.Datetime(string="Thử lại lúc", index=True)
    last_error = fields.Char(string="Lỗi gần nhất")
    processed_at = fields.Datetime(string="Xử lý lúc")

    @api.private
    @api.model
    def _enqueue_event(self, event=None, operation="upsert", gcal_event_id=""):
        """Coalesce and enqueue one non-blocking Google Calendar sync job + schedule postcommit flush."""
        if operation not in ("upsert", "delete"):
            return self.browse()
        Outbox = self.sudo()
        ev = event.sudo().exists() if event else self.env["calendar.event"].sudo()
        snap_gid = str(gcal_event_id or (ev.tp_gcal_event_id if ev else "") or "").strip()

        if operation == "delete" and not snap_gid:
            # Never synced to Google Calendar: mark any pending upsert job done and skip API call.
            if ev:
                pending = Outbox.search([("event_id", "=", ev.id), ("state", "=", "pending")])
                if pending:
                    pending.write({"state": "done", "processed_at": fields.Datetime.now(), "last_error": False})
                ev.with_context(tp_gcal_nested=_GCAL_NESTED, dont_notify=True).write(
                    {"tp_gcal_sync_state": "none", "tp_gcal_last_error": False, "tp_gcal_recipient_count": 0}
                )
            return self.browse()

        existing = Outbox.browse()
        if ev:
            existing = Outbox.search([("event_id", "=", ev.id), ("state", "=", "pending")], order="id desc", limit=1)
        elif snap_gid:
            existing = Outbox.search(
                [("gcal_event_id", "=", snap_gid), ("state", "=", "pending")],
                order="id desc",
                limit=1,
            )

        vals = {
            "operation": operation,
            "state": "pending",
            "retry_count": 0,
            "next_retry_at": False,
            "last_error": False,
        }
        if snap_gid:
            vals["gcal_event_id"] = snap_gid

        if existing:
            existing.write(vals)
            job = existing
        else:
            vals["event_id"] = ev.id if ev else False
            vals["gcal_event_id"] = snap_gid or False
            job = Outbox.create(vals)

        if ev and operation == "upsert":
            ev.with_context(tp_gcal_nested=_GCAL_NESTED, dont_notify=True).write(
                {"tp_gcal_sync_state": "pending", "tp_gcal_last_error": False}
            )

        self._schedule_postcommit_wake()
        return job

    @api.private
    @api.model
    def _schedule_postcommit_wake(self):
        if _is_gcal_neutralized(self.env) or config.get("test_enable"):
            return
        store = self.env.cr.postcommit.data
        if store.get("tp_gcal_wake_queued"):
            return
        store["tp_gcal_wake_queued"] = True
        registry = self.env.registry
        dbname = self.env.cr.dbname

        def _after_commit():
            _gcal_spawn_bg_flush(registry, dbname)

        self.env.cr.postcommit.add(_after_commit)

    @api.private
    @api.model
    def _process_pending_jobs(self, limit=50):
        """Process ready pending outbox jobs using FOR UPDATE SKIP LOCKED.

        Always returns immediately with zero outbound HTTP calls when neutralized (DEV/Test).
        """
        if _is_gcal_neutralized(self.env):
            return {"neutralized": True, "processed": 0, "synced": 0, "deleted": 0, "skipped": 0, "errors": 0}

        secret = _gcal_read_secret()
        if not secret:
            return {
                "neutralized": False,
                "configured": False,
                "processed": 0,
                "synced": 0,
                "deleted": 0,
                "skipped": 0,
                "errors": 0,
            }

        now = fields.Datetime.now()
        self.sudo().flush_model()
        self.env.cr.execute(
            """
            SELECT id
              FROM tp_hang_doi_google_calendar
             WHERE state = 'pending'
               AND (next_retry_at IS NULL OR next_retry_at <= %s)
             ORDER BY id ASC
             LIMIT %s
               FOR UPDATE SKIP LOCKED
            """,
            [now, int(limit or 50)],
        )
        job_ids = [row[0] for row in self.env.cr.fetchall()]
        stats = {
            "neutralized": False,
            "configured": True,
            "processed": 0,
            "synced": 0,
            "deleted": 0,
            "skipped": 0,
            "errors": 0,
        }
        if not job_ids:
            return stats

        jobs = self.sudo().browse(job_ids)
        for job in jobs:
            stats["processed"] += 1
            outcome = job._execute_single_job(secret, now)
            if outcome in stats:
                stats[outcome] += 1
        return stats

    @api.private
    def _execute_single_job(self, secret, now):
        self.ensure_one()
        ev = self.event_id.sudo().with_context(active_test=False).exists() if self.event_id else self.env["calendar.event"].sudo()
        cal_id = quote(secret.get("calendar_id") or "primary", safe="")
        gid = str(self.gcal_event_id or (ev.tp_gcal_event_id if ev else "") or "").strip()

        def _mark_event(vals):
            if ev and ev.exists():
                ev.with_context(tp_gcal_nested=_GCAL_NESTED, dont_notify=True).write(vals)

        def _mark_done():
            self.write({"state": "done", "processed_at": fields.Datetime.now(), "last_error": False})

        def _mark_retry(err_msg):
            clean_err = _sanitize_error_text(err_msg)
            retries = (self.retry_count or 0) + 1
            if retries >= GCAL_MAX_RETRIES:
                self.write(
                    {
                        "state": "failed",
                        "retry_count": retries,
                        "last_error": clean_err,
                        "processed_at": fields.Datetime.now(),
                    }
                )
            else:
                backoff_min = min(60, 2 ** retries)
                self.write(
                    {
                        "state": "pending",
                        "retry_count": retries,
                        "next_retry_at": fields.Datetime.now() + timedelta(minutes=backoff_min),
                        "last_error": clean_err,
                    }
                )
            _mark_event({"tp_gcal_sync_state": "error", "tp_gcal_last_error": clean_err})
            return "errors"

        try:
            should_delete = (
                self.operation == "delete"
                or not ev
                or not ev.active
                or bool(ev.tp_schedule_cancelled)
                or ev.tp_room_booking_state == "cancelled"
                or not (ev.tp_schedule_scope in ("internal", "external") or ev.tp_room_id)
            )
            if should_delete:
                if gid:
                    resp = _gcal_api_request(
                        "DELETE",
                        f"/calendars/{cal_id}/events/{quote(gid, safe='')}",
                        secret,
                        params={"sendUpdates": "all"},
                    )
                    if resp.status_code not in (200, 204, 404, 410):
                        return _mark_retry(f"Google Calendar DELETE HTTP {resp.status_code}: {resp.text[:160]}")
                _mark_event(
                    {
                        "tp_gcal_event_id": False,
                        "tp_gcal_sync_state": "none",
                        "tp_gcal_last_sync": fields.Datetime.now(),
                        "tp_gcal_last_error": False,
                        "tp_gcal_recipient_count": 0,
                    }
                )
                _mark_done()
                return "deleted"

            # Upsert path for live schedule event
            attendees = ev._tp_gcal_collect_eligible_attendees()
            if not attendees:
                if gid:
                    resp = _gcal_api_request(
                        "DELETE",
                        f"/calendars/{cal_id}/events/{quote(gid, safe='')}",
                        secret,
                        params={"sendUpdates": "all"},
                    )
                    if resp.status_code not in (200, 204, 404, 410):
                        return _mark_retry(f"Google Calendar cleanup DELETE HTTP {resp.status_code}: {resp.text[:160]}")
                _mark_event(
                    {
                        "tp_gcal_event_id": False,
                        "tp_gcal_sync_state": "skipped",
                        "tp_gcal_last_sync": fields.Datetime.now(),
                        "tp_gcal_last_error": False,
                        "tp_gcal_recipient_count": 0,
                    }
                )
                _mark_done()
                return "skipped"

            # Do not retroactively push already-ended meetings that were never synced
            if not gid and ev.tp_booking_stop and ev.tp_booking_stop <= now:
                _mark_event(
                    {
                        "tp_gcal_sync_state": "skipped",
                        "tp_gcal_last_error": False,
                        "tp_gcal_recipient_count": 0,
                    }
                )
                _mark_done()
                return "skipped"

            payload = ev._tp_gcal_build_payload(attendees)
            resp = None
            if gid:
                resp = _gcal_api_request(
                    "PATCH",
                    f"/calendars/{cal_id}/events/{quote(gid, safe='')}",
                    secret,
                    json_body=payload,
                    params={"sendUpdates": "all"},
                )
                if resp.status_code in (404, 410):
                    # Event disappeared on Google Calendar side -> re-create cleanly
                    gid = ""
            if not gid:
                resp = _gcal_api_request(
                    "POST",
                    f"/calendars/{cal_id}/events",
                    secret,
                    json_body=payload,
                    params={"sendUpdates": "all"},
                )

            if resp is None or resp.status_code not in (200, 201):
                code = resp.status_code if resp is not None else 0
                body = resp.text[:160] if resp is not None else "no response"
                return _mark_retry(f"Google Calendar UPSERT HTTP {code}: {body}")

            data = resp.json() if resp.content else {}
            new_gid = str(data.get("id") or gid or "").strip()
            _mark_event(
                {
                    "tp_gcal_event_id": new_gid or False,
                    "tp_gcal_sync_state": "synced",
                    "tp_gcal_last_sync": fields.Datetime.now(),
                    "tp_gcal_last_error": False,
                    "tp_gcal_recipient_count": len(attendees),
                }
            )
            if new_gid and self.gcal_event_id != new_gid:
                self.write({"gcal_event_id": new_gid})
            _mark_done()
            return "synced"
        except Exception as exc:  # noqa: BLE001 - network/SSL/timeout retries via outbox
            _logger.warning("Google Calendar sync job #%s error: %s", self.id, _sanitize_error_text(exc))
            return _mark_retry(f"{type(exc).__name__}: {exc}")

    @api.private
    @api.model
    def _cron_process_outbox(self):
        """Scheduled safety net (every 2 min): process pending/retry jobs & prune old done rows."""
        res = self._process_pending_jobs(limit=50)
        cutoff = fields.Datetime.now() - timedelta(days=GCAL_DONE_RETENTION_DAYS)
        old_done = self.sudo().search([("state", "=", "done"), ("processed_at", "<", cutoff)], limit=500)
        if old_done:
            old_done.unlink()
        return res

    @api.private
    @api.model
    def _get_status_summary(self):
        """Admin-facing status summary (never exposes client_secret or refresh_token)."""
        neutralized = _is_gcal_neutralized(self.env)
        secret = None if neutralized else _gcal_read_secret()
        configured = bool(secret)

        if neutralized:
            status_key = "neutralized"
            status_label = "Đã khóa an toàn trên môi trường DEV"
        elif configured:
            status_key = "active"
            status_label = "Đang hoạt động"
        else:
            status_key = "unconfigured"
            status_label = "Chưa cấu hình khóa OAuth"

        Event = self.env["calendar.event"].sudo().with_context(active_test=False)
        Outbox = self.sudo()
        synced_count = Event.search_count(
            [("tp_schedule_scope", "!=", False), ("tp_gcal_sync_state", "=", "synced"), ("active", "=", True)]
        )
        pending_count = Outbox.search_count([("state", "=", "pending")])
        error_count = Outbox.search_count([("state", "=", "failed")]) + Event.search_count(
            [("tp_schedule_scope", "!=", False), ("tp_gcal_sync_state", "=", "error"), ("active", "=", True)]
        )
        last_failed = Outbox.search([("state", "in", ("pending", "failed")), ("last_error", "!=", False)], order="id desc", limit=1)
        last_synced_ev = Event.search(
            [("tp_schedule_scope", "!=", False), ("tp_gcal_last_sync", "!=", False)],
            order="tp_gcal_last_sync desc, id desc",
            limit=1,
        )
        last_sync_label = ""
        if last_synced_ev and last_synced_ev.tp_gcal_last_sync:
            local_dt = _to_local(last_synced_ev.tp_gcal_last_sync, ZoneInfo(GCAL_TIMEZONE))
            last_sync_label = local_dt.strftime("%d/%m/%Y %H:%M")

        return {
            "neutralized": neutralized,
            "configured": configured,
            "status_key": status_key,
            "status_label": status_label,
            "account_email": (secret.get("account_email") if secret else "") or "",
            "synced_count": synced_count,
            "pending_count": pending_count,
            "error_count": error_count,
            "last_sync_label": last_sync_label,
            "last_error": last_failed.last_error if last_failed else "",
        }

    @api.private
    @api.model
    def _test_connection_and_retry(self):
        """Verify live Google Calendar OAuth2 token + retry failed/pending outbox jobs."""
        if _is_gcal_neutralized(self.env):
            return {
                "ok": True,
                "neutralized": True,
                "message": "Môi trường DEV đang bật khóa an toàn (neutralized), không gọi Google API thật.",
                "status": self._get_status_summary(),
            }
        secret = _gcal_read_secret()
        if not secret:
            return {
                "ok": False,
                "neutralized": False,
                "message": "Chưa tìm thấy tệp khóa OAuth Google Calendar hợp lệ trên máy chủ Production.",
                "status": self._get_status_summary(),
            }

        try:
            cal_id = quote(secret.get("calendar_id") or "primary", safe="")
            resp = _gcal_api_request(
                "GET",
                f"/calendars/{cal_id}/events",
                secret,
                params={"maxResults": 1},
            )
            if resp.status_code != 200:
                return {
                    "ok": False,
                    "neutralized": False,
                    "message": f"Kiểm tra kết nối Google Calendar thất bại (HTTP {resp.status_code}): {_sanitize_error_text(resp.text)}",
                    "status": self._get_status_summary(),
                }
        except Exception as exc:  # noqa: BLE001
            return {
                "ok": False,
                "neutralized": False,
                "message": f"Không thể kết nối Google Calendar: {_sanitize_error_text(exc)}",
                "status": self._get_status_summary(),
            }

        # Re-queue failed jobs and errored active schedule events
        Outbox = self.sudo()
        failed_jobs = Outbox.search([("state", "=", "failed")])
        if failed_jobs:
            failed_jobs.write({"state": "pending", "retry_count": 0, "next_retry_at": False, "last_error": False})
        pending_wait = Outbox.search([("state", "=", "pending"), ("next_retry_at", "!=", False)])
        if pending_wait:
            pending_wait.write({"next_retry_at": False})

        errored_events = self.env["calendar.event"].sudo().search(
            [
                ("tp_schedule_scope", "!=", False),
                ("active", "=", True),
                ("tp_schedule_cancelled", "=", False),
                ("tp_gcal_sync_state", "=", "error"),
            ]
        )
        for ev in errored_events:
            Outbox._enqueue_event(ev, operation="upsert")

        stats = Outbox._process_pending_jobs(limit=50)
        account = secret.get("account_email") or "tài khoản đại diện công ty"
        msg = (
            f"Kết nối Google Calendar ({account}) hoạt động bình thường. "
            f"Đã xử lý {stats['processed']} tác vụ (đồng bộ: {stats['synced']}, xóa: {stats['deleted']}, lỗi: {stats['errors']})."
        )
        return {
            "ok": stats["errors"] == 0,
            "neutralized": False,
            "message": msg,
            "stats": stats,
            "status": self._get_status_summary(),
        }


class CalendarEventGoogleSync(models.Model):
    _inherit = "calendar.event"

    tp_gcal_event_id = fields.Char(
        string="Google Calendar Event ID",
        copy=False,
        index="btree_not_null",
        readonly=True,
        export_string_translation=False,
    )
    tp_gcal_sync_state = fields.Selection(
        [
            ("none", "Chưa đồng bộ"),
            ("pending", "Đang chờ đẩy"),
            ("synced", "Đã đồng bộ Google Calendar"),
            ("skipped", "Không có email nhận"),
            ("error", "Lỗi tạm thời"),
        ],
        string="Trạng thái đồng bộ Google Calendar",
        default="none",
        copy=False,
        readonly=True,
        index=True,
        export_string_translation=False,
    )
    tp_gcal_last_sync = fields.Datetime(
        string="Đồng bộ Google Calendar lúc",
        readonly=True,
        copy=False,
        export_string_translation=False,
    )
    tp_gcal_last_error = fields.Char(
        string="Lỗi đồng bộ Google Calendar gần nhất",
        readonly=True,
        copy=False,
        export_string_translation=False,
    )
    tp_gcal_recipient_count = fields.Integer(
        string="Số thành viên đã gửi Google Calendar",
        default=0,
        readonly=True,
        copy=False,
        export_string_translation=False,
    )

    @api.private
    def _tp_gcal_is_schedule_event(self):
        self.ensure_one()
        return bool(self.tp_schedule_scope in ("internal", "external") or self.tp_room_id)

    @api.private
    def _tp_gcal_collect_eligible_attendees(self):
        """Return deduplicated `[(email, display_name)]` for active, permitted schedule members.

        Enforces:
        - `emp.active == True` and (when linked to a user) `user.active == True and not user.share`.
        - For `effective_privacy == 'private'`, only explicitly allowed members of the event
          (organizer, host, explicit invited employees / partners) are ever considered.
        - Never exposes email addresses via any public/directory API.
        """
        self.ensure_one()
        ev = self.sudo()
        Emp = self.env["hr.employee"].sudo()
        company = ev.tp_room_id.company_id if ev.tp_room_id else (ev.user_id.company_id or self.env.company)

        candidates = []
        seen_emp_ids = set()

        def _add_emp(emp):
            if emp and emp.id and emp.id not in seen_emp_ids:
                seen_emp_ids.add(emp.id)
                candidates.append(emp)

        # 1. Host employee
        if ev.tp_host_employee_id:
            _add_emp(ev.tp_host_employee_id)

        # 2. Organizer's active employee
        organizer = ev.user_id or ev.create_uid
        if organizer and organizer.active and not organizer.share:
            org_emp = Emp.search(
                [("user_id", "=", organizer.id), ("active", "=", True), ("company_id", "=", company.id)],
                order="id asc",
                limit=1,
            ) or Emp.search([("user_id", "=", organizer.id), ("active", "=", True)], order="id asc", limit=1)
            _add_emp(org_emp)

        # 3. Explicitly invited employees (includes active staff even without an Odoo account)
        for emp in ev.tp_invited_employee_ids.sorted("id"):
            _add_emp(emp)

        # 4. Employees mapped to event partner_ids
        if ev.partner_ids:
            partner_ids = ev.partner_ids.ids
            mapped_emps = Emp.search(
                [
                    ("active", "=", True),
                    "|",
                    ("user_id.partner_id", "in", partner_ids),
                    ("work_contact_id", "in", partner_ids),
                ],
                order="id asc",
            )
            for emp in mapped_emps:
                _add_emp(emp)

        attendees = []
        seen_emails = set()
        for emp in candidates:
            email = _tp_resolve_employee_calendar_email(emp)
            if not email or email in seen_emails:
                continue
            seen_emails.add(email)
            attendees.append((email, emp.name or ""))
        return attendees

    @api.private
    def _tp_gcal_build_payload(self, attendees):
        """Build Google Calendar API v3 event payload with strict PII & anti-tampering locks."""
        self.ensure_one()
        ev = self.sudo()
        tz = ZoneInfo(GCAL_TIMEZONE)
        scope = ev.tp_schedule_scope or ("internal" if ev.tp_room_id else "external")
        title_text = (ev.name or "Cuộc họp").strip()
        prefix = "[TPD · Họp nội bộ]" if scope == "internal" else "[TPD · Công tác]"
        summary = f"{prefix} {title_text}"

        start_utc = ev.tp_booking_start or ev.start
        stop_utc = ev.tp_booking_stop or ev.stop
        if ev.allday:
            st_date = _to_local(start_utc, tz).date()
            en_date = _to_local(stop_utc, tz).date()
            if en_date <= st_date:
                en_date = st_date + timedelta(days=1)
            start_obj = {"date": st_date.isoformat()}
            end_obj = {"date": en_date.isoformat()}
        else:
            st_local = _to_local(start_utc, tz)
            en_local = _to_local(stop_utc, tz)
            start_obj = {"dateTime": st_local.isoformat(), "timeZone": GCAL_TIMEZONE}
            end_obj = {"dateTime": en_local.isoformat(), "timeZone": GCAL_TIMEZONE}

        if scope == "internal":
            room = ev.tp_room_id
            if room and room.location:
                location = f"{room.name} ({room.location}) — TPD Holding"
            elif room:
                location = f"{room.name} — TPD Holding"
            else:
                location = "TPD Holding"
        else:
            ext_loc = (ev.tp_external_location or "").strip()
            location = ext_loc if ext_loc else "Ngoài công ty — TPD Holding"

        cat_label = CATEGORIES.get(ev.tp_schedule_category, ("", ""))[1]
        host_name = ev._tp_sched_host_name()
        partner_unit = (ev.tp_partner_unit_name or "").strip()
        prep_note = (ev.tp_preparation_note or "").strip()
        plain_notes = html2plaintext(ev.notes or "").strip()
        detail_url = f"{GCAL_PUBLIC_ORIGIN}{SCHEDULE_URL}/{ev.id}"

        lines = []
        if cat_label:
            lines.append(f"Loại hình: {cat_label}")
        if host_name:
            host_label = "Chủ trì" if scope == "internal" else "Chủ trì / Trưởng đoàn"
            lines.append(f"{host_label}: {host_name}")
        if partner_unit:
            lines.append(f"Đơn vị / Đối tác: {partner_unit}")
        if prep_note:
            lines.append(f"Công tác chuẩn bị:\n{prep_note}")
        if plain_notes:
            lines.append(f"Ghi chú:\n{plain_notes}")
        lines.append(f"Xem chi tiết trên TPD Holding: {detail_url}")

        is_private = ev.effective_privacy == "private"
        return {
            "summary": summary,
            "location": location,
            "description": "\n\n".join(lines),
            "start": start_obj,
            "end": end_obj,
            "attendees": [{"email": email, "displayName": name} for email, name in attendees],
            "guestsCanModify": False,
            "guestsCanInviteOthers": False,
            "guestsCanSeeOtherGuests": False,
            "visibility": "private" if is_private else "default",
            "reminders": {
                "useDefault": False,
                "overrides": [
                    {"method": "popup", "minutes": 30},
                    {"method": "popup", "minutes": 10},
                ],
            },
        }

    @api.private
    def _tp_gcal_detail_status(self):
        """Privacy-safe Google Calendar sync status for ScheduleDetail (zero email addresses)."""
        self.ensure_one()
        ev = self.sudo()
        state = ev.tp_gcal_sync_state or "none"
        neutralized = _is_gcal_neutralized(self.env)
        if state == "synced":
            cnt = int(ev.tp_gcal_recipient_count or 0)
            if cnt <= 0:
                cnt = len(ev._tp_gcal_collect_eligible_attendees())
            label = f"Đã tự động gửi lịch tới {cnt} thành viên có đăng ký Email"
        elif state == "pending":
            if neutralized:
                label = "Đã khóa gửi Google Calendar trên môi trường DEV"
            else:
                cnt = len(ev._tp_gcal_collect_eligible_attendees())
                label = (
                    f"Đang đồng bộ tự động tới {cnt} thành viên có đăng ký Email…"
                    if cnt
                    else "Đang kiểm tra danh sách email đồng bộ Google Calendar…"
                )
        elif state == "error":
            label = "Đang chờ thử lại đồng bộ Google Calendar"
        elif state == "skipped":
            label = "Chưa có thành viên nào đăng ký Email trong Thông tin cá nhân"
        else:
            if neutralized:
                label = "Đã khóa gửi Google Calendar trên môi trường DEV"
            else:
                cnt = len(ev._tp_gcal_collect_eligible_attendees())
                label = (
                    f"Sẵn sàng đồng bộ tới {cnt} thành viên có đăng ký Email"
                    if cnt
                    else "Chưa có thành viên nào đăng ký Email trong Thông tin cá nhân"
                )
        return {
            "state": state,
            "neutralized": neutralized,
            "recipient_count": int(ev.tp_gcal_recipient_count or 0),
            "label": label,
        }

    # ------------------------------------------------------------------
    # Schedule CRUD hooks -> non-blocking outbox
    # ------------------------------------------------------------------
    def _tp_sched_after_change(self, before):
        res = super()._tp_sched_after_change(before)
        if self.env.context.get("tp_gcal_nested") is _GCAL_NESTED:
            return res
        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        for ev in self.sudo().with_context(active_test=False).exists():
            is_sched = ev._tp_gcal_is_schedule_event()
            is_live = bool(
                is_sched
                and ev.active
                and not ev.tp_schedule_cancelled
                and ev.tp_room_booking_state != "cancelled"
                and ev.tp_booking_start
                and ev.tp_booking_stop
            )
            if is_live:
                Outbox._enqueue_event(ev, operation="upsert")
            elif ev.tp_gcal_event_id or (ev.id in before and before[ev.id].get("scope")):
                Outbox._enqueue_event(ev, operation="delete", gcal_event_id=ev.tp_gcal_event_id or "")
        return res

    def unlink(self):
        if self.env.context.get("tp_gcal_nested") is _GCAL_NESTED:
            return super().unlink()
        snapshots = [
            (ev.id, ev.tp_gcal_event_id or "")
            for ev in self.sudo().with_context(active_test=False)
            if ev._tp_gcal_is_schedule_event() or ev.tp_gcal_event_id
        ]
        res = super().unlink()
        if snapshots:
            Outbox = self.env["tp.google.calendar.outbox"].sudo()
            for old_id, old_gid in snapshots:
                if old_gid:
                    Outbox._enqueue_event(None, operation="delete", gcal_event_id=old_gid)
                else:
                    orphan = Outbox.search([("event_id", "=", old_id), ("state", "=", "pending")])
                    if orphan:
                        orphan.write({"state": "done", "processed_at": fields.Datetime.now(), "last_error": False})
        return res

    def action_mass_deletion(self, recurrence_update_setting):
        if self.env.context.get("tp_gcal_nested") is _GCAL_NESTED:
            return super().action_mass_deletion(recurrence_update_setting)
        family = self._tp_sched_family().sudo().with_context(active_test=False)
        before_gids = {
            ev.id: ev.tp_gcal_event_id or ""
            for ev in family
            if ev._tp_gcal_is_schedule_event() or ev.tp_gcal_event_id
        }
        res = super().action_mass_deletion(recurrence_update_setting)
        if before_gids:
            kept = set(self.sudo().browse(list(before_gids)).exists().ids)
            Outbox = self.env["tp.google.calendar.outbox"].sudo()
            for old_id, old_gid in before_gids.items():
                if old_id in kept:
                    continue
                if old_gid:
                    Outbox._enqueue_event(None, operation="delete", gcal_event_id=old_gid)
        return res

    @api.private
    @api.model
    def _tp_gcal_resync_future_schedules_for_employees(self, employees, extra_partner_ids=(), extra_user_ids=()):
        """Enqueue upsert for every ongoing/upcoming schedule involving any of these employees."""
        emp_ids = [e.id for e in (employees or ()) if e.id]
        partner_ids = {int(pid) for pid in (extra_partner_ids or ()) if pid}
        user_ids = {int(uid) for uid in (extra_user_ids or ()) if uid}
        emp_recs = employees.sudo() if employees else self.env["hr.employee"].sudo()
        for emp in emp_recs:
            if emp.user_id:
                user_ids.add(emp.user_id.id)
                if emp.user_id.partner_id:
                    partner_ids.add(emp.user_id.partner_id.id)
            if emp.work_contact_id:
                partner_ids.add(emp.work_contact_id.id)
        if not emp_ids and not partner_ids and not user_ids:
            return self.browse()

        member_dom = Domain.FALSE
        if emp_ids:
            member_dom |= Domain("tp_host_employee_id", "in", emp_ids) | Domain("tp_invited_employee_ids", "in", emp_ids)
        if partner_ids:
            member_dom |= Domain("partner_ids", "in", sorted(partner_ids))
        if user_ids:
            member_dom |= Domain("user_id", "in", sorted(user_ids))

        now = fields.Datetime.now()
        events = self.sudo().search(
            Domain("tp_schedule_scope", "!=", False)
            & Domain("active", "=", True)
            & Domain("tp_schedule_cancelled", "=", False)
            & Domain("tp_booking_stop", ">", now)
            & member_dom
        )
        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        for ev in events:
            Outbox._enqueue_event(ev, operation="upsert")
        return events


class HrEmployeeGoogleSync(models.Model):
    _inherit = "hr.employee"

    def write(self, vals):
        watched = {"private_email", "work_email", "active", "user_id"}
        if not (watched & set(vals)):
            return super().write(vals)
        recs_su = self.sudo().with_context(active_test=False)
        before_email = {e.id: _tp_resolve_employee_calendar_email(e) for e in recs_su}
        before_pids = {
            e.user_id.partner_id.id
            for e in recs_su
            if e.user_id and e.user_id.partner_id
        } | {e.work_contact_id.id for e in recs_su if e.work_contact_id}
        before_uids = {e.user_id.id for e in recs_su if e.user_id}

        res = super().write(vals)

        changed_ids = []
        for e in recs_su.exists():
            if _tp_resolve_employee_calendar_email(e) != before_email.get(e.id, ""):
                changed_ids.append(e.id)
        if changed_ids:
            self.env["calendar.event"].sudo()._tp_gcal_resync_future_schedules_for_employees(
                self.env["hr.employee"].sudo().with_context(active_test=False).browse(changed_ids),
                extra_partner_ids=before_pids,
                extra_user_ids=before_uids,
            )
        return res


class ResUsersGoogleSync(models.Model):
    _inherit = "res.users"

    def write(self, vals):
        if "active" not in vals:
            return super().write(vals)
        recs_su = self.sudo().with_context(active_test=False)
        before_active = {u.id: bool(u.active) for u in recs_su}
        res = super().write(vals)
        flipped = [u for u in recs_su.exists() if bool(u.active) != before_active.get(u.id)]
        if flipped:
            flipped_ids = [u.id for u in flipped]
            flipped_pids = [u.partner_id.id for u in flipped if u.partner_id]
            emps = self.env["hr.employee"].sudo().with_context(active_test=False).search(
                [("user_id", "in", flipped_ids)]
            )
            self.env["calendar.event"].sudo()._tp_gcal_resync_future_schedules_for_employees(
                emps,
                extra_partner_ids=flipped_pids,
                extra_user_ids=flipped_ids,
            )
        return res
