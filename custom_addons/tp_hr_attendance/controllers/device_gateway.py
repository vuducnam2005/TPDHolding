"""HTTP endpoints for tp-device-gateway callbacks & authenticated protected face photo viewing.

Security defense-in-depth:
1. Internal gateway callbacks (`/tp/internal/device-gateway/*`) are NEVER reachable from
   Cloudflare/public Internet: reject CF-Connecting-IP / CF-Ray or non-private client IP (403),
   enforce bounded payload (512 KiB), and verify HMAC-SHA256 with ±300s timestamp window.
2. Protected face photo preview (`/tp/attendance/face/photo/<id>`) requires authenticated Odoo
   session + 3-tier Face Admin RBAC + DEC-062/076 target protection, and responds with
   `Cache-Control: no-store, private` so biometric portraits NEVER land in public caches.
"""
import json
import logging

from odoo import http
from odoo.exceptions import AccessError
from odoo.http import request

from odoo.addons.tp_hr_attendance.models.attendance_common import (
    require_face_admin,
    require_face_target_access,
    require_original_admin,
)
from odoo.addons.tp_hr_attendance.models.face_data import _blob_to_bytes, _detect_face_magic_mime
from odoo.addons.tp_hr_attendance.models.device_gateway import (
    MAX_INGEST_BODY_BYTES,
    is_internal_gateway_request,
    verify_gateway_hmac,
)

_logger = logging.getLogger(__name__)


def _json_response(payload, status=200):
    return request.make_response(
        json.dumps(payload, ensure_ascii=False),
        headers=[("Content-Type", "application/json; charset=utf-8")],
        status=status,
    )


def _read_and_verify():
    httpreq = request.httprequest
    ok_net, net_reason = is_internal_gateway_request(httpreq)
    if not ok_net:
        _logger.warning("Rejected non-internal device-gateway request: %s", net_reason)
        return None, _json_response({"ok": False, "error": "forbidden"}, status=403)

    cl = httpreq.content_length
    if cl is not None and cl > MAX_INGEST_BODY_BYTES:
        return None, _json_response({"ok": False, "error": "payload_too_large"}, status=413)

    raw_body = httpreq.get_data(cache=False, as_text=False) or b""
    if len(raw_body) > MAX_INGEST_BODY_BYTES:
        return None, _json_response({"ok": False, "error": "payload_too_large"}, status=413)

    ok_sig, sig_reason = verify_gateway_hmac(
        request.env,
        timestamp=httpreq.headers.get("X-TP-Timestamp", ""),
        nonce=httpreq.headers.get("X-TP-Nonce", ""),
        signature=httpreq.headers.get("X-TP-Signature", ""),
        raw_body=raw_body,
    )
    if not ok_sig:
        _logger.warning("Rejected unsigned/invalid device-gateway request: %s", sig_reason)
        return None, _json_response({"ok": False, "error": sig_reason}, status=401)

    try:
        data = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    except (UnicodeDecodeError, ValueError):
        return None, _json_response({"ok": False, "error": "invalid_json"}, status=400)
    if not isinstance(data, dict):
        return None, _json_response({"ok": False, "error": "invalid_payload"}, status=400)
    return data, None


def _load_enti_machine_photo(env, prof):
    """Load historical attendance-machine portrait from tp.hr.attendance.enti.employee.image.

    STRICT SEPARATION: NEVER reads hr.employee.image_1920 (profile avatar).
    Only serves verified raster images (JPEG/PNG/WEBP) for non-deleted active/synced profiles.
    """
    if not prof or not prof.employee_id or prof.is_employee_deleted:
        return b"", ""
    if prof.sync_state in ("unregistered", "deleted_confirmed"):
        return b"", ""
    enti_recs = env["tp.hr.attendance.enti.employee.image"].sudo().search(
        [
            ("employee_id", "=", prof.employee_id.id),
            ("company_id", "=", prof.company_id.id),
        ],
        order="id desc",
    )
    if not enti_recs:
        return b"", ""
    att = env["ir.attachment"].sudo().search(
        [
            ("res_model", "=", "tp.hr.attendance.enti.employee.image"),
            ("res_field", "=", "enti_image_1920"),
            ("res_id", "in", enti_recs.ids),
            ("mimetype", "not in", ("image/svg+xml", False, "")),
            ("file_size", ">", 0),
        ],
        order="id desc",
        limit=1,
    )
    raw = b""
    if att:
        att_raw = att.raw
        if hasattr(att_raw, "content"):
            raw = bytes(att_raw.content or b"")
        elif isinstance(att_raw, (bytes, bytearray, memoryview)):
            raw = bytes(att_raw)
        elif att_raw:
            raw = _blob_to_bytes(att_raw)
        if not raw:
            rec = enti_recs.filtered(lambda r: r.id == att.res_id)[:1]
            if rec and rec.enti_image_1920:
                raw = _blob_to_bytes(rec.enti_image_1920)
    if not raw:
        return b"", ""
    mime = _detect_face_magic_mime(raw)
    if not mime:
        return b"", ""
    return raw, mime


