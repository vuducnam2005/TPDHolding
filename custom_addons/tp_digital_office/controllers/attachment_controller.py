# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""ACL-checked upload & download controller for tp.announcement, versions, and tp.meeting.minute."""
import os
import re

from odoo import Command, http
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http import request
from odoo.http.stream import content_disposition

from odoo.addons.tp_digital_office.models.announcement_files import (
    BLOCKED_EXTENSIONS,
    ERROR_MESSAGES,
    INLINE_SAFE_MIMETYPES,
    MAX_FILE_BYTES,
    UPLOAD_ROUTE_MAX_CONTENT,
    inspect_upload,
    sanitize_filename,
    serialize_attachment,
)

_DANGEROUS_MIMETYPE_SNIPPETS = (
    'html', 'javascript', 'ecmascript', 'svg', 'x-msdownload', 'x-sh', 'x-bat',
)
_READ_CHUNK = 1024 * 1024


def _sanitize_upload_filename(raw_name):
    base = os.path.basename((raw_name or 'tep-dinh-kem').replace('\\', '/')).strip()
    base = re.sub(r'[\x00-\x1f<>:"|?*]+', '_', base)
    return base or 'tep-dinh-kem'


def _is_dangerous_file(filename, mimetype, raw_bytes):
    """Legacy check kept unchanged for meeting-minute uploads."""
    _stem, ext = os.path.splitext(filename.lower())
    if ext in BLOCKED_EXTENSIONS:
        return True
    mime_l = (mimetype or '').lower()
    if any(tok in mime_l for tok in _DANGEROUS_MIMETYPE_SNIPPETS):
        return True
    head = (raw_bytes[:512] or b'').lstrip().lower()
    if head.startswith((b'<!doctype html', b'<html', b'<script', b'<svg', b'<?xml')):
        if b'<script' in head or b'<svg' in head or b'<html' in head or b'onerror=' in head or b'onload=' in head:
            return True
    return False


def _read_bounded(file_storage, limit):
    """Read at most ``limit + 1`` bytes so an oversized part is never fully loaded in memory."""
    chunks = []
    total = 0
    stream = file_storage.stream
    while total <= limit:
        chunk = stream.read(min(_READ_CHUNK, limit + 1 - total))
        if not chunk:
            break
        chunks.append(chunk)
        total += len(chunk)
    return b''.join(chunks)


def _error(code, message, status=400):
    return request.make_json_response({'ok': False, 'code': code, 'error': message}, status=status)


