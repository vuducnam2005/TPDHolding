# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""HTTP endpoints for private request attachments and filtered XLSX export."""
import base64
import io
import json

from werkzeug.exceptions import Forbidden, NotFound

from odoo import _, http
from odoo.exceptions import AccessError, UserError
from odoo.http import request
from odoo.http.stream import content_disposition

from odoo.addons.tp_request.models.attendance_bridge import CORR_EVIDENCE_TAG
from odoo.addons.tp_request.models.request_common import (
    APPROVAL_STATES,
    ATTENDANCE_BRIDGE_HANDLER_KINDS,
    DEFAULT_CATEGORY_BY_HANDLER,
    EXECUTION_STATES,
    FINANCIAL_SETTLEMENT_STATES,
    PRIORITIES,
    REQUEST_CATEGORIES,
    SKIP_EVIDENCE_MIRROR,
    format_dt_local,
    internal,
    is_live_admin_user,
)

MAX_UPLOAD_BYTES = 15 * 1024 * 1024  # 15 MB per file
SAFE_RASTER_IMAGE_MIMES = (
    'image/jpeg',
    'image/jpg',
    'image/png',
    'image/webp',
    'image/gif',
)
ALLOWED_MIME_PREFIXES = (
    *SAFE_RASTER_IMAGE_MIMES,
    'application/pdf',
    'text/plain',
    'application/msword',
    'application/vnd.openxmlformats-officedocument.',
    'application/vnd.ms-excel',
    'application/zip',
    'application/x-zip-compressed',
)
BLOCKED_UPLOAD_EXTENSIONS = (
    '.svg', '.svgz', '.html', '.htm', '.xhtml', '.xml',
    '.js', '.mjs', '.cjs', '.exe', '.dll', '.bat', '.cmd', '.ps1', '.vbs', '.scr',
)


def _is_verified_inline_media(mimetype, raw):
    mime = (mimetype or '').lower().strip()
    head = bytes(raw[:16]) if raw else b''
    if head.lstrip().lower().startswith((b'<svg', b'<!doctype html', b'<html', b'<script', b'<?xml')):
        return False
    if mime in ('image/jpeg', 'image/jpg'):
        return head.startswith(b'\xff\xd8\xff')
    if mime == 'image/png':
        return head.startswith(b'\x89PNG\r\n\x1a\n')
    if mime == 'image/gif':
        return head.startswith((b'GIF87a', b'GIF89a'))
    if mime == 'image/webp':
        return len(head) >= 12 and head[:4] == b'RIFF' and head[8:12] == b'WEBP'
    if mime == 'application/pdf':
        return head.startswith(b'%PDF-')
    return False


def _safe_excel_cell(val):
    text = str(val or '')
    if text and (text.lstrip(' \t\r\n').startswith(('=', '+', '-', '@')) or text.startswith(('\t', '\r', '\n'))):
        return "'" + text
    return text


