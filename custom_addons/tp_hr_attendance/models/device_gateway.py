"""Direct attendance device gateway integration (ZKTeco SenseFace 7B -> tp-device-gateway -> Odoo).

Reuses the existing attendance models and projection pipeline:
- ``tp.hr.attendance.source`` (new kind ``device_gateway`` + gateway telemetry & System Admin controls)
- ``tp.hr.attendance.source.code`` (strict exact-match employee PIN mapping, never by name/fuzzy)
- ``tp.hr.attendance.event`` (immutable normalized raw punch log with 3-tier deduplication)
- ``tp.hr.attendance.enti.day`` -> ``_tp_project_to_canonical()`` -> ``tp.hr.attendance.day`` & ``tp.hr.attendance.session``
- ``_tp_enti_notify()`` -> ``tp_hr_attendance/updated`` Odoo bus realtime broadcast
- Existing ``correction`` / ``clear_day`` / ``manual_note`` / ``late_override_set`` precedence
"""
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import secrets as py_secrets
import threading
import time
import urllib.error
import urllib.request
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools import config as odoo_config

from .attendance_common import (
    ADVISORY_KEY,
    DEFAULT_TZ,
    GATEWAY_HEARTBEAT_STALE_SECONDS,
    deny_direct,
    internal,
    is_internal,
    is_original_admin,
    local_now,
    normalize_location,
    require_original_admin,
)
from .attendance_figures import parse_hours
from .attendance_logic import CODE_MAX
from .attendance_sync_base import digest_day_payload as _digest, parse_time_str as _parse_time_str

_logger = logging.getLogger(__name__)

MAX_INGEST_BODY_BYTES = 512 * 1024  # 512 KiB
DEFAULT_GATEWAY_SECRETS_FILE = "/run/tp-secrets/device_gateway_secrets.json"
DEV_GATEWAY_SECRETS_FILE = "/run/tp-dev-secrets/device_gateway_secrets.json"
LOCAL_GATEWAY_SECRETS_FILE = os.path.join(os.path.dirname(__file__), "..", "..", "..", ".local", "device_gateway_secrets.json")
DEFAULT_LUNCH_BREAK = (12 * 60, 13 * 60 + 30)  # 12:00-13:30 matching verified company shift
MIN_CHECKOUT_GAP = timedelta(minutes=3)  # Anti-double-scan debounce (180s) for chronological first/last resolution

_SECRETS_CACHE_LOCK = threading.Lock()
_SECRETS_CACHE = {"path": None, "mtime": None, "data": {}}

EVENT_TYPES = [
    ("check_in", "Vào"),
    ("check_out", "Ra"),
    ("break_out", "Ra giữa ca"),
    ("break_in", "Vào lại ca"),
    ("overtime_in", "Vào tăng ca"),
    ("overtime_out", "Ra tăng ca"),
    ("punch", "Lượt chấm"),
    ("unknown", "Chưa rõ trạng thái"),
]

PROCESSING_STATES = [
    ("applied", "Đã cập nhật bảng công"),
    ("pending_map", "Chưa ghép mã nhân viên"),
    ("duplicate", "Trùng lặp (đã bỏ qua)"),
    ("superseded_correction", "Giữ điều chỉnh / xóa công đã duyệt"),
    ("needs_review", "Cần kiểm tra"),
    ("ignored", "Bỏ qua (ngoài phạm vi ngày áp dụng)"),
    ("error", "Lỗi dữ liệu"),
]

GATEWAY_STATUSES = [
    ("unknown", "Chưa kết nối"),
    ("ok", "Đang hoạt động"),
    ("degraded", "Có sự kiện chờ / cảnh báo"),
    ("paused", "Đã khóa nhận dữ liệu"),
    ("offline", "Mất kết nối bộ nhận"),
]

PUNCH_MODES = [
    ("first_last", "Vào đầu / Ra cuối trong ngày (khuyên dùng cho máy quét khuôn mặt)"),
    ("auto", "Tự động (theo trạng thái máy; mặc định vào đầu / ra cuối)"),
    ("explicit", "Bắt buộc máy gửi rõ Vào/Ra"),
]

GATEWAY_CONFIG_FIELDS = frozenset({
    "gateway_id",
    "gateway_admin_url",
    "device_id",
    "device_serial",
    "device_ip",
    "device_port",
    "punch_mode",
    "active_from_date",
})

GATEWAY_TELEMETRY_FIELDS = frozenset({
    "gateway_status",
    "device_online",
    "device_firmware",
    "device_push_version",
    "device_user_count",
    "device_face_count",
    "last_heartbeat_at",
    "last_device_seen_at",
    "last_event_received_at",
    "last_event_processed_at",
    "queue_depth",
    "queue_error_count",
    "avg_latency_ms",
    "intake_paused",
})

_ALLOWED_INTERNAL_HOSTS = frozenset({
    "127.0.0.1",
    "localhost",
    "tp-device-gateway",
    "tp-dev-device-gateway",
    "device-gateway",
})

_WEEKDAY_VI = ("T2", "T3", "T4", "T5", "T6", "T7", "CN")


# ---------------------------------------------------------------------- secrets & HMAC
def _secrets_file_path():
    explicit = (os.environ.get("TP_DEVICE_GATEWAY_SECRETS_FILE") or "").strip()
    if explicit:
        return explicit
    for candidate in (DEFAULT_GATEWAY_SECRETS_FILE, DEV_GATEWAY_SECRETS_FILE):
        if os.path.isfile(candidate):
            return candidate
    return os.path.abspath(LOCAL_GATEWAY_SECRETS_FILE)


def get_gateway_secrets(env=None):
    """Hot-reload gateway shared secrets from server file (never logged or returned to browsers)."""
    path = _secrets_file_path()
    data = {}
    with _SECRETS_CACHE_LOCK:
        if path and os.path.isfile(path):
            try:
                mtime = os.path.getmtime(path)
                if _SECRETS_CACHE["path"] != path or _SECRETS_CACHE["mtime"] != mtime:
                    with open(path, encoding="utf-8") as fh:
                        loaded = json.load(fh)
                    _SECRETS_CACHE["path"] = path
                    _SECRETS_CACHE["mtime"] = mtime
                    _SECRETS_CACHE["data"] = loaded if isinstance(loaded, dict) else {}
                data = dict(_SECRETS_CACHE["data"])
            except (OSError, ValueError, TypeError) as exc:
                _logger.warning("Could not read device gateway secrets file: %s", exc)
                data = dict(_SECRETS_CACHE["data"])

    active = str(data.get("active_secret") or os.environ.get("TP_GW_ACTIVE_SECRET") or "").strip()
    previous = str(data.get("previous_secret") or os.environ.get("TP_GW_PREVIOUS_SECRET") or "").strip()
    admin_tok = str(data.get("admin_token") or os.environ.get("TP_GW_ADMIN_TOKEN") or "").strip()
    prev_admin_tok = str(data.get("previous_admin_token") or os.environ.get("TP_GW_PREVIOUS_ADMIN_TOKEN") or "").strip()
    admin_url = str(data.get("gateway_admin_url") or os.environ.get("TP_GW_ADMIN_URL") or "").strip()

    # In Odoo unit tests only, allow test-local config parameter override without touching filesystem.
    if env is not None and odoo_config.get("test_enable") and not active:
        Param = env["ir.config_parameter"].sudo()
        get_val = getattr(Param, "get_str", None) or getattr(Param, "get_param", None)
        if get_val:
            active = (get_val("tp_hr_attendance.test_gateway_secret") or "").strip()
            previous = (get_val("tp_hr_attendance.test_gateway_prev_secret") or "").strip()
            admin_tok = (get_val("tp_hr_attendance.test_gateway_admin_token") or "").strip() or active

    valid_secrets = []
    for candidate in (active, previous):
        if candidate and candidate not in valid_secrets:
            valid_secrets.append(candidate)

    return {
        "active_secret": active,
        "previous_secret": previous,
        "valid_secrets": tuple(valid_secrets),
        "admin_token": admin_tok or active,
        "previous_admin_token": prev_admin_tok or previous,
        "gateway_admin_url": admin_url,
    }


def _compute_hmac(secret, timestamp, nonce, raw_body):
    body_hash = hashlib.sha256(raw_body or b"").hexdigest()
    canonical = f"{timestamp}.{nonce}.{body_hash}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), canonical, hashlib.sha256).hexdigest()


_NONCE_CACHE_LOCK = threading.Lock()
_SEEN_GATEWAY_NONCES = {}
_MAX_NONCE_CACHE_SIZE = 4096


