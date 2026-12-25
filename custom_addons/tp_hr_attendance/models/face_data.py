"""Direct biometric face management on ZKTeco SenseFace 7B via tp-device-gateway.

Key guarantees:
1. Strict separation from profile avatar (``hr.employee.image_1920``): uploading or changing
   face data NEVER overwrites the profile avatar, and changing avatar NEVER pushes a face.
2. Protected biometric vault (``tp.hr.attendance.face.blob``, ``groups="base.group_no_one"``):
   NEVER exposed via public ``/web/image`` endpoints, logs, Git or frontend bundles.
3. Three-tier Admin RBAC: Admin tối cao, Admin hệ thống, Admin phân quyền have full access
   to Face Data management while strictly preserving DEC-062/DEC-076 protected-admin rules.
   Regular employees are blocked at every backend boundary (ORM, RPC, HTTP, batch).
4. Verified SenseFace 7B ADMS protocol:
   - Register/Replace/Restore: ``USERINFO`` -> ``BIOPHOTO (Format=1, Url={{PHOTO_URL}}, 480x640 JPEG)``
     -> mandatory ``DATA QUERY BIODATA Type=9`` read-back proving ``biodata_face_count >= 1``.
   - Delete face / Archive suspend: ``DATA DELETE BIOPHOTO`` -> ``DATA DELETE BIODATA Type=9``
     -> mandatory ``DATA QUERY BIODATA Type=9`` read-back proving ``biodata_face_count == 0``.
   - Account delete cleanup: adds ``DATA DELETE USERINFO`` -> ``DATA QUERY USERINFO`` read-back,
     persisting an offline-safe tombstone so PINs and pending tasks are never lost or reused early.
"""
import base64
import binascii
import hashlib
import json
import logging
import re
import unicodedata
import uuid
from datetime import timedelta
from io import BytesIO

from PIL import Image, ImageOps, ImageStat, UnidentifiedImageError

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .attendance_common import (
    DEFAULT_TZ,
    GATEWAY_HEARTBEAT_STALE_SECONDS,
    admin_tier,
    can_manage_face_target,
    deny_direct,
    fold,
    internal,
    is_internal,
    require_face_admin,
    require_face_target_access,
)
from .attendance_logic import CODE_MAX

_logger = logging.getLogger(__name__)

ADVISORY_KEY_FACE = 761135
MAX_FACE_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MiB upload cap
MIN_FACE_DIM = 320
MAX_FACE_DIM = 8000
TARGET_FACE_WIDTH = 480
TARGET_FACE_HEIGHT = 640
TARGET_MAX_JPEG_BYTES = 95 * 1024  # Keeps SenseFace 7B HTTP pull fast & reliable
STUCK_TASK_TIMEOUT_MINUTES = 10

DESIRED_STATES = [
    ("unregistered", "Chưa đăng ký"),
    ("active", "Đang hoạt động"),
    ("archived_suspended", "Đã lưu trữ (gỡ tạm trên máy)"),
    ("deleted", "Đã yêu cầu xóa"),
]

SYNC_STATES = [
    ("unregistered", "Chưa đăng ký"),
    ("pending_send", "Chờ gửi"),
    ("processing", "Đang xử lý"),
    ("confirmed", "Đã xác nhận trên thiết bị"),
    ("pending_suspend", "Chờ gỡ tạm thời"),
    ("suspended", "Đã gỡ tạm thời"),
    ("pending_delete", "Chờ xóa"),
    ("deleted_confirmed", "Đã xác nhận xóa"),
    ("error", "Đồng bộ lỗi"),
    ("unverified", "Chưa xác minh được trạng thái thiết bị"),
]

NEEDS_ATTENTION_SYNC_STATES = frozenset({
    "pending_send",
    "processing",
    "pending_suspend",
    "pending_delete",
    "error",
    "unverified",
})

TASK_OPERATIONS = [
    ("enroll_photo", "Đăng ký khuôn mặt từ ảnh"),
    ("replace_photo", "Thay đổi ảnh khuôn mặt"),
    ("delete_face", "Xóa dữ liệu khuôn mặt"),
    ("suspend_archive", "Gỡ tạm thời (lưu trữ tài khoản)"),
    ("restore_unarchive", "Khôi phục khuôn mặt (bỏ lưu trữ)"),
    ("delete_account_cleanup", "Gỡ nhận diện (xóa tài khoản)"),
    ("verify_status", "Đọc lại xác minh trạng thái thiết bị"),
]

TASK_STATES = [
    ("queued", "Chờ gửi"),
    ("sent", "Thiết bị đã nhận lệnh"),
    ("device_acked", "Thiết bị báo thực hiện thành công"),
    ("verifying", "Đang đọc lại xác minh"),
    ("verified", "Đã đọc lại và xác minh"),
    ("failed", "Thất bại"),
    ("timeout", "Quá thời gian phản hồi"),
    ("superseded", "Bị thay thế bởi thao tác mới hơn"),
    ("cancelled", "Đã hủy"),
]

ACTIVE_TASK_STATES = ("queued", "sent", "device_acked", "verifying")
TERMINAL_TASK_STATES = ("verified", "failed", "timeout", "superseded", "cancelled")

AUDIT_ACTIONS = [
    ("enroll_photo", "Đăng ký khuôn mặt từ ảnh"),
    ("replace_photo", "Thay đổi ảnh khuôn mặt"),
    ("rollback_photo", "Khôi phục ảnh khuôn mặt phiên bản trước"),
    ("delete_face", "Xóa dữ liệu khuôn mặt"),
    ("suspend_archive", "Gỡ tạm thời khuôn mặt"),
    ("restore_unarchive", "Khôi phục khuôn mặt sau bỏ lưu trữ"),
    ("delete_account_cleanup", "Tạo tác vụ gỡ khuôn mặt do xóa tài khoản"),
    ("verify_status", "Đọc lại trạng thái thiết bị"),
    ("retry_task", "Thử lại tác vụ đồng bộ"),
    ("pin_assign", "Cấp mã PIN trên máy chấm công"),
    ("device_confirmed", "Thiết bị xác nhận kết quả"),
    ("device_failed", "Thiết bị báo lỗi hoặc chưa trích xuất được khuôn mặt"),
]

_SECRET_SANITIZE_RE = re.compile(
    r"(?i)(token|secret|password|passwd|content|tmp|photo_b64|authorization|cookie)\s*[:=]\s*[^\s&;,\"']+",
)


def _blob_to_b64(val):
    """Extract clean ASCII base64 string from Odoo 20 BinaryValue / bytes / str."""
    if not val:
        return ""
    if hasattr(val, "to_base64"):
        res = val.to_base64()
        return res.decode("ascii") if isinstance(res, bytes) else str(res)
    if isinstance(val, (bytes, bytearray)):
        return val.decode("ascii")
    return str(val)


def _blob_to_bytes(val):
    """Extract raw image bytes from Odoo 20 BinaryValue / bytes / str."""
    if not val:
        return b""
    if hasattr(val, "content"):
        return bytes(val.content or b"")
    b64 = _blob_to_b64(val)
    return base64.b64decode(b64) if b64 else b""


def sanitize_face_error(message):
    """Strip any accidental tokens/base64 fragments from error text before persisting or displaying."""
    text = str(message or "").strip()
    if not text:
        return ""
    text = _SECRET_SANITIZE_RE.sub(lambda m: f"{m.group(1)}=[REDACTED]", text)
    # Strip long unbroken base64-like runs (>= 80 chars)
    text = re.sub(r"[A-Za-z0-9+/=]{80,}", "[REDACTED_BLOB]", text)
    return text[:280]


def _safe_device_name(name):
    """Format an ASCII-safe name (max 24 chars, no tabs/newlines) for ZKTeco ADMS USERINFO."""
    raw = str(name or "").replace("đ", "d").replace("Đ", "D")
    norm = unicodedata.normalize("NFKD", raw)
    ascii_only = "".join(ch for ch in norm if unicodedata.category(ch) != "Mn" and 32 <= ord(ch) <= 126)
    cleaned = " ".join(ascii_only.replace("\t", " ").replace("\r", " ").replace("\n", " ").split())
    return (cleaned or "TPD USER")[:24]