class TpRequestController(http.Controller):

    @http.route('/tp_request/attachment/<int:attachment_id>', type='http', auth='user', methods=['GET'])
    def download_attachment(self, attachment_id, download=None, **kw):
        att = request.env['ir.attachment'].sudo().browse(attachment_id).exists()
        if not att or att.res_model != 'tp.request' or not att.res_id:
            raise NotFound()
        req = request.env['tp.request'].browse(att.res_id).exists()
        if not req:
            raise NotFound()
        try:
            req.check_access('read')
        except AccessError:
            raise Forbidden(_('Bạn không có quyền xem hoặc tải tệp đính kèm của hồ sơ này.'))

        raw_obj = att.raw
        raw = raw_obj.content if hasattr(raw_obj, 'content') else (raw_obj or b'')
        can_inline = not download and _is_verified_inline_media(att.mimetype, raw)
        disposition = 'inline' if can_inline else 'attachment'
        headers = [
            ('Content-Type', (att.mimetype if can_inline else 'application/octet-stream') or 'application/octet-stream'),
            ('Content-Length', str(len(raw))),
            ('Content-Disposition', content_disposition(att.name or f'file_{att.id}', disposition_type=disposition)),
            ('X-Content-Type-Options', 'nosniff'),
            ('Content-Security-Policy', "default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; sandbox"),
            ('Cache-Control', 'private, no-store'),
        ]
        return request.make_response(raw, headers=headers)

    @http.route('/tp_request/attachment/upload', type='http', auth='user', methods=['POST'])
    def upload_attachment(self, request_id=None, **kw):
        ufile = request.httprequest.files.get('file')
        if not ufile:
            return request.make_json_response({'ok': False, 'error': 'Không tìm thấy tệp tải lên.'}, status=400)
        fname_lower = (ufile.filename or '').strip().lower()
        if fname_lower.endswith(BLOCKED_UPLOAD_EXTENSIONS):
            return request.make_json_response({
                'ok': False,
                'error': 'Định dạng tệp không được phép tải lên vì lý do an toàn bảo mật (không hỗ trợ SVG/HTML/Script/tệp thực thi).',
            }, status=400)
        raw = ufile.read(MAX_UPLOAD_BYTES + 1)
        if len(raw) > MAX_UPLOAD_BYTES:
            return request.make_json_response({'ok': False, 'error': 'Dung lượng tệp vượt quá giới hạn 15 MB.'}, status=400)
        mimetype = (ufile.mimetype or 'application/octet-stream').lower().strip()
        if not any(mimetype == prefix if prefix in SAFE_RASTER_IMAGE_MIMES else mimetype.startswith(prefix) for prefix in ALLOWED_MIME_PREFIXES):
            return request.make_json_response({
                'ok': False,
                'error': 'Định dạng tệp không được hỗ trợ. Hỗ trợ ảnh PNG/JPG/WEBP/GIF, PDF, Word, Excel, TXT, ZIP.',
            }, status=400)
        probe_head = raw[:512].lstrip().lower()
        if probe_head.startswith((b'<svg', b'<!doctype html', b'<html', b'<script')) or b'<svg' in probe_head[:256]:
            return request.make_json_response({
                'ok': False,
                'error': 'Nội dung tệp chứa mã HTML/SVG không an toàn.',
            }, status=400)

        rec = None
        if request_id and str(request_id).isdigit():
            rec = request.env['tp.request'].browse(int(request_id)).exists()
            if not rec:
                return request.make_json_response({'ok': False, 'error': 'Hồ sơ không tồn tại.'}, status=404)
            try:
                rec.check_access('read')
            except AccessError:
                return request.make_json_response({'ok': False, 'error': 'Không có quyền đính kèm tệp vào hồ sơ này.'}, status=403)
            uid = request.env.uid
            can_owner = rec.requester_user_id.id == uid and rec.approval_state in ('draft', 'returned')
            can_exec = (
                rec.approval_state == 'approved'
                and (
                    rec.execution_state in ('pending', 'in_progress')
                    or (
                        rec.handler_kind in ('expense_advance', 'equipment_purchase')
                        and rec.financial_settlement_state == 'pending_disbursement'
                    )
                )
                and (uid in rec.executor_user_ids.ids or rec.assigned_executor_id.id == uid
                     or (rec.type_id.executor_mode == 'admin_group' and is_live_admin_user(request.env.user, company=rec.company_id)))
            )
            if not (can_owner or can_exec):
                return request.make_json_response({'ok': False, 'error': 'Hồ sơ hiện không cho phép thêm tệp đính kèm.'}, status=403)
            if len(rec.attachment_ids) >= (rec.type_id.max_attachments or 10):
                return request.make_json_response({'ok': False, 'error': f'Đã đạt giới hạn tối đa {rec.type_id.max_attachments or 10} tệp đính kèm.'}, status=400)

        att = request.env['ir.attachment'].sudo().create({
            'name': ufile.filename or 'attachment',
            'raw': raw,
            'mimetype': mimetype,
            'res_model': 'tp.request' if rec else False,
            'res_id': rec.id if rec else 0,
            'public': False,
            'access_token': False,
        })
        if rec:
            internal(rec).write({'attachment_ids': [(4, att.id)]})
            if hasattr(rec, '_tp_record_attachment_audit'):
                rec._tp_record_attachment_audit('attachment_add', att.name, att.file_size or len(raw), mimetype)
            if (
                rec.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS
                and rec.attendance_correction_id
                and rec.requester_user_id.id == request.env.uid
                and rec.approval_state in ('draft', 'returned')
                and not rec.attendance_correction_id.sudo().evidence_file
            ):
                att.sudo().write({'description': CORR_EVIDENCE_TAG})
                corr_user = request.env['tp.hr.attendance.correction'].browse(rec.attendance_correction_id.id)
                corr_user.with_context(_tp_skip_evidence_mirror=SKIP_EVIDENCE_MIRROR).write({
                    'evidence_file': base64.b64encode(raw).decode('ascii'),
                    'evidence_name': att.name,
                })
        return request.make_json_response({
            'ok': True,
            'attachment': {
                'id': att.id,
                'name': att.name,
                'mimetype': att.mimetype,
                'file_size': att.file_size or len(raw),
                'download_url': f'/tp_request/attachment/{att.id}',
            },
        })

    @http.route('/tp_request/attachment/<int:attachment_id>/delete', type='http', auth='user', methods=['POST'])
    def delete_attachment(self, attachment_id, **kw):
        att = request.env['ir.attachment'].sudo().browse(attachment_id).exists()
        if not att:
            return request.make_json_response({'ok': False, 'error': 'Tệp không tồn tại.'}, status=404)
        rec = None
        was_corr_evidence = False
        corr_id = 0
        if att.res_model == 'tp.request' and att.res_id:
            rec = request.env['tp.request'].browse(att.res_id).exists()
            if not rec or rec.requester_user_id.id != request.env.uid or rec.approval_state not in ('draft', 'returned'):
                return request.make_json_response({'ok': False, 'error': 'Không có quyền gỡ tệp đính kèm này.'}, status=403)
            was_corr_evidence = att.description == CORR_EVIDENCE_TAG
            if rec.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and rec.attendance_correction_id:
                corr_id = rec.attendance_correction_id.id
            internal(rec).write({'attachment_ids': [(3, att.id)]})
            removed_name = att.name
            removed_size = att.file_size or 0
            removed_mime = att.mimetype or ''
        elif not att.res_model and not att.res_id and att.create_uid.id == request.env.uid:
            removed_name = att.name
            removed_size = 0
            removed_mime = ''
        else:
            return request.make_json_response({'ok': False, 'error': 'Không có quyền gỡ tệp đính kèm này.'}, status=403)
        att.sudo().unlink()
        if rec and hasattr(rec, '_tp_record_attachment_audit'):
            rec._tp_record_attachment_audit('attachment_remove', removed_name, removed_size, removed_mime)
        if was_corr_evidence and corr_id and rec:
            corr_user = request.env['tp.hr.attendance.correction'].browse(corr_id)
            remaining = rec.sudo().attachment_ids.filtered(
                lambda a: a.res_model == 'tp.request' and a.res_id == rec.id,
            )[:1]
            if remaining:
                rem_obj = remaining.raw
                rem_bytes = rem_obj.content if hasattr(rem_obj, 'content') else (rem_obj or b'')
                remaining.sudo().write({'description': CORR_EVIDENCE_TAG})
                corr_user.with_context(_tp_skip_evidence_mirror=SKIP_EVIDENCE_MIRROR).write({
                    'evidence_file': base64.b64encode(rem_bytes).decode('ascii') if rem_bytes else False,
                    'evidence_name': remaining.name or False,
                })
            else:
                corr_user.with_context(_tp_skip_evidence_mirror=SKIP_EVIDENCE_MIRROR).write({
                    'evidence_file': False,
                    'evidence_name': False,
                })
        return request.make_json_response({'ok': True})

    @http.route('/tp_request/export.xlsx', type='http', auth='user', methods=['GET'])
    def export_xlsx(self, mode='mine', params='{}', **kw):
        import openpyxl  # noqa: PLC0415
        from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415

        try:
            parsed = json.loads(params or '{}')
            if not isinstance(parsed, dict):
                parsed = {}
        except ValueError:
            parsed = {}

        RequestModel = request.env['tp.request']
        try:
            dom = RequestModel._tp_build_filter_domain(mode, parsed)
        except (AccessError, UserError) as exc:
            raise Forbidden(str(exc))

        records = RequestModel.search(dom, order='submitted_at desc, id desc')
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'De nghi & Phe duyet'

        cat_map = dict(REQUEST_CATEGORIES)
        state_map = dict(APPROVAL_STATES)
        exec_map = dict(EXECUTION_STATES)
        fin_map = dict(FINANCIAL_SETTLEMENT_STATES)
        prio_map = dict(PRIORITIES)

        # Row 1-2: Title & applied filter metadata summary
        mode_labels = {
            'mine': 'Đề nghị của tôi',
            'to_approve': 'Cần tôi duyệt',
            'to_execute': 'Cần thực hiện',
            'watching': 'Đang theo dõi',
            'handled': 'Tôi đã xử lý',
            'monitor': 'Giám sát toàn hệ thống',
            'intervene': 'Cần can thiệp',
            'admin_all': 'Tất cả đề nghị',
            'overview': 'Tổng quan',
        }
        filter_notes = [f"Danh sách: {mode_labels.get(mode, mode)}"]
        if parsed.get('category') and parsed['category'] in cat_map:
            filter_notes.append(f"Nhóm: {cat_map[parsed['category']]}")
        sub_f = parsed.get('submitted_from') or parsed.get('date_from')
        sub_t = parsed.get('submitted_to') or parsed.get('date_to')
        if sub_f or sub_t:
            filter_notes.append(f"Ngày gửi: {sub_f or '...'} -> {sub_t or '...'}")
        if parsed.get('due_from') or parsed.get('due_to'):
            filter_notes.append(f"Hạn xử lý: {parsed.get('due_from') or '...'} -> {parsed.get('due_to') or '...'}")
        if parsed.get('completed_from') or parsed.get('completed_to'):
            filter_notes.append(f"Hoàn thành: {parsed.get('completed_from') or '...'} -> {parsed.get('completed_to') or '...'}")
        if parsed.get('search'):
            filter_notes.append(f"Từ khóa: {parsed['search']}")
        filter_notes.append(f"Tổng số: {len(records)} hồ sơ")

        headers = [
            'Mã đề nghị', 'Tiêu đề', 'Nhóm danh mục', 'Loại đề nghị', 'Người gửi', 'Mã NV', 'Phòng ban',
            'Ngày gửi', 'Bước hiện tại', 'Hạn xử lý', 'Ngày hoàn thành', 'Ưu tiên',
            'Trạng thái duyệt', 'Trạng thái thực hiện', 'Số tiền đề nghị', 'Trạng thái thực chi',
            'Quá hạn', 'Người xử lý hiện tại',
        ]
        ws.append(headers)
        header_fill = PatternFill('solid', fgColor='17324D')
        header_font = Font(bold=True, color='FFFFFF')
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center', vertical='center')

        for r in records:
            due = r.execution_due_at if (r.approval_state == 'approved' and r.execution_state in ('pending', 'in_progress')) else r.due_at
            cat = r.category or DEFAULT_CATEGORY_BY_HANDLER.get(r.handler_kind, 'admin')
            can_money = r.handler_kind in ('expense_advance', 'equipment_purchase') and r._tp_can_view_money()
            amount_cell = float(r.requested_amount or 0.0) if (can_money and r.handler_kind == 'expense_advance') else None
            fin_cell = (
                fin_map.get(r.financial_settlement_state, r.financial_settlement_state)
                if can_money else '—'
            )
            ws.append([
                _safe_excel_cell(r.code),
                _safe_excel_cell(r.title),
                _safe_excel_cell(cat_map.get(cat, cat)),
                _safe_excel_cell(r.type_id.name),
                _safe_excel_cell(r.requester_name_snap or r.requester_user_id.sudo().name),
                _safe_excel_cell(r.requester_code_snap or ''),
                _safe_excel_cell(r.department_name_snap or (r.department_id.sudo().name if r.department_id else '')),
                _safe_excel_cell(format_dt_local(r.submitted_at or r.create_date)),
                _safe_excel_cell(r.current_step_name or '—'),
                _safe_excel_cell(format_dt_local(due)),
                _safe_excel_cell(format_dt_local(r.completed_at)),
                _safe_excel_cell(prio_map.get(r.priority, r.priority)),
                _safe_excel_cell(r._tp_status_label() or state_map.get(r.approval_state, r.approval_state)),
                _safe_excel_cell(exec_map.get(r.execution_state, r.execution_state) if r.type_id.requires_execution else '—'),
                amount_cell if amount_cell is not None else '',
                _safe_excel_cell(fin_cell),
                'Có' if r.is_overdue else 'Không',
                _safe_excel_cell(', '.join(r.current_approver_ids.sudo().mapped('name')) or '—'),
            ])

        for row_cells in ws.iter_rows(min_row=2, min_col=15, max_col=15):
            for c in row_cells:
                if isinstance(c.value, (int, float)):
                    c.number_format = '#,##0'

        ws.freeze_panes = 'A2'
        last_col = openpyxl.utils.get_column_letter(len(headers))
        ws.auto_filter.ref = f'A1:{last_col}{max(len(records) + 1, 1)}'
        widths = [16, 36, 22, 24, 24, 10, 22, 18, 24, 18, 18, 13, 24, 20, 16, 28, 10, 28]
        for idx, width in enumerate(widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = width

        ws_meta = wb.create_sheet('Thong tin bo loc')
        ws_meta.append([_safe_excel_cell(f'TPD Holding — BÁO CÁO ĐỀ NGHỊ & PHÊ DUYỆT ({request.env.company.name})')])
        ws_meta['A1'].font = Font(bold=True, size=13, color='17324D')
        ws_meta.append(['Thông số xuất báo cáo', 'Giá trị'])
        for line_label, line_val in (
            ('Người xuất', request.env.user.name),
            ('Danh sách', mode_labels.get(mode, mode)),
            ('Tổng số hồ sơ', len(records)),
            ('Điều kiện lọc áp dụng', ' | '.join(filter_notes)),
        ):
            ws_meta.append([line_label, _safe_excel_cell(line_val)])
        ws_meta.column_dimensions['A'].width = 28
        ws_meta.column_dimensions['B'].width = 72

        buf = io.BytesIO()
        wb.save(buf)
        data = buf.getvalue()
        headers_http = [
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition(f'de_nghi_{mode}.xlsx')),
            ('Content-Length', str(len(data))),
            ('Cache-Control', 'private, no-store'),
        ]
        return request.make_response(data, headers=headers_http)

    @http.route('/tp_request/print/<int:request_id>', type='http', auth='user', methods=['GET'])
    def print_request_pdf(self, request_id, download='', **kw):
        try:
            base_url = (request.httprequest.url_root or '').rstrip('/')
            pdf_bytes, filename = request.env['tp.request.pdf.renderer'].render_request_pdf(
                request_id, base_url=base_url,
            )
        except AccessError as exc:
            raise Forbidden() from exc
        except ValueError as exc:
            raise NotFound() from exc
        safe_name = ''.join(ch if (ch.isalnum() or ch in '._-') else '_' for ch in (filename or 'phieu_de_nghi.pdf'))
        disp = content_disposition(safe_name) if str(download) == '1' else f'inline; filename="{safe_name}"'
        return request.make_response(pdf_bytes, headers=[
            ('Content-Type', 'application/pdf'),
            ('Content-Disposition', disp),
            ('Content-Length', str(len(pdf_bytes))),
            ('X-Content-Type-Options', 'nosniff'),
            ('Cache-Control', 'private, no-store'),
        ])

    @http.route('/tp_request/history/export_xlsx', type='http', auth='user', methods=['GET'])
    def export_history_xlsx(self, params='{}', **kw):
        import openpyxl  # noqa: PLC0415
        from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415

        try:
            parsed = json.loads(params or '{}')
            if not isinstance(parsed, dict):
                parsed = {}
        except ValueError:
            parsed = {}
        parsed['page'] = 1
        parsed['page_size'] = 5000
        res = request.env['tp.request'].tp_global_history_data(parsed)
        rows = res.get('rows') or []

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Lich su hoat dong'
        headers = [
            'Thời điểm', 'Mã hồ sơ', 'Tiêu đề đề nghị', 'Loại đề nghị',
            'Người thao tác', 'Vai trò', 'Thay mặt cho', 'Hành động',
            'Bước duyệt', 'Trạng thái trước', 'Trạng thái sau',
            'Phiên bản', 'Chu kỳ', 'Nguồn', 'Tóm tắt thay đổi', 'Ý kiến / lý do',
        ]
        ws.append(headers)
        fill_hdr = PatternFill('solid', fgColor='17324D')
        font_hdr = Font(bold=True, color='FFFFFF', size=11)
        for col_idx in range(1, len(headers) + 1):
            c = ws.cell(row=1, column=col_idx)
            c.fill = fill_hdr
            c.font = font_hdr
            c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

        for r in rows:
            ws.append([
                _safe_excel_cell(r.get('created_at_display') or '—'),
                _safe_excel_cell(r.get('request_code') or ''),
                _safe_excel_cell(r.get('request_title') or ''),
                _safe_excel_cell(r.get('type_name') or ''),
                _safe_excel_cell(r.get('actor_name') or ''),
                _safe_excel_cell(r.get('actor_role_context') or '—'),
                _safe_excel_cell(r.get('represented_user_name') or '—'),
                _safe_excel_cell(r.get('action_label') or r.get('action') or ''),
                _safe_excel_cell(r.get('step_name') or '—'),
                _safe_excel_cell(r.get('state_before') or '—'),
                _safe_excel_cell(r.get('state_after') or '—'),
                f"v{r.get('content_version') or 1}",
                int(r.get('submission_cycle') or 0),
                _safe_excel_cell(r.get('source_label') or ''),
                _safe_excel_cell(r.get('changes_summary') or '—'),
                _safe_excel_cell(r.get('note') or '—'),
            ])

        ws.freeze_panes = 'A2'
        widths = [18, 16, 34, 24, 22, 18, 22, 22, 22, 16, 16, 10, 8, 16, 32, 36]
        for idx, width in enumerate(widths, start=1):
            ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = width

        ws_meta = wb.create_sheet('Thong tin bo loc')
        ws_meta.append([_safe_excel_cell(f'TPD Holding — NHẬT KÝ HOẠT ĐỘNG ({request.env.company.name})')])
        ws_meta.append(['Người xuất', _safe_excel_cell(request.env.user.name)])
        ws_meta.append(['Tổng số dòng xuất', len(rows)])
        ws_meta.append(['Tìm kiếm', _safe_excel_cell(parsed.get('search') or 'Không')])
        ws_meta.column_dimensions['A'].width = 24
        ws_meta.column_dimensions['B'].width = 60

        buf = io.BytesIO()
        wb.save(buf)
        data = buf.getvalue()
        return request.make_response(data, headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition('lich_su_yeu_cau.xlsx')),
            ('Content-Length', str(len(data))),
            ('Cache-Control', 'private, no-store'),
        ])

    @http.route('/tp_request/reports/export_xlsx', type='http', auth='user', methods=['GET'])
    def export_reports_xlsx(self, params='{}', **kw):
        import openpyxl  # noqa: PLC0415
        from openpyxl.styles import Alignment, Font, PatternFill  # noqa: PLC0415

        try:
            parsed = json.loads(params or '{}')
            if not isinstance(parsed, dict):
                parsed = {}
        except ValueError:
            parsed = {}
        data = request.env['tp.request'].tp_reports_data(parsed)
        kpis = data.get('kpis') or {}
        period = data.get('period') or {}

        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = 'Tong quan & SLA'
        fill_hdr = PatternFill('solid', fgColor='17324D')
        font_hdr = Font(bold=True, color='FFFFFF', size=11)

        def _style_head(sheet, headers_list, widths_list):
            sheet.append(headers_list)
            for idx, w in enumerate(widths_list, start=1):
                c = sheet.cell(row=1, column=idx)
                c.fill = fill_hdr
                c.font = font_hdr
                c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
                sheet.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w
            sheet.freeze_panes = 'A2'

        _style_head(ws, ['Chỉ số', 'Giá trị', 'Ghi chú'], [36, 22, 48])
        summary_rows = [
            ('Kỳ phân tích', f"{period.get('date_from')} -> {period.get('date_to')}", period.get('basis_label') or ''),
            ('Tổng số hồ sơ trong kỳ', kpis.get('total', 0), 'Chỉ tính hồ sơ trong phạm vi quyền xem'),
            ('Đang chờ duyệt', kpis.get('pending', 0), ''),
            ('Cần bổ sung', kpis.get('returned', 0), ''),
            ('Đã duyệt', kpis.get('approved', 0), f"Tỷ lệ duyệt: {kpis.get('approval_rate_pct', 0)}%"),
            ('Từ chối', kpis.get('rejected', 0), ''),
            ('Đã thu hồi / rút', kpis.get('withdrawn', 0), ''),
            ('Vô hiệu lực sau duyệt', kpis.get('invalidated', 0), ''),
            ('Đúng hạn SLA', kpis.get('sla_on_time_count', 0), f"Tỷ lệ đúng hạn: {kpis.get('sla_on_time_rate_pct', 0)}%"),
            ('Đã xử lý · Trễ SLA', kpis.get('sla_late_count', 0), ''),
            ('Quá hạn đang mở', kpis.get('sla_overdue_open_count', 0), ''),
            ('Thời gian duyệt trung bình (giờ)', kpis.get('avg_approval_hours', 0), ''),
            ('Thời gian thực hiện trung bình (giờ)', kpis.get('avg_exec_hours', 0), ''),
        ]
        for label, val, note in summary_rows:
            ws.append([_safe_excel_cell(label), _safe_excel_cell(val) if isinstance(val, str) else val, _safe_excel_cell(note)])

        ws_fin = wb.create_sheet('Tai chinh theo tien te')
        _style_head(
            ws_fin,
            ['Tiền tệ', 'Số hồ sơ', 'Tổng đề xuất', 'Tổng đã duyệt hiệu lực', 'Đã chốt duyệt tường minh (SL)', 'Tổng thực chi đã đối chiếu (SL)'],
            [14, 12, 22, 24, 28, 30],
        )
        for fc in (data.get('financial_by_currency') or []):
            ws_fin.append([
                _safe_excel_cell(f"{fc.get('currency_name')} ({fc.get('currency_symbol')})"),
                fc.get('request_count', 0),
                fc.get('requested_total', 0.0),
                fc.get('approved_total', 0.0),
                f"{fc.get('explicit_approved_total', 0.0):,.0f} ({fc.get('explicit_approved_count', 0)})",
                f"{fc.get('settled_total', 0.0):,.0f} ({fc.get('settled_count', 0)})",
            ])

        ws_type = wb.create_sheet('Theo loai de nghi')
        _style_head(ws_type, ['Mã loại', 'Tên loại đề nghị', 'Tổng', 'Đã duyệt', 'Từ chối', 'Chờ duyệt', 'Quá hạn', 'Giờ duyệt TB'], [20, 34, 10, 12, 12, 12, 12, 14])
        for t in (data.get('by_type') or []):
            ws_type.append([
                _safe_excel_cell(t.get('type_code')),
                _safe_excel_cell(t.get('type_name')),
                t.get('total', 0), t.get('approved', 0), t.get('rejected', 0),
                t.get('pending', 0), t.get('overdue', 0), t.get('avg_hours', 0.0),
            ])

        ws_dept = wb.create_sheet('Theo phong ban')
        _style_head(ws_dept, ['Phòng ban', 'Tổng', 'Đã duyệt', 'Từ chối', 'Chờ duyệt', 'Quá hạn'], [34, 12, 12, 12, 12, 12])
        for dp in (data.get('by_department') or []):
            ws_dept.append([
                _safe_excel_cell(dp.get('department_name')),
                dp.get('total', 0), dp.get('approved', 0), dp.get('rejected', 0),
                dp.get('pending', 0), dp.get('overdue', 0),
            ])

        buf = io.BytesIO()
        wb.save(buf)
        xlsx_bytes = buf.getvalue()
        return request.make_response(xlsx_bytes, headers=[
            ('Content-Type', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'),
            ('Content-Disposition', content_disposition('bao_cao_yeu_cau.xlsx')),
            ('Content-Length', str(len(xlsx_bytes))),
            ('Cache-Control', 'private, no-store'),
        ])