def verify_gateway_hmac(env, *, timestamp, nonce, signature, raw_body, max_skew_sec=300):
    """Verify HMAC-SHA256 headers against hot-reloaded active/previous secrets with replay cache."""
    sec = get_gateway_secrets(env)
    valid = sec["valid_secrets"]
    if not valid:
        return False, "gateway_secret_not_configured"
    ts_clean = str(timestamp or "").strip()
    nonce_clean = str(nonce or "").strip()
    sig_clean = str(signature or "").strip().lower()
    if not ts_clean or not nonce_clean or not sig_clean:
        return False, "missing_auth_headers"
    try:
        ts_val = int(ts_clean)
    except ValueError:
        return False, "invalid_timestamp"
    now_ts = time.time()
    if abs(now_ts - ts_val) > max_skew_sec:
        return False, "timestamp_out_of_window"
    matched = False
    for candidate in valid:
        expected = _compute_hmac(candidate, ts_clean, nonce_clean, raw_body).lower()
        if hmac.compare_digest(expected, sig_clean):
            matched = True
            break
    if not matched:
        return False, "invalid_signature"
    nonce_key = f"{sig_clean}:{ts_clean}:{nonce_clean}"
    ttl = max(60, int(max_skew_sec) * 2)
    with _NONCE_CACHE_LOCK:
        cutoff = now_ts - ttl
        if len(_SEEN_GATEWAY_NONCES) >= _MAX_NONCE_CACHE_SIZE:
            expired = [k for k, seen_at in _SEEN_GATEWAY_NONCES.items() if seen_at < cutoff]
            for k in expired:
                _SEEN_GATEWAY_NONCES.pop(k, None)
            if len(_SEEN_GATEWAY_NONCES) >= _MAX_NONCE_CACHE_SIZE:
                oldest_key = min(_SEEN_GATEWAY_NONCES, key=_SEEN_GATEWAY_NONCES.get)
                _SEEN_GATEWAY_NONCES.pop(oldest_key, None)
        seen_at = _SEEN_GATEWAY_NONCES.get(nonce_key)
        if seen_at is not None and seen_at >= cutoff:
            return False, "replayed_nonce"
        _SEEN_GATEWAY_NONCES[nonce_key] = now_ts
    return True, "ok"


def _is_private_ip(raw_ip):
    text = str(raw_ip or "").strip()
    if not text:
        return False
    try:
        addr = ipaddress.ip_address(text)
        if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
            addr = addr.ipv4_mapped
        if addr.is_link_local or addr.is_multicast or addr.is_unspecified:
            return False
        return bool(addr.is_loopback or addr.is_private)
    except ValueError:
        return False


def is_internal_gateway_request(httprequest):
    """Ensure the gateway ingest/heartbeat routes are NEVER reachable from Cloudflare/public Internet."""
    headers = httprequest.headers
    if headers.get("CF-Connecting-IP") or headers.get("CF-Ray"):
        return False, "cloudflare_public_header_blocked"
    xff = (headers.get("X-Forwarded-For") or "").strip()
    if xff:
        for hop in xff.split(","):
            if not _is_private_ip(hop.strip()):
                return False, "non_private_forwarded_ip"
    remote = getattr(httprequest, "remote_addr", "") or ""
    if not _is_private_ip(remote):
        return False, f"non_private_remote_ip:{remote}"
    return True, "ok"


def validate_internal_admin_url(url):
    """SSRF guard: gateway admin URL may only point to loopback, internal Docker service, or private LAN."""
    clean = str(url or "").strip().rstrip("/")
    if not clean:
        return ""
    parsed = urlparse(clean)
    if parsed.scheme not in ("http", "https"):
        raise ValidationError("URL quản trị bộ nhận chỉ chấp nhận HTTP/HTTPS nội bộ.")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValidationError("URL quản trị bộ nhận thiếu địa chỉ máy chủ.")
    if host in _ALLOWED_INTERNAL_HOSTS or _is_private_ip(host):
        return clean
    raise ValidationError(
        f"Địa chỉ bộ nhận '{host}' không thuộc mạng nội bộ cho phép (chỉ loopback, Docker nội bộ hoặc LAN riêng).",
    )


def _compute_dedupe_fingerprint(namespace, device_id, device_serial, employee_code, event_utc, event_type, transaction_id, raw_hash):
    """3-tier deduplication key:
    1. Device transaction_id if present.
    2. device_id + employee_code + event_time_utc + event_type.
    3. raw_payload_hash fallback.
    """
    if transaction_id:
        basis = f"{namespace}|tx|{device_serial}|{transaction_id}"
    elif device_id and employee_code and event_utc and event_type:
        basis = f"{namespace}|ev|{device_id}|{employee_code}|{event_utc:%Y-%m-%dT%H:%M:%S}|{event_type}"
    else:
        basis = f"{namespace}|raw|{device_serial}|{raw_hash}"
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()


def _parse_utc_iso(value):
    text = str(value or "").strip()
    if not text:
        return False
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return False
    if dt.tzinfo is not None:
        dt = dt.astimezone(UTC).replace(tzinfo=None)
    return dt.replace(microsecond=0)


def _compute_late_early_minutes(work_date, in_local, out_local, reference_hours_str, is_scheduled_day):
    """Compute (di_muon, ve_som) matching TPD company reference shift (08:30-17:00, lunch 12:00-13:30)."""
    if not is_scheduled_day:
        return 0, 0
    start_h, end_h = parse_hours(reference_hours_str)
    start_min = int(round(start_h * 60))
    end_min = int(round(end_h * 60))
    lunch_start, lunch_end = DEFAULT_LUNCH_BREAK

    di_muon = 0
    if in_local is not None:
        # Matches verified ENTI behavior: 08:30:07 -> 0 min; 08:32:58 -> 2 min; 14:58:01 -> 298 min (minus 90m lunch).
        in_min = in_local.hour * 60 + in_local.minute
        if in_min > start_min:
            raw_late = in_min - start_min
            if in_min > lunch_start:
                overlap = max(0, min(in_min, lunch_end) - max(start_min, lunch_start))
                raw_late = max(0, raw_late - overlap)
            di_muon = raw_late

    ve_som = 0
    if out_local is not None:
        # Matches verified ENTI behavior: 11:46:58 -> 313 min (17:00 - 11:47), 12:06:10 -> 293 min.
        out_min_ceil = out_local.hour * 60 + out_local.minute + (1 if out_local.second > 0 else 0)
        if out_min_ceil < end_min:
            ve_som = end_min - out_min_ceil

    return di_muon, ve_som


# ---------------------------------------------------------------------- Event model extension
class AttendanceEventGateway(models.Model):
    _inherit = "tp.hr.attendance.event"

    device_id = fields.Char("Mã thiết bị", readonly=True, index=True)
    device_serial = fields.Char("Số seri thiết bị", readonly=True, index=True)
    event_time_server = fields.Datetime("Thời điểm bộ nhận tiếp nhận (UTC)", readonly=True)
    event_type = fields.Selection(EVENT_TYPES, "Loại sự kiện", readonly=True, default="punch")
    punch_state = fields.Char("Trạng thái máy gửi", readonly=True)
    verify_mode = fields.Char("Phương thức xác thực", readonly=True)
    raw_payload_hash = fields.Char("Mã băm dữ liệu gốc", readonly=True, index=True)
    raw_payload = fields.Text("Dữ liệu gốc (chỉ kỹ thuật)", readonly=True, groups="base.group_no_one")
    processing_state = fields.Selection(
        PROCESSING_STATES,
        "Trạng thái xử lý",
        readonly=True,
        default="applied",
        index=True,
    )
    error_message = fields.Char("Thông báo lỗi", readonly=True)
    latency_ms = fields.Integer("Độ trễ xử lý (ms)", readonly=True)

    def write(self, vals):
        # Raw events remain immutable; internal remap/projection may only update mapping & processing state.
        deny_direct(self)
        allowed = {"employee_id", "state", "processing_state", "error_message"}
        if set(vals) - allowed:
            raise AccessError(self.env._("Sự kiện thô không được sửa."))
        return models.Model.write(self, vals)


