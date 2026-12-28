# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""UI-TABLES-AUTO-FIT-AND-MEETING-DOCS-001 — Two-stage meeting attachments on `calendar.event`.

Every attachment is stored on native `ir.attachment` with `public=False`, `access_token=False`,
`res_model='calendar.event'`, and `tp_meeting_doc_stage` distinguishing:
- ``pre_meeting``: preparation documents uploaded at creation/editing time;
- ``post_meeting``: post-meeting minutes, conclusions, reports and acceptance photos.

Dangerous executable/script extensions are rejected server-side, privacy masks strip attachments
completely for hidden private events (backed by `IrAttachmentCalendarPrivacy` and
`IrBinaryCalendarPrivacy`), and post-meeting uploads notify participants via internal inbox + bus
with zero outgoing email.
"""

import base64
import mimetypes
import os
import re
from pathlib import Path

from markupsafe import Markup

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, MissingError, ValidationError

from .personal_calendar import MAX_EVENT_ATTACHMENT_BYTES, _fmt_slot, _user_tz
from .schedule import NOTICE_PREFIX, SCHEDULE_URL, _to_local

STAGE_PRE = "pre_meeting"
STAGE_POST = "post_meeting"
STAGE_SELECTION = [
    (STAGE_PRE, "Tài liệu cuộc họp (Chuẩn bị)"),
    (STAGE_POST, "Tài liệu sau cuộc họp (Biên bản / Kết luận)"),
]
VALID_STAGES = frozenset({STAGE_PRE, STAGE_POST})
MAX_BATCH_FILES = 20
MAX_FILENAME_LEN = 220

BLOCKED_ATTACHMENT_EXTENSIONS = frozenset(
    {
        ".exe",
        ".dll",
        ".bat",
        ".cmd",
        ".ps1",
        ".vbs",
        ".vbe",
        ".js",
        ".jse",
        ".mjs",
        ".cjs",
        ".msi",
        ".msp",
        ".scr",
        ".hta",
        ".com",
        ".pif",
        ".jar",
        ".sh",
        ".bash",
        ".svg",
        ".svgz",
        ".html",
        ".htm",
        ".xhtml",
    }
)
BLOCKED_ATTACHMENT_MIMETYPES = frozenset(
    {
        "application/x-msdownload",
        "application/x-msdos-program",
        "application/x-dosexec",
        "application/javascript",
        "text/javascript",
        "application/x-javascript",
        "application/x-sh",
        "application/x-bat",
        "image/svg+xml",
        "text/html",
        "application/xhtml+xml",
    }
)
PREVIEW_EXTENSIONS = frozenset({".pdf", ".png", ".jpg", ".jpeg", ".webp", ".gif"})
PREVIEW_MIMETYPES = frozenset({"application/pdf", "image/png", "image/jpeg", "image/webp", "image/gif"})

_CTRL_CHARS_RE = re.compile(r"[\x00-\x1f\x7f]+")


def _clean_filename(raw_name):
    text = str(raw_name or "").replace("\\", "/")
    base = os.path.basename(text).strip()
    base = _CTRL_CHARS_RE.sub("", base).strip()
    if not base or base in (".", ".."):
        base = "tai-lieu-hop"
    if len(base) > MAX_FILENAME_LEN:
        stem = Path(base).stem[: MAX_FILENAME_LEN - 20]
        ext = Path(base).suffix[:18]
        base = f"{stem}{ext}"
    return base


def _classify_file(filename, mimetype):
    ext = Path(filename or "").suffix.lower()
    mime = (mimetype or "").lower().split(";")[0].strip()
    if ext == ".pdf" or mime == "application/pdf":
        return "pdf", "PDF"
    if ext in (".doc", ".docx", ".odt", ".rtf") or "wordprocessingml" in mime or mime == "application/msword":
        return "doc", ext.lstrip(".").upper() or "DOC"
    if ext in (".xls", ".xlsx", ".ods", ".csv") or "spreadsheetml" in mime or mime == "application/vnd.ms-excel":
        return "xls", ext.lstrip(".").upper() or "XLS"
    if ext in (".ppt", ".pptx", ".odp") or "presentationml" in mime or mime == "application/vnd.ms-powerpoint":
        return "ppt", ext.lstrip(".").upper() or "PPT"
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".heic") or mime.startswith("image/"):
        return "img", "IMG"
    if ext in (".zip", ".rar", ".7z", ".tar", ".gz"):
        return "zip", ext.lstrip(".").upper() or "ZIP"
    if ext in (".dwg", ".dxf", ".rvt", ".ifc"):
        return "cad", ext.lstrip(".").upper() or "CAD"
    label = ext.lstrip(".").upper()[:5] if ext else "FILE"
    return "file", label or "FILE"


def _can_preview_file(filename, mimetype):
    ext = Path(filename or "").suffix.lower()
    mime = (mimetype or "").lower().split(";")[0].strip()
    return ext in PREVIEW_EXTENSIONS and (not mime or mime in PREVIEW_MIMETYPES or mime == "application/octet-stream")


def _validate_meeting_file(env, filename, base64_data, mimetype=""):
    """Validate one uploaded file (name, extension, mimetype, base64 payload, 25 MB limit)."""
    clean_name = _clean_filename(filename)
    ext = Path(clean_name).suffix.lower()
    if ext in BLOCKED_ATTACHMENT_EXTENSIONS:
        raise ValidationError(
            env._(
                "Tệp “%(name)s” có định dạng %(ext)s không được phép tải lên vì lý do bảo mật.",
                name=clean_name,
                ext=ext,
            )
        )
    raw_mime = str(mimetype or "").lower().split(";")[0].strip()
    if raw_mime in BLOCKED_ATTACHMENT_MIMETYPES:
        raise ValidationError(
            env._("Tệp “%(name)s” có loại nội dung không được phép tải lên vì lý do bảo mật.", name=clean_name)
        )
    if not base64_data:
        raise ValidationError(env._("Nội dung tệp “%(name)s” đang trống.", name=clean_name))
    payload = str(base64_data).strip()
    if payload.startswith("data:") and "," in payload:
        payload = payload.split(",", 1)[1]
    try:
        raw_bytes = base64.b64decode(payload, validate=False)
    except Exception as exc:
        raise ValidationError(env._("Không đọc được dữ liệu tệp “%(name)s”.", name=clean_name)) from exc
    if not raw_bytes:
        raise ValidationError(env._("Nội dung tệp “%(name)s” đang trống.", name=clean_name))
    if len(raw_bytes) > MAX_EVENT_ATTACHMENT_BYTES:
        raise ValidationError(
            env._("Tệp “%(name)s” vượt quá dung lượng tối đa 25 MB.", name=clean_name)
        )
    guessed, _enc = mimetypes.guess_type(clean_name)
    safe_mime = raw_mime or guessed or "application/octet-stream"
    if safe_mime in BLOCKED_ATTACHMENT_MIMETYPES:
        raise ValidationError(
            env._("Tệp “%(name)s” có loại nội dung không được phép tải lên vì lý do bảo mật.", name=clean_name)
        )
    return clean_name, raw_bytes, safe_mime


class IrAttachmentScheduleStage(models.Model):
    _inherit = "ir.attachment"

    tp_meeting_doc_stage = fields.Selection(
        STAGE_SELECTION,
        string="Giai đoạn tài liệu cuộc họp",
        index=True,
        export_string_translation=False,
    )


class CalendarEventScheduleAttachments(models.Model):
    _inherit = "calendar.event"

    def _tp_can_manage_schedule_attachments(self):
        """Creator, organizer, host/delegation head, or admin with edit permission on active schedule."""
        self.ensure_one()
        if self.env.su:
            return True
        user = self.env.user
        if not user.active or not user._is_internal():
            return False
        ev_su = self.sudo()
        if not ev_su.active or ev_su.tp_schedule_cancelled:
            return False
        companies = self.env.companies.ids
        if ev_su.tp_room_id and ev_su.tp_room_id.company_id.id not in companies:
            return False
        if not ev_su.tp_room_id and ev_su.user_id and ev_su.user_id.company_id.id not in companies:
            return False
        if self._tp_can_modify_event():
            return True
        if ev_su.create_uid and ev_su.create_uid.id == user.id:
            return True
        host_user = ev_su._tp_sched_host_user()
        if host_user and host_user.id == user.id:
            return True
        return False

    @api.model
    def _tp_sched_validate_upload_batch(self, raw_files, default_stage=None):
        """Validate a list of uploaded file dicts before writing anything to the database."""
        if not isinstance(raw_files, list) or not raw_files:
            raise ValidationError(self.env._("Vui lòng chọn ít nhất một tệp để đính kèm."))
        if len(raw_files) > MAX_BATCH_FILES:
            raise ValidationError(
                self.env._("Mỗi lần tải lên tối đa %(limit)s tệp.", limit=MAX_BATCH_FILES)
            )
        validated = []
        for item in raw_files:
            if not isinstance(item, dict):
                raise ValidationError(self.env._("Dữ liệu tệp đính kèm không hợp lệ."))
            stage = str(item.get("stage") or default_stage or STAGE_PRE).strip()
            if stage not in VALID_STAGES:
                raise ValidationError(self.env._("Giai đoạn tài liệu cuộc họp không hợp lệ."))
            name, raw_bytes, safe_mime = _validate_meeting_file(
                self.env,
                item.get("name") or item.get("filename"),
                item.get("base64") or item.get("data"),
                item.get("mimetype") or "",
            )
            validated.append(
                {
                    "stage": stage,
                    "name": name,
                    "raw": raw_bytes,
                    "mimetype": safe_mime,
                }
            )
        return validated

    def _tp_sched_attachments_map(self, caller_env=None, include_rows=True):
        """Batch-load attachments for all schedules in `self` (1 query total, zero N+1)."""
        out = {
            eid: {"pre": [], "post": [], "pre_count": 0, "post_count": 0}
            for eid in self.ids
        }
        if not self.ids:
            return out
        env = caller_env or self.env
        tz = _user_tz(env)
        atts = self.env["ir.attachment"].sudo().search(
            [("res_model", "=", "calendar.event"), ("res_id", "in", self.ids)],
            order="create_date asc, id asc",
        )
        for att in atts:
            bucket = out.get(att.res_id)
            if bucket is None:
                continue
            stage = att.tp_meeting_doc_stage if att.tp_meeting_doc_stage in VALID_STAGES else STAGE_PRE
            key = "post" if stage == STAGE_POST else "pre"
            bucket[f"{key}_count"] += 1
            if not include_rows:
                continue
            fname = att.name or "tai-lieu-hop"
            mime = att.mimetype or "application/octet-stream"
            file_kind, file_badge = _classify_file(fname, mime)
            can_preview = _can_preview_file(fname, mime)
            uploaded_at = _to_local(att.create_date, tz).strftime("%d/%m/%Y %H:%M") if att.create_date else ""
            bucket[key].append(
                {
                    "id": att.id,
                    "name": fname,
                    "mimetype": mime,
                    "extension": Path(fname).suffix.lower(),
                    "file_kind": file_kind,
                    "file_badge": file_badge,
                    "file_size": att.file_size or 0,
                    "stage": stage,
                    "uploaded_by": att.create_uid.name or "",
                    "uploaded_at": uploaded_at,
                    "download_url": f"/web/content/{att.id}?download=true",
                    "preview_url": f"/web/content/{att.id}" if can_preview else "",
                    "can_preview": can_preview,
                    "can_delete": False,  # filled per caller on the event
                }
            )
        return out

    def _tp_sched_attach_validated(self, validated_files):
        """Create private `ir.attachment` rows on `self` (caller permissions already verified)."""
        self.ensure_one()
        if not validated_files:
            return self.env["ir.attachment"]
        vals_list = [
            {
                "name": item["name"],
                "raw": item["raw"],
                "mimetype": item["mimetype"],
                "res_model": "calendar.event",
                "res_id": self.id,
                "public": False,
                "access_token": False,
                "company_id": self.env.company.id,
                "tp_meeting_doc_stage": item["stage"],
            }
            for item in validated_files
        ]
        # `.sudo()` keeps `self.env.uid` as `create_uid` while allowing a designated host who is not
        # the calendar event owner to attach meeting documents after `_tp_can_manage_schedule_attachments`.
        return self.env["ir.attachment"].sudo().create(vals_list)

    def _tp_sched_notify_post_docs(self, filenames):
        """Notify all active internal members (except uploader) about new post-meeting documents (0 email)."""
        self.ensure_one()
        if self.env.uid == SUPERUSER_ID or not filenames:
            return
        ev_su = self.sudo()
        if not ev_su.tp_schedule_scope or not ev_su.active or ev_su.tp_schedule_cancelled:
            return
        me_pid = self.env.user.partner_id.id
        member_users = ev_su._tp_sched_member_users()
        partner_ids = sorted({u.partner_id.id for u in member_users if u.partner_id and u.partner_id.id != me_pid})
        if not partner_ids:
            return
        is_private = ev_su.effective_privacy == "private"
        scope = ev_su.tp_schedule_scope
        prefix = f"[{NOTICE_PREFIX[scope]}]"
        title = "Lịch riêng tư" if is_private else (ev_su.name or "Cuộc họp")
        tz = _user_tz(self.env)
        slot = _fmt_slot(ev_su.tp_booking_start, ev_su.tp_booking_stop, tz, ev_su.allday)
        who = self.env.user.name
        if is_private:
            lead_text = self.env._("%(who)s đã cập nhật tài liệu sau cuộc họp cho một lịch riêng tư.", who=who)
            toast_msg = slot
        else:
            shown_names = ", ".join(filenames[:3])
            if len(filenames) > 3:
                shown_names = f"{shown_names} (+{len(filenames) - 3} tệp)"
            lead_text = self.env._(
                "📄 Đã cập nhật tài liệu sau cuộc họp / công tác “%(title)s”: %(files)s",
                title=title,
                files=shown_names,
            )
            toast_msg = shown_names
        url = f"{SCHEDULE_URL}/{self.id}"
        body = Markup("<p>%s</p>") % lead_text
        body += Markup("<p>%s: <strong>%s</strong></p>") % ("Người tải lên", who)
        body += Markup("<p>%s: <strong>%s</strong></p>") % ("Thời gian lịch", slot)
        body += Markup('<p><a href="%s">Xem lịch &amp; tải tài liệu</a></p>') % url
        self.env.user.partner_id.sudo().with_context(
            tp_force_inbox=True,
            no_mail_to_attendees=True,
            mail_notify_force_send=False,
            mail_create_nosubscribe=True,
        ).message_notify(
            partner_ids=partner_ids,
            subject=f"{prefix} Tài liệu sau cuộc họp: {title}",
            body=body,
            subtype_xmlid="mail.mt_comment",
        )
        self._tp_sched_queue_toast(
            partner_ids,
            {
                "event_id": self.id,
                "kind": "post_docs",
                "scope": scope,
                "title": f"{prefix} Tài liệu sau cuộc họp: {title}",
                "message": toast_msg,
            },
        )

    def _tp_sched_serialize_attachments_response(self):
        self.ensure_one()
        can_manage = self._tp_can_manage_schedule_attachments()
        att_info = self._tp_sched_attachments_map(include_rows=True)[self.id]
        pre = [dict(r, can_delete=can_manage) for r in att_info["pre"]]
        post = [dict(r, can_delete=can_manage) for r in att_info["post"]]
        return {
            "ok": True,
            "event_id": self.id,
            "can_manage_attachments": can_manage,
            "pre_attachments": pre,
            "post_attachments": post,
            "pre_attachment_count": len(pre),
            "post_attachment_count": len(post),
            "attachment_count": len(pre) + len(post),
        }

    # ------------------------------------------------------------------
    # Public RPCs for two-stage attachments
    # ------------------------------------------------------------------
    @api.model
    def tp_schedule_upload_attachments(self, event_id, stage, files):
        """Upload one or more pre_meeting / post_meeting documents directly onto a schedule."""
        self.env["res.users"]._tp_require_internal_caller()
        clean_stage = str(stage or "").strip()
        if clean_stage not in VALID_STAGES:
            raise ValidationError(self.env._("Giai đoạn tài liệu cuộc họp không hợp lệ."))
        ev = self.with_context(active_test=False).browse(int(event_id or 0)).exists()
        if not ev or not ev.sudo().tp_schedule_scope:
            raise MissingError(self.env._("Lịch họp / công tác không còn tồn tại."))
        ev_su = ev.sudo()
        if not ev_su.active or ev_su.tp_schedule_cancelled:
            raise ValidationError(self.env._("Không thể đính kèm tài liệu vào lịch đã bị hủy."))
        if not ev._tp_can_manage_schedule_attachments():
            raise AccessError(
                self.env._("Chỉ người tạo lịch, người chủ trì hoặc quản trị viên mới có quyền đính kèm tài liệu.")
            )
        validated = self._tp_sched_validate_upload_batch(files, default_stage=clean_stage)
        for item in validated:
            item["stage"] = clean_stage
        created = ev._tp_sched_attach_validated(validated)
        if clean_stage == STAGE_POST:
            ev._tp_sched_notify_post_docs([item["name"] for item in validated])
        self._tp_sched_queue_board_bus()
        payload = ev._tp_sched_serialize_attachments_response()
        payload["uploaded_ids"] = created.ids
        return payload

    @api.model
    def tp_schedule_delete_attachment(self, event_id, attachment_id):
        """Delete one meeting attachment (creator, host, or admin only)."""
        self.env["res.users"]._tp_require_internal_caller()
        ev = self.with_context(active_test=False).browse(int(event_id or 0)).exists()
        if not ev or not ev.sudo().tp_schedule_scope:
            raise MissingError(self.env._("Lịch họp / công tác không còn tồn tại."))
        ev_su = ev.sudo()
        if not ev_su.active or ev_su.tp_schedule_cancelled:
            raise ValidationError(self.env._("Không thể xóa tài liệu của lịch đã bị hủy."))
        if not ev._tp_can_manage_schedule_attachments():
            raise AccessError(
                self.env._("Chỉ người tạo lịch, người chủ trì hoặc quản trị viên mới có quyền xóa tài liệu.")
            )
        att = self.env["ir.attachment"].sudo().browse(int(attachment_id or 0)).exists()
        if not att or att.res_model != "calendar.event" or att.res_id != ev.id:
            raise MissingError(self.env._("Tài liệu đính kèm không tồn tại trên lịch này."))
        att.unlink()
        self._tp_sched_queue_board_bus()
        return ev._tp_sched_serialize_attachments_response()