class TpDigitalOfficeAttachmentController(http.Controller):
    MAX_BYTES = MAX_FILE_BYTES

    @http.route(
        '/tp_digital_office/upload_attachment', type='http', auth='user', methods=['POST'], csrf=True,
        max_content_length=UPLOAD_ROUTE_MAX_CONTENT,
    )
    def upload_attachment(self, res_model=None, res_id=None, upload_key=None, **kwargs):
        file = request.httprequest.files.get('file')
        try:
            res_id = int(res_id or 0)
        except (TypeError, ValueError):
            res_id = 0

        if res_model not in ('tp.announcement', 'tp.announcement.version', 'tp.meeting.minute'):
            return _error('invalid', 'Model không hợp lệ.')
        if not file:
            return _error('empty', 'Chưa chọn tệp.')

        raw = _read_bounded(file, self.MAX_BYTES)
        if not raw:
            return _error('empty', ERROR_MESSAGES['empty'])
        if len(raw) > self.MAX_BYTES:
            return _error('too_large', ERROR_MESSAGES['too_large'], status=413)

        if res_model == 'tp.meeting.minute':
            return self._upload_meeting_minute(res_id, file, raw)

        safe_name = sanitize_filename(file.filename)
        verdict = inspect_upload(safe_name, raw)
        if not verdict['ok']:
            return _error(verdict['code'], verdict['error'])

        ann = request.env['tp.announcement'].sudo().browse(res_id).exists()
        if not ann or ann.company_id not in request.env.user.company_ids:
            return _error('forbidden', 'Không tìm thấy thông báo hoặc bạn không có quyền đính kèm.', status=403)
        stage = res_model == 'tp.announcement.version'
        try:
            att, info = ann.with_user(request.env.user)._tp_store_upload(
                safe_name, raw, upload_key=upload_key or '', stage=stage,
            )
        except AccessError as exc:
            request.env.cr.rollback()
            return _error('forbidden', str(exc.args[0] if exc.args else exc), status=403)
        except (ValidationError, UserError) as exc:
            request.env.cr.rollback()
            message = str(exc.args[0] if exc.args else exc)
            code = 'limit' if message in (ERROR_MESSAGES['too_many'], ERROR_MESSAGES['total_too_large']) else 'state'
            return _error(code, message)

        url = '' if stage else ann._tp_attachment_url(att)
        payload = serialize_attachment(att, url)
        payload.update({
            'staged': stage,
            'already_uploaded': bool(info.get('already_uploaded')),
            'same_content_as': info.get('same_content_as') or '',
        })
        return request.make_json_response({'ok': True, 'attachment': payload})

    def _upload_meeting_minute(self, res_id, file, raw):
        ir_http = request.env['ir.http']
        if hasattr(ir_http, '_tp_is_feature_released') and not ir_http._tp_is_feature_released('digital_office.meeting_minutes'):
            return _error('unreleased', 'Chức năng này chưa được phát hành.', status=403)
        safe_name = _sanitize_upload_filename(file.filename)
        mimetype = file.mimetype or 'application/octet-stream'
        if _is_dangerous_file(safe_name, mimetype, raw):
            return _error(
                'blocked',
                'Định dạng tệp không được phép tải lên vì lý do an toàn hệ thống (không hỗ trợ HTML/SVG/Script/tệp thực thi).',
            )
        rec = request.env['tp.meeting.minute'].browse(res_id).exists()
        if not rec or not rec._tp_can_manage():
            return _error('forbidden', 'Không có quyền đính kèm tệp.', status=403)
        att = request.env['ir.attachment'].sudo().create({
            'name': safe_name,
            'raw': raw,
            'res_model': 'tp.meeting.minute',
            'res_id': rec.id,
            'mimetype': mimetype,
        })
        from odoo.addons.tp_digital_office.models.meeting_minute import _MINUTE_SENTINEL
        rec.with_context(_tp_minute_internal_write=_MINUTE_SENTINEL).write({'attachment_ids': [Command.link(att.id)]})
        return request.make_json_response({
            'ok': True,
            'attachment': {
                'id': att.id,
                'name': att.name,
                'mimetype': att.mimetype or mimetype,
                'file_size': att.file_size or len(raw),
                'download_url': f'/tp_digital_office/attachment/tp.meeting.minute/{rec.id}/{att.id}',
                'staged': False,
            },
        })

    @http.route(
        '/tp_digital_office/attachment/<string:res_model>/<int:res_id>/<int:att_id>',
        type='http', auth='user', methods=['GET'],
    )
    def download_attachment(self, res_model, res_id, att_id, download=None, **kwargs):
        if res_model not in ('tp.announcement', 'tp.announcement.version', 'tp.meeting.minute'):
            return request.not_found()

        att = request.env['ir.attachment'].sudo().browse(att_id).exists()
        if not att:
            return request.not_found()

        try:
            if res_model == 'tp.announcement':
                rec = request.env['tp.announcement'].sudo().browse(res_id).exists()
                if not rec or not rec._tp_can_download_attachment():
                    return request.not_found()
                # Only files currently part of the announcement (removed/staged files are never served).
                if att.id not in rec._tp_live_attachments().ids:
                    return request.not_found()
            elif res_model == 'tp.announcement.version':
                ver = request.env['tp.announcement.version'].sudo().browse(res_id).exists()
                if not ver or not ver.announcement_id or not ver.announcement_id._tp_can_download_attachment():
                    return request.not_found()
                if att.id not in ver.attachment_ids.ids:
                    return request.not_found()
            else:
                ir_http = request.env['ir.http']
                if hasattr(ir_http, '_tp_is_feature_released') and not ir_http._tp_is_feature_released('digital_office.meeting_minutes'):
                    return request.make_response('Chức năng này chưa được phát hành.', status=403)
                rec = request.env['tp.meeting.minute'].browse(res_id).exists()
                if not rec:
                    return request.not_found()
                rec.check_access('read')
                if att.res_model != 'tp.meeting.minute' or att.res_id != rec.id:
                    return request.not_found()
        except AccessError:
            return request.not_found()

        mime = (att.mimetype or 'application/octet-stream').lower()
        force_dl = str(download or '').lower() in ('1', 'true', 'yes')
        safe_inline = (not force_dl) and (mime in INLINE_SAFE_MIMETYPES)
        stream = request.env['ir.binary']._get_stream_from(
            att, 'raw', filename=att.name or 'tep-dinh-kem',
            mimetype=mime if safe_inline else 'application/octet-stream',
        )
        stream.download_name = att.name or 'tep-dinh-kem'
        response = stream.get_response(
            as_attachment=not safe_inline,
            content_security_policy="default-src 'none'; img-src 'self'; object-src 'self'" if safe_inline else "default-src 'none'",
        )
        response.headers['Content-Disposition'] = content_disposition(
            att.name or 'tep-dinh-kem', disposition_type='inline' if safe_inline else 'attachment',
        )
        response.headers['Cache-Control'] = 'private, no-store'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        return response