# ---------------------------------------------------------------------- Gateway Audit Log
class AttendanceGatewayAudit(models.Model):
    _name = "tp.hr.attendance.gateway.audit"
    _table = "tp_nhat_ky_bo_nhan_cham_cong"
    _description = "Nhật ký thao tác quản trị bộ nhận máy chấm công"
    _order = "created_at desc, id desc"
    _check_company_auto = True

    source_id = fields.Many2one("tp.hr.attendance.source", "Nguồn bộ nhận", required=True, ondelete="cascade", index=True)
    company_id = fields.Many2one(related="source_id.company_id", store=True, string="Công ty", index=True)
    actor_id = fields.Many2one("res.users", "Người thực hiện", required=True, readonly=True)
    action = fields.Selection([
        ("config_update", "Cập nhật cấu hình bộ nhận"),
        ("test_connection", "Kiểm tra kết nối bộ nhận"),
        ("replay_queue", "Đồng bộ bù hàng đợi"),
        ("pause_intake", "Khóa nhận dữ liệu"),
        ("resume_intake", "Mở nhận dữ liệu"),
        ("view_logs", "Xem log bộ nhận"),
        ("map_code", "Ghép mã nhân viên máy chấm công"),
        ("reproject_dates", "Chiếu lại bảng công theo khoảng ngày"),
    ], "Thao tác", required=True, readonly=True, index=True)
    result = fields.Selection([("ok", "Thành công"), ("error", "Thất bại")], "Kết quả", required=True, readonly=True)
    summary = fields.Char("Chi tiết đã lọc an toàn", readonly=True)
    created_at = fields.Datetime("Thời điểm", required=True, readonly=True, default=fields.Datetime.now, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        deny_direct(self)
        return super().create(vals_list)

    def write(self, vals):
        raise AccessError(self.env._("Nhật ký quản trị bộ nhận không được sửa."))

    def unlink(self):
        raise AccessError(self.env._("Nhật ký quản trị bộ nhận không được xóa."))


# ---------------------------------------------------------------------- AttendanceSource gateway extension
class AttendanceSourceGateway(models.Model):
    _inherit = "tp.hr.attendance.source"

    kind = fields.Selection(
        selection_add=[("device_gateway", "Máy chấm công trực tiếp (Gateway)")],
        ondelete={"device_gateway": "cascade"},
    )
    gateway_id = fields.Char("Mã bộ nhận (Gateway ID)", index=True)
    gateway_admin_url = fields.Char(
        "URL quản trị nội bộ bộ nhận",
        help="Ví dụ: http://tp-device-gateway:8092 (chỉ mạng Docker/LAN nội bộ, không mở ra Internet).",
    )
    device_id = fields.Char("Mã thiết bị")
    device_serial = fields.Char("Số seri máy chấm công", index=True)
    device_ip = fields.Char("IP máy chấm công")
    device_port = fields.Integer("Cổng nhận dữ liệu", default=8091)
    punch_mode = fields.Selection(PUNCH_MODES, "Quy tắc xác định Vào/Ra", default="first_last", required=True)
    active_from_date = fields.Date(
        "Áp dụng từ ngày",
        help="Bỏ qua sự kiện lịch sử cũ trước ngày này để bảo toàn dữ liệu cũ khi cắt chuyển.",
    )

    gateway_status = fields.Selection(GATEWAY_STATUSES, "Trạng thái bộ nhận", default="unknown", readonly=True)
    device_online = fields.Boolean("Máy chấm công trực tuyến", default=False, readonly=True)
    device_firmware = fields.Char("Phiên bản firmware máy", readonly=True)
    device_push_version = fields.Char("Phiên bản ADMS Push", readonly=True)
    device_user_count = fields.Integer("Số user trên máy", default=0, readonly=True)
    device_face_count = fields.Integer("Số khuôn mặt trên máy", default=0, readonly=True)
    last_heartbeat_at = fields.Datetime("Nhịp tim bộ nhận gần nhất", readonly=True)
    last_device_seen_at = fields.Datetime("Tín hiệu máy gần nhất", readonly=True)
    last_event_received_at = fields.Datetime("Nhận sự kiện gần nhất", readonly=True)
    last_event_processed_at = fields.Datetime("Xử lý thành công gần nhất", readonly=True)
    queue_depth = fields.Integer("Số sự kiện trong hàng đợi", default=0, readonly=True)
    queue_error_count = fields.Integer("Số sự kiện lỗi hàng đợi", default=0, readonly=True)
    avg_latency_ms = fields.Integer("Độ trễ trung bình (ms)", default=0, readonly=True)
    intake_paused = fields.Boolean("Đã khóa nhận dữ liệu", default=False, readonly=True)

    @api.constrains("gateway_admin_url", "device_port")
    def _check_gateway_config(self):
        for source in self:
            if source.gateway_admin_url:
                validate_internal_admin_url(source.gateway_admin_url)
            if source.device_port and not (1 <= source.device_port <= 65535):
                raise ValidationError(self.env._("Cổng bộ nhận phải trong khoảng 1–65535."))

    def _tp_guard(self, vals):
        if not is_internal(self):
            if set(vals) & GATEWAY_TELEMETRY_FIELDS:
                raise AccessError(self.env._("Thông số trạng thái bộ nhận chỉ được hệ thống cập nhật."))
            company = self.company_id[:1] if self else (
                self.env["res.company"].browse(vals["company_id"]) if vals.get("company_id") else self.env.company
            )
            is_gw_touch = bool(
                (set(vals) & GATEWAY_CONFIG_FIELDS)
                or vals.get("kind") == "device_gateway"
                or any(src.kind == "device_gateway" for src in self),
            )
            if is_gw_touch:
                require_original_admin(
                    self.env,
                    company,
                    self.env._("Chỉ Admin hệ thống hoặc Admin tối cao được cấu hình bộ nhận máy chấm công trực tiếp."),
                )
        return super()._tp_guard(vals)

    # ------------------------------------------------------------------ audit helper
    def _tp_gateway_audit(self, action, result, summary):
        self.ensure_one()
        internal(self.env["tp.hr.attendance.gateway.audit"]).create({
            "source_id": self.id,
            "actor_id": self.env.uid,
            "action": action,
            "result": result,
            "summary": str(summary or "")[:240],
            "created_at": fields.Datetime.now(),
        })

    # ------------------------------------------------------------------ gateway admin HTTP client
    def _tp_effective_gateway_admin_url(self):
        self.ensure_one()
        url = (self.gateway_admin_url or "").strip()
        if not url:
            url = get_gateway_secrets(self.env).get("gateway_admin_url") or ""
        return validate_internal_admin_url(url) if url else ""

    def _tp_call_gateway_admin(self, method, path, payload=None, timeout=8.0):
        self.ensure_one()
        base = self._tp_effective_gateway_admin_url()
        if not base:
            raise UserError(self.env._("Chưa cấu hình URL quản trị nội bộ của bộ nhận (tp-device-gateway)."))
        sec = get_gateway_secrets(self.env)
        secret = sec["active_secret"] or sec["admin_token"]
        if not secret:
            raise UserError(self.env._("Chưa cấu hình khóa bí mật bộ nhận trên máy chủ."))
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else b""
        ts = str(int(time.time()))
        nonce = py_secrets.token_hex(12)
        sig = _compute_hmac(secret, ts, nonce, raw)
        headers = {
            "X-TP-Gateway-Id": self.gateway_id or "odoo-admin",
            "X-TP-Timestamp": ts,
            "X-TP-Nonce": nonce,
            "X-TP-Signature": sig,
            "X-TP-Gateway-Token": sec["admin_token"],
        }
        if payload is not None:
            headers["Content-Type"] = "application/json; charset=utf-8"
        req = urllib.request.Request(
            f"{base}{path}",
            data=(raw if method.upper() == "POST" else None),
            headers=headers,
            method=method.upper(),
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read().decode("utf-8", errors="replace")
                return int(resp.status), json.loads(body) if body else {}
        except urllib.error.HTTPError as exc:
            raise UserError(self.env._("Bộ nhận phản hồi lỗi HTTP %(code)s.", code=exc.code)) from exc
        except (urllib.error.URLError, TimeoutError, ValueError) as exc:
            raise UserError(self.env._("Không kết nối được tới bộ nhận nội bộ: %(err)s", err=str(exc)[:160])) from exc

    # ------------------------------------------------------------------ source lookup for incoming HTTP
    @api.model
    def _tp_find_gateway_source(self, gateway_id="", device_serial=""):
        gw = str(gateway_id or "").strip()
        sn = str(device_serial or "").strip()
        base = [("kind", "=", "device_gateway")]
        if sn:
            found = self.sudo().search(base + [("device_serial", "=", sn)], order="id", limit=1)
            if found:
                return found
        if gw:
            found = self.sudo().search(base + [("gateway_id", "=", gw)], order="id", limit=1)
            if found:
                return found
        return self.sudo().search(base, order="id", limit=1)

    # ------------------------------------------------------------------ heartbeat ingestion
    @api.private
    @api.model
    def tp_receive_gateway_heartbeat(self, payload):
        gateway_id = str(payload.get("gateway_id") or "").strip()
        snapshot = payload.get("snapshot") or {}
        devices = snapshot.get("devices") or []
        first_dev = devices[0] if devices and isinstance(devices[0], dict) else {}
        serial = str(first_dev.get("device_serial") or (payload.get("allowed_device_serials") or [""])[0] or "").strip()
        source = self._tp_find_gateway_source(gateway_id=gateway_id, device_serial=serial)
        if not source:
            return {"ok": False, "error": "gateway_source_not_configured"}
        if not source._tp_try_lock_source_sync(nowait=True):
            return {"ok": True, "skipped": "busy", "source_id": source.id}

        now = fields.Datetime.now()
        gw_status = str(snapshot.get("status") or "ok")
        if gw_status not in ("ok", "degraded", "paused", "offline", "unknown"):
            gw_status = "ok"
        vals = {
            "gateway_status": gw_status,
            "device_online": bool(first_dev.get("online")),
            "last_heartbeat_at": now,
            "queue_depth": max(0, int(snapshot.get("queue_depth") or 0)),
            "queue_error_count": max(0, int(snapshot.get("queue_failed") or 0)),
            "avg_latency_ms": max(0, int(snapshot.get("avg_latency_ms") or 0)),
            "intake_paused": bool(snapshot.get("intake_paused")),
            "last_success_at": now,
        }
        caps_list = snapshot.get("capabilities") or []
        first_cap = next(
            (c for c in caps_list if isinstance(c, dict) and (not serial or c.get("device_serial") == serial)),
            caps_list[0] if caps_list and isinstance(caps_list[0], dict) else None,
        )
        if first_cap:
            if first_cap.get("firmware_version"):
                vals["device_firmware"] = str(first_cap["firmware_version"])[:128]
            if first_cap.get("push_version"):
                vals["device_push_version"] = str(first_cap["push_version"])[:64]
            if first_cap.get("device_name") and not source.device_model:
                vals["device_model"] = str(first_cap["device_name"])[:128]
            if first_cap.get("user_count") is not None:
                vals["device_user_count"] = max(0, int(first_cap["user_count"]))
            if first_cap.get("face_count") is not None:
                vals["device_face_count"] = max(0, int(first_cap["face_count"]))
        if first_dev.get("last_seen_at"):
            seen_dt = _parse_utc_iso(first_dev["last_seen_at"])
            if seen_dt:
                vals["last_device_seen_at"] = seen_dt
        if first_dev.get("last_ip") and not source.device_ip:
            vals["device_ip"] = str(first_dev["last_ip"])[:64]
        if snapshot.get("last_event_received_at"):
            rec_dt = _parse_utc_iso(snapshot["last_event_received_at"])
            if rec_dt:
                vals["last_event_received_at"] = rec_dt
        if snapshot.get("last_event_processed_at"):
            proc_dt = _parse_utc_iso(snapshot["last_event_processed_at"])
            if proc_dt:
                vals["last_event_processed_at"] = proc_dt
        if snapshot.get("last_odoo_error"):
            vals["last_error"] = str(snapshot["last_odoo_error"])[:240]
            vals["last_error_at"] = now
        elif source.last_error:
            vals["last_error"] = False

        prev_status = source.gateway_status
        prev_queue = source.queue_depth
        internal(source).write(vals)
        if prev_status != vals["gateway_status"] or (prev_queue == 0) != (vals["queue_depth"] == 0):
            health = "paused" if vals["intake_paused"] else ("ok" if vals["gateway_status"] == "ok" else "error")
            source._tp_notify_attendance_updated(
                dates=(),
                health=health,
                change_type="health",
                queue_depth=vals["queue_depth"],
                pending_map_count=source._tp_gateway_pending_map_count(),
            )
        return {"ok": True, "source_id": source.id}

    # ------------------------------------------------------------------ event ingestion (gateway -> Odoo)
    @api.private
    @api.model
    def tp_ingest_gateway_payload(self, payload):
        gateway_id = str(payload.get("gateway_id") or "").strip()
        events = payload.get("events") or []
        if not isinstance(events, list):
            return {"ok": False, "error": "events_must_be_list"}
        first_serial = ""
        for ev in events:
            if isinstance(ev, dict) and ev.get("device_serial"):
                first_serial = str(ev["device_serial"]).strip()
                break
        source = self._tp_find_gateway_source(gateway_id=gateway_id, device_serial=first_serial)
        if not source:
            return {"ok": False, "error": "gateway_source_not_configured"}
        return source.tp_ingest_gateway_events(events)

    @api.private
    def tp_ingest_gateway_events(self, events):
        """Process a batch of normalized device events transactionally with strict dedupe & precedence."""
        self.ensure_one()
        if self.kind != "device_gateway":
            raise UserError(self.env._("Nguồn không phải loại bộ nhận máy chấm công trực tiếp."))
        if self.state == "paused" or self.intake_paused:
            return {"ok": False, "error": "intake_paused"}

        self._lock_source_sync()
        Event = self.env["tp.hr.attendance.event"].sudo()
        codes = self._tp_code_employees()
        tz_name = self.timezone or DEFAULT_TZ
        zone = ZoneInfo(tz_name)
        now = fields.Datetime.now()
        results = []
        changed_dates = set()
        changed_emp_ids = set()
        change_types = set()
        latest_clock = ""
        latest_event_ts = self.latest_event_at
        processed_count = 0

        for raw in events:
            if not isinstance(raw, dict):
                continue
            dedupe_key = str(raw.get("dedupe_key") or "").strip()
            device_id = str(raw.get("device_id") or self.device_id or "").strip()[:64]
            device_serial = str(raw.get("device_serial") or self.device_serial or "").strip()[:64]
            employee_code = str(raw.get("employee_code") or "").strip()
            punch_state = str(raw.get("punch_state") if raw.get("punch_state") is not None else "").strip()[:16]
            verify_mode = str(raw.get("verify_mode") or "").strip()[:32]
            event_type = str(raw.get("event_type") or "punch").strip()
            if event_type not in dict(EVENT_TYPES):
                event_type = "unknown"
            transaction_id = str(raw.get("transaction_id") or "").strip()[:128]
            raw_payload = str(raw.get("raw_payload") or "")[:512]
            raw_payload_hash = str(raw.get("raw_payload_hash") or "").strip()[:64]
            if not raw_payload_hash:
                raw_payload_hash = hashlib.sha256(f"{device_serial}|{raw_payload}".encode("utf-8")).hexdigest()
            event_time_server = _parse_utc_iso(raw.get("event_time_server") or raw.get("received_at")) or now

            try:
                with self.env.cr.savepoint():
                    # Validate employee_code & timestamp — NEVER fabricate a day for malformed input.
                    if not employee_code or len(employee_code) > CODE_MAX or any(ch.isspace() for ch in employee_code):
                        results.append({
                            "dedupe_key": dedupe_key,
                            "ack": True,
                            "processing_state": "error",
                            "error_message": "Thiếu hoặc sai định dạng mã nhân viên.",
                        })
                        continue

                    ts_raw = raw.get("event_time_device_utc") or raw.get("event_time_device")
                    event_utc = _parse_utc_iso(ts_raw)
                    if not event_utc:
                        results.append({
                            "dedupe_key": dedupe_key,
                            "ack": True,
                            "processing_state": "error",
                            "error_message": "Thời điểm chấm công từ máy không hợp lệ.",
                        })
                        continue
                    local_dt = event_utc.replace(tzinfo=UTC).astimezone(zone)
                    if local_dt.year < 2020 or event_utc > now + timedelta(hours=24):
                        results.append({
                            "dedupe_key": dedupe_key,
                            "ack": True,
                            "processing_state": "error",
                            "error_message": "Thời điểm chấm công ngoài phạm vi hợp lệ.",
                        })
                        continue
                    work_date = local_dt.date()

                    fp = _compute_dedupe_fingerprint(
                        self.namespace,
                        device_id,
                        device_serial,
                        employee_code,
                        event_utc,
                        event_type,
                        transaction_id,
                        raw_payload_hash,
                    )

                    existing = Event.search([("company_id", "=", self.company_id.id), ("fingerprint", "=", fp)], limit=1)
                    if not existing and not transaction_id and raw_payload_hash:
                        existing = Event.search([
                            ("source_id", "=", self.id),
                            ("raw_payload_hash", "=", raw_payload_hash),
                            ("source_event_id", "in", (False, "")),
                        ], limit=1)
                    if existing:
                        results.append({
                            "dedupe_key": dedupe_key or fp,
                            "ack": True,
                            "processing_state": "duplicate",
                            "event_id": existing.id,
                            "changed": False,
                        })
                        continue

                    employee = codes.get(employee_code)
                    direction = "IN" if event_type in ("check_in", "break_in", "overtime_in") else (
                        "OUT" if event_type in ("check_out", "break_out", "overtime_out") else "UNKNOWN"
                    )
                    latency_ms = max(0, int((now - event_time_server).total_seconds() * 1000))

                    if not employee:
                        ev_rec = internal(Event).create({
                            "source_id": self.id,
                            "namespace": self.namespace,
                            "source_event_id": transaction_id or False,
                            "external_code": employee_code,
                            "employee_id": False,
                            "timestamp": event_utc,
                            "tz": tz_name,
                            "local_date": work_date,
                            "direction": direction,
                            "received_at": now,
                            "fingerprint": fp,
                            "state": "unmapped",
                            "device_id": device_id,
                            "device_serial": device_serial,
                            "event_time_server": event_time_server,
                            "event_type": event_type,
                            "punch_state": punch_state,
                            "verify_mode": verify_mode,
                            "raw_payload_hash": raw_payload_hash,
                            "raw_payload": raw_payload,
                            "processing_state": "pending_map",
                            "error_message": "Mã nhân viên chưa được khai báo trên nguồn chấm công.",
                            "latency_ms": latency_ms,
                        })
                        processed_count += 1
                        results.append({
                            "dedupe_key": dedupe_key or fp,
                            "ack": True,
                            "processing_state": "pending_map",
                            "event_id": ev_rec.id,
                            "changed": False,
                        })
                        continue

                    if self.active_from_date and work_date < self.active_from_date:
                        ev_rec = internal(Event).create({
                            "source_id": self.id,
                            "namespace": self.namespace,
                            "source_event_id": transaction_id or False,
                            "external_code": employee_code,
                            "employee_id": employee.id,
                            "timestamp": event_utc,
                            "tz": tz_name,
                            "local_date": work_date,
                            "direction": direction,
                            "received_at": now,
                            "fingerprint": fp,
                            "state": "mapped",
                            "device_id": device_id,
                            "device_serial": device_serial,
                            "event_time_server": event_time_server,
                            "event_type": event_type,
                            "punch_state": punch_state,
                            "verify_mode": verify_mode,
                            "raw_payload_hash": raw_payload_hash,
                            "raw_payload": raw_payload,
                            "processing_state": "ignored",
                            "error_message": f"Sự kiện trước ngày áp dụng ({self.active_from_date:%d/%m/%Y}); giữ nguyên dữ liệu cũ.",
                            "latency_ms": latency_ms,
                        })
                        processed_count += 1
                        results.append({
                            "dedupe_key": dedupe_key or fp,
                            "ack": True,
                            "processing_state": "ignored",
                            "event_id": ev_rec.id,
                            "changed": False,
                        })
                        continue

                    ev_rec = internal(Event).create({
                        "source_id": self.id,
                        "namespace": self.namespace,
                        "source_event_id": transaction_id or False,
                        "external_code": employee_code,
                        "employee_id": employee.id,
                        "timestamp": event_utc,
                        "tz": tz_name,
                        "local_date": work_date,
                        "direction": direction,
                        "received_at": now,
                        "fingerprint": fp,
                        "state": "mapped",
                        "device_id": device_id,
                        "device_serial": device_serial,
                        "event_time_server": event_time_server,
                        "event_type": event_type,
                        "punch_state": punch_state,
                        "verify_mode": verify_mode,
                        "raw_payload_hash": raw_payload_hash,
                        "raw_payload": raw_payload,
                        "processing_state": "applied",
                        "latency_ms": latency_ms,
                    })
                    proj = self._tp_device_project_employee_day(employee, work_date, external_code=employee_code)
                    if ev_rec.processing_state != proj["processing_state"] or proj.get("error_message"):
                        internal(ev_rec).write({
                            "processing_state": proj["processing_state"],
                            "error_message": proj.get("error_message") or False,
                        })
                    processed_count += 1
                    if not latest_event_ts or event_utc > latest_event_ts:
                        latest_event_ts = event_utc
                    latest_clock = local_dt.strftime("%H:%M:%S")
                    if proj["changed"]:
                        changed_dates.add(work_date)
                        changed_emp_ids.add(employee.id)
                        change_types.add(proj["change_type"])
                    results.append({
                        "dedupe_key": dedupe_key or fp,
                        "ack": True,
                        "processing_state": proj["processing_state"],
                        "event_id": ev_rec.id,
                        "changed": proj["changed"],
                    })
            except Exception as exc:  # noqa: BLE001
                _logger.exception("Failed processing device gateway event (source=%s)", self.id)
                results.append({
                    "dedupe_key": dedupe_key,
                    "ack": False,
                    "processing_state": "error",
                    "error_message": type(exc).__name__,
                })

        # Update source timestamps & latency stats
        source_vals = {
            "last_success_at": now,
            "last_event_received_at": now,
            "last_heartbeat_at": now,
            "gateway_status": "ok",
            "device_online": True,
        }
        if self.state != "ready":
            source_vals["state"] = "ready"
        if self.last_error:
            source_vals["last_error"] = False
        if processed_count:
            source_vals["last_event_processed_at"] = now
        if latest_event_ts and latest_event_ts != self.latest_event_at:
            source_vals["latest_event_at"] = latest_event_ts
        recent_lat = Event.search(
            [("source_id", "=", self.id), ("latency_ms", ">=", 0)],
            order="id desc",
            limit=50,
        ).mapped("latency_ms")
        if recent_lat:
            source_vals["avg_latency_ms"] = int(round(sum(recent_lat) / len(recent_lat)))
        internal(self).write(source_vals)

        if changed_dates:
            primary_change = "punch_out" if "punch_out" in change_types else (
                "punch_in" if "punch_in" in change_types else "punch_updated"
            )
            self._tp_notify_attendance_updated(
                dates=changed_dates,
                health="ok",
                employee_ids=sorted(changed_emp_ids),
                change_type=primary_change,
                received_clock=latest_clock or local_now(tz_name).strftime("%H:%M:%S"),
                queue_depth=self.queue_depth,
                pending_map_count=self._tp_gateway_pending_map_count(),
            )
        elif any(r.get("processing_state") == "pending_map" for r in results):
            self._tp_notify_attendance_updated(
                dates=(),
                health="ok",
                change_type="pending_map",
                received_clock=local_now(tz_name).strftime("%H:%M:%S"),
                queue_depth=self.queue_depth,
                pending_map_count=self._tp_gateway_pending_map_count(),
            )

        return {"ok": True, "source_id": self.id, "processed": processed_count, "results": results}

    # ------------------------------------------------------------------ Event -> Day adapter
    def _tp_device_project_employee_day(self, employee, work_date, external_code=""):
        """Aggregate raw device events for (employee, work_date) into tp.hr.attendance.enti.day -> canonical day.

        Precedence enforced:
        1. Approved correction / clear_day tombstone (never overwritten; open in-only edit takes machine out).
        2. Direct machine events (preserving any earlier same-day legacy ENTI punch during mid-day cutover).
        3. Explicit machine IN/OUT respected; SenseFace default Status=0 resolves earliest -> in, latest -> out;
           unknown/contradictory status flags 'review' instead of guessing.
        """
        self.ensure_one()
        company = self.company_id
        tz_name = self.timezone or DEFAULT_TZ
        zone = ZoneInfo(tz_name)
        now = fields.Datetime.now()

        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [ADVISORY_KEY, company.id])

        # Check approved correction / clear_day first
        Correction = self.env["tp.hr.attendance.correction"].sudo()
        approved_corr = Correction.search([
            ("company_id", "=", company.id),
            ("employee_id", "=", employee.id),
            ("work_date", "=", work_date),
            ("state", "=", "approved"),
        ], order="reviewed_at desc, id desc", limit=1)
        if approved_corr and (approved_corr.operation_kind == "clear_day" or approved_corr.requested_out):
            return {"changed": False, "processing_state": "superseded_correction", "change_type": "none"}

        Event = self.env["tp.hr.attendance.event"].sudo()
        events = Event.search([
            ("source_id", "=", self.id),
            ("employee_id", "=", employee.id),
            ("local_date", "=", work_date),
            ("state", "=", "mapped"),
            ("processing_state", "not in", ("error", "ignored", "duplicate")),
        ], order="timestamp asc, id asc")
        if not events:
            return {"changed": False, "processing_state": "ignored", "change_type": "none"}

        key_nv = external_code or events[0].external_code

        # Check pre-existing non-correction ENTI day timestamps on the SAME day (lossless mid-day cutover!)
        EntiDay = self.env["tp.hr.attendance.enti.day"].sudo()
        legacy_enti = EntiDay.search([
            ("company_id", "=", company.id),
            ("employee_id", "=", employee.id),
            ("work_date", "=", work_date),
            ("source_id", "!=", self.id),
            ("state", "=", "applied"),
        ], order="id desc", limit=1)
        pre_in_dt = legacy_enti.check_in_dt if legacy_enti and legacy_enti.check_in_dt else False
        pre_out_dt = legacy_enti.check_out_dt if legacy_enti and legacy_enti.check_out_dt else False

        # Resolve IN / OUT according to configured punch_mode and anti-double-scan debounce
        has_unknown = any(ev.event_type == "unknown" for ev in events)
        explicit_outs = [ev for ev in events if ev.event_type in ("check_out", "overtime_out")]
        explicit_ins = [ev for ev in events if ev.event_type in ("check_in", "overtime_in")]
        all_ts = sorted({ts for ts in ([ev.timestamp for ev in events] + [pre_in_dt, pre_out_dt]) if ts})
        in_dt = False
        out_dt = False
        forced_data_state = None
        proc_state = "applied"
        err_msg = ""

        def _first_last_from(timestamps):
            if not timestamps:
                return False, False
            first_ts = timestamps[0]
            last_ts = (
                timestamps[-1]
                if len(timestamps) >= 2 and (timestamps[-1] - first_ts) >= MIN_CHECKOUT_GAP
                else False
            )
            return first_ts, last_ts

        if has_unknown:
            forced_data_state = "review"
            proc_state = "needs_review"
            err_msg = "Trạng thái vào/ra máy gửi không xác định; đánh dấu cần kiểm tra."
            unknown_ts = sorted({ev.timestamp for ev in events})
            in_dt, out_dt = _first_last_from(unknown_ts)
        elif self.punch_mode == "first_last":
            # Always resolve chronologically (earliest -> IN, latest >= MIN_CHECKOUT_GAP -> OUT),
            # completely ignoring terminal touch-button labels (check_in/check_out/overtime_*/break_*).
            in_dt, out_dt = _first_last_from(all_ts)
        elif self.punch_mode == "explicit":
            if explicit_outs:
                out_candidates = [ev.timestamp for ev in explicit_outs]
                if pre_out_dt:
                    out_candidates.append(pre_out_dt)
                out_dt = max(out_candidates)

                in_candidates = [ev.timestamp for ev in explicit_ins]
                if pre_in_dt:
                    in_candidates.append(pre_in_dt)
                in_dt = min(in_candidates) if in_candidates else False
                if in_dt and out_dt <= in_dt:
                    forced_data_state = "review"
                    proc_state = "needs_review"
                    err_msg = "Giờ ra từ máy không sau giờ vào; đánh dấu cần kiểm tra."
            elif len(all_ts) >= 2:
                forced_data_state = "review"
                proc_state = "needs_review"
                err_msg = "Nhiều lượt chấm cùng trạng thái Vào ở chế độ bắt buộc phân biệt Vào/Ra."
                in_dt = all_ts[0]
                out_dt = False
            elif len(all_ts) == 1:
                in_dt = all_ts[0]
                out_dt = False
        else:
            # punch_mode == "auto":
            # - If both explicit IN (or pre_in_dt) and explicit OUT exist: respect exact machine directions.
            # - If 100% of punches are stuck on OUT/overtime_out (no explicit IN / pre_in_dt)
            #   or there are no explicit OUTs (SenseFace default Status=0): fall back to first/last + debounce.
            in_candidates = [ev.timestamp for ev in explicit_ins]
            if pre_in_dt:
                in_candidates.append(pre_in_dt)
            if explicit_outs and in_candidates:
                out_candidates = [ev.timestamp for ev in explicit_outs]
                if pre_out_dt:
                    out_candidates.append(pre_out_dt)
                out_dt = max(out_candidates)
                in_dt = min(in_candidates)
                if out_dt <= in_dt:
                    forced_data_state = "review"
                    proc_state = "needs_review"
                    err_msg = "Giờ ra từ máy không sau giờ vào; đánh dấu cần kiểm tra."
            else:
                in_dt, out_dt = _first_last_from(all_ts)

        in_local = in_dt.replace(tzinfo=UTC).astimezone(zone) if in_dt else None
        out_local = out_dt.replace(tzinfo=UTC).astimezone(zone) if out_dt else None
        vao_full = in_local.strftime("%Y-%m-%dT%H:%M:%S") if in_local else ""
        ra_full = out_local.strftime("%Y-%m-%dT%H:%M:%S") if out_local else ""
        vao_clock, in_utc = _parse_time_str(vao_full, work_date, tz_name) if vao_full else ("", False)
        ra_clock, out_utc = _parse_time_str(ra_full, work_date, tz_name) if ra_full else ("", False)

        # Compute late/early minutes on scheduled working day
        Day = self.env["tp.hr.attendance.day"].sudo()
        rule = Day._tp_rule_for(company, work_date, employee.department_id)
        is_scheduled = bool(rule._weekday_on(work_date)) if rule else (work_date.weekday() < 6)
        ref_hours = Day._tp_reference_hours()
        di_muon, ve_som = _compute_late_early_minutes(work_date, in_local, out_local, ref_hours, is_scheduled)

        day_obj = {
            "caLV": "HC" if is_scheduled else "",
            "vaoDau": vao_full,
            "raCuoi": ra_full,
            "diMuon": di_muon,
            "veSom": ve_som,
            "lamChinh": 0.0,
            "lamThem": 0.0,
            "congLam": 1.0 if (in_utc and out_utc and out_utc > in_utc) else 0.0,
            "kyHieu": "",
            "dayOfWeek": work_date.isoweekday(),
            "thuTrongTuan": _WEEKDAY_VI[work_date.weekday()],
            "deviceSerial": self.device_serial or "",
        }
        digest = _digest(day_obj)
        existing_day = EntiDay.search([
            ("source_id", "=", self.id),
            ("key_nv", "=", key_nv),
            ("work_date", "=", work_date),
        ], limit=1)
        prev_had_in = bool(existing_day and existing_day.vao_dau)
        prev_had_out = bool(existing_day and existing_day.ra_cuoi)

        vals = {
            "employee_id": employee.id,
            "ca_lv": day_obj["caLV"],
            "vao_dau": vao_clock,
            "ra_cuoi": ra_clock,
            "check_in_dt": in_utc or False,
            "check_out_dt": out_utc or False,
            "day_of_week": day_obj["dayOfWeek"],
            "thu_trong_tuan": day_obj["thuTrongTuan"],
            "di_muon": di_muon,
            "ve_som": ve_som,
            "lam_chinh": 0.0,
            "lam_them": 0.0,
            "cong_lam": day_obj["congLam"],
            "ky_hieu": "",
            "raw_hash": digest,
            "raw_json": json.dumps(day_obj, ensure_ascii=False),
            "received_at": now,
            "changed_at": now,
        }
        if existing_day:
            internal(existing_day).write(vals)
            enti_rec = existing_day
        else:
            enti_rec = internal(EntiDay).create(dict(vals, source_id=self.id, key_nv=key_nv, work_date=work_date))

        changed = enti_rec._tp_project_to_canonical(forced_data_state=forced_data_state)
        if enti_rec.state == "superseded_correction":
            proc_state = "superseded_correction"

        change_type = "punch_updated"
        if ra_clock and not prev_had_out:
            change_type = "punch_out"
        elif vao_clock and not prev_had_in:
            change_type = "punch_in"

        return {
            "changed": bool(changed),
            "processing_state": proc_state,
            "error_message": err_msg,
            "change_type": change_type,
        }

    # ------------------------------------------------------------------ Remap when HR/Admin declares code
    def _tp_remap(self):
        super()._tp_remap()
        Event = self.env["tp.hr.attendance.event"].sudo()
        for source in self.filtered(lambda s: s.kind == "device_gateway"):
            codes = source._tp_code_employees()
            if not codes:
                continue
            waiting = Event.search([
                ("source_id", "=", source.id),
                ("processing_state", "=", "pending_map"),
                ("external_code", "in", list(codes)),
            ], order="timestamp asc, id asc")
            if not waiting:
                continue
            affected = set()
            for ev in waiting:
                emp = codes.get(ev.external_code)
                if not emp:
                    continue
                if source.active_from_date and ev.local_date < source.active_from_date:
                    internal(ev).write({
                        "employee_id": emp.id,
                        "state": "mapped",
                        "processing_state": "ignored",
                        "error_message": f"Sự kiện trước ngày áp dụng ({source.active_from_date:%d/%m/%Y}).",
                    })
                    continue
                internal(ev).write({
                    "employee_id": emp.id,
                    "state": "mapped",
                    "processing_state": "applied",
                    "error_message": False,
                })
                affected.add((emp, ev.local_date, ev.external_code))
            changed_dates = set()
            changed_emps = set()
            for emp, work_date, ext_code in affected:
                proj = source._tp_device_project_employee_day(emp, work_date, external_code=ext_code)
                if proj["changed"]:
                    changed_dates.add(work_date)
                    changed_emps.add(emp.id)
            if changed_dates:
                source._tp_notify_attendance_updated(
                    dates=changed_dates,
                    health="ok",
                    employee_ids=sorted(changed_emps),
                    change_type="punch_updated",
                    received_clock=local_now(source.timezone or DEFAULT_TZ).strftime("%H:%M:%S"),
                    queue_depth=source.queue_depth,
                    pending_map_count=source._tp_gateway_pending_map_count(),
                )

    # ------------------------------------------------------------------ Admin metrics & RPCs (System Admin ONLY)
    def _tp_gateway_pending_map_count(self):
        self.ensure_one()
        return self.env["tp.hr.attendance.event"].sudo().search_count([
            ("source_id", "=", self.id),
            ("processing_state", "=", "pending_map"),
        ])

    def _tp_gateway_error_count(self):
        self.ensure_one()
        return self.env["tp.hr.attendance.event"].sudo().search_count([
            ("source_id", "=", self.id),
            ("processing_state", "in", ("error", "needs_review")),
        ])

    @api.model
    def _tp_gateway_unmapped_summary(self, source, limit=20):
        if not source:
            return []
        self.env["tp.hr.attendance.event"].flush_model([
            "source_id", "external_code", "processing_state", "local_date", "timestamp",
        ])
        self.env.cr.execute("""
            SELECT external_code, COUNT(*), MAX(local_date), MAX(timestamp)
              FROM tp_su_kien_cham_cong_tho
             WHERE source_id = %s AND processing_state = 'pending_map'
          GROUP BY external_code
          ORDER BY MAX(timestamp) DESC, external_code
             LIMIT %s
        """, [source.id, limit])
        rows = self.env.cr.fetchall()
        out = []
        for ext_code, cnt, latest_day, _latest_ts in rows:
            out.append({
                "id": f"gw:{source.id}:{ext_code}",
                "code": ext_code,
                "count": cnt,
                "latest_date": latest_day.strftime("%d/%m/%Y") if latest_day else "",
                "reason": f"{cnt} sự kiện đang chờ ghép mã (gần nhất {latest_day:%d/%m/%Y})" if latest_day else f"{cnt} sự kiện chờ ghép mã",
            })
        return out

    @api.model
    def _tp_build_gateway_admin_overview(self, company):
        """Build System Admin / Supreme Admin gateway dashboard payload (never exposes secrets)."""
        if not is_original_admin(self.env, company):
            return None
        source = self.sudo().search([
            ("company_id", "=", company.id),
            ("kind", "=", "device_gateway"),
        ], order="live_enabled desc, id asc", limit=1)
        if not source:
            return {"configured": False}

        tz_name = source.timezone or DEFAULT_TZ
        tz_ctx = self.with_context(tz=tz_name)

        def _fmt(dt):
            return fields.Datetime.context_timestamp(tz_ctx, dt).strftime("%d/%m/%Y %H:%M:%S") if dt else ""

        now = fields.Datetime.now()
        hb_age = int((now - source.last_heartbeat_at).total_seconds()) if source.last_heartbeat_at else None
        effective_status = source.gateway_status or "unknown"
        if source.intake_paused:
            effective_status = "paused"
        elif hb_age is not None and hb_age > GATEWAY_HEARTBEAT_STALE_SECONDS:
            effective_status = "offline"

        device_online = bool(source.device_online and effective_status != "offline")
        if source.last_device_seen_at and (now - source.last_device_seen_at).total_seconds() > GATEWAY_HEARTBEAT_STALE_SECONDS:
            device_online = False

        Event = self.env["tp.hr.attendance.event"].sudo()
        pending_map_count = source._tp_gateway_pending_map_count()
        error_event_count = source._tp_gateway_error_count()
        total_events = Event.search_count([("source_id", "=", source.id)])
        status_labels = dict(GATEWAY_STATUSES)

        return {
            "configured": True,
            "source_id": source.id,
            "name": source.name,
            "live_enabled": bool(source.live_enabled),
            "state": source.state,
            "gateway_id": source.gateway_id or "",
            "gateway_status": effective_status,
            "gateway_status_label": status_labels.get(effective_status, effective_status),
            "device_online": device_online,
            "device_status_label": "Trực tuyến" if device_online else "Mất tín hiệu / Chưa kết nối",
            "device_id": source.device_id or "",
            "device_serial": source.device_serial or "",
            "device_ip": source.device_ip or "",
            "device_port": source.device_port or 8091,
            "device_firmware": source.device_firmware or "",
            "device_push_version": source.device_push_version or "",
            "device_user_count": source.device_user_count or 0,
            "device_face_count": source.device_face_count or 0,
            "punch_mode": source.punch_mode or "first_last",
            "active_from_date": source.active_from_date.isoformat() if source.active_from_date else "",
            "location_name": source.location_name or "",
            "last_heartbeat_at": _fmt(source.last_heartbeat_at),
            "heartbeat_age_sec": hb_age,
            "last_device_seen_at": _fmt(source.last_device_seen_at),
            "last_event_received_at": _fmt(source.last_event_received_at),
            "last_event_processed_at": _fmt(source.last_event_processed_at),
            "queue_depth": source.queue_depth or 0,
            "queue_error_count": source.queue_error_count or 0,
            "error_event_count": error_event_count,
            "pending_map_count": pending_map_count,
            "total_events": total_events,
            "mapped_codes_count": len(source.code_ids),
            "avg_latency_ms": source.avg_latency_ms or 0,
            "intake_paused": bool(source.intake_paused),
            "last_error": source.last_error or "",
            "unmapped_items": self._tp_gateway_unmapped_summary(source),
        }

    def _tp_require_gateway_admin_source(self, source_id=False):
        company = self.env.company
        require_original_admin(
            self.env,
            company,
            self.env._("Chỉ Admin hệ thống hoặc Admin tối cao mới có quyền quản trị bộ nhận máy chấm công."),
        )
        domain = [("company_id", "=", company.id), ("kind", "=", "device_gateway")]
        if source_id:
            domain.append(("id", "=", int(source_id)))
        source = self.sudo().search(domain, order="live_enabled desc, id asc", limit=1)
        if not source:
            raise UserError(self.env._("Chưa khai báo nguồn bộ nhận máy chấm công trực tiếp cho công ty này."))
        return source

    @api.model
    def tp_gateway_test_connection(self, source_id=False):
        source = self._tp_require_gateway_admin_source(source_id)
        try:
            status_code, data = source._tp_call_gateway_admin("GET", "/internal/status")
            if status_code != 200 or not data.get("ok"):
                raise UserError(self.env._("Bộ nhận phản hồi không hợp lệ."))
            source.tp_receive_gateway_heartbeat(data)
            snap = data.get("snapshot") or {}
            msg = (
                f"Kết nối bộ nhận thành công: trạng thái={snap.get('status')}, "
                f"hàng đợi={snap.get('queue_depth', 0)}, độ trễ TB={snap.get('avg_latency_ms', 0)} ms."
            )
            source._tp_gateway_audit("test_connection", "ok", msg)
            return {"ok": True, "message": msg, "gateway": self._tp_build_gateway_admin_overview(source.company_id)}
        except Exception as exc:  # noqa: BLE001
            internal(source).write({"gateway_status": "offline", "last_error": str(exc)[:240], "last_error_at": fields.Datetime.now()})
            source._tp_gateway_audit("test_connection", "error", str(exc)[:240])
            return {"ok": False, "message": str(exc)}

    @api.model
    def tp_gateway_replay_queue(self, source_id=False):
        source = self._tp_require_gateway_admin_source(source_id)
        gw_result = {}
        try:
            _code, data = source._tp_call_gateway_admin("POST", "/internal/flush", payload={})
            gw_result = data.get("result") or {}
        except Exception as exc:  # noqa: BLE001
            source._tp_gateway_audit("replay_queue", "error", f"Lỗi gọi bộ nhận: {exc}"[:240])
            return {"ok": False, "message": str(exc)}

        # Also run remap for any pending_map events whose codes were declared
        source._tp_remap()
        delivered = int(gw_result.get("delivered") or 0)
        requeued = int(gw_result.get("requeued") or 0)
        msg = f"Đồng bộ bù hoàn tất: đã gửi {delivered} sự kiện (khôi phục thử lại {requeued} mục)."
        source._tp_gateway_audit("replay_queue", "ok", msg)
        return {"ok": True, "message": msg, "delivered": delivered, "requeued": requeued}

    @api.model
    def tp_gateway_toggle_intake(self, paused, source_id=False):
        source = self._tp_require_gateway_admin_source(source_id)
        target = bool(paused)
        action_name = "pause_intake" if target else "resume_intake"
        try:
            _code, data = source._tp_call_gateway_admin("POST", "/internal/intake", payload={"paused": target})
            actual = bool(data.get("intake_paused", target))
            source._lock_source_sync()
            internal(source).write({
                "intake_paused": actual,
                "gateway_status": "paused" if actual else "ok",
            })
            msg = "Đã khóa nhận sự kiện mới từ máy chấm công." if actual else "Đã mở nhận dữ liệu trực tiếp từ máy chấm công."
            source._tp_gateway_audit(action_name, "ok", msg)
            source._tp_notify_attendance_updated(
                dates=(),
                health="paused" if actual else "ok",
                change_type="health",
                queue_depth=source.queue_depth,
                pending_map_count=source._tp_gateway_pending_map_count(),
            )
            return {"ok": True, "intake_paused": actual, "message": msg}
        except Exception as exc:  # noqa: BLE001
            source._tp_gateway_audit(action_name, "error", str(exc)[:240])
            return {"ok": False, "message": str(exc)}

    @api.model
    def tp_gateway_fetch_logs(self, source_id=False, limit=100):
        source = self._tp_require_gateway_admin_source(source_id)
        lim = max(10, min(200, int(limit or 100)))
        gw_logs = []
        gw_err = ""
        try:
            _code, data = source._tp_call_gateway_admin("GET", f"/internal/logs?limit={lim}")
            gw_logs = data.get("logs") or []
        except Exception as exc:  # noqa: BLE001
            gw_err = str(exc)

        tz_ctx = self.with_context(tz=source.timezone or DEFAULT_TZ)
        audits = self.env["tp.hr.attendance.gateway.audit"].sudo().search(
            [("source_id", "=", source.id)],
            order="created_at desc, id desc",
            limit=50,
        )
        action_labels = dict(audits._fields["action"].selection)
        audit_rows = [{
            "id": rec.id,
            "at": fields.Datetime.context_timestamp(tz_ctx, rec.created_at).strftime("%d/%m/%Y %H:%M:%S") if rec.created_at else "",
            "actor": rec.actor_id.name or "",
            "action": action_labels.get(rec.action, rec.action),
            "result": rec.result,
            "summary": rec.summary or "",
        } for rec in audits]
        source._tp_gateway_audit("view_logs", "ok" if not gw_err else "error", f"Xem {len(gw_logs)} dòng log bộ nhận.")
        return {
            "ok": True,
            "gateway_logs": gw_logs,
            "gateway_error": gw_err,
            "audit_logs": audit_rows,
        }

    @api.model
    def tp_gateway_update_config(self, vals, source_id=False):
        """System Admin / Supreme Admin updates non-secret gateway settings (secrets stay in server file)."""
        source = self._tp_require_gateway_admin_source(source_id)
        if not isinstance(vals, dict):
            raise ValidationError(self.env._("Cấu hình không hợp lệ."))
        allowed = {
            "gateway_id", "gateway_admin_url", "device_id", "device_serial",
            "device_ip", "device_port", "punch_mode", "active_from_date", "live_enabled", "location_name",
        }
        clean = {}
        for k, v in vals.items():
            if k not in allowed:
                continue
            if k == "gateway_admin_url":
                clean[k] = validate_internal_admin_url(v) or False
            elif k == "location_name":
                clean[k] = normalize_location(self.env, v) or False
            elif k == "device_port":
                clean[k] = int(v or 8091)
            elif k == "live_enabled":
                clean[k] = bool(v)
            elif k == "active_from_date":
                clean[k] = date.fromisoformat(str(v)[:10]) if v else False
            elif k == "punch_mode":
                mode_val = str(v or "").strip()
                if mode_val not in dict(PUNCH_MODES):
                    raise ValidationError(self.env._("Quy tắc xác định Vào/Ra không hợp lệ."))
                clean[k] = mode_val
            else:
                clean[k] = str(v or "").strip() or False
        if clean:
            internal(source).write(clean)
            if "location_name" in clean:
                source._tp_sync_day_locations(source.location_name or "", apply_all=False)
            source._tp_gateway_audit("config_update", "ok", f"Cập nhật trường: {', '.join(sorted(clean))}")
        return {"ok": True, "gateway": self._tp_build_gateway_admin_overview(source.company_id)}

    @api.model
    def tp_gateway_map_code(self, external_code, employee_id, source_id=False):
        """System Admin / Supreme Admin declares an exact machine PIN -> employee link and remaps pending events."""
        source = self._tp_require_gateway_admin_source(source_id)
        code_clean = str(external_code or "").strip()
        if not code_clean or len(code_clean) > CODE_MAX or any(ch.isspace() for ch in code_clean):
            raise ValidationError(self.env._("Mã trên máy không hợp lệ."))
        employee = self.env["hr.employee"].sudo().browse(int(employee_id or 0)).exists()
        if not employee or employee.company_id != source.company_id or not employee.active:
            raise ValidationError(self.env._("Không tìm thấy nhân viên hợp lệ trong công ty hiện tại."))
        Code = self.env["tp.hr.attendance.source.code"].sudo()
        existing = Code.search([("source_id", "=", source.id), ("external_code", "=", code_clean)], limit=1)
        if existing:
            raise UserError(self.env._("Mã %(code)s đã được gắn cho nhân viên %(emp)s.", code=code_clean, emp=existing.employee_id.name))
        internal(Code).create({
            "source_id": source.id,
            "external_code": code_clean,
            "employee_id": employee.id,
            "note": "Ghép trực tiếp bởi Admin hệ thống từ quản trị bộ nhận",
        })
        source._tp_remap()
        msg = f"Đã gắn mã máy '{code_clean}' -> {employee.tp_employee_code or employee.id} ({employee.name})."
        source._tp_gateway_audit("map_code", "ok", msg)
        return {"ok": True, "message": msg, "gateway": self._tp_build_gateway_admin_overview(source.company_id)}

    @api.model
    def tp_gateway_reproject_dates(self, date_from, date_to, source_id=False):
        """System Admin / Supreme Admin re-projects all mapped raw device events in [date_from, date_to].

        Preserves approved corrections, clear_day tombstones, manual_note and late_override_set.
        """
        source = self._tp_require_gateway_admin_source(source_id)

        def _parse_date(val, label):
            if isinstance(val, datetime):
                return val.date()
            if isinstance(val, date):
                return val
            text = str(val or "").strip()[:10]
            if not text:
                raise ValidationError(self.env._("Thiếu %(label)s.", label=label))
            try:
                return date.fromisoformat(text)
            except ValueError as exc:
                raise ValidationError(self.env._("%(label)s không đúng định dạng YYYY-MM-DD.", label=label)) from exc

        d_from = _parse_date(date_from, "ngày bắt đầu")
        d_to = _parse_date(date_to, "ngày kết thúc")
        if d_from > d_to:
            raise ValidationError(self.env._("Ngày bắt đầu không được sau ngày kết thúc."))
        if (d_to - d_from).days > 366:
            raise ValidationError(self.env._("Khoảng ngày chiếu lại tối đa 366 ngày mỗi lần."))

        source._lock_source_sync()
        effective_from = max(d_from, source.active_from_date) if source.active_from_date else d_from
        Event = self.env["tp.hr.attendance.event"].sudo()
        Employee = self.env["hr.employee"].sudo().with_context(active_test=False)

        pairs = []
        if effective_from <= d_to:
            Event.flush_model(["source_id", "employee_id", "local_date", "state", "processing_state"])
            self.env.cr.execute("""
                SELECT DISTINCT employee_id, local_date
                  FROM tp_su_kien_cham_cong_tho
                 WHERE source_id = %s
                   AND state = 'mapped'
                   AND employee_id IS NOT NULL
                   AND COALESCE(processing_state, '') NOT IN ('error', 'ignored', 'duplicate')
                   AND local_date >= %s
                   AND local_date <= %s
                 ORDER BY local_date ASC, employee_id ASC
            """, [source.id, effective_from, d_to])
            pairs = self.env.cr.fetchall()

        changed_dates = set()
        changed_emps = set()
        changed_count = 0
        superseded_count = 0
        for emp_id, work_date in pairs:
            employee = Employee.browse(emp_id).exists()
            if not employee:
                continue
            proj = source._tp_device_project_employee_day(employee, work_date)
            day_events = Event.search([
                ("source_id", "=", source.id),
                ("employee_id", "=", employee.id),
                ("local_date", "=", work_date),
                ("state", "=", "mapped"),
                ("processing_state", "not in", ("error", "ignored", "duplicate")),
            ])
            target_proc = proj["processing_state"]
            target_err = proj.get("error_message") or False
            stale_events = day_events.filtered(
                lambda ev, tp=target_proc, te=target_err: ev.processing_state != tp or (ev.error_message or False) != te
            )
            if stale_events:
                internal(stale_events).write({
                    "processing_state": target_proc,
                    "error_message": target_err,
                })
            if proj["processing_state"] == "superseded_correction":
                superseded_count += 1
            if proj["changed"]:
                changed_count += 1
                changed_dates.add(work_date)
                changed_emps.add(employee.id)

        if changed_dates:
            source._tp_notify_attendance_updated(
                dates=changed_dates,
                health="ok",
                employee_ids=sorted(changed_emps),
                change_type="punch_updated",
                received_clock=local_now(source.timezone or DEFAULT_TZ).strftime("%H:%M:%S"),
                queue_depth=source.queue_depth,
                pending_map_count=source._tp_gateway_pending_map_count(),
            )

        msg = (
            f"Chiếu lại bảng công từ {d_from:%d/%m/%Y} đến {d_to:%d/%m/%Y}: "
            f"kiểm tra {len(pairs)} lượt ngày công, cập nhật {changed_count}, giữ nguyên điều chỉnh đã duyệt {superseded_count}."
        )
        source._tp_gateway_audit("reproject_dates", "ok", msg)
        return {
            "ok": True,
            "source_id": source.id,
            "date_from": d_from.isoformat(),
            "date_to": d_to.isoformat(),
            "total_pairs": len(pairs),
            "changed_count": changed_count,
            "superseded_correction_count": superseded_count,
            "changed_dates": sorted(d.isoformat() for d in changed_dates),
            "message": msg,
        }