def _resolve_protected_face_photo(env, prof, want_slot="current"):
    """Resolve biometric portrait bytes for a face profile (vault first, then historical device scan).

    NEVER falls back to hr.employee.image_1920 (profile avatar).
    """
    if not prof or prof.sync_state in ("unregistered", "deleted_confirmed"):
        return b"", ""
    Blob = env["tp.hr.attendance.face.blob"].sudo()
    slot = str(want_slot or "current").strip().lower()
    if slot == "active" and prof.sync_state != "confirmed":
        rb_blob = Blob.search([("profile_id", "=", prof.id), ("slot", "=", "rollback")], limit=1)
        if rb_blob and rb_blob.image_b64:
            raw = _blob_to_bytes(rb_blob.image_b64)
            if raw:
                return raw, rb_blob.mime_type or _detect_face_magic_mime(raw) or "image/jpeg"
        if (prof.device_biodata_count or 0) > 0:
            raw, mime = _load_enti_machine_photo(env, prof)
            if raw:
                return raw, mime
    cur_blob = Blob.search([("profile_id", "=", prof.id), ("slot", "=", "current")], limit=1)
    if cur_blob and cur_blob.image_b64:
        raw = _blob_to_bytes(cur_blob.image_b64)
        if raw:
            return raw, cur_blob.mime_type or _detect_face_magic_mime(raw) or "image/jpeg"
    return _load_enti_machine_photo(env, prof)


class DeviceGatewayController(http.Controller):
    @http.route(
        "/tp/internal/device-gateway/ingest",
        type="http",
        auth="none",
        methods=["POST"],
        csrf=False,
    )
    def ingest_events(self):
        payload, err_resp = _read_and_verify()
        if err_resp is not None:
            return err_resp
        try:
            result = request.env["tp.hr.attendance.source"].sudo().tp_ingest_gateway_payload(payload)
            return _json_response(result, status=200)
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Device gateway ingest failed")
            return _json_response({"ok": False, "error": type(exc).__name__}, status=500)

    @http.route(
        "/tp/internal/device-gateway/heartbeat",
        type="http",
        auth="none",
        methods=["POST"],
        csrf=False,
    )
    def heartbeat(self):
        payload, err_resp = _read_and_verify()
        if err_resp is not None:
            return err_resp
        try:
            from psycopg2.errors import LockNotAvailable, SerializationFailure  # noqa: PLC0415

            with request.env.cr.savepoint():
                result = request.env["tp.hr.attendance.source"].sudo().tp_receive_gateway_heartbeat(payload)
            return _json_response(result, status=200)
        except (LockNotAvailable, SerializationFailure):
            return _json_response({"ok": True, "skipped": "busy"}, status=200)
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Device gateway heartbeat failed")
            return _json_response({"ok": False, "error": type(exc).__name__}, status=500)

    @http.route(
        "/tp/internal/device-gateway/command-result",
        type="http",
        auth="none",
        methods=["POST"],
        csrf=False,
    )
    def command_result(self):
        payload, err_resp = _read_and_verify()
        if err_resp is not None:
            return err_resp
        try:
            result = request.env["tp.hr.attendance.face.profile"].sudo().tp_receive_gateway_command_results(payload)
            return _json_response(result, status=200)
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Device gateway command-result failed")
            return _json_response({"ok": False, "error": type(exc).__name__}, status=500)

    @http.route(
        "/tp/internal/device-gateway/device-data",
        type="http",
        auth="none",
        methods=["POST"],
        csrf=False,
    )
    def device_data(self):
        payload, err_resp = _read_and_verify()
        if err_resp is not None:
            return err_resp
        try:
            result = request.env["tp.hr.attendance.face.profile"].sudo().tp_receive_gateway_device_data(payload)
            return _json_response(result, status=200)
        except Exception as exc:  # noqa: BLE001
            _logger.exception("Device gateway device-data failed")
            return _json_response({"ok": False, "error": type(exc).__name__}, status=500)

    @http.route(
        "/tp/attendance/face/photo/<int:profile_id>",
        type="http",
        auth="user",
        methods=["GET"],
    )
    def protected_face_photo(self, profile_id, **kwargs):
        """Serve protected biometric portrait ONLY to authorized 3-tier admins with target access."""
        try:
            prof = request.env["tp.hr.attendance.face.profile"].sudo().browse(int(profile_id)).exists()
            if not prof or prof.company_id not in request.env.companies:
                return request.make_response(b"Not Found", status=404)
            require_face_admin(request.env, prof.company_id)
            if prof.employee_id and not prof.is_employee_deleted:
                require_face_target_access(request.env, prof.employee_id, allow_self=True)
            else:
                require_original_admin(request.env, prof.company_id)
            want_slot = str(request.params.get("slot") or "current").strip().lower()
            raw, mime = _resolve_protected_face_photo(request.env, prof, want_slot=want_slot)
            if not raw:
                return request.make_response(b"Not Found", status=404)
            return request.make_response(
                raw,
                headers=[
                    ("Content-Type", mime or "image/jpeg"),
                    ("Content-Length", str(len(raw))),
                    ("Cache-Control", "no-store, no-cache, must-revalidate, private"),
                    ("Pragma", "no-cache"),
                    ("X-Content-Type-Options", "nosniff"),
                ],
                status=200,
            )
        except AccessError:
            return request.make_response(b"Forbidden", status=403)