def _detect_face_magic_mime(raw_bytes):
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) < 12:
        return None
    head = bytes(raw_bytes[:16])
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_and_normalize_face_photo(photo_b64_or_bytes):
    """Strictly validate and normalize portrait photo for ZKTeco SenseFace 7B (480x640 RGB JPEG).

    No external AI service is ever called. Returns ``(jpeg_bytes, metadata_dict)``.
    Raises ``ValidationError`` with actionable Vietnamese guidance on any violation.
    """
    if isinstance(photo_b64_or_bytes, (bytes, bytearray)):
        raw_bytes = bytes(photo_b64_or_bytes)
    else:
        text = str(photo_b64_or_bytes or "").strip()
        if not text:
            raise ValidationError("Vui lòng chọn ảnh chân dung trước khi đăng ký lên máy chấm công.")
        if text.startswith("data:"):
            if "," not in text:
                raise ValidationError("Dữ liệu ảnh tải lên không đúng định dạng. Vui lòng chọn lại tệp ảnh JPG, PNG hoặc WEBP.")
            text = text.split(",", 1)[1]
        try:
            raw_bytes = base64.b64decode("".join(text.split()), validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValidationError("Tệp ảnh bị lỗi hoặc không đọc được. Vui lòng chọn lại tệp ảnh JPG, PNG hoặc WEBP hợp lệ.") from exc

    if not raw_bytes:
        raise ValidationError("Tệp ảnh trống. Vui lòng chọn ảnh chân dung rõ khuôn mặt.")
    if len(raw_bytes) > MAX_FACE_UPLOAD_BYTES:
        mb = round(len(raw_bytes) / (1024 * 1024), 2)
        raise ValidationError(
            f"Dung lượng ảnh quá lớn ({mb} MB, tối đa 5 MB). Vui lòng nén nhẹ hoặc chọn ảnh chân dung dưới 5 MB.",
        )

    mime = _detect_face_magic_mime(raw_bytes)
    if not mime:
        raise ValidationError(
            "Định dạng tệp không được hỗ trợ. Chỉ chấp nhận ảnh JPG, PNG hoặc WEBP (không dùng PDF, GIF, SVG hay ảnh chụp màn hình lỗi).",
        )

    try:
        with Image.open(BytesIO(raw_bytes)) as opened:
            opened.verify()
        with Image.open(BytesIO(raw_bytes)) as img:
            img = ImageOps.exif_transpose(img)
            w, h = img.size
            if w < MIN_FACE_DIM or h < MIN_FACE_DIM:
                raise ValidationError(
                    f"Độ phân giải ảnh quá nhỏ ({w}×{h} px). Máy chấm công cần tối thiểu {MIN_FACE_DIM}×{MIN_FACE_DIM} px "
                    f"(khuyến nghị ảnh chân dung dọc từ {TARGET_FACE_WIDTH}×{TARGET_FACE_HEIGHT} px trở lên).",
                )
            if w > MAX_FACE_DIM or h > MAX_FACE_DIM:
                raise ValidationError(
                    f"Kích thước ảnh quá lớn ({w}×{h} px, tối đa {MAX_FACE_DIM} px mỗi cạnh). Vui lòng giảm kích thước ảnh.",
                )
            ratio = w / float(h)
            if ratio < 0.4 or ratio > 2.2:
                raise ValidationError(
                    "Tỷ lệ khung hình ảnh không phù hợp ảnh chân dung. Vui lòng cắt ảnh dọc rõ khuôn mặt (tỷ lệ gần 3:4).",
                )

            if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
                bg = Image.new("RGB", img.size, (245, 245, 245))
                rgba = img.convert("RGBA")
                bg.paste(rgba, mask=rgba.split()[-1])
                rgb = bg
            else:
                rgb = img.convert("RGB")

            gray = rgb.convert("L")
            stat = ImageStat.Stat(gray)
            mean_luma = float(stat.mean[0])
            std_luma = float(stat.stddev[0])
            if std_luma < 8.0:
                raise ValidationError(
                    "Ảnh không có chi tiết khuôn mặt rõ nét (ảnh trơn/một màu). Vui lòng chọn ảnh chân dung chính diện rõ mặt.",
                )
            if mean_luma < 22.0:
                raise ValidationError(
                    "Ảnh quá tối, máy chấm công khó nhận diện khuôn mặt. Vui lòng chọn ảnh chụp ở nơi đủ sáng.",
                )
            if mean_luma > 246.0:
                raise ValidationError(
                    "Ảnh bị lóa hoặc quá sáng. Vui lòng chọn ảnh chân dung có ánh sáng cân bằng, rõ đường nét khuôn mặt.",
                )

            # Center-crop gently to 3:4 portrait aspect ratio and resize to verified 480x640 SenseFace 7B format
            target_ratio = TARGET_FACE_WIDTH / float(TARGET_FACE_HEIGHT)  # 0.75
            cur_ratio = w / float(h)
            if cur_ratio > target_ratio:
                new_w = int(round(h * target_ratio))
                left = max(0, (w - new_w) // 2)
                cropped = rgb.crop((left, 0, left + new_w, h))
            else:
                new_h = int(round(w / target_ratio))
                # Bias slightly toward upper-center so forehead/head is never cut off
                top = max(0, int((h - new_h) * 0.35))
                cropped = rgb.crop((0, top, w, min(h, top + new_h)))

            resized = cropped.resize((TARGET_FACE_WIDTH, TARGET_FACE_HEIGHT), Image.Resampling.LANCZOS)
            out_bytes = b""
            for quality in (88, 82, 76, 68):
                buf = BytesIO()
                resized.save(buf, format="JPEG", quality=quality, optimize=True, progressive=False)
                out_bytes = buf.getvalue()
                if len(out_bytes) <= TARGET_MAX_JPEG_BYTES:
                    break
    except ValidationError:
        raise
    except (UnidentifiedImageError, OSError, ValueError) as exc:
        raise ValidationError(
            "Không thể giải mã tệp ảnh. Vui lòng chọn ảnh JPG, PNG hoặc WEBP nguyên vẹn.",
        ) from exc

    sha256_hex = hashlib.sha256(out_bytes).hexdigest()
    meta = {
        "mime": "image/jpeg",
        "width": TARGET_FACE_WIDTH,
        "height": TARGET_FACE_HEIGHT,
        "size": len(out_bytes),
        "sha256": sha256_hex,
    }
    return out_bytes, meta


# ---------------------------------------------------------------------- Protected biometric vault
class AttendanceFaceBlob(models.Model):
    """Protected biometric photo vault — NEVER exposed on public avatar URLs or logs."""

    _name = "tp.hr.attendance.face.blob"
    _table = "tp_anh_khuon_mat_bao_ve"
    _description = "Kho lưu trữ ảnh đăng ký khuôn mặt được bảo vệ"
    _order = "id desc"
    _check_company_auto = True

    profile_id = fields.Many2one(
        "tp.hr.attendance.face.profile",
        "Hồ sơ khuôn mặt",
        required=True,
        ondelete="cascade",
        index=True,
    )
    company_id = fields.Many2one(related="profile_id.company_id", store=True, string="Công ty", index=True)
    version = fields.Integer("Phiên bản dữ liệu", required=True)
    slot = fields.Selection(
        [("current", "Phiên bản hiện hành"), ("rollback", "Bản dự phòng khi thay ảnh")],
        "Vai trò lưu trữ",
        required=True,
        default="current",
        index=True,
    )
    image_b64 = fields.Binary("Dữ liệu ảnh bảo vệ", attachment=True, groups="base.group_no_one")
    sha256 = fields.Char("Mã băm SHA-256", required=True, readonly=True)
    mime_type = fields.Char("Định dạng", default="image/jpeg", readonly=True)
    width = fields.Integer("Chiều rộng", readonly=True)
    height = fields.Integer("Chiều cao", readonly=True)
    byte_size = fields.Integer("Dung lượng (byte)", readonly=True)
    created_at = fields.Datetime("Thời điểm lưu", default=fields.Datetime.now, readonly=True)

    _profile_slot_unique = models.Constraint(
        "UNIQUE(profile_id, slot)",
        "Mỗi hồ sơ khuôn mặt chỉ có một bản ghi hiện hành và một bản dự phòng.",
    )

    @api.model_create_multi
    def create(self, vals_list):
        deny_direct(self)
        return super().create(vals_list)

    def read(self, fields=None, load="_classic_read"):
        if not self.env.su and not is_internal(self):
            raise AccessError(self.env._("Kho lưu trữ ảnh khuôn mặt chỉ được truy cập qua kiểm tra phân quyền của hệ thống."))
        return super().read(fields=fields, load=load)

    def write(self, vals):
        deny_direct(self)
        return super().write(vals)

    def unlink(self):
        deny_direct(self)
        # Ensure underlying filestore attachments are also cleaned when permanently deleted
        att_ids = self.env["ir.attachment"].sudo().search([
            ("res_model", "=", self._name),
            ("res_id", "in", self.ids),
        ])
        res = super().unlink()
        if att_ids:
            att_ids.unlink()
        return res


# ---------------------------------------------------------------------- Immutable metadata audit log
class AttendanceFaceAudit(models.Model):
    """Immutable metadata-only audit log for face operations (NEVER stores biometric images or tokens)."""

    _name = "tp.hr.attendance.face.audit"
    _table = "tp_nhat_ky_khuon_mat"
    _description = "Nhật ký thao tác dữ liệu khuôn mặt"
    _order = "created_at desc, id desc"
    _check_company_auto = True

    company_id = fields.Many2one("res.company", "Công ty", required=True, index=True, readonly=True)
    source_id = fields.Many2one("tp.hr.attendance.source", "Thiết bị / Nguồn", required=True, ondelete="restrict", index=True, readonly=True)
    profile_id = fields.Many2one("tp.hr.attendance.face.profile", "Hồ sơ khuôn mặt", ondelete="set null", index=True, readonly=True)
    task_id = fields.Many2one("tp.hr.attendance.face.task", "Tác vụ đồng bộ", ondelete="set null", index=True, readonly=True)
    employee_id = fields.Many2one("hr.employee", "Nhân viên", ondelete="set null", index=True, readonly=True)
    employee_name_snap = fields.Char("Tên nhân viên", readonly=True)
    pin = fields.Char("Mã PIN trên máy", readonly=True, index=True)
    device_serial = fields.Char("Số seri thiết bị", readonly=True)
    actor_id = fields.Many2one("res.users", "Người thực hiện", required=True, readonly=True)
    action = fields.Selection(AUDIT_ACTIONS, "Thao tác", required=True, readonly=True, index=True)
    data_version = fields.Integer("Phiên bản dữ liệu", readonly=True)
    result = fields.Selection([("ok", "Thành công"), ("pending", "Đang chờ"), ("error", "Thất bại")], "Kết quả", required=True, readonly=True)
    summary = fields.Char("Chi tiết (chỉ metadata)", readonly=True)
    created_at = fields.Datetime("Thời điểm", required=True, readonly=True, default=fields.Datetime.now, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        deny_direct(self)
        return super().create(vals_list)

    def read(self, fields=None, load="_classic_read"):
        if not self.env.su and not is_internal(self):
            require_face_admin(self.env, self.env.company)
        return super().read(fields=fields, load=load)

    def write(self, vals):
        raise AccessError(self.env._("Nhật ký dữ liệu khuôn mặt không được sửa."))

    def unlink(self):
        raise AccessError(self.env._("Nhật ký dữ liệu khuôn mặt không được xóa."))


# ---------------------------------------------------------------------- Durable multi-step task queue
class AttendanceFaceTask(models.Model):
    """Durable bidirectional task orchestrating multi-step ADMS commands & read-back verification."""

    _name = "tp.hr.attendance.face.task"
    _table = "tp_tac_vu_khuon_mat"
    _description = "Tác vụ đồng bộ dữ liệu khuôn mặt với máy chấm công"
    _order = "created_at desc, id desc"
    _check_company_auto = True

    task_uid = fields.Char("Mã tác vụ", required=True, readonly=True, index=True, default=lambda self: str(uuid.uuid4()))
    profile_id = fields.Many2one("tp.hr.attendance.face.profile", "Hồ sơ khuôn mặt", required=True, ondelete="cascade", index=True)
    source_id = fields.Many2one("tp.hr.attendance.source", "Nguồn thiết bị", required=True, ondelete="restrict", index=True)
    company_id = fields.Many2one(related="source_id.company_id", store=True, string="Công ty", index=True)
    employee_id = fields.Many2one("hr.employee", "Nhân viên", ondelete="set null", index=True)
    employee_name_snap = fields.Char("Tên nhân viên", readonly=True)
    pin = fields.Char("Mã PIN trên máy", required=True, readonly=True, index=True)
    device_serial = fields.Char("Số seri thiết bị", required=True, readonly=True, index=True)
    operation_type = fields.Selection(TASK_OPERATIONS, "Loại thao tác", required=True, readonly=True, index=True)
    data_version = fields.Integer("Phiên bản dữ liệu", required=True, readonly=True)
    desired_state = fields.Char("Trạng thái mong muốn", readonly=True)
    confirmed_state = fields.Char("Trạng thái đã xác nhận", readonly=True)
    actor_id = fields.Many2one("res.users", "Người thực hiện", required=True, readonly=True)
    state = fields.Selection(TASK_STATES, "Trạng thái tác vụ", required=True, default="queued", readonly=True, index=True)
    current_step_index = fields.Integer("Bước hiện tại", default=0, readonly=True)
    current_command_uid = fields.Char("Mã lệnh gateway hiện tại", readonly=True, index=True)
    steps_json = fields.Text("Kế hoạch lệnh (metadata)", readonly=True, groups="base.group_no_one")
    attempts = fields.Integer("Số lần thử", default=0, readonly=True)
    return_code = fields.Integer("Mã trả về thiết bị", readonly=True)
    created_at = fields.Datetime("Thời điểm tạo", required=True, default=fields.Datetime.now, readonly=True, index=True)
    sent_at = fields.Datetime("Thời điểm gửi thiết bị", readonly=True)
    acked_at = fields.Datetime("Thời điểm thiết bị phản hồi", readonly=True)
    verified_at = fields.Datetime("Thời điểm đọc lại xác minh", readonly=True)
    error_message = fields.Char("Lỗi gần nhất (đã lọc)", readonly=True)
    gateway_dispatch_pending = fields.Boolean("Chờ đẩy sang bộ nhận", default=False, readonly=True, index=True)

    _task_uid_unique = models.Constraint("UNIQUE(task_uid)", "Mã tác vụ khuôn mặt phải duy nhất.")

    @api.model_create_multi
    def create(self, vals_list):
        deny_direct(self)
        return super().create(vals_list)

    def read(self, fields=None, load="_classic_read"):
        if not self.env.su and not is_internal(self):
            require_face_admin(self.env, self.env.company)
        return super().read(fields=fields, load=load)

    def write(self, vals):
        deny_direct(self)
        return super().write(vals)

    def unlink(self):
        deny_direct(self)
        return super().unlink()

    def _tp_steps(self):
        self.ensure_one()
        try:
            data = json.loads(self.steps_json or "[]")
            return data if isinstance(data, list) else []
        except ValueError:
            return []

    def _tp_dispatch_current_step(self):
        """Send the current step's ADMS command to tp-device-gateway (never fails transaction if gateway is briefly offline)."""
        self.ensure_one()
        steps = self._tp_steps()
        idx = int(self.current_step_index or 0)
        if idx < 0 or idx >= len(steps):
            return False
        step = steps[idx]
        cmd_uid = f"{self.task_uid}:s{idx}:a{int(self.attempts or 0) + 1}"
        payload = {
            "command_uid": cmd_uid,
            "device_serial": self.device_serial,
            "pin": self.pin,
            "operation_type": step["op"],
            "data_version": self.data_version,
            "command_text": step["cmd"],
            "max_attempts": 3,
            "timeout_sec": 60 if step["op"] == "upload_biophoto" else 45,
        }
        if step.get("use_vault_photo"):
            slot = step.get("blob_slot") or "current"
            blob = self.env["tp.hr.attendance.face.blob"].sudo().search([
                ("profile_id", "=", self.profile_id.id),
                ("slot", "=", slot),
            ], limit=1)
            if not blob or not blob.image_b64:
                msg = "Không tìm thấy ảnh khuôn mặt đã lưu trong kho bảo vệ để gửi xuống thiết bị."
                internal(self).write({
                    "state": "failed",
                    "error_message": msg,
                    "gateway_dispatch_pending": False,
                })
                internal(self.profile_id).write({
                    "sync_state": "error",
                    "last_error": msg,
                })
                return False
            raw_b64 = _blob_to_b64(blob.image_b64)
            payload["photo_b64"] = raw_b64

        try:
            status_code, resp = self.source_id.sudo()._tp_call_gateway_admin("POST", "/internal/commands", payload=payload, timeout=8.0)
            if status_code != 200 or not resp.get("ok"):
                raise UserError(resp.get("error") or f"HTTP {status_code}")
            gw_cmd = resp.get("command") or {}
            next_state = self.state
            if gw_cmd.get("status") == "superseded":
                next_state = "superseded"
            elif idx > 0 and step["op"] in ("verify_biodata", "verify_userinfo"):
                next_state = "verifying"
            internal(self).write({
                "current_command_uid": cmd_uid,
                "attempts": int(self.attempts or 0) + 1,
                "state": next_state,
                "gateway_dispatch_pending": False,
            })
            return True
        except Exception as exc:  # noqa: BLE001 - durable queue survives temporary gateway outage
            err = sanitize_face_error(f"Bộ nhận đang tạm gián đoạn, tác vụ giữ trong hàng đợi chờ gửi lại: {exc}")
            _logger.warning("Face task %s step %s deferred (gateway unreachable): %s", self.task_uid, idx, err)
            internal(self).write({
                "current_command_uid": cmd_uid,
                "gateway_dispatch_pending": True,
                "error_message": err,
            })
            return False

    @api.model
    def _tp_cron_face_task_watchdog(self):
        """Retry deferred gateway dispatches and flag stuck tasks when device is online."""
        now = fields.Datetime.now()
        # 1. Retry deferred dispatches
        deferred = self.sudo().search([
            ("gateway_dispatch_pending", "=", True),
            ("state", "in", ACTIVE_TASK_STATES),
        ], order="id asc", limit=30)
        for task in deferred:
            try:
                task._tp_dispatch_current_step()
            except Exception as exc:  # noqa: BLE001
                _logger.warning("Watchdog dispatch retry failed for task %s: %s", task.task_uid, exc)

        # 2. Flag tasks stuck in sent/verifying for > STUCK_TASK_TIMEOUT_MINUTES while device IS online
        cutoff = now - timedelta(minutes=STUCK_TASK_TIMEOUT_MINUTES)
        stuck = self.sudo().search([
            ("state", "in", ("sent", "device_acked", "verifying")),
            ("write_date", "<=", cutoff),
        ], limit=50)
        for task in stuck:
            src = task.source_id.sudo()
            device_online = bool(
                src.device_online
                and src.last_device_seen_at
                and (now - src.last_device_seen_at).total_seconds() <= GATEWAY_HEARTBEAT_STALE_SECONDS
            )
            if not device_online:
                # Device is offline: NEVER lose or discard the task!
                continue
            msg = "Thiết bị không phản hồi trong thời gian quy định. Vui lòng thử lại hoặc kiểm tra kết nối máy chấm công."
            internal(task).write({"state": "timeout", "error_message": msg})
            if task.profile_id.data_version == task.data_version:
                internal(task.profile_id).write({"sync_state": "error", "last_error": msg})
                task.profile_id._tp_audit(
                    "device_failed",
                    "error",
                    f"Quá thời gian chờ phản hồi thiết bị cho tác vụ {task.operation_type}.",
                    task=task,
                )
                src._tp_notify_face_updated(profile_ids=[task.profile_id.id], task_id=task.id, sync_state="error")


# ---------------------------------------------------------------------- Main Face Profile model
class AttendanceFaceProfile(models.Model):
    """Per-(employee/tombstone, device) biometric face state & management RPCs."""

    _name = "tp.hr.attendance.face.profile"
    _table = "tp_du_lieu_khuon_mat"
    _description = "Dữ liệu khuôn mặt trên máy chấm công"
    _order = "is_employee_deleted asc, is_employee_archived asc, employee_name_snap asc, id asc"
    _check_company_auto = True

    source_id = fields.Many2one(
        "tp.hr.attendance.source",
        "Thiết bị / Nguồn",
        required=True,
        ondelete="restrict",
        index=True,
    )
    company_id = fields.Many2one(related="source_id.company_id", store=True, string="Công ty", index=True)
    device_serial = fields.Char("Số seri thiết bị", required=True, index=True)
    employee_id = fields.Many2one("hr.employee", "Nhân viên", check_company=True, ondelete="set null", index=True)
    employee_name_snap = fields.Char("Họ tên nhân viên", required=True, index=True)
    employee_code_snap = fields.Char("Mã nhân viên TPD", index=True)
    department_id = fields.Many2one("hr.department", "Phòng ban", ondelete="set null", index=True)
    department_name_snap = fields.Char("Tên phòng ban")
    user_id_snap = fields.Integer("ID tài khoản liên kết")
    pin = fields.Char("Mã PIN trên máy", required=True, index=True)

    data_version = fields.Integer("Phiên bản dữ liệu", default=0, required=True)
    desired_state = fields.Selection(DESIRED_STATES, "Trạng thái mong muốn trên TPD", default="unregistered", required=True, index=True)
    sync_state = fields.Selection(SYNC_STATES, "Trạng thái đã xác nhận trên thiết bị", default="unregistered", required=True, index=True)

    device_user_exists = fields.Boolean("Có tài khoản trên máy", default=False, readonly=True)
    device_biodata_count = fields.Integer("Số mẫu khuôn mặt (BIODATA)", default=0, readonly=True)
    device_biophoto_count = fields.Integer("Số ảnh sinh trắc (BIOPHOTO)", default=0, readonly=True)
    device_bio_version = fields.Char("Phiên bản mẫu khuôn mặt", readonly=True)

    last_synced_at = fields.Datetime("Lần đồng bộ thành công cuối", readonly=True)
    last_verified_at = fields.Datetime("Lần xác minh thiết bị cuối", readonly=True)
    last_error = fields.Char("Lỗi gần nhất", readonly=True)

    photo_sha256 = fields.Char("Mã băm ảnh đăng ký", readonly=True)
    photo_mime = fields.Char("Định dạng ảnh", readonly=True)
    photo_width = fields.Integer("Chiều rộng ảnh", readonly=True)
    photo_height = fields.Integer("Chiều cao ảnh", readonly=True)
    photo_size = fields.Integer("Dung lượng ảnh (byte)", readonly=True)
    has_stored_photo = fields.Boolean("Có ảnh lưu bảo vệ trên TPD", default=False, readonly=True)

    permanently_deleted = fields.Boolean("Đã xóa vĩnh viễn khuôn mặt", default=False, readonly=True)
    is_employee_archived = fields.Boolean("Nhân viên đã lưu trữ", default=False, readonly=True, index=True)
    is_employee_deleted = fields.Boolean("Hồ sơ đã xóa (Tombstone)", default=False, readonly=True, index=True)
    tombstone_reason = fields.Char("Lý do gỡ do xóa tài khoản", readonly=True)

    active_task_id = fields.Many2one("tp.hr.attendance.face.task", "Tác vụ gần nhất", ondelete="set null", readonly=True)
    blob_ids = fields.One2many("tp.hr.attendance.face.blob", "profile_id", "Kho ảnh bảo vệ", groups="base.group_no_one")
    task_ids = fields.One2many("tp.hr.attendance.face.task", "profile_id", "Lịch sử tác vụ")
    audit_ids = fields.One2many("tp.hr.attendance.face.audit", "profile_id", "Nhật ký thao tác")

    # ------------------------------------------------------------------ ORM security guards
    @api.model_create_multi
    def create(self, vals_list):
        deny_direct(self)
        return super().create(vals_list)

    def read(self, fields=None, load="_classic_read"):
        if not self.env.su and not is_internal(self):
            require_face_admin(self.env, self.env.company)
        return super().read(fields=fields, load=load)

    def write(self, vals):
        deny_direct(self)
        return super().write(vals)

    def unlink(self):
        deny_direct(self)
        return super().unlink()

    def _lock_profile(self):
        self.ensure_one()
        self.env.cr.execute("SELECT id FROM tp_du_lieu_khuon_mat WHERE id = %s FOR UPDATE", [self.id])
        self.invalidate_recordset()

    def _tp_audit(self, action, result, summary, *, task=None, actor=None):
        self.ensure_one()
        actor_uid = (actor.id if actor else self.env.uid) or self.env.ref("base.user_root").id
        internal(self.env["tp.hr.attendance.face.audit"]).create({
            "company_id": self.company_id.id,
            "source_id": self.source_id.id,
            "profile_id": self.id,
            "task_id": task.id if task else False,
            "employee_id": self.employee_id.id if self.employee_id else False,
            "employee_name_snap": self.employee_name_snap,
            "pin": self.pin,
            "device_serial": self.device_serial,
            "actor_id": actor_uid,
            "action": action,
            "data_version": self.data_version,
            "result": result,
            "summary": sanitize_face_error(summary)[:240],
            "created_at": fields.Datetime.now(),
        })

    # ------------------------------------------------------------------ PIN & source resolution helpers
    @api.model
    def _tp_gateway_sources(self, company, source_id=False):
        domain = [("company_id", "=", company.id), ("kind", "=", "device_gateway")]
        if source_id:
            domain.append(("id", "=", int(source_id)))
        return self.env["tp.hr.attendance.source"].sudo().search(domain, order="live_enabled desc, id asc")

    @api.model
    def _tp_check_pin_reuse_safe(self, source, pin, *, target_employee_id=False):
        """Forbid reusing a machine PIN while any prior tombstone/profile still has pending removal or unverified device data."""
        pin_s = str(pin or "").strip()
        if not pin_s:
            return
        conflicts = self.sudo().search([
            ("source_id", "=", source.id),
            ("pin", "=", pin_s),
        ])
        for prof in conflicts:
            if target_employee_id and prof.employee_id and prof.employee_id.id == int(target_employee_id):
                continue
            pending_tasks = self.env["tp.hr.attendance.face.task"].sudo().search_count([
                ("profile_id", "=", prof.id),
                ("state", "in", ACTIVE_TASK_STATES),
            ])
            unreconciled = prof.sync_state not in ("deleted_confirmed", "unregistered") or bool(prof.device_user_exists) or bool(prof.device_biodata_count)
            if pending_tasks or unreconciled:
                raise UserError(
                    self.env._(
                        "Không thể dùng mã PIN '%(pin)s' vì hồ sơ trước (%(owner)s) vẫn còn tác vụ gỡ chưa hoàn tất "
                        "hoặc dữ liệu trên máy chấm công chưa được đối soát sạch.",
                        pin=pin_s,
                        owner=prof.employee_name_snap or prof.pin,
                    ),
                )

    @api.model
    def _tp_allocate_safe_pin(self, source, employee):
        """Return existing source.code PIN for employee, or allocate a guaranteed unused numeric PIN."""
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [ADVISORY_KEY_FACE, source.id])
        Code = self.env["tp.hr.attendance.source.code"].sudo()
        existing = Code.search([
            ("source_id", "=", source.id),
            ("employee_id", "=", employee.id),
        ], order="id asc", limit=1)
        if existing:
            return existing.external_code

        used_pins = set(Code.search([("source_id", "=", source.id)]).mapped("external_code"))
        used_pins |= set(self.sudo().search([("source_id", "=", source.id)]).mapped("pin"))
        max_num = 99
        for p in used_pins:
            if str(p).isdigit():
                val = int(p)
                if val < 90000:  # Ignore synthetic probe PINs >= 90000
                    max_num = max(max_num, val)
        candidate = str(max_num + 1)
        while candidate in used_pins:
            max_num += 1
            candidate = str(max_num + 1)
        self._tp_check_pin_reuse_safe(source, candidate, target_employee_id=employee.id)
        internal(Code).create({
            "source_id": source.id,
            "external_code": candidate,
            "employee_id": employee.id,
            "note": "Cấp tự động khi đăng ký dữ liệu khuôn mặt từ TPD",
        })
        return candidate

    @api.model
    def _tp_ensure_profiles_for_gateway_sources(self, company=None):
        """Ensure every mapped employee on a device_gateway source has a tracked profile row."""
        domain = [("kind", "=", "device_gateway")]
        if company:
            domain.append(("company_id", "=", company.id))
        sources = self.env["tp.hr.attendance.source"].sudo().search(domain)
        created = self.browse()
        for src in sources:
            serial = (src.device_serial or "").strip()
            if not serial:
                continue
            existing_by_emp = {
                p.employee_id.id: p
                for p in self.sudo().search([("source_id", "=", src.id), ("employee_id", "!=", False)])
            }
            for code in src.sudo().code_ids:
                emp = code.employee_id.sudo().with_context(active_test=False)
                if not emp or emp.id in existing_by_emp:
                    continue
                prof = internal(self).create({
                    "source_id": src.id,
                    "device_serial": serial,
                    "employee_id": emp.id,
                    "employee_name_snap": emp.name or code.external_code,
                    "employee_code_snap": emp.tp_employee_code or "",
                    "department_id": emp.department_id.id or False,
                    "department_name_snap": emp.department_id.name or "",
                    "user_id_snap": emp.user_id.id or 0,
                    "pin": code.external_code,
                    "desired_state": "archived_suspended" if not emp.active else "unregistered",
                    "sync_state": "unverified",
                    "is_employee_archived": not emp.active,
                })
                existing_by_emp[emp.id] = prof
                created |= prof
        return created

    def _tp_get_or_create_profile(self, source, employee, *, pin_override=None):
        self.env.cr.execute("SELECT pg_advisory_xact_lock(%s, %s)", [ADVISORY_KEY_FACE, source.id])
        serial = (source.device_serial or "").strip()
        if not serial:
            raise UserError(self.env._("Thiết bị '%(name)s' chưa khai báo số seri (device_serial).", name=source.name))
        emp = employee.sudo().with_context(active_test=False)
        prof = self.sudo().search([
            ("source_id", "=", source.id),
            ("employee_id", "=", emp.id),
        ], limit=1)
        if prof:
            prof._lock_profile()
            # Keep snapshot metadata fresh
            snap_vals = {
                "device_serial": serial,
                "employee_name_snap": emp.name or prof.employee_name_snap,
                "employee_code_snap": emp.tp_employee_code or "",
                "department_id": emp.department_id.id or False,
                "department_name_snap": emp.department_id.name or "",
                "user_id_snap": emp.user_id.id or 0,
                "is_employee_archived": not emp.active,
            }
            internal(prof).write(snap_vals)
            return prof

        pin = str(pin_override or "").strip()
        if pin:
            if len(pin) > CODE_MAX or any(ch.isspace() for ch in pin):
                raise ValidationError(self.env._("Mã PIN trên máy không hợp lệ."))
            self._tp_check_pin_reuse_safe(source, pin, target_employee_id=emp.id)
            Code = self.env["tp.hr.attendance.source.code"].sudo()
            ex_code = Code.search([("source_id", "=", source.id), ("external_code", "=", pin)], limit=1)
            if ex_code and ex_code.employee_id != emp:
                raise UserError(self.env._("Mã PIN '%(pin)s' đã gắn cho nhân viên %(emp)s.", pin=pin, emp=ex_code.employee_id.name))
            if not ex_code:
                internal(Code).create({
                    "source_id": source.id,
                    "external_code": pin,
                    "employee_id": emp.id,
                    "note": "Gắn mã PIN khi đăng ký dữ liệu khuôn mặt",
                })
        else:
            pin = self._tp_allocate_safe_pin(source, emp)

        prof = internal(self).create({
            "source_id": source.id,
            "device_serial": serial,
            "employee_id": emp.id,
            "employee_name_snap": emp.name or pin,
            "employee_code_snap": emp.tp_employee_code or "",
            "department_id": emp.department_id.id or False,
            "department_name_snap": emp.department_id.name or "",
            "user_id_snap": emp.user_id.id or 0,
            "pin": pin,
            "desired_state": "unregistered",
            "sync_state": "unregistered",
            "is_employee_archived": not emp.active,
        })
        prof._lock_profile()
        return prof

    # ------------------------------------------------------------------ Supersede & Task Builder
    def _tp_supersede_active_tasks(self, new_version):
        self.ensure_one()
        active_tasks = self.env["tp.hr.attendance.face.task"].sudo().search([
            ("profile_id", "=", self.id),
            ("state", "in", ACTIVE_TASK_STATES),
        ])
        for old_task in active_tasks:
            internal(old_task).write({
                "state": "superseded",
                "gateway_dispatch_pending": False,
                "error_message": f"Bị thay thế bởi phiên bản mới hơn (v{new_version}).",
            })

    def _tp_build_steps(self, operation_type, *, photo_size=0, blob_slot="current"):
        self.ensure_one()
        pin = self.pin
        safe_name = _safe_device_name(self.employee_name_snap)
        if operation_type in ("enroll_photo", "replace_photo", "restore_unarchive"):
            return [
                {
                    "op": "sync_user",
                    "cmd": f"DATA UPDATE USERINFO PIN={pin}\tName={safe_name}\tPri=0\tPasswd=\tCard=\tGrp=1\tTZ=0000000100000000\tVerify=-1",
                },
                {
                    "op": "upload_biophoto",
                    "cmd": f"DATA UPDATE BIOPHOTO PIN={pin}\tNo=0\tIndex=0\tType=9\tSize={int(photo_size)}\tFormat=1\tUrl={{{{PHOTO_URL}}}}\tPostBackTmpFlag=1",
                    "use_vault_photo": True,
                    "blob_slot": blob_slot,
                },
                {
                    "op": "verify_biodata",
                    "cmd": f"DATA QUERY BIODATA Type=9\tPin={pin}",
                },
            ]
        if operation_type in ("delete_face", "suspend_archive"):
            return [
                {"op": "delete_biophoto", "cmd": f"DATA DELETE BIOPHOTO PIN={pin}"},
                {"op": "delete_biodata", "cmd": f"DATA DELETE BIODATA Pin={pin}\tType=9"},
                {"op": "verify_biodata", "cmd": f"DATA QUERY BIODATA Type=9\tPin={pin}"},
            ]
        if operation_type == "delete_account_cleanup":
            return [
                {"op": "delete_biophoto", "cmd": f"DATA DELETE BIOPHOTO PIN={pin}"},
                {"op": "delete_biodata", "cmd": f"DATA DELETE BIODATA Pin={pin}\tType=9"},
                {"op": "delete_user", "cmd": f"DATA DELETE USERINFO PIN={pin}"},
                {"op": "verify_userinfo", "cmd": f"DATA QUERY USERINFO PIN={pin}"},
            ]
        if operation_type == "verify_status":
            return [
                {"op": "verify_userinfo", "cmd": f"DATA QUERY USERINFO PIN={pin}"},
            ]
        raise ValidationError(self.env._("Loại tác vụ không hợp lệ: %(op)s", op=operation_type))

    def _tp_enqueue_operation(
        self,
        operation_type,
        *,
        desired_state,
        sync_state,
        photo_size=0,
        blob_slot="current",
        actor=None,
        bump_version=True,
        dispatch=True,
    ):
        self.ensure_one()
        self._lock_profile()
        next_ver = (self.data_version + 1) if bump_version else max(1, self.data_version)
        if bump_version:
            self._tp_supersede_active_tasks(next_ver)

        steps = self._tp_build_steps(operation_type, photo_size=photo_size, blob_slot=blob_slot)
        actor_uid = (actor.id if actor else self.env.uid) or self.env.ref("base.user_root").id
        task = internal(self.env["tp.hr.attendance.face.task"]).create({
            "task_uid": str(uuid.uuid4()),
            "profile_id": self.id,
            "source_id": self.source_id.id,
            "employee_id": self.employee_id.id if self.employee_id else False,
            "employee_name_snap": self.employee_name_snap,
            "pin": self.pin,
            "device_serial": self.device_serial,
            "operation_type": operation_type,
            "data_version": next_ver,
            "desired_state": desired_state,
            "actor_id": actor_uid,
            "state": "queued",
            "current_step_index": 0,
            "steps_json": json.dumps(steps, ensure_ascii=False),
            "created_at": fields.Datetime.now(),
        })
        internal(self).write({
            "data_version": next_ver,
            "desired_state": desired_state,
            "sync_state": sync_state,
            "active_task_id": task.id,
            "last_error": False,
        })
        if dispatch:
            task._tp_dispatch_current_step()
        self.source_id.sudo()._tp_notify_face_updated(
            profile_ids=[self.id],
            task_id=task.id,
            sync_state=sync_state,
            event=operation_type,
        )
        return task

    # ------------------------------------------------------------------ Vault helpers
    def _tp_save_vault_photo(self, jpeg_bytes, meta, *, keep_rollback=False):
        self.ensure_one()
        Blob = self.env["tp.hr.attendance.face.blob"].sudo()
        existing_cur = Blob.search([("profile_id", "=", self.id), ("slot", "=", "current")], limit=1)
        existing_rb = Blob.search([("profile_id", "=", self.id), ("slot", "=", "rollback")], limit=1)
        if keep_rollback and existing_cur:
            if self.sync_state != "confirmed" and existing_rb:
                # Preserve the last confirmed working photo in rollback when retrying a failed/pending replace
                internal(existing_cur).unlink()
                Blob.flush_model()
            else:
                if existing_rb:
                    internal(existing_rb).unlink()
                    Blob.flush_model()
                internal(existing_cur).write({"slot": "rollback"})
                Blob.flush_model()
        else:
            if existing_cur:
                internal(existing_cur).unlink()
            if existing_rb and not keep_rollback:
                internal(existing_rb).unlink()
            Blob.flush_model()

        b64_data = base64.b64encode(jpeg_bytes).decode("ascii")
        blob = internal(Blob).create({
            "profile_id": self.id,
            "version": self.data_version + 1,
            "slot": "current",
            "image_b64": b64_data,
            "sha256": meta["sha256"],
            "mime_type": meta["mime"],
            "width": meta["width"],
            "height": meta["height"],
            "byte_size": meta["size"],
        })
        return blob

    def _tp_wipe_vault_blobs(self, *, only_rollback=False):
        self.ensure_one()
        domain = [("profile_id", "=", self.id)]
        if only_rollback:
            domain.append(("slot", "=", "rollback"))
        blobs = self.env["tp.hr.attendance.face.blob"].sudo().search(domain)
        if blobs:
            internal(blobs).unlink()

    # ------------------------------------------------------------------ Public RPC API (3 Admin Tiers)
    @api.model
    def tp_face_overview(self, params=None):
        """Return full filtered Face Data table, counters, device health, and employee choices for the 3 admin tiers."""
        company = self.env.company
        require_face_admin(self.env, company)
        params = params or {}
        tier = admin_tier(self.env, company, lock=False)
        sources = self._tp_gateway_sources(company)
        self._tp_ensure_profiles_for_gateway_sources(company)

        now = fields.Datetime.now()
        tz_name = (sources[:1].timezone if sources else DEFAULT_TZ) or DEFAULT_TZ
        tz_ctx = self.with_context(tz=tz_name)

        def _fmt(dt):
            return fields.Datetime.context_timestamp(tz_ctx, dt).strftime("%d/%m/%Y %H:%M:%S") if dt else ""

        devices = []
        device_online_map = {}
        for src in sources:
            hb_age = int((now - src.last_heartbeat_at).total_seconds()) if src.last_heartbeat_at else None
            gw_offline = bool(hb_age is not None and hb_age > GATEWAY_HEARTBEAT_STALE_SECONDS)
            dev_online = bool(
                src.device_online
                and not gw_offline
                and (not src.last_device_seen_at or (now - src.last_device_seen_at).total_seconds() <= GATEWAY_HEARTBEAT_STALE_SECONDS)
            )
            device_online_map[src.id] = dev_online
            devices.append({
                "id": src.id,
                "name": src.name,
                "device_serial": src.device_serial or "",
                "device_ip": src.device_ip or "",
                "device_model": src.device_model or "ZKTeco SenseFace 7B",
                "device_firmware": src.device_firmware or "",
                "device_push_version": src.device_push_version or "",
                "device_online": dev_online,
                "device_user_count": src.device_user_count or 0,
                "device_face_count": src.device_face_count or 0,
                "last_device_seen_at": _fmt(src.last_device_seen_at),
                "supports_remote_photo_enroll": True,
                "photo_requirement_note": "Ảnh chân dung chính diện JPG/PNG/WEBP, tối thiểu 320×320 px (tự chuẩn hóa 480×640 JPEG), tối đa 5 MB.",
            })

        # Human-friendly non-technical status mapping for the main Face Data UI
        UI_SYNC_OPTIONS = [
            {"value": "no_data", "label": "Chưa có dữ liệu"},
            {"value": "pending", "label": "Đang chờ đồng bộ"},
            {"value": "updating", "label": "Đang cập nhật"},
            {"value": "synced", "label": "Đã đồng bộ"},
            {"value": "deleted", "label": "Đã xóa khỏi máy"},
            {"value": "error", "label": "Đồng bộ lỗi"},
        ]

        def _friendly_error(raw_err):
            txt = sanitize_face_error(raw_err or "")
            if not txt:
                return ""
            low = txt.lower()
            if "biodata = 0" in low or "không trích xuất được mẫu" in low:
                return "Máy chấm công chưa nhận diện được khuôn mặt từ ảnh này. Vui lòng chọn ảnh chụp thẳng, rõ nét và đủ sáng."
            if "không phản hồi" in low or "timeout" in low:
                return "Máy chấm công chưa phản hồi. Vui lòng kiểm tra kết nối máy rồi bấm Thử lại."
            if "từ chối" in low or "mã trả về" in low:
                return "Máy chấm công chưa chấp nhận ảnh này. Vui lòng thử lại hoặc chọn ảnh chân dung khác."
            if "vẫn báo còn" in low:
                return "Máy chấm công chưa hoàn tất xóa khuôn mặt. Vui lòng bấm Thử lại."
            return re.sub(r"\s*\((?:BIODATA[^)]*|PIN=[^)]*|mã trả về[^)]*)\)", "", txt).strip()

        def _compute_ui_status(sync_state, active_op, has_face_on_device, device_online):
            if sync_state == "confirmed":
                return ("registered", "Đã có dữ liệu", "synced", "Đã đồng bộ", "")
            if sync_state == "deleted_confirmed" or sync_state == "suspended":
                return ("deleted", "Chưa có dữ liệu", "deleted", "Đã xóa khỏi máy", "")
            if sync_state == "processing":
                if active_op == "delete_face":
                    return ("updating", "Đang xóa khuôn mặt", "updating", "Đang cập nhật", "Đang gửi yêu cầu xóa tới máy chấm công")
                return ("updating", "Đang cập nhật", "updating", "Đang cập nhật", "Đang gửi ảnh tới máy chấm công")
            if sync_state in ("pending_send", "pending_suspend", "pending_delete"):
                hint = "Đang chờ máy chấm công xác nhận" if (not device_online or sync_state == "pending_delete") else "Đang chờ máy chấm công nhận dữ liệu"
                if sync_state == "pending_delete":
                    return ("updating", "Đang chờ xóa", "pending", "Đang chờ đồng bộ", hint)
                if active_op == "replace_photo" or has_face_on_device:
                    return ("updating", "Đang cập nhật", "pending", "Đang chờ đồng bộ", hint)
                return ("no_data", "Chưa có dữ liệu", "pending", "Đang chờ đồng bộ", hint)
            if sync_state == "error":
                if has_face_on_device:
                    return ("registered", "Đã có dữ liệu", "error", "Đồng bộ lỗi", "Ảnh khuôn mặt cũ vẫn đang hoạt động")
                return ("no_data", "Chưa có dữ liệu", "error", "Đồng bộ lỗi", "")
            # unregistered / unverified
            return ("no_data", "Chưa có dữ liệu", "no_data", "Chưa có dữ liệu", "")

        all_profiles = self.sudo().search([("company_id", "=", company.id)])
        desired_labels = dict(DESIRED_STATES)
        sync_labels = dict(SYNC_STATES)
        primary_source = sources[:1]

        # Build complete company roster: all existing profiles + active employees without any face profile yet
        emp_recs = self.env["hr.employee"].sudo().search([("company_id", "=", company.id), ("active", "=", True)])
        profiled_emp_ids = {p.employee_id.id for p in all_profiles if p.employee_id}
        unprofiled_active_emps = emp_recs.filtered(lambda e: e.id not in profiled_emp_ids)

        # Aggregate KPI counts over ALL tracked rows (profiles + active employees without face data)
        counts = {
            "total": len(all_profiles) + len(unprofiled_active_emps),
            "confirmed": 0,
            "pending": 0,
            "suspended": 0,
            "error": 0,
            "unverified": 0,
            "unregistered": len(unprofiled_active_emps),
            "deleted_confirmed": 0,
            "needs_attention": 0,
        }
        ui_counts = {
            "total": len(all_profiles) + len(unprofiled_active_emps),
            "synced": 0,
            "pending": 0,
            "updating": 0,
            "no_data": len(unprofiled_active_emps),
            "deleted": 0,
            "error": 0,
        }
        for p in all_profiles:
            st = p.sync_state
            if st == "confirmed":
                counts["confirmed"] += 1
            elif st in ("pending_send", "processing", "pending_suspend", "pending_delete"):
                counts["pending"] += 1
            elif st == "suspended":
                counts["suspended"] += 1
            elif st == "error":
                counts["error"] += 1
            elif st == "unverified":
                counts["unverified"] += 1
            elif st == "unregistered":
                counts["unregistered"] += 1
            elif st == "deleted_confirmed":
                counts["deleted_confirmed"] += 1
            if st in NEEDS_ATTENTION_SYNC_STATES:
                counts["needs_attention"] += 1

            p_task = p.active_task_id.sudo()
            _, _, u_sync, _, _ = _compute_ui_status(
                st,
                p_task.operation_type if p_task else "",
                bool(p.device_biodata_count and p.device_biodata_count > 0),
                device_online_map.get(p.source_id.id, False),
            )
            if u_sync in ui_counts:
                ui_counts[u_sync] += 1

        # Apply filters (TP_TABLE_FILTER_STANDARD compliant)
        search_q = fold(params.get("search") or "")
        dept_filter = int(params.get("department_id") or 0)
        source_filter = int(params.get("source_id") or 0)
        state_filter = str(params.get("sync_state") or "").strip()
        ui_state_filter = str(params.get("ui_sync_state") or "").strip()
        emp_scope = str(params.get("employee_scope") or "all").strip()
        only_attention = bool(params.get("needs_attention"))

        # Check rollback blobs in bulk
        rb_profile_ids = set(
            self.env["tp.hr.attendance.face.blob"].sudo().search([
                ("company_id", "=", company.id),
                ("slot", "=", "rollback"),
            ]).mapped("profile_id").ids,
        )

        def _initials(full_name):
            parts = [p for p in str(full_name or "").strip().split() if p]
            if not parts:
                return "?"
            if len(parts) == 1:
                return parts[0][:2].upper()
            return (parts[0][0] + parts[-1][0]).upper()

        has_dept_seq = "tp_sequence" in self.env["hr.department"]._fields
        has_dept_kind = "tp_department_kind" in self.env["hr.department"]._fields
        has_emp_seq = "sequence" in self.env["hr.employee"]._fields
        has_avatar_ver = "tp_avatar_version" in self.env["hr.employee"]._fields

        # Detect employees with an actual uploaded raster photo (ignoring Odoo's default SVG placeholder)
        all_emp_ids = list({
            *(p.employee_id.id for p in all_profiles if p.employee_id),
            *emp_recs.ids,
        })
        real_avatar_emp_ids = set(
            self.env["ir.attachment"].sudo().search([
                ("res_model", "=", "hr.employee"),
                ("res_field", "in", ("image_1920", "image_128")),
                ("res_id", "in", all_emp_ids),
                ("mimetype", "not in", ("image/svg+xml", False, "")),
                ("file_size", ">", 0),
            ]).mapped("res_id"),
        ) if all_emp_ids else set()

        # Batch-detect historical attendance-machine photos in tp.hr.attendance.enti.employee.image.
        # STRICT SEPARATION: Face Data UI ONLY shows biometric vault photos or original
        # attendance-machine photos — NEVER falls back to hr.employee.image_1920 profile avatars.
        enti_photo_ver_by_emp = {}
        if all_emp_ids:
            enti_recs = self.env["tp.hr.attendance.enti.employee.image"].sudo().search(
                [("employee_id", "in", all_emp_ids), ("company_id", "=", company.id)],
                order="id asc",
            )
            enti_emp_by_id = {rec.id: rec.employee_id.id for rec in enti_recs if rec.employee_id}
            if enti_emp_by_id:
                enti_atts = self.env["ir.attachment"].sudo().search(
                    [
                        ("res_model", "=", "tp.hr.attendance.enti.employee.image"),
                        ("res_field", "=", "enti_image_1920"),
                        ("res_id", "in", list(enti_emp_by_id.keys())),
                        ("mimetype", "not in", ("image/svg+xml", False, "")),
                        ("file_size", ">", 0),
                    ],
                    order="id asc",
                )
                for att in enti_atts:
                    eid = enti_emp_by_id.get(att.res_id)
                    if eid:
                        enti_photo_ver_by_emp[eid] = (att.checksum or str(att.id))[:12]

        def _face_photo_meta(prof_rec, emp_rec, deleted=False, can_view=True, force_active_slot=False):
            if not prof_rec or not can_view or prof_rec.sync_state in ("unregistered", "deleted_confirmed"):
                return "", False, ""
            has_rb_local = prof_rec.id in rb_profile_ids
            has_vault = bool(prof_rec.has_stored_photo)
            enti_ver = enti_photo_ver_by_emp.get(emp_rec.id, "") if (emp_rec and not deleted) else ""
            has_enti = bool(enti_ver)
            has_dev_face = bool((prof_rec.device_biodata_count or 0) > 0)
            use_active = bool(
                force_active_slot
                or ((has_rb_local or (has_enti and has_dev_face)) and prof_rec.sync_state != "confirmed")
            )
            slot = "active" if use_active else "current"
            if has_vault and not (use_active and not has_rb_local and has_enti and prof_rec.sync_state != "confirmed"):
                source = "vault"
                ver = str(prof_rec.data_version)
            elif has_enti:
                source = "device_history"
                ver = f"{prof_rec.data_version}-{enti_ver}"
            else:
                return "", False, ""
            return f"/tp/attendance/face/photo/{prof_rec.id}?v={ver}&slot={slot}", True, source

        def _emp_avatar(emp_rec, deleted=False):
            if not emp_rec or deleted or emp_rec.id not in real_avatar_emp_ids:
                return "", "", ""
            av = str(getattr(emp_rec, "tp_avatar_version", "") or "") if has_avatar_ver else ""
            if not av and emp_rec.write_date:
                av = str(int(emp_rec.write_date.timestamp()))
            qs = f"?unique={av}" if av else ""
            return (
                f"/web/image/hr.employee.public/{emp_rec.id}/avatar_128{qs}",
                f"/web/image/hr.employee.public/{emp_rec.id}/image_512{qs}",
                av,
            )

        raw_rows = []
        for prof in all_profiles:
            emp = prof.employee_id.sudo().with_context(active_test=False)
            emp_name = (emp.name if emp else "") or prof.employee_name_snap or ""
            emp_code = (emp.tp_employee_code if emp else "") or prof.employee_code_snap or ""
            dept_rec = (emp.department_id if emp and emp.department_id else prof.department_id)
            dept_id = dept_rec.id if dept_rec else 0
            dept_name = (dept_rec.name if dept_rec else "") or prof.department_name_snap or ""
            dept_seq = int(getattr(dept_rec, "tp_sequence", 10) or 0) if (dept_rec and has_dept_seq) else 999999
            dept_is_virtual = bool(dept_rec and has_dept_kind and getattr(dept_rec, "tp_department_kind", "") == "virtual")
            emp_seq = int(getattr(emp, "sequence", 10) or 0) if (emp and has_emp_seq) else 999999
            is_deleted = bool(prof.is_employee_deleted or not emp)
            is_archived = bool((emp and not emp.active) or prof.is_employee_archived)

            task = prof.active_task_id.sudo()
            dev_online = device_online_map.get(prof.source_id.id, False)
            has_face_dev = bool((prof.device_biodata_count or 0) > 0)
            ui_face_st, ui_face_lbl, ui_sync_st, ui_sync_lbl, ui_sync_hint = _compute_ui_status(
                prof.sync_state,
                task.operation_type if task else "",
                has_face_dev,
                dev_online,
            )

            if source_filter and prof.source_id.id != source_filter:
                continue
            if dept_filter and dept_id != dept_filter:
                continue
            if state_filter and prof.sync_state != state_filter:
                continue
            if ui_state_filter and ui_sync_st != ui_state_filter:
                continue
            if emp_scope == "active" and (is_archived or is_deleted):
                continue
            if emp_scope == "archived" and not (is_archived and not is_deleted):
                continue
            if emp_scope == "deleted" and not is_deleted:
                continue
            if only_attention and prof.sync_state not in NEEDS_ATTENTION_SYNC_STATES:
                continue
            if search_q:
                hay = fold(f"{emp_name} {emp_code} {prof.pin} {dept_name}")
                if search_q not in hay:
                    continue

            can_mutate = True if is_deleted else can_manage_face_target(self.env, emp, allow_self=True)
            avatar_url, avatar_large_url, avatar_ver = _emp_avatar(emp, deleted=is_deleted)
            face_photo_url, has_face_photo, face_photo_source = _face_photo_meta(
                prof, emp, deleted=is_deleted, can_view=can_mutate,
            )

            sort_key = (
                1 if is_deleted else 0,
                0 if dept_id else 1,
                dept_seq,
                dept_id or 999999,
                1 if is_archived else 0,
                emp_seq,
                fold(emp_name),
                emp.id if emp else 999999,
                prof.id,
            )
            raw_rows.append((sort_key, {
                "id": prof.id,
                "row_key": f"prof_{prof.id}",
                "employee_id": emp.id if emp else False,
                "employee_name": emp_name,
                "employee_initials": _initials(emp_name),
                "avatar_url": avatar_url,
                "avatar_large_url": avatar_large_url,
                "has_real_avatar": bool(avatar_url),
                "avatar_version": avatar_ver,
                "face_photo_url": face_photo_url,
                "has_face_photo": has_face_photo,
                "face_photo_source": face_photo_source,
                "current_photo_url": face_photo_url,
                "photo_is_face_vault": has_face_photo,
                "employee_code": emp_code,
                "department_id": dept_id or False,
                "department_name": dept_name,
                "department_sequence": dept_seq,
                "department_is_virtual": dept_is_virtual,
                "is_employee_archived": is_archived,
                "is_employee_deleted": is_deleted,
                "tombstone_reason": prof.tombstone_reason or "",
                "pin": prof.pin,
                "source_id": prof.source_id.id,
                "device_name": prof.source_id.name,
                "device_serial": prof.device_serial,
                "device_online": dev_online,
                "data_version": prof.data_version,
                "desired_state": prof.desired_state,
                "desired_state_label": desired_labels.get(prof.desired_state, prof.desired_state),
                "sync_state": prof.sync_state,
                "sync_state_label": sync_labels.get(prof.sync_state, prof.sync_state),
                "ui_face_state": ui_face_st,
                "ui_face_state_label": ui_face_lbl,
                "ui_sync_state": ui_sync_st,
                "ui_sync_state_label": ui_sync_lbl,
                "ui_sync_hint": ui_sync_hint,
                "ui_last_error": _friendly_error(prof.last_error),
                "has_active_face": bool(prof.sync_state == "confirmed" or (prof.sync_state == "error" and has_face_dev)),
                "device_user_exists": bool(prof.device_user_exists),
                "device_biodata_count": prof.device_biodata_count or 0,
                "device_biophoto_count": prof.device_biophoto_count or 0,
                "device_bio_version": prof.device_bio_version or "",
                "last_synced_at": _fmt(prof.last_synced_at),
                "last_verified_at": _fmt(prof.last_verified_at),
                "last_updated_at": _fmt(prof.last_synced_at or prof.write_date),
                "last_error": prof.last_error or "",
                "has_stored_photo": bool(prof.has_stored_photo),
                "has_rollback_photo": prof.id in rb_profile_ids,
                "permanently_deleted": bool(prof.permanently_deleted),
                "can_mutate": can_mutate,
                "protected_note": "" if can_mutate else "Tài khoản được bảo vệ theo phân quyền quản trị",
                "active_task_id": task.id if task else False,
                "active_task_state": task.state if task else "",
                "active_task_op": task.operation_type if task else "",
                "active_task_label": dict(TASK_STATES).get(task.state, "") if task else "",
                "needs_attention": prof.sync_state in NEEDS_ATTENTION_SYNC_STATES,
            }))

        # Add active employees without any face profile yet so they appear clearly as "Chưa có dữ liệu"
        if primary_source and emp_scope not in ("archived", "deleted"):
            prim_online = device_online_map.get(primary_source.id, False)
            for emp in unprofiled_active_emps:
                emp_name = emp.name or ""
                emp_code = emp.tp_employee_code or ""
                dept_rec = emp.department_id
                dept_id = dept_rec.id if dept_rec else 0
                dept_name = dept_rec.name if dept_rec else ""
                dept_seq = int(getattr(dept_rec, "tp_sequence", 10) or 0) if (dept_rec and has_dept_seq) else 999999
                dept_is_virtual = bool(dept_rec and has_dept_kind and getattr(dept_rec, "tp_department_kind", "") == "virtual")
                emp_seq = int(getattr(emp, "sequence", 10) or 0) if has_emp_seq else 999999

                if source_filter and primary_source.id != source_filter:
                    continue
                if dept_filter and dept_id != dept_filter:
                    continue
                if state_filter and state_filter != "unregistered":
                    continue
                if ui_state_filter and ui_state_filter != "no_data":
                    continue
                if only_attention:
                    continue
                if search_q:
                    hay = fold(f"{emp_name} {emp_code} {dept_name}")
                    if search_q not in hay:
                        continue

                can_mutate = can_manage_face_target(self.env, emp, allow_self=True)
                avatar_url, avatar_large_url, avatar_ver = _emp_avatar(emp, deleted=False)
                sort_key = (
                    0,
                    0 if dept_id else 1,
                    dept_seq,
                    dept_id or 999999,
                    0,
                    emp_seq,
                    fold(emp_name),
                    emp.id,
                    0,
                )
                raw_rows.append((sort_key, {
                    "id": False,
                    "row_key": f"emp_{emp.id}",
                    "employee_id": emp.id,
                    "employee_name": emp_name,
                    "employee_initials": _initials(emp_name),
                    "avatar_url": avatar_url,
                    "avatar_large_url": avatar_large_url,
                    "has_real_avatar": bool(avatar_url),
                    "avatar_version": avatar_ver,
                    "face_photo_url": "",
                    "has_face_photo": False,
                    "face_photo_source": "",
                    "current_photo_url": "",
                    "photo_is_face_vault": False,
                    "employee_code": emp_code,
                    "department_id": dept_id or False,
                    "department_name": dept_name,
                    "department_sequence": dept_seq,
                    "department_is_virtual": dept_is_virtual,
                    "is_employee_archived": False,
                    "is_employee_deleted": False,
                    "tombstone_reason": "",
                    "pin": "",
                    "source_id": primary_source.id,
                    "device_name": primary_source.name,
                    "device_serial": primary_source.device_serial or "",
                    "device_online": prim_online,
                    "data_version": 0,
                    "desired_state": "none",
                    "desired_state_label": desired_labels.get("none", "Chưa đăng ký"),
                    "sync_state": "unregistered",
                    "sync_state_label": sync_labels.get("unregistered", "Chưa đăng ký"),
                    "ui_face_state": "no_data",
                    "ui_face_state_label": "Chưa có dữ liệu",
                    "ui_sync_state": "no_data",
                    "ui_sync_state_label": "Chưa có dữ liệu",
                    "ui_sync_hint": "",
                    "ui_last_error": "",
                    "has_active_face": False,
                    "device_user_exists": False,
                    "device_biodata_count": 0,
                    "device_biophoto_count": 0,
                    "device_bio_version": "",
                    "last_synced_at": "",
                    "last_verified_at": "",
                    "last_updated_at": "",
                    "last_error": "",
                    "has_stored_photo": False,
                    "has_rollback_photo": False,
                    "permanently_deleted": False,
                    "can_mutate": can_mutate,
                    "protected_note": "" if can_mutate else "Tài khoản được bảo vệ theo phân quyền quản trị",
                    "active_task_id": False,
                    "active_task_state": "",
                    "active_task_op": "",
                    "active_task_label": "",
                    "needs_attention": False,
                }))

        raw_rows.sort(key=lambda pair: pair[0])
        rows = [item for _, item in raw_rows]

        # Pagination (default 100 so department groups stay intact like Danh sách nhân viên)
        page_size = int(params.get("page_size") or 100)
        if page_size not in (20, 50, 100, 200):
            page_size = 100
        total_filtered = len(rows)
        page_count = max(1, -(-total_filtered // page_size))
        page = min(max(1, int(params.get("page") or 1)), page_count)
        paged_rows = rows[(page - 1) * page_size : page * page_size]

        # Selectable employees for Add modal (active company employees in HR department/sequence order)
        pin_by_emp = {}
        if primary_source:
            for code in primary_source.sudo().code_ids:
                pin_by_emp[code.employee_id.id] = code.external_code
            for prof in all_profiles.filtered(lambda p: p.source_id == primary_source and p.employee_id):
                pin_by_emp.setdefault(prof.employee_id.id, prof.pin)

        emp_recs = emp_recs.sorted(
            key=lambda e: (
                0 if e.department_id else 1,
                int(getattr(e.department_id, "tp_sequence", 10) or 0) if (e.department_id and has_dept_seq) else 999999,
                e.department_id.id or 999999,
                int(getattr(e, "sequence", 10) or 0) if has_emp_seq else 999999,
                fold(e.name or ""),
                e.id,
            ),
        )
        selectable_employees = []
        for e in emp_recs:
            if not can_manage_face_target(self.env, e, allow_self=True):
                continue
            prof_match = all_profiles.filtered(lambda p: p.employee_id.id == e.id and (not primary_source or p.source_id == primary_source))[:1]
            av_url, av_large_url, av_ver = _emp_avatar(e, deleted=False)
            has_active = bool(prof_match and (prof_match.sync_state == "confirmed" or (prof_match.sync_state == "error" and (prof_match.device_biodata_count or 0) > 0)))
            face_url, has_face_pic, face_src = _face_photo_meta(
                prof_match, e, deleted=False, can_view=True, force_active_slot=True,
            )
            selectable_employees.append({
                "id": e.id,
                "name": e.name or "",
                "initials": _initials(e.name or ""),
                "avatar_url": av_url,
                "avatar_large_url": av_large_url,
                "has_real_avatar": bool(av_url),
                "avatar_version": av_ver,
                "face_photo_url": face_url,
                "has_face_photo": has_face_pic,
                "face_photo_source": face_src,
                "current_photo_url": face_url,
                "photo_is_face_vault": has_face_pic,
                "code": e.tp_employee_code or "",
                "department_id": e.department_id.id or False,
                "department_name": e.department_id.name or "",
                "pin": pin_by_emp.get(e.id, ""),
                "profile_id": prof_match.id if prof_match else False,
                "data_version": prof_match.data_version if prof_match else 0,
                "sync_state": prof_match.sync_state if prof_match else "unregistered",
                "has_active_face": has_active,
            })

        departments = self.env["tp.hr.attendance.day"]._tp_departments(company)
        return {
            "admin_tier": tier,
            "devices": devices,
            "departments": departments,
            "counts": counts,
            "ui_counts": ui_counts,
            "rows": paged_rows,
            "pagination": {
                "page": page,
                "page_count": page_count,
                "page_size": page_size,
                "total": total_filtered,
            },
            "employees": selectable_employees,
            "sync_state_options": [{"value": k, "label": v} for k, v in SYNC_STATES],
            "ui_sync_options": UI_SYNC_OPTIONS,
        }

    @api.model
    def tp_face_profile_detail(self, profile_id):
        """Return full detail, task history, and metadata audit trail for one face profile."""
        company = self.env.company
        require_face_admin(self.env, company)
        prof = self.sudo().browse(int(profile_id or 0)).exists()
        if not prof or prof.company_id != company:
            raise UserError(self.env._("Không tìm thấy hồ sơ dữ liệu khuôn mặt."))

        emp = prof.employee_id.sudo().with_context(active_test=False)
        can_mutate = True if (prof.is_employee_deleted or not emp) else can_manage_face_target(self.env, emp, allow_self=True)
        tz_ctx = self.with_context(tz=(prof.source_id.timezone or DEFAULT_TZ))

        def _fmt(dt):
            return fields.Datetime.context_timestamp(tz_ctx, dt).strftime("%d/%m/%Y %H:%M:%S") if dt else ""

        op_labels = dict(TASK_OPERATIONS)
        task_state_labels = dict(TASK_STATES)
        audit_labels = dict(AUDIT_ACTIONS)

        tasks = self.env["tp.hr.attendance.face.task"].sudo().search(
            [("profile_id", "=", prof.id)],
            order="created_at desc, id desc",
            limit=30,
        )
        audits = self.env["tp.hr.attendance.face.audit"].sudo().search(
            [("profile_id", "=", prof.id)],
            order="created_at desc, id desc",
            limit=40,
        )
        has_rollback = bool(
            self.env["tp.hr.attendance.face.blob"].sudo().search_count([("profile_id", "=", prof.id), ("slot", "=", "rollback")]),
        )
        return {
            "id": prof.id,
            "employee_id": emp.id if emp else False,
            "employee_name": (emp.name if emp else "") or prof.employee_name_snap,
            "employee_code": (emp.tp_employee_code if emp else "") or prof.employee_code_snap or "",
            "department_name": (emp.department_id.name if emp and emp.department_id else "") or prof.department_name_snap or "",
            "pin": prof.pin,
            "source_id": prof.source_id.id,
            "device_name": prof.source_id.name,
            "device_serial": prof.device_serial,
            "data_version": prof.data_version,
            "desired_state": prof.desired_state,
            "desired_state_label": dict(DESIRED_STATES).get(prof.desired_state, prof.desired_state),
            "sync_state": prof.sync_state,
            "sync_state_label": dict(SYNC_STATES).get(prof.sync_state, prof.sync_state),
            "device_user_exists": bool(prof.device_user_exists),
            "device_biodata_count": prof.device_biodata_count or 0,
            "device_biophoto_count": prof.device_biophoto_count or 0,
            "device_bio_version": prof.device_bio_version or "",
            "last_synced_at": _fmt(prof.last_synced_at),
            "last_verified_at": _fmt(prof.last_verified_at),
            "last_error": prof.last_error or "",
            "has_stored_photo": bool(prof.has_stored_photo),
            "has_rollback_photo": has_rollback,
            "photo_preview_url": f"/tp/attendance/face/photo/{prof.id}?v={prof.data_version}" if (prof.has_stored_photo and can_mutate) else "",
            "photo_meta": {
                "mime": prof.photo_mime or "",
                "width": prof.photo_width or 0,
                "height": prof.photo_height or 0,
                "size": prof.photo_size or 0,
                "sha256_short": (prof.photo_sha256 or "")[:12],
            },
            "permanently_deleted": bool(prof.permanently_deleted),
            "is_employee_archived": bool((emp and not emp.active) or prof.is_employee_archived),
            "is_employee_deleted": bool(prof.is_employee_deleted or not emp),
            "tombstone_reason": prof.tombstone_reason or "",
            "can_mutate": can_mutate,
            "tasks": [{
                "id": t.id,
                "task_uid": t.task_uid,
                "operation_type": t.operation_type,
                "operation_label": op_labels.get(t.operation_type, t.operation_type),
                "data_version": t.data_version,
                "state": t.state,
                "state_label": task_state_labels.get(t.state, t.state),
                "actor": t.actor_id.name or "",
                "attempts": t.attempts,
                "return_code": t.return_code,
                "created_at": _fmt(t.created_at),
                "sent_at": _fmt(t.sent_at),
                "acked_at": _fmt(t.acked_at),
                "verified_at": _fmt(t.verified_at),
                "error_message": t.error_message or "",
            } for t in tasks],
            "audits": [{
                "id": a.id,
                "at": _fmt(a.created_at),
                "actor": a.actor_id.name or "",
                "action": audit_labels.get(a.action, a.action),
                "version": a.data_version,
                "result": a.result,
                "summary": a.summary or "",
            } for a in audits],
        }

    @api.model
    def tp_face_validate_preview(self, photo_b64):
        """Server-side validation + normalized preview before admin confirms 'Đăng ký lên máy'."""
        require_face_admin(self.env, self.env.company)
        jpeg_bytes, meta = validate_and_normalize_face_photo(photo_b64)
        return {
            "ok": True,
            "preview_data_url": "data:image/jpeg;base64," + base64.b64encode(jpeg_bytes).decode("ascii"),
            "meta": meta,
        }

    @api.model
    def tp_face_register_photo(self, employee_id, photo_b64, source_id=False, pin_override=None, expected_version=None, mode=None):
        """Register or replace an employee's face photo on the device (strictly separated from profile avatar!)."""
        company = self.env.company
        require_face_admin(self.env, company)

        emp = self.env["hr.employee"].sudo().with_context(active_test=False).browse(int(employee_id or 0)).exists()
        if not emp or emp.company_id != company:
            raise ValidationError(self.env._("Không tìm thấy nhân viên hợp lệ trong công ty hiện tại."))
        if not emp.active:
            raise ValidationError(self.env._("Nhân viên đang ở trạng thái lưu trữ; hãy bỏ lưu trữ trước khi đăng ký khuôn mặt mới."))
        require_face_target_access(self.env, emp, allow_self=True)

        sources = self._tp_gateway_sources(company, source_id=source_id)
        if not sources:
            raise UserError(self.env._("Chưa cấu hình máy chấm công trực tiếp cho công ty này."))
        source = sources[0]

        jpeg_bytes, meta = validate_and_normalize_face_photo(photo_b64)
        prof = self._tp_get_or_create_profile(source, emp, pin_override=pin_override)

        if str(mode or "").strip().lower() == "add" and (
            prof.sync_state == "confirmed" or (prof.sync_state == "error" and (prof.device_biodata_count or 0) > 0)
        ):
            raise ValidationError(
                self.env._(
                    "Nhân viên %(emp)s đã có dữ liệu khuôn mặt trên máy chấm công. Vui lòng dùng nút Sửa để thay ảnh mới.",
                    emp=emp.name,
                ),
            )

        if expected_version is not None and int(expected_version) != int(prof.data_version):
            raise ValidationError(
                self.env._(
                    "Dữ liệu khuôn mặt của %(emp)s vừa được quản trị viên khác cập nhật. "
                    "Vui lòng làm mới danh sách trước khi gửi lại.",
                    emp=emp.name,
                ),
            )

        is_replace = bool(prof.has_stored_photo or prof.device_biodata_count > 0 or prof.sync_state == "confirmed")
        op_type = "replace_photo" if is_replace else "enroll_photo"
        prof._tp_save_vault_photo(jpeg_bytes, meta, keep_rollback=is_replace)

        internal(prof).write({
            "photo_sha256": meta["sha256"],
            "photo_mime": meta["mime"],
            "photo_width": meta["width"],
            "photo_height": meta["height"],
            "photo_size": meta["size"],
            "has_stored_photo": True,
            "permanently_deleted": False,
            "is_employee_archived": False,
            "is_employee_deleted": False,
        })
        task = prof._tp_enqueue_operation(
            op_type,
            desired_state="active",
            sync_state="pending_send",
            photo_size=meta["size"],
        )
        prof._tp_audit(
            op_type,
            "pending",
            f"Đã tạo yêu cầu {'thay ảnh' if is_replace else 'đăng ký'} khuôn mặt (PIN={prof.pin}, {meta['width']}x{meta['height']}px, {meta['size']}B) — chờ máy xác nhận.",
            task=task,
        )
        return {
            "ok": True,
            "profile_id": prof.id,
            "task_id": task.id,
            "task_uid": task.task_uid,
            "pin": prof.pin,
            "data_version": prof.data_version,
            "sync_state": prof.sync_state,
            "message": f"Đã gửi yêu cầu {'cập nhật' if is_replace else 'thêm'} khuôn mặt của {emp.name} tới {source.name}.",
        }

    @api.model
    def tp_face_rollback_photo(self, profile_id):
        """Restore previous working photo version when a replace_photo failed device template extraction."""
        company = self.env.company
        require_face_admin(self.env, company)
        prof = self.sudo().browse(int(profile_id or 0)).exists()
        if not prof or prof.company_id != company:
            raise UserError(self.env._("Không tìm thấy hồ sơ khuôn mặt."))
        if prof.employee_id:
            require_face_target_access(self.env, prof.employee_id, allow_self=True)
        prof._lock_profile()
        Blob = self.env["tp.hr.attendance.face.blob"].sudo()
        rb = Blob.search([("profile_id", "=", prof.id), ("slot", "=", "rollback")], limit=1)
        if not rb or not rb.image_b64:
            raise UserError(self.env._("Không còn phiên bản ảnh dự phòng trước đó để khôi phục."))
        cur = Blob.search([("profile_id", "=", prof.id), ("slot", "=", "current")], limit=1)
        if cur:
            internal(cur).unlink()
            Blob.flush_model()
        internal(rb).write({"slot": "current"})
        Blob.flush_model()
        internal(prof).write({
            "photo_sha256": rb.sha256,
            "photo_mime": rb.mime_type,
            "photo_width": rb.width,
            "photo_height": rb.height,
            "photo_size": rb.byte_size,
            "has_stored_photo": True,
        })
        task = prof._tp_enqueue_operation(
            "restore_unarchive",
            desired_state="active",
            sync_state="pending_send",
            photo_size=rb.byte_size,
        )
        prof._tp_audit("rollback_photo", "pending", f"Khôi phục ảnh phiên bản trước cho PIN={prof.pin}.", task=task)
        return {"ok": True, "profile_id": prof.id, "task_id": task.id, "message": "Đã gửi lệnh khôi phục ảnh khuôn mặt phiên bản trước."}

    @api.model
    def tp_face_delete(self, profile_id, expected_version=None):
        """Permanently delete face data ONLY on managed device (preserves attendance history, card & fingerprint)."""
        company = self.env.company
        require_face_admin(self.env, company)
        prof = self.sudo().browse(int(profile_id or 0)).exists()
        if not prof or prof.company_id != company:
            raise UserError(self.env._("Không tìm thấy hồ sơ dữ liệu khuôn mặt."))
        if prof.employee_id:
            require_face_target_access(self.env, prof.employee_id, allow_self=True)
        prof._lock_profile()
        if expected_version is not None and int(expected_version) != int(prof.data_version):
            raise ValidationError(self.env._("Dữ liệu đã thay đổi bởi phiên khác. Vui lòng làm mới danh sách."))

        # Wipe stored photos immediately so no active copy can ever be pushed back!
        prof._tp_wipe_vault_blobs(only_rollback=False)
        internal(prof).write({
            "has_stored_photo": False,
            "photo_sha256": False,
            "photo_size": 0,
            "permanently_deleted": True,
        })
        task = prof._tp_enqueue_operation(
            "delete_face",
            desired_state="deleted",
            sync_state="pending_delete",
        )
        prof._tp_audit(
            "delete_face",
            "pending",
            f"Đã yêu cầu xóa vĩnh viễn dữ liệu khuôn mặt trên máy (PIN={prof.pin}, giữ nguyên lịch sử chấm công & thẻ/vân tay).",
            task=task,
        )
        return {
            "ok": True,
            "profile_id": prof.id,
            "task_id": task.id,
            "data_version": prof.data_version,
            "sync_state": prof.sync_state,
            "message": f"Đã gửi yêu cầu xóa dữ liệu khuôn mặt của {prof.employee_name_snap} tới {prof.source_id.name}.",
        }

    @api.model
    def tp_face_suspend(self, profile_id, expected_version=None):
        """Temporarily remove face from device while keeping protected photo in vault for future restore."""
        company = self.env.company
        require_face_admin(self.env, company)
        prof = self.sudo().browse(int(profile_id or 0)).exists()
        if not prof or prof.company_id != company:
            raise UserError(self.env._("Không tìm thấy hồ sơ dữ liệu khuôn mặt."))
        if prof.employee_id:
            require_face_target_access(self.env, prof.employee_id, allow_self=True)
        prof._lock_profile()
        if expected_version is not None and int(expected_version) != int(prof.data_version):
            raise ValidationError(self.env._("Dữ liệu đã thay đổi bởi phiên khác. Vui lòng làm mới danh sách."))

        task = prof._tp_enqueue_operation(
            "suspend_archive",
            desired_state="archived_suspended",
            sync_state="pending_suspend",
        )
        prof._tp_audit(
            "suspend_archive",
            "pending",
            f"Đã yêu cầu gỡ tạm thời khuôn mặt trên máy (PIN={prof.pin}); giữ ảnh trong kho bảo vệ nếu có.",
            task=task,
        )
        return {
            "ok": True,
            "profile_id": prof.id,
            "task_id": task.id,
            "data_version": prof.data_version,
            "sync_state": prof.sync_state,
            "message": f"Đã tạo yêu cầu gỡ tạm thời khuôn mặt của {prof.employee_name_snap} (PIN {prof.pin}).",
        }

    @api.model
    def tp_face_restore(self, profile_id, expected_version=None):
        """Restore suspended face from protected vault (NEVER restores permanently deleted face!)."""
        company = self.env.company
        require_face_admin(self.env, company)
        prof = self.sudo().browse(int(profile_id or 0)).exists()
        if not prof or prof.company_id != company:
            raise UserError(self.env._("Không tìm thấy hồ sơ dữ liệu khuôn mặt."))
        emp = prof.employee_id.sudo().with_context(active_test=False)
        if not emp or prof.is_employee_deleted:
            raise UserError(self.env._("Hồ sơ nhân viên đã bị xóa; không thể khôi phục khuôn mặt."))
        if not emp.active:
            raise UserError(self.env._("Nhân viên đang bị lưu trữ; hãy bỏ lưu trữ hồ sơ trước khi khôi phục khuôn mặt."))
        require_face_target_access(self.env, emp, allow_self=True)
        prof._lock_profile()
        if expected_version is not None and int(expected_version) != int(prof.data_version):
            raise ValidationError(self.env._("Dữ liệu đã thay đổi bởi phiên khác. Vui lòng làm mới danh sách."))
        if prof.permanently_deleted:
            raise UserError(self.env._("Khuôn mặt đã bị xóa vĩnh viễn trước đó; không thể tự khôi phục. Vui lòng tải ảnh đăng ký mới."))
        blob = self.env["tp.hr.attendance.face.blob"].sudo().search([
            ("profile_id", "=", prof.id),
            ("slot", "=", "current"),
        ], limit=1)
        if not blob or not blob.image_b64:
            raise UserError(
                self.env._("TPD chưa lưu bản ảnh khuôn mặt trong kho bảo vệ cho nhân viên này. Vui lòng đăng ký lại bằng ảnh mới."),
            )
        task = prof._tp_enqueue_operation(
            "restore_unarchive",
            desired_state="active",
            sync_state="pending_send",
            photo_size=blob.byte_size,
        )
        prof._tp_audit(
            "restore_unarchive",
            "pending",
            f"Đã yêu cầu khôi phục khuôn mặt từ kho bảo vệ lên máy (PIN={prof.pin}).",
            task=task,
        )
        return {
            "ok": True,
            "profile_id": prof.id,
            "task_id": task.id,
            "data_version": prof.data_version,
            "sync_state": prof.sync_state,
            "message": f"Đã đưa yêu cầu khôi phục khuôn mặt của {prof.employee_name_snap} (PIN {prof.pin}) vào hàng đợi.",
        }

    @api.model
    def tp_face_retry(self, profile_ids=None):
        """Retry failed / timed-out / pending-dispatch tasks within caller's authorized scope."""
        company = self.env.company
        require_face_admin(self.env, company)
        domain = [("company_id", "=", company.id)]
        if profile_ids:
            ids = [int(x) for x in profile_ids if int(x)]
            domain.append(("id", "in", ids))
        else:
            domain.append(("sync_state", "in", ("error", "pending_send", "pending_suspend", "pending_delete")))

        profiles = self.sudo().search(domain)
        retried = 0
        skipped_protected = 0
        for prof in profiles:
            emp = prof.employee_id.sudo().with_context(active_test=False)
            if emp and not prof.is_employee_deleted and not can_manage_face_target(self.env, emp, allow_self=True):
                skipped_protected += 1
                continue
            prof._lock_profile()
            last_task = prof.active_task_id.sudo()
            if last_task and last_task.gateway_dispatch_pending and last_task.state in ACTIVE_TASK_STATES:
                last_task._tp_dispatch_current_step()
                retried += 1
                continue
            if last_task and last_task.state in ("failed", "timeout"):
                op = last_task.operation_type
                photo_sz = 0
                if op in ("enroll_photo", "replace_photo", "restore_unarchive"):
                    blob = self.env["tp.hr.attendance.face.blob"].sudo().search([
                        ("profile_id", "=", prof.id),
                        ("slot", "=", "current"),
                    ], limit=1)
                    if not blob:
                        continue
                    photo_sz = blob.byte_size
                next_sync = (
                    "pending_delete" if op in ("delete_face", "delete_account_cleanup")
                    else "pending_suspend" if op == "suspend_archive"
                    else "pending_send"
                )
                task = prof._tp_enqueue_operation(
                    op,
                    desired_state=prof.desired_state,
                    sync_state=next_sync,
                    photo_size=photo_sz,
                )
                prof._tp_audit("retry_task", "pending", f"Thử lại tác vụ {op} (PIN={prof.pin}).", task=task)
                retried += 1

        return {
            "ok": True,
            "retried": retried,
            "skipped_protected": skipped_protected,
            "message": (
                f"Đã gửi thử lại {retried} tác vụ lỗi/tồn đọng."
                if retried
                else "Không có tác vụ lỗi nào đủ điều kiện thử lại trong phạm vi quyền của bạn."
            ),
        }

    @api.model
    def tp_face_refresh_status(self, profile_ids=None, source_id=False):
        """Query live device capabilities (INFO) and read back per-PIN face status via DATA QUERY USERINFO."""
        company = self.env.company
        require_face_admin(self.env, company)
        sources = self._tp_gateway_sources(company, source_id=source_id)
        if not sources:
            raise UserError(self.env._("Chưa cấu hình máy chấm công trực tiếp (TP Device Gateway)."))
        self._tp_ensure_profiles_for_gateway_sources(company)

        # Pull cached capabilities/snapshots from gateway immediately first so UI gets instant update if already observed
        for src in sources:
            try:
                status_code, data = src._tp_call_gateway_admin("GET", "/internal/capabilities", timeout=6.0)
                if status_code == 200 and data.get("ok"):
                    for cap in data.get("capabilities") or []:
                        if cap.get("device_serial") == src.device_serial:
                            cvals = {}
                            if cap.get("firmware_version"):
                                cvals["device_firmware"] = str(cap["firmware_version"])[:128]
                            if cap.get("push_version"):
                                cvals["device_push_version"] = str(cap["push_version"])[:64]
                            if cap.get("user_count") is not None:
                                cvals["device_user_count"] = max(0, int(cap["user_count"]))
                            if cap.get("face_count") is not None:
                                cvals["device_face_count"] = max(0, int(cap["face_count"]))
                            if cvals:
                                internal(src).write(cvals)
                    # Enqueue INFO probe to refresh counts live
                    if src.device_serial:
                        src._tp_call_gateway_admin("POST", "/internal/commands", payload={
                            "command_uid": f"info-{src.id}-{uuid.uuid4().hex[:8]}",
                            "device_serial": src.device_serial,
                            "operation_type": "probe_info",
                            "command_text": "INFO",
                        }, timeout=6.0)
            except Exception as exc:  # noqa: BLE001
                _logger.warning("Gateway capability refresh warning for source %s: %s", src.id, exc)

        domain = [("company_id", "=", company.id), ("source_id", "in", sources.ids)]
        if profile_ids:
            domain.append(("id", "in", [int(x) for x in profile_ids if int(x)]))
        profiles = self.sudo().search(domain)
        queued = 0
        for prof in profiles:
            # Skip profiles already mid-mutation (don't clobber pending enroll/delete!)
            if prof.sync_state in ("pending_send", "processing", "pending_suspend", "pending_delete"):
                continue
            prof._tp_enqueue_operation(
                "verify_status",
                desired_state=prof.desired_state,
                sync_state=prof.sync_state,
                bump_version=False,
            )
            queued += 1

        return {
            "ok": True,
            "queued": queued,
            "message": f"Đã gửi yêu cầu đọc lại trạng thái thực tế trên máy chấm công cho {queued} hồ sơ.",
        }

    # ------------------------------------------------------------------ Internal Gateway Callbacks
    @api.private
    @api.model
    def tp_receive_gateway_command_results(self, payload):
        """Process signed command ACK callbacks from tp-device-gateway, advancing multi-step state machines."""
        commands = payload.get("commands") or []
        if not isinstance(commands, list):
            return {"ok": False, "error": "commands_must_be_list"}

        Task = self.env["tp.hr.attendance.face.task"].sudo()
        now = fields.Datetime.now()
        acked_uids = []
        updated_profiles = {}

        for item in commands:
            if not isinstance(item, dict):
                continue
            cmd_uid = str(item.get("command_uid") or "").strip()
            if not cmd_uid:
                continue
            acked_uids.append(cmd_uid)
            serial = str(item.get("device_serial") or "").strip()
            gw_status = str(item.get("status") or "").strip()
            ret_code = item.get("return_code")
            meta = item.get("response_meta") or {}
            last_err = sanitize_face_error(item.get("last_error") or "")

            task = Task.search([("current_command_uid", "=", cmd_uid)], limit=1)
            if not task:
                # Could be standalone INFO probe; update source counts if returned
                if str(item.get("operation_type") or "") == "probe_info" and gw_status == "succeeded" and meta:
                    src = self.env["tp.hr.attendance.source"].sudo()._tp_find_gateway_source(device_serial=serial)
                    if src:
                        uvals = {}
                        if str(meta.get("UserCount", "")).isdigit():
                            uvals["device_user_count"] = int(meta["UserCount"])
                        if str(meta.get("FaceCount", "")).isdigit():
                            uvals["device_face_count"] = int(meta["FaceCount"])
                        if meta.get("FWVersion"):
                            uvals["device_firmware"] = str(meta["FWVersion"])[:128]
                        if uvals:
                            internal(src).write(uvals)
                continue

            # Guard 1: wrong serial callback must be strictly ignored
            if serial and task.device_serial != serial:
                _logger.warning("Ignored face command callback with mismatched serial %s != %s", serial, task.device_serial)
                continue

            prof = task.profile_id.sudo()
            prof._lock_profile()

            # Guard 2: ignore stale/duplicate callbacks on already-terminal tasks or superseded versions
            if task.state in TERMINAL_TASK_STATES:
                continue
            if task.data_version < prof.data_version:
                internal(task).write({"state": "superseded"})
                continue

            if gw_status == "sent":
                internal(task).write({"state": "sent", "sent_at": now})
                if prof.sync_state == "pending_send":
                    internal(prof).write({"sync_state": "processing"})
                    updated_profiles.setdefault(prof.source_id.id, set()).add(prof.id)
                continue

            if gw_status in ("superseded", "cancelled"):
                internal(task).write({"state": gw_status, "error_message": last_err or task.error_message})
                continue

            if gw_status in ("failed", "timeout"):
                err_vi = (
                    "Thiết bị không phản hồi trong thời gian quy định."
                    if gw_status == "timeout"
                    else f"Thiết bị từ chối hoặc báo lỗi lệnh (mã trả về {ret_code})."
                )
                internal(task).write({
                    "state": gw_status,
                    "return_code": int(ret_code) if ret_code is not None else False,
                    "acked_at": now,
                    "error_message": err_vi,
                })
                internal(prof).write({"sync_state": "error", "last_error": err_vi})
                prof._tp_audit("device_failed", "error", f"{err_vi} ({task.operation_type})", task=task, actor=task.actor_id)
                updated_profiles.setdefault(prof.source_id.id, set()).add(prof.id)
                continue

            if gw_status == "succeeded":
                steps = task._tp_steps()
                idx = int(task.current_step_index or 0)
                internal(task).write({
                    "return_code": int(ret_code) if ret_code is not None else 0,
                    "acked_at": now,
                })
                if idx + 1 < len(steps):
                    # Advance to next step (e.g. USERINFO -> BIOPHOTO -> verify_biodata)
                    next_idx = idx + 1
                    next_op = steps[next_idx].get("op") or ""
                    internal(task).write({
                        "current_step_index": next_idx,
                        "state": "verifying" if next_op in ("verify_biodata", "verify_userinfo") else "device_acked",
                    })
                    if prof.sync_state == "pending_send":
                        internal(prof).write({"sync_state": "processing"})
                    task._tp_dispatch_current_step()
                    updated_profiles.setdefault(prof.source_id.id, set()).add(prof.id)
                    continue

                # FINAL verification step completed! Apply strict read-back proof rules.
                snap = meta.get("pin_snapshot") if isinstance(meta, dict) else None
                self._tp_finalize_verified_task(prof, task, snap, now)
                updated_profiles.setdefault(prof.source_id.id, set()).add(prof.id)

        Source = self.env["tp.hr.attendance.source"].sudo()
        for src_id, prof_ids in updated_profiles.items():
            Source.browse(src_id)._tp_notify_face_updated(profile_ids=sorted(prof_ids), event="command_result")

        return {"ok": True, "acked_uids": acked_uids}

    def _tp_finalize_verified_task(self, prof, task, snap, now):
        """Evaluate read-back evidence from device before setting any terminal confirmed state."""
        if isinstance(snap, dict):
            user_exists = bool(snap.get("user_exists"))
            biodata_cnt = max(0, int(snap.get("biodata_face_count") or 0))
            biophoto_cnt = max(0, int(snap.get("biophoto_count") or 0))
            maj = str(snap.get("bio_major_ver") or "").strip()
            minv = str(snap.get("bio_minor_ver") or "").strip()
            bio_ver = f"{maj}.{minv}" if maj and minv else (maj or "")
        else:
            user_exists = bool(prof.device_user_exists)
            biodata_cnt = int(prof.device_biodata_count or 0)
            biophoto_cnt = int(prof.device_biophoto_count or 0)
            bio_ver = prof.device_bio_version or ""

        op = task.operation_type
        snap_vals = {
            "device_biodata_count": biodata_cnt,
            "device_biophoto_count": biophoto_cnt,
            "device_bio_version": bio_ver,
            "last_verified_at": now,
        }
        if isinstance(snap, dict) and "user_exists" in snap:
            snap_vals["device_user_exists"] = user_exists

        if op in ("enroll_photo", "replace_photo", "restore_unarchive"):
            if biodata_cnt >= 1:
                snap_vals.update({
                    "device_user_exists": True,
                    "sync_state": "confirmed",
                    "last_synced_at": now,
                    "last_error": False,
                })
                internal(prof).write(snap_vals)
                internal(task).write({
                    "state": "verified",
                    "confirmed_state": "confirmed",
                    "verified_at": now,
                    "error_message": False,
                })
                prof._tp_wipe_vault_blobs(only_rollback=True)
                prof._tp_audit(
                    "device_confirmed",
                    "ok",
                    f"Đã đọc lại và xác nhận khuôn mặt trên máy (BIODATA={biodata_cnt}, ver={bio_ver or 'OK'}, PIN={prof.pin}).",
                    task=task,
                    actor=task.actor_id,
                )
            else:
                has_rb = bool(
                    self.env["tp.hr.attendance.face.blob"].sudo().search_count([("profile_id", "=", prof.id), ("slot", "=", "rollback")]),
                )
                err = (
                    "Máy chấm công đã nhận ảnh nhưng không trích xuất được mẫu khuôn mặt (BIODATA = 0). "
                    "Vui lòng tải ảnh chân dung chính diện rõ nét, ánh sáng đều."
                )
                if has_rb:
                    err += " Bạn có thể bấm 'Khôi phục phiên bản trước' để quay lại ảnh hoạt động cũ."
                snap_vals.update({"sync_state": "error", "last_error": err})
                internal(prof).write(snap_vals)
                internal(task).write({
                    "state": "failed",
                    "confirmed_state": "unregistered",
                    "verified_at": now,
                    "error_message": err,
                })
                prof._tp_audit("device_failed", "error", err, task=task, actor=task.actor_id)
            return

        if op == "delete_face":
            if biodata_cnt == 0:
                prof._tp_wipe_vault_blobs(only_rollback=False)
                snap_vals.update({
                    "sync_state": "deleted_confirmed",
                    "has_stored_photo": False,
                    "photo_sha256": False,
                    "photo_size": 0,
                    "permanently_deleted": True,
                    "last_synced_at": now,
                    "last_error": False,
                })
                internal(prof).write(snap_vals)
                internal(task).write({
                    "state": "verified",
                    "confirmed_state": "deleted_confirmed",
                    "verified_at": now,
                    "error_message": False,
                })
                prof._tp_audit(
                    "device_confirmed",
                    "ok",
                    f"Đã đọc lại và xác nhận xóa sạch mẫu khuôn mặt trên máy (BIODATA=0, PIN={prof.pin}).",
                    task=task,
                    actor=task.actor_id,
                )
            else:
                err = f"Máy chấm công vẫn báo còn {biodata_cnt} mẫu khuôn mặt sau lệnh xóa; vui lòng thử lại."
                snap_vals.update({"sync_state": "error", "last_error": err})
                internal(prof).write(snap_vals)
                internal(task).write({"state": "failed", "verified_at": now, "error_message": err})
                prof._tp_audit("device_failed", "error", err, task=task, actor=task.actor_id)
            return

        if op == "suspend_archive":
            if biodata_cnt == 0:
                snap_vals.update({
                    "sync_state": "suspended",
                    "last_synced_at": now,
                    "last_error": False,
                })
                internal(prof).write(snap_vals)
                internal(task).write({
                    "state": "verified",
                    "confirmed_state": "suspended",
                    "verified_at": now,
                    "error_message": False,
                })
                prof._tp_audit(
                    "device_confirmed",
                    "ok",
                    f"Đã xác nhận gỡ tạm thời khuôn mặt trên máy (BIODATA=0, PIN={prof.pin}); giữ dữ liệu khôi phục trong kho bảo vệ.",
                    task=task,
                    actor=task.actor_id,
                )
            else:
                err = f"Máy vẫn báo còn {biodata_cnt} mẫu khuôn mặt sau yêu cầu gỡ tạm thời; vui lòng thử lại."
                snap_vals.update({"sync_state": "error", "last_error": err})
                internal(prof).write(snap_vals)
                internal(task).write({"state": "failed", "verified_at": now, "error_message": err})
                prof._tp_audit("device_failed", "error", err, task=task, actor=task.actor_id)
            return

        if op == "delete_account_cleanup":
            if not user_exists and biodata_cnt == 0:
                prof._tp_wipe_vault_blobs(only_rollback=False)
                snap_vals.update({
                    "device_user_exists": False,
                    "sync_state": "deleted_confirmed",
                    "has_stored_photo": False,
                    "permanently_deleted": True,
                    "last_synced_at": now,
                    "last_error": False,
                })
                internal(prof).write(snap_vals)
                internal(task).write({
                    "state": "verified",
                    "confirmed_state": "deleted_confirmed",
                    "verified_at": now,
                    "error_message": False,
                })
                prof._tp_audit(
                    "device_confirmed",
                    "ok",
                    f"Đã xác nhận gỡ hoàn toàn tài khoản & khuôn mặt trên máy cho hồ sơ đã xóa (PIN={prof.pin}).",
                    task=task,
                    actor=task.actor_id,
                )
            else:
                err = "Thiết bị chưa xác nhận xóa sạch tài khoản/khuôn mặt; vui lòng thử lại."
                snap_vals.update({"sync_state": "error", "last_error": err})
                internal(prof).write(snap_vals)
                internal(task).write({"state": "failed", "verified_at": now, "error_message": err})
                prof._tp_audit("device_failed", "error", err, task=task, actor=task.actor_id)
            return

        if op == "verify_status":
            if biodata_cnt >= 1:
                if prof.desired_state == "archived_suspended":
                    snap_vals.update({
                        "sync_state": "error",
                        "last_error": "Thiết bị vẫn còn khuôn mặt dù nhân viên đang ở trạng thái lưu trữ — cần gỡ tạm thời lại.",
                    })
                elif prof.desired_state == "deleted":
                    snap_vals.update({
                        "sync_state": "error",
                        "last_error": "Thiết bị vẫn còn khuôn mặt dù đã yêu cầu xóa — cần thử xóa lại.",
                    })
                else:
                    snap_vals.update({
                        "desired_state": "active",
                        "sync_state": "confirmed",
                        "last_synced_at": now,
                        "last_error": False,
                    })
            else:
                if prof.desired_state == "archived_suspended":
                    snap_vals.update({"sync_state": "suspended", "last_error": False})
                elif prof.desired_state == "deleted":
                    snap_vals.update({"sync_state": "deleted_confirmed", "last_error": False})
                elif prof.desired_state == "active" and prof.has_stored_photo:
                    snap_vals.update({
                        "sync_state": "error",
                        "last_error": "Máy chấm công không có mẫu khuôn mặt dù TPD kỳ vọng đang hoạt động — vui lòng gửi lại.",
                    })
                else:
                    snap_vals.update({"desired_state": "unregistered", "sync_state": "unregistered", "last_error": False})
            internal(prof).write(snap_vals)
            internal(task).write({
                "state": "verified",
                "confirmed_state": prof.sync_state,
                "verified_at": now,
                "error_message": False,
            })

    @api.private
    @api.model
    def tp_receive_gateway_device_data(self, payload):
        """Update per-PIN observed device telemetry from OPERLOG/BIODATA/querydata batches."""
        batches = payload.get("batches") or []
        if not isinstance(batches, list):
            return {"ok": False, "error": "batches_must_be_list"}

        now = fields.Datetime.now()
        Source = self.env["tp.hr.attendance.source"].sudo()
        updated_by_source = {}
        for batch in batches:
            if not isinstance(batch, dict):
                continue
            serial = str(batch.get("device_serial") or "").strip()
            src = Source._tp_find_gateway_source(device_serial=serial)
            if not src:
                continue
            for item in batch.get("pins") or []:
                pin = str(item.get("pin") or "").strip()
                if not pin:
                    continue
                prof = self.sudo().search([("source_id", "=", src.id), ("pin", "=", pin)], limit=1)
                if not prof:
                    continue
                prof._lock_profile()
                vals = {"last_verified_at": now}
                if item.get("user_seen"):
                    vals["device_user_exists"] = True
                if int(item.get("biodata_face_count") or 0) > 0:
                    vals["device_biodata_count"] = int(item["biodata_face_count"])
                if int(item.get("biophoto_count") or 0) > 0:
                    vals["device_biophoto_count"] = int(item["biophoto_count"])
                maj = str(item.get("bio_major_ver") or "").strip()
                minv = str(item.get("bio_minor_ver") or "").strip()
                if maj:
                    vals["device_bio_version"] = f"{maj}.{minv}" if minv else maj
                internal(prof).write(vals)
                updated_by_source.setdefault(src.id, set()).add(prof.id)

        for src_id, pids in updated_by_source.items():
            Source.browse(src_id)._tp_notify_face_updated(profile_ids=sorted(pids), event="device_data")
        return {"ok": True}

    # ------------------------------------------------------------------ Lifecycle Sync Triggers
    @api.model
    def _tp_handle_employee_archive(self, employees):
        """Archive hook: temporarily remove face on all managed gateway devices while keeping protected vault copy."""
        for emp in employees.sudo().with_context(active_test=False):
            profiles = self.sudo().search([("employee_id", "=", emp.id)])
            if not profiles:
                # Check if employee has mapped PINs on any device_gateway source even without a profile yet
                codes = self.env["tp.hr.attendance.source.code"].sudo().search([
                    ("employee_id", "=", emp.id),
                    ("source_id.kind", "=", "device_gateway"),
                ])
                for code in codes:
                    if not code.source_id.device_serial:
                        continue
                    profiles |= self._tp_get_or_create_profile(code.source_id, emp, pin_override=code.external_code)
            for prof in profiles:
                prof._lock_profile()
                internal(prof).write({"is_employee_archived": True})
                if prof.permanently_deleted or prof.desired_state == "deleted":
                    continue
                if prof.desired_state == "archived_suspended" and prof.sync_state in ("pending_suspend", "suspended"):
                    continue
                task = prof._tp_enqueue_operation(
                    "suspend_archive",
                    desired_state="archived_suspended",
                    sync_state="pending_suspend",
                )
                prof._tp_audit(
                    "suspend_archive",
                    "pending",
                    f"Tự động tạo yêu cầu gỡ tạm khuôn mặt do lưu trữ tài khoản/nhân viên (PIN={prof.pin}).",
                    task=task,
                )

    @api.model
    def _tp_handle_employee_unarchive(self, employees):
        """Unarchive hook: automatically restore valid vault face; NEVER restore permanently deleted face!"""
        Blob = self.env["tp.hr.attendance.face.blob"].sudo()
        for emp in employees.sudo().with_context(active_test=False):
            profiles = self.sudo().search([("employee_id", "=", emp.id)])
            for prof in profiles:
                prof._lock_profile()
                internal(prof).write({"is_employee_archived": False})
                if prof.permanently_deleted or prof.desired_state == "deleted":
                    prof._tp_audit(
                        "restore_unarchive",
                        "ok",
                        f"Bỏ lưu trữ nhân viên (PIN={prof.pin}): không tự khôi phục vì khuôn mặt đã bị xóa vĩnh viễn trước đó.",
                    )
                    continue
                if prof.desired_state != "archived_suspended":
                    continue
                blob = Blob.search([("profile_id", "=", prof.id), ("slot", "=", "current")], limit=1)
                if blob and blob.image_b64:
                    task = prof._tp_enqueue_operation(
                        "restore_unarchive",
                        desired_state="active",
                        sync_state="pending_send",
                        photo_size=blob.byte_size,
                    )
                    prof._tp_audit(
                        "restore_unarchive",
                        "pending",
                        f"Tự động khôi phục khuôn mặt từ kho bảo vệ do bỏ lưu trữ (PIN={prof.pin}).",
                        task=task,
                    )
                else:
                    msg = "Nhân viên đã bỏ lưu trữ nhưng TPD không có ảnh khuôn mặt lưu trữ để khôi phục tự động — vui lòng đăng ký lại khuôn mặt."
                    internal(prof).write({
                        "desired_state": "unregistered",
                        "sync_state": "unregistered",
                        "last_error": msg,
                    })
                    prof._tp_audit("restore_unarchive", "ok", msg)
                    prof.source_id.sudo()._tp_notify_face_updated(profile_ids=[prof.id], event="unarchive_needs_enroll")

    @api.model
    def _tp_handle_employee_delete_tombstone(self, employees, reason="Xóa tài khoản / hồ sơ nhân viên"):
        """Account/Employee delete hook: capture PIN/snapshot BEFORE unlink and enqueue offline-safe device removal."""
        Code = self.env["tp.hr.attendance.source.code"].sudo()
        for emp in employees.sudo().with_context(active_test=False):
            # Capture every device_gateway mapping BEFORE employee/source_code rows disappear
            codes = Code.search([
                ("employee_id", "=", emp.id),
                ("source_id.kind", "=", "device_gateway"),
            ])
            profiles = self.sudo().search([("employee_id", "=", emp.id)])
            for code in codes:
                if code.source_id.device_serial and not profiles.filtered(lambda p: p.source_id == code.source_id):
                    profiles |= self._tp_get_or_create_profile(code.source_id, emp, pin_override=code.external_code)

            for prof in profiles:
                prof._lock_profile()
                if prof.is_employee_deleted and prof.desired_state == "deleted" and prof.sync_state in ("pending_delete", "deleted_confirmed"):
                    continue
                prof._tp_wipe_vault_blobs(only_rollback=False)
                internal(prof).write({
                    "employee_name_snap": emp.name or prof.employee_name_snap,
                    "employee_code_snap": emp.tp_employee_code or prof.employee_code_snap or "",
                    "department_name_snap": (emp.department_id.name if emp.department_id else "") or prof.department_name_snap or "",
                    "user_id_snap": emp.user_id.id or prof.user_id_snap or 0,
                    "has_stored_photo": False,
                    "photo_sha256": False,
                    "photo_size": 0,
                    "permanently_deleted": True,
                    "is_employee_deleted": True,
                    "tombstone_reason": str(reason or "Xóa tài khoản / hồ sơ nhân viên")[:200],
                })
                task = prof._tp_enqueue_operation(
                    "delete_account_cleanup",
                    desired_state="deleted",
                    sync_state="pending_delete",
                )
                prof._tp_audit(
                    "delete_account_cleanup",
                    "pending",
                    f"Tạo bản ghi chờ gỡ (tombstone) do xóa hồ sơ nhân viên '{emp.name}' (PIN={prof.pin}).",
                    task=task,
                )
            # Release source.code links AFTER tombstone captured PINs (PIN reuse guard still blocks reuse until verified!)
            if codes:
                internal(codes).unlink()


# ---------------------------------------------------------------------- PIN Reuse Guard on source.code
class AttendanceSourceCodeFaceGuard(models.Model):
    _inherit = "tp.hr.attendance.source.code"

    @api.model_create_multi
    def create(self, vals_list):
        FaceProfile = self.env["tp.hr.attendance.face.profile"].sudo()
        Source = self.env["tp.hr.attendance.source"].sudo()
        for vals in vals_list:
            src_id = vals.get("source_id")
            pin = vals.get("external_code")
            if src_id and pin:
                src = Source.browse(src_id)
                if src.kind == "device_gateway":
                    FaceProfile._tp_check_pin_reuse_safe(src, pin, target_employee_id=vals.get("employee_id"))
        return super().create(vals_list)

    def write(self, vals):
        if "external_code" in vals or "employee_id" in vals or "source_id" in vals:
            FaceProfile = self.env["tp.hr.attendance.face.profile"].sudo()
            Source = self.env["tp.hr.attendance.source"].sudo()
            for rec in self:
                src = Source.browse(vals["source_id"]) if vals.get("source_id") else rec.source_id.sudo()
                pin = vals.get("external_code", rec.external_code)
                emp_id = vals.get("employee_id", rec.employee_id.id)
                if src.kind == "device_gateway":
                    FaceProfile._tp_check_pin_reuse_safe(src, pin, target_employee_id=emp_id)
        return super().write(vals)


# ---------------------------------------------------------------------- Employee & Account Lifecycle Hooks
class HrEmployeeFaceLifecycle(models.Model):
    """Integrate employee archive, unarchive, and permanent deletion cleanly with Face Data tombstones."""

    _inherit = "hr.employee"

    def write(self, vals):
        archiving = self.env["hr.employee"]
        unarchiving = self.env["hr.employee"]
        if "active" in vals:
            target_active = bool(vals["active"])
            before = self.sudo().with_context(active_test=False)
            if not target_active:
                archiving = before.filtered("active")
            else:
                unarchiving = before.filtered(lambda e: not e.active)
        res = super().write(vals)
        if archiving:
            self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_archive(archiving)
        if unarchiving:
            # Only restore if linked user account is not locked/disabled
            eligible = unarchiving.filtered(lambda e: not e.user_id or (e.user_id.active and not getattr(e.user_id, "tp_hr_locked", False)))
            if eligible:
                self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_unarchive(eligible)
        return res

    def _tp_delete_plan(self):
        """Allow permanent deletion of employees with face profiles/PINs by converting them into tombstones."""
        plan = super()._tp_delete_plan()
        face_models = {
            "tp.hr.attendance.face.profile",
            "tp.hr.attendance.face.task",
            "tp.hr.attendance.face.audit",
            "tp.hr.attendance.source.code",
        }
        face_labels = {self._tp_label(m, "employee_id") for m in face_models if m in self.env}
        for _emp_id, entry in (plan.get("employees") or {}).items():
            remaining_blocks = []
            had_face_refs = False
            for item in entry.get("block") or []:
                label = item[0] if item else ""
                if label in face_labels:
                    had_face_refs = True
                else:
                    remaining_blocks.append(item)
            entry["block"] = remaining_blocks
            if had_face_refs:
                entry.setdefault("keep", []).append([
                    "Dữ liệu khuôn mặt máy chấm công: tạo bản ghi chờ gỡ (tombstone) để gỡ nhận diện trên thiết bị kể cả khi máy đang ngoại tuyến",
                    1,
                ])
                entry["keep"].sort(key=lambda item: [str(part) for part in item])
        return plan

    def _tp_permanent_unlink(self, plan, audit_vals_list):
        reason = (audit_vals_list[0].get("reason") if audit_vals_list else "") or "Xóa vĩnh viễn hồ sơ nhân viên"
        self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_delete_tombstone(self, reason=reason)
        return super(HrEmployeeFaceLifecycle, self.with_context(_tp_face_tombstone_done=_FACE_TOMBSTONE_DONE))._tp_permanent_unlink(plan, audit_vals_list)

    def unlink(self):
        if self.env.context.get("_tp_face_tombstone_done") is not _FACE_TOMBSTONE_DONE:
            self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_delete_tombstone(self, reason="Xóa hồ sơ nhân viên")
        return super().unlink()


_FACE_TOMBSTONE_DONE = object()


class ResUsersFaceLifecycle(models.Model):
    """Sync direct user account archive/lock/unlock/unlink with face suspension & restoration."""

    _inherit = "res.users"

    def write(self, vals):
        disabling = self.env["res.users"]
        enabling = self.env["res.users"]
        if "active" in vals or "tp_hr_locked" in vals:
            before = self.sudo().with_context(active_test=False)
            was_enabled = {u.id: (bool(u.active) and not bool(getattr(u, "tp_hr_locked", False))) for u in before}
            res = super().write(vals)
            after = self.sudo().with_context(active_test=False)
            for u in after:
                now_enabled = bool(u.active) and not bool(getattr(u, "tp_hr_locked", False))
                if was_enabled.get(u.id) and not now_enabled:
                    disabling |= u
                elif not was_enabled.get(u.id) and now_enabled:
                    enabling |= u
        else:
            res = super().write(vals)

        if disabling:
            emps = self.env["hr.employee"].sudo().with_context(active_test=False).search([("user_id", "in", disabling.ids)])
            if emps:
                self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_archive(emps)
        if enabling:
            emps = self.env["hr.employee"].sudo().with_context(active_test=False).search([
                ("user_id", "in", enabling.ids),
                ("active", "=", True),
            ])
            if emps:
                self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_unarchive(emps)
        return res

    def unlink(self):
        emps = self.env["hr.employee"].sudo().with_context(active_test=False).search([("user_id", "in", self.ids)])
        if emps:
            self.env["tp.hr.attendance.face.profile"].sudo()._tp_handle_employee_delete_tombstone(emps, reason="Xóa tài khoản đăng nhập")
        return super().unlink()
