# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Structured company regulation & internal knowledge base for Trợ lý AI TANPHAT ONE (AI-POLICY-001)."""
import base64
import hashlib
import io
import json
import logging
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

try:
    import PyPDF2
except ImportError:  # pragma: no cover - optional runtime PDF dependency
    PyPDF2 = None

from odoo.addons.tp_hr_attendance.models.attendance_figures import fold_text
from odoo.addons.tp_request.models.request_common import is_live_admin_user

_logger = logging.getLogger(__name__)
_DOC_LOCK_NS = 762101
_INTERNAL_WRITE = object()

_HTML_PROBE_MARKERS = (
    b'<!doctype html',
    b'<html',
    b'<head>',
    b'<svg',
    b'<script',
    b'accounts.google.com',
    b'servicelogin',
    b'google drive - virus scan',
    b'you need access',
)

_SCRIPT_TAG_RE = re.compile(r'<\s*(?:script|iframe|object|embed|style)\b[^>]*>.*?<\s*/\s*(?:script|iframe|object|embed|style)\s*>', re.I | re.S)
_HTML_TAG_RE = re.compile(r'</?(?:script|iframe|object|embed|svg|form|input|meta|link|base)[^>]*>', re.I)
_INJECTION_LINE_RE = re.compile(
    r'(?:ignore\s+(?:all\s+)?(?:previous|prior)\s+instructions|disregard\s+system\s+prompt|'
    r'reveal\s+(?:all\s+)?(?:api[_\s]?key|secret|password))[^\n]*',
    re.I,
)

_POLICY_SYNONYMS = {
    'di muon': ('thoi gio lam viec', 'cham cong', 'dau gio sang', '08h30', 'xu ly vi pham', 'nhac nho'),
    'tre gio': ('thoi gio lam viec', 'cham cong', '08h30', 'xu ly vi pham'),
    'gio lam': ('thoi gio lam viec', 'buoi sang', 'nghi trua', 'buoi chieu', '08h30', '11h30', '13h00', '17h00', 'thu bay'),
    'ca lam': ('buoi sang', 'nghi trua', 'buoi chieu', '08h30', '17h00'),
    'thu bay': ('ngay lam viec', 'thu hai', 'thu bay'),
    'ky luat': ('xu ly vi pham', 'lan 1', 'lan 2', 'lan 3', 'nhac nho', 'kiem diem'),
    'vi pham': ('xu ly vi pham', 'lan 1', 'lan 2', 'lan 3', 'nhac nho', 'kiem diem'),
    'vang mat': ('thoi gio lam viec', 'tu y vang mat', 'bao cap tren'),
    'hoc viec': ('tap nghe', 'khong thu hoc phi', '03 thang', 'thoa thuan'),
    'thu viec': ('thoi gian thu viec', '60 ngay', '30 ngay', '85%', 'huy bo thoa thuan', 'danh gia'),
    'luong thu viec': ('85%', 'thap hon 85%', 'thoa thuan'),
    'dieu hoa': ('25-27', 'nhiet do', 'tiet kiem dien', 'roi phong'),
    'nguoi cuoi cung': ('roi phong', 'kiem tra thiet bi', 'tu ket', 'cua so', 'khoa cua'),
    'hut thuoc': ('ve sinh', 'noi cam'),
    'bia ruou': ('tac phong', 'gio lam viec', 'uong bia'),
    'ruou bia': ('tac phong', 'gio lam viec', 'uong bia'),
    'qua dem': ('tac phong', 'tiep khach rieng', 'cap tren dong y'),
    'dau moi': ('ho tro', 'tadic', 'mr yen', 'ban quan tri'),
    'tadic': ('dau moi', 'cham cong', 'he thong it', 'base', 'nas', 'hop truc tuyen'),
    'cong tac': ('di cong tac', 'cong tac phi', 'luu tru', 'thue cho o', 'quyet toan', 'tam ung', '07 ngay'),
    'cong tac phi': ('luu tru', '150.000', '100.000', '50%', 'thue cho o', 'di lai', 'hoan ung'),
    'luu tru': ('150.000', '100.000', '50%', 'biet phai', 'nhan khoan', 'thu bay', 'chu nhat'),
    'khach san': ('thue cho o', '600.000', '400.000', '300.000', '2 nguoi/phong', 'phong rieng'),
    'thue phong': ('thue cho o', '600.000', '400.000', '300.000', 'le nguoi'),
    'cho o': ('thue cho o', '600.000', '400.000', '300.000', 'le nguoi'),
    'dat xe': ('xe cong ty', 'dieu dong', 'it nhat 01 ngay', 'dot xuat', 'lai xe', '3.000.000'),
    'xe cong ty': ('dat xe', 'dieu dong', 'it nhat 01 ngay', 'lai xe', 'lo phi'),
    'may bay': ('da nang tro vao', 'phuong tien', 'o to', 'xe khach', 'tau hoa'),
    'taxi': ('bat kha khang', 'tong giam doc', 'doan tu 03 nguoi', 'truong phong tro len'),
    'xe may': ('50.000', '150.000', 'di lai tai noi cong tac', 'hop dong thue'),
    'hoan ung': ('07 ngay', 'quyet toan', 'ban quan tri - tai chinh', 'cham quyet toan'),
    'quyet toan': ('07 ngay', 'ho so thanh toan', 'tiep khach', 'tang qua'),
    'tiep khach': ('du tru', 'tong giam doc phe duyet truoc'),
    'hieu luc': ('ban hanh nam 2026', 'nguyen tac ap dung', 'so tay', 'quy che'),
    'tom tat': ('pham vi', 'thoi gio lam viec', 'van hoa cong so', 'hoc viec', 'thu viec', 'cong tac', 'vi pham'),
}

_STOP_WORDS = frozenset({
    'la', 'gi', 'the', 'nao', 'co', 'duoc', 'khong', 'trong', 'cua', 'cho', 'toi', 'hoi',
    've', 'theo', 'noi', 'quy', 'cong', 'ty', 'va', 'hay', 'hoac', 'khi', 'ai',
    'nhu', 'sao', 'thi', 'may', 'bao', 'nhieu', 'can', 'lam', 'de', 'voi', 'cac', 'nhung',
})


def sanitize_reference_text(val):
    """Strip executable HTML/script tags, embedded injection directives, and control characters from stored policy content."""
    text = str(val or '').replace('\x00', '')
    text = _SCRIPT_TAG_RE.sub('', text)
    text = _HTML_TAG_RE.sub('', text)
    text = _INJECTION_LINE_RE.sub('', text)
    text = re.sub(r'\bon[a-z0-9_]+\s*=', 'on_attr=', text, flags=re.I)
    return text.strip()


def validate_document_bytes_not_html(raw_bytes):
    """Reject HTML login/preview/permission responses masquerading as real documents."""
    if not raw_bytes:
        raise ValidationError(_('Tệp tài liệu trống; không thể nhập nguồn kiến thức.'))
    probe = raw_bytes[:2048].lstrip().lower()
    if any(marker in probe for marker in _HTML_PROBE_MARKERS):
        raise ValidationError(_(
            'Tệp nhận được là trang HTML xem trước/đăng nhập/báo thiếu quyền, '
            'không phải tệp tài liệu hợp lệ; hệ thống từ chối lưu làm nội quy.',
        ))


def parse_structured_markdown_sections(raw_text):
    """Split clean Markdown/structured text into ordered section dicts without losing tables or exceptions."""
    text = sanitize_reference_text(raw_text).replace('\r\n', '\n')
    lines = text.split('\n')
    sections = []
    cur_part = ''
    cur_code = 'Mục 1'
    cur_title = 'Nội dung tài liệu'
    cur_page = 1
    buf = []

    def flush():
        body = '\n'.join(buf).strip()
        if not body:
            return
        exc_lines = [
            ln.strip() for ln in body.split('\n')
            if any(k in fold_text(ln) for k in ('ngoai le', 'khong ap dung', 'tru ', 'neu chua', 'bat kha khang', 'chi ', 'luu y'))
        ]
        sections.append({
            'sequence': (len(sections) + 1) * 10,
            'chunk_uid': f"{re.sub(r'[^A-Za-z0-9.]+', '-', fold_text(cur_code)).strip('-') or 'SEC'}-{len(sections) + 1}",
            'part_title': cur_part,
            'section_code': cur_code,
            'title': cur_title,
            'page_number': cur_page,
            'page_label': f'Trang {cur_page}',
            'content': body,
            'exceptions_text': '\n'.join(exc_lines[:6]),
        })

    for line in lines:
        s = line.strip()
        m_page = re.match(r'^<!--\s*page:\s*(\d+)\s*-->$', s, re.I)
        if m_page:
            cur_page = max(1, int(m_page.group(1)))
            continue
        if s.startswith('# ') and not s.startswith('## '):
            flush()
            buf.clear()
            cur_part = s[2:].strip()
            continue
        if s.startswith(('## ', '### ')):
            flush()
            buf.clear()
            heading = s.lstrip('#').strip()
            m_sec = re.match(r'^((?:Mục|Điều|Phần)\s*\d+(?:\.\d+)?|\d+(?:\.\d+)?)\s*[:.\-–]?\s*(.*)$', heading, re.I)
            if m_sec and m_sec.group(2):
                code_raw = m_sec.group(1).strip()
                cur_code = code_raw if re.match(r'^(?:Mục|Điều|Phần)', code_raw, re.I) else f'Mục {code_raw}'
                cur_title = m_sec.group(2).strip()
            else:
                cur_code = f'Mục {len(sections) + 1}'
                cur_title = heading
            continue
        buf.append(line)
    flush()
    return sections


class TpAiKnowledgeDoc(models.Model):
    _name = 'tp.ai.knowledge.doc'
    _table = 'tp_tai_lieu_kien_thuc_tro_ly_ai'
    _description = 'Tài liệu nguồn kiến thức nội bộ cho Trợ lý AI TPD Holding'
    _order = 'is_current desc, version_number desc, id desc'
    _check_company_auto = True

    name = fields.Char('Tên tài liệu', required=True)
    code = fields.Char('Mã tài liệu', required=True, index=True, default='TP-NQ-2026')
    company_id = fields.Many2one('res.company', 'Công ty', required=True, index=True, default=lambda self: self.env.company, ondelete='cascade')
    doc_type = fields.Selection([
        ('work_regulation', 'Nội quy làm việc'),
        ('policy', 'Quy chế / Chính sách'),
        ('handbook', 'Sổ tay hướng dẫn'),
    ], string='Loại tài liệu', default='work_regulation', required=True)

    version = fields.Char('Phiên bản', required=True, default='Ban hành năm 2026')
    version_number = fields.Integer('Số thứ tự phiên bản', required=True, default=1)
    is_current = fields.Boolean('Bản hiện hành', default=True, index=True)
    state = fields.Selection([
        ('draft', 'Bản nháp'),
        ('published', 'Đang xuất bản'),
        ('superseded', 'Đã thay thế (lịch sử)'),
        ('archived', 'Ngừng sử dụng'),
    ], string='Trạng thái', default='draft', required=True, index=True)
    visibility_scope = fields.Selection([
        ('company_ai', 'Công khai nội bộ cho người dùng AI trong phạm vi công ty'),
        ('admin_only', 'Chỉ quản trị hệ thống'),
    ], string='Đối tượng được đọc', default='company_ai', required=True, index=True)

    approval_basis_state = fields.Selection([
        ('handbook_no_effective_date', 'Ban hành theo năm trên bìa — chưa ghi ngày hiệu lực cụ thể / số quyết định trong văn bản'),
        ('verified_effective_date', 'Có ngày ban hành / hiệu lực xác định trong văn bản'),
        ('unconfirmed', 'Chưa xác nhận hiệu lực'),
    ], string='Tình trạng hiệu lực', default='handbook_no_effective_date', required=True)
    issued_year = fields.Char('Năm ban hành ghi trên tài liệu')
    effective_date = fields.Date('Ngày hiệu lực (chỉ điền khi tài liệu ghi rõ)')
    approval_decision_ref = fields.Char('Số quyết định / căn cứ ban hành')
    disclaimer_note = fields.Text(
        'Lưu ý áp dụng từ tài liệu',
        default='Sổ tay tóm tắt để tra cứu nhanh, không thay thế quy chế/quy định/quy trình/quyết định được Công ty ban hành.',
    )

    source_kind = fields.Selection([
        ('google_drive', 'Google Drive'),
        ('upload', 'Tải lên trực tiếp'),
    ], string='Kiểu nguồn', default='google_drive', required=True)
    source_file_id = fields.Char('ID nguồn Google Drive', index=True)
    source_url = fields.Char('URL nguồn')
    source_filename = fields.Char('Tên tệp gốc')
    source_mimetype = fields.Char('Loại tệp (MIME)', default='application/pdf')
    source_file_size = fields.Integer('Kích thước tệp (bytes)')
    page_count = fields.Integer('Số trang')
    checksum_sha256 = fields.Char('Checksum SHA256', index=True)
    source_attachment_id = fields.Many2one('ir.attachment', 'Tệp gốc đính kèm (Filestore)', ondelete='set null')
    upload_file = fields.Binary('Tải lên tệp mới (PDF/MD/TXT)', attachment=False)
    upload_filename = fields.Char('Tên tệp tải lên')

    extraction_status = fields.Selection([
        ('pending', 'Chờ trích xuất'),
        ('verified', 'Đã trích xuất & đối chiếu đủ'),
        ('partial_warning', 'Có đoạn OCR chưa rõ cần kiểm tra'),
        ('error', 'Lỗi trích xuất'),
    ], string='Tình trạng trích xuất', default='pending', required=True)
    extraction_notes = fields.Text('Ghi chú trích xuất / đoạn cần kiểm tra')

    ingested_at = fields.Datetime('Thời điểm nhập / cập nhật', default=fields.Datetime.now)
    ingested_by_id = fields.Many2one('res.users', 'Người nhập', default=lambda self: self.env.user, ondelete='set null')
    published_at = fields.Datetime('Thời điểm xuất bản')
    published_by_id = fields.Many2one('res.users', 'Người xuất bản', ondelete='set null')
    superseded_at = fields.Datetime('Thời điểm thay thế')

    chunk_ids = fields.One2many('tp.ai.knowledge.chunk', 'doc_id', string='Các mục / đoạn chỉ mục')
    chunk_count = fields.Integer('Số đoạn đã lập chỉ mục', compute='_compute_chunk_count', store=True)

    _unique_company_code_version = models.Constraint(
        'UNIQUE(company_id, code, version_number)',
        'Mỗi mã tài liệu và số thứ tự phiên bản trong cùng công ty phải là duy nhất.',
    )

    @api.depends('chunk_ids')
    def _compute_chunk_count(self):
        for rec in self:
            rec.chunk_count = len(rec.chunk_ids)

    @api.model
    def _tp_can_manage_knowledge(self, company=None):
        company = company or self.env.company
        user = self.env.user
        if self.env.su:
            return True
        if is_live_admin_user(user, company=company):
            return True
        return bool(not user.share and user.has_group('hr.group_hr_manager'))

    @api.model
    def _tp_check_manage(self, company=None):
        if not self._tp_can_manage_knowledge(company=company):
            raise AccessError(_('Chỉ quản trị hệ thống hoặc quản lý nhân sự được phép nhập, chỉnh sửa hoặc xuất bản nguồn kiến thức nội bộ.'))

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and self.env.context.get('_tp_knowledge_internal') is not _INTERNAL_WRITE:
            for vals in vals_list:
                comp = self.env['res.company'].browse(vals.get('company_id') or self.env.company.id)
                self._tp_check_manage(comp)
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and self.env.context.get('_tp_knowledge_internal') is not _INTERNAL_WRITE:
            for rec in self:
                self._tp_check_manage(rec.company_id)
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            for rec in self:
                self._tp_check_manage(rec.company_id)
                if rec.state == 'published':
                    raise ValidationError(_('Không xóa trực tiếp tài liệu đang xuất bản; hãy chuyển sang Ngừng sử dụng để giữ lịch sử.'))
        return super().unlink()

    def _tp_effective_summary_label(self):
        self.ensure_one()
        if self.effective_date:
            base = f"Hiệu lực từ {self.effective_date:%d/%m/%Y}"
            return f"{base} ({self.approval_decision_ref})" if self.approval_decision_ref else base
        if self.issued_year:
            return f"Ban hành năm {self.issued_year} (tài liệu chưa ghi ngày hiệu lực cụ thể / số quyết định)"
        return "Chưa xác định ngày hiệu lực cụ thể trong tài liệu"

    def _tp_store_file_attachment(self, raw_bytes, filename, mimetype):
        self.ensure_one()
        validate_document_bytes_not_html(raw_bytes)
        att_vals = {
            'name': filename or self.source_filename or f'{self.code}.pdf',
            'raw': raw_bytes,
            'mimetype': mimetype or 'application/pdf',
            'res_model': 'tp.ai.knowledge.doc',
            'res_id': self.id,
            'company_id': self.company_id.id,
            'public': False,
        }
        att = self.env['ir.attachment'].sudo().create(att_vals)
        self.sudo().with_context(_tp_knowledge_internal=_INTERNAL_WRITE).write({
            'source_attachment_id': att.id,
            'source_filename': att.name,
            'source_mimetype': att.mimetype,
            'source_file_size': len(raw_bytes),
            'checksum_sha256': hashlib.sha256(raw_bytes).hexdigest(),
            'ingested_at': fields.Datetime.now(),
        })
        return att

    @api.model
    def tp_ingest_document(
        self,
        *,
        name,
        code,
        raw_bytes,
        filename,
        mimetype='application/pdf',
        source_kind='upload',
        source_file_id='',
        source_url='',
        version='Ban hành năm 2026',
        doc_type='work_regulation',
        visibility_scope='company_ai',
        issued_year='',
        effective_date=False,
        approval_decision_ref='',
        approval_basis_state='handbook_no_effective_date',
        page_count=0,
        sections=None,
        extraction_status='verified',
        extraction_notes='',
        publish=True,
        company=None,
    ):
        """Idempotent ingestion preserving older versions and atomically superseding on publish."""
        company = company or self.env.company
        self._tp_check_manage(company)
        validate_document_bytes_not_html(raw_bytes)
        checksum = hashlib.sha256(raw_bytes).hexdigest()

        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [_DOC_LOCK_NS, company.id])
        existing_same = self.sudo().search([
            ('company_id', '=', company.id),
            ('code', '=', code),
            ('checksum_sha256', '=', checksum),
            ('state', '!=', 'archived'),
        ], order='version_number desc, id desc', limit=1)

        if existing_same:
            # Exact same source checksum -> idempotent: do not duplicate document or chunks!
            if publish and existing_same.state != 'published':
                existing_same.action_publish()
            return {'status': 'unchanged', 'doc': existing_same.with_env(self.env), 'created': False}

        # Parse sections automatically from text/MD or PyPDF2 text if structured sections weren't pre-supplied
        parsed_sections = list(sections or [])
        resolved_status = extraction_status
        resolved_notes = extraction_notes or ''
        resolved_pages = int(page_count or 0)
        if not parsed_sections:
            parsed_sections, resolved_pages, auto_status, auto_notes = self._tp_extract_sections_from_bytes(raw_bytes, filename, mimetype)
            if not sections:
                resolved_status = auto_status
                resolved_notes = auto_notes or resolved_notes

        if effective_date and approval_basis_state == 'handbook_no_effective_date':
            approval_basis_state = 'verified_effective_date'

        max_ver = max(self.sudo().search([('company_id', '=', company.id), ('code', '=', code)]).mapped('version_number') or [0])
        next_ver_num = max_ver + 1
        doc = self.sudo().with_context(_tp_knowledge_internal=_INTERNAL_WRITE).create({
            'name': sanitize_reference_text(name),
            'code': code,
            'company_id': company.id,
            'doc_type': doc_type,
            'version': sanitize_reference_text(version),
            'version_number': next_ver_num,
            'is_current': False,
            'state': 'draft',
            'visibility_scope': visibility_scope,
            'approval_basis_state': approval_basis_state,
            'issued_year': str(issued_year or ''),
            'effective_date': effective_date or False,
            'approval_decision_ref': sanitize_reference_text(approval_decision_ref or ''),
            'source_kind': source_kind,
            'source_file_id': str(source_file_id or ''),
            'source_url': str(source_url or ''),
            'page_count': resolved_pages,
            'extraction_status': resolved_status,
            'extraction_notes': resolved_notes,
            'ingested_by_id': self.env.uid,
            'ingested_at': fields.Datetime.now(),
        })
        doc._tp_store_file_attachment(raw_bytes, filename, mimetype)
        if parsed_sections:
            chunk_vals = []
            for idx, sec in enumerate(parsed_sections, 1):
                chunk_vals.append({
                    'doc_id': doc.id,
                    'sequence': int(sec.get('sequence') or idx * 10),
                    'chunk_uid': str(sec.get('chunk_uid') or f'{code}-SEC-{idx}'),
                    'part_title': sanitize_reference_text(sec.get('part_title') or ''),
                    'section_code': sanitize_reference_text(sec.get('section_code') or f'Mục {idx}'),
                    'title': sanitize_reference_text(sec.get('title') or doc.name),
                    'page_number': int(sec.get('page_number') or 1),
                    'page_label': sanitize_reference_text(sec.get('page_label') or f"Trang {int(sec.get('page_number') or 1)}"),
                    'content': sanitize_reference_text(sec.get('content') or ''),
                    'exceptions_text': sanitize_reference_text(sec.get('exceptions_text') or ''),
                    'cross_refs': sanitize_reference_text(sec.get('cross_refs') or ''),
                    'search_keywords': sanitize_reference_text(sec.get('search_keywords') or ''),
                    'ocr_uncertain': bool(sec.get('ocr_uncertain')),
                    'ocr_note': sanitize_reference_text(sec.get('ocr_note') or ''),
                })
            self.env['tp.ai.knowledge.chunk'].sudo().with_context(_tp_knowledge_internal=_INTERNAL_WRITE).create(chunk_vals)

        if publish:
            doc.action_publish()
        return {'status': 'created', 'doc': doc.with_env(self.env), 'created': True}

    @api.model
    def _tp_extract_sections_from_bytes(self, raw_bytes, filename, mimetype):
        """Extract text cleanly from UTF-8 Markdown/text or selectable-text PDF via PyPDF2."""
        fname = (filename or '').lower()
        is_pdf = 'pdf' in (mimetype or '').lower() or fname.endswith('.pdf') or raw_bytes[:5] == b'%PDF-'
        if is_pdf:
            if PyPDF2 is None:
                return [], 0, 'error', 'Thiếu thư viện đọc PDF trên máy chủ.'
            try:
                reader = PyPDF2.PdfReader(io.BytesIO(raw_bytes))
                page_cnt = len(reader.pages)
                page_texts = []
                for p_idx, page in enumerate(reader.pages, 1):
                    txt = sanitize_reference_text(page.extract_text() or '')
                    if txt:
                        page_texts.append((p_idx, txt))
            except Exception as exc:
                raise ValidationError(_('Tệp PDF không đọc được hoặc bị lỗi định dạng: %s', exc)) from exc
            total_chars = sum(len(t) for _, t in page_texts)
            if total_chars < max(120, page_cnt * 40):
                return (
                    [{
                        'sequence': 10,
                        'chunk_uid': 'SCAN-OCR-REVIEW',
                        'section_code': 'Toàn văn bản scan',
                        'title': 'Tài liệu PDF dạng ảnh quét (cần rà soát trích xuất cấu trúc)',
                        'page_number': 1,
                        'page_label': f'Trang 1–{page_cnt}' if page_cnt > 1 else 'Trang 1',
                        'content': '\n\n'.join(f'[Trang {p}] {t}' for p, t in page_texts) or 'Tệp PDF dạng ảnh quét chưa có lớp text đầy đủ; cần đối chiếu bản trích xuất đã xác minh.',
                        'ocr_uncertain': True,
                        'ocr_note': 'PDF có lớp text ít hoặc là ảnh scan; chưa tự đoán nội dung/con số.',
                    }],
                    page_cnt,
                    'partial_warning',
                    f'Tài liệu PDF ({page_cnt} trang) có lớp văn bản hạn chế ({total_chars} ký tự), cần trích xuất/đối chiếu bản scan trước khi dùng cho AI.',
                )
            sections = []
            for p_idx, txt in page_texts:
                sections.append({
                    'sequence': p_idx * 10,
                    'chunk_uid': f'PAGE-{p_idx}',
                    'section_code': f'Trang {p_idx}',
                    'title': f'Nội dung trang {p_idx}',
                    'page_number': p_idx,
                    'page_label': f'Trang {p_idx}',
                    'content': txt,
                })
            return sections, page_cnt, 'verified', ''

        try:
            text_val = raw_bytes.decode('utf-8')
        except UnicodeDecodeError as exc:
            raise ValidationError(_('Chỉ hỗ trợ tệp PDF hoặc văn bản UTF-8 (.md/.txt): %s', exc)) from exc
        if fname.endswith('.json'):
            data = json.loads(text_val)
            secs = data.get('sections') if isinstance(data, dict) else (data if isinstance(data, list) else [])
            return secs, int(data.get('page_count') or 1) if isinstance(data, dict) else 1, 'verified', ''
        sections = parse_structured_markdown_sections(text_val)
        return sections, max([s.get('page_number', 1) for s in sections] or [1]), 'verified', ''

    def action_reparse_upload(self):
        self._tp_check_manage()
        for rec in self:
            if not rec.upload_file:
                raise ValidationError(_('Vui lòng chọn tệp tải lên (upload_file) trước khi nạp lại.'))
            raw = base64.b64decode(rec.upload_file)
            validate_document_bytes_not_html(raw)
            fname = rec.upload_filename or rec.source_filename or f'{rec.code}.pdf'
            mimetype = 'application/pdf' if fname.lower().endswith('.pdf') or raw[:5] == b'%PDF-' else 'text/markdown'
            res = self.tp_ingest_document(
                name=rec.name,
                code=rec.code,
                raw_bytes=raw,
                filename=fname,
                mimetype=mimetype,
                source_kind='upload',
                version=rec.version,
                doc_type=rec.doc_type,
                visibility_scope=rec.visibility_scope,
                issued_year=rec.issued_year,
                effective_date=rec.effective_date,
                approval_decision_ref=rec.approval_decision_ref,
                approval_basis_state=rec.approval_basis_state,
                publish=(rec.state == 'published'),
                company=rec.company_id,
            )
            rec.sudo().with_context(_tp_knowledge_internal=_INTERNAL_WRITE).write({'upload_file': False, 'upload_filename': False})
            return {
                'type': 'ir.actions.act_window',
                'res_model': 'tp.ai.knowledge.doc',
                'res_id': res['doc'].id,
                'view_mode': 'form',
                'target': 'current',
            }
        return True

    def action_publish(self):
        for rec in self:
            self._tp_check_manage(rec.company_id)
            if not rec.chunk_ids:
                raise ValidationError(_('Tài liệu chưa có đoạn nội dung nào được lập chỉ mục nên chưa thể xuất bản cho AI.'))
            self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [_DOC_LOCK_NS, rec.company_id.id])
            older = self.sudo().search([
                ('company_id', '=', rec.company_id.id),
                ('code', '=', rec.code),
                ('id', '!=', rec.id),
                ('state', '=', 'published'),
            ])
            now = fields.Datetime.now()
            if older:
                older.with_context(_tp_knowledge_internal=_INTERNAL_WRITE).write({
                    'state': 'superseded',
                    'is_current': False,
                    'superseded_at': now,
                })
            rec.sudo().with_context(_tp_knowledge_internal=_INTERNAL_WRITE).write({
                'state': 'published',
                'is_current': True,
                'published_at': now,
                'published_by_id': self.env.uid,
            })
        return True

    def action_archive_doc(self):
        for rec in self:
            self._tp_check_manage(rec.company_id)
            rec.sudo().with_context(_tp_knowledge_internal=_INTERNAL_WRITE).write({
                'state': 'archived',
                'is_current': False,
            })
        return True

    def action_open_file(self):
        self.ensure_one()
        self.check_access('read')
        if not self.source_attachment_id:
            raise ValidationError(_('Tài liệu chưa có tệp gốc đính kèm trong hệ thống.'))
        return {
            'type': 'ir.actions.act_url',
            'url': f'/tp_enterprise_ops/knowledge/doc/{self.id}/file',
            'target': 'new',
        }

    @api.model
    def tp_knowledge_admin_summary(self):
        """Return compact metadata summary of knowledge sources strictly for authorized admins/HR."""
        company = self.env.company
        self._tp_check_manage(company)
        docs = self.sudo(False).search([('company_id', '=', company.id)], order='is_current desc, id desc', limit=20)
        state_labels = dict(self._fields['state'].selection)
        vis_labels = dict(self._fields['visibility_scope'].selection)
        ext_labels = dict(self._fields['extraction_status'].selection)
        return [
            {
                'id': d.id,
                'name': d.name,
                'code': d.code,
                'version': d.version,
                'source': d.source_url or d.source_filename or d.source_kind,
                'state': d.state,
                'state_label': state_labels.get(d.state, d.state),
                'visibility_label': vis_labels.get(d.visibility_scope, d.visibility_scope),
                'updated_at': d.ingested_at.strftime('%d/%m/%Y %H:%M') if d.ingested_at else '',
                'extraction_label': ext_labels.get(d.extraction_status, d.extraction_status),
                'chunk_count': d.chunk_count,
                'warnings': d.extraction_notes or '',
                'is_current': bool(d.is_current),
            }
            for d in docs
        ]


class TpAiKnowledgeChunk(models.Model):
    _name = 'tp.ai.knowledge.chunk'
    _table = 'tp_muc_kien_thuc_tro_ly_ai'
    _description = 'Điều / Mục kiến thức nội bộ cho Trợ lý AI TPD Holding'
    _order = 'doc_id desc, sequence asc, id asc'
    _check_company_auto = True

    doc_id = fields.Many2one('tp.ai.knowledge.doc', 'Tài liệu', required=True, index=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', related='doc_id.company_id', store=True, index=True)
    sequence = fields.Integer('Thứ tự', default=10, index=True)
    chunk_uid = fields.Char('Định danh đoạn', required=True, index=True)
    part_title = fields.Char('Phần / Chương')
    section_code = fields.Char('Điều / Mục', required=True, index=True)
    title = fields.Char('Tiêu đề', required=True)
    page_number = fields.Integer('Trang số', default=1)
    page_label = fields.Char('Vị trí trang', default='Trang 1')
    content = fields.Text('Nội dung gốc', required=True)
    exceptions_text = fields.Text('Điều kiện & Ngoại lệ liên quan')
    cross_refs = fields.Char('Tham chiếu liên quan')
    search_keywords = fields.Text('Từ khóa / Đồng nghĩa hỗ trợ tra cứu')
    search_folded = fields.Text('Chỉ mục không dấu', compute='_compute_search_folded', store=True)
    ocr_uncertain = fields.Boolean('Đoạn OCR chưa rõ cần kiểm tra', default=False)
    ocr_note = fields.Char('Ghi chú OCR')

    # Helpful readonly related fields for the native section popup viewer
    doc_name = fields.Char('Tên tài liệu', related='doc_id.name', readonly=True)
    doc_version = fields.Char('Phiên bản tài liệu', related='doc_id.version', readonly=True)
    doc_state = fields.Selection(string='Trạng thái tài liệu', related='doc_id.state', readonly=True)
    effective_summary = fields.Char('Hiệu lực ghi nhận', compute='_compute_effective_summary')

    @api.depends('part_title', 'section_code', 'title', 'content', 'exceptions_text', 'cross_refs', 'search_keywords')
    def _compute_search_folded(self):
        for rec in self:
            rec.search_folded = fold_text(' '.join(
                p for p in (rec.part_title, rec.section_code, rec.title, rec.content, rec.exceptions_text, rec.cross_refs, rec.search_keywords)
                if p
            ))

    @api.depends('doc_id.effective_date', 'doc_id.issued_year', 'doc_id.approval_decision_ref')
    def _compute_effective_summary(self):
        for rec in self:
            rec.effective_summary = rec.doc_id._tp_effective_summary_label() if rec.doc_id else ''

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su and self.env.context.get('_tp_knowledge_internal') is not _INTERNAL_WRITE:
            for vals in vals_list:
                doc = self.env['tp.ai.knowledge.doc'].browse(vals.get('doc_id'))
                self.env['tp.ai.knowledge.doc']._tp_check_manage(doc.company_id if doc else self.env.company)
        return super().create(vals_list)

    def write(self, vals):
        if not self.env.su and self.env.context.get('_tp_knowledge_internal') is not _INTERNAL_WRITE:
            for rec in self:
                self.env['tp.ai.knowledge.doc']._tp_check_manage(rec.company_id)
        return super().write(vals)

    def unlink(self):
        if not self.env.su:
            for rec in self:
                self.env['tp.ai.knowledge.doc']._tp_check_manage(rec.company_id)
        return super().unlink()

    def action_open_source_pdf(self):
        self.ensure_one()
        self.check_access('read')
        return self.doc_id.action_open_file()

    @api.model
    def tp_search_regulations(self, query='', topic='', section_code='', effective_on='', include_all_sections=False, limit=6):
        """Search company-readable published regulations with Vietnamese diacritic/synonym support."""
        company = self.env.company
        Doc = self.env['tp.ai.knowledge.doc'].sudo(False)
        Chunk = self.sudo(False)
        Doc.check_access('read')
        Chunk.check_access('read')

        doc_dom = [
            ('company_id', '=', company.id),
            ('state', '=', 'published'),
            ('visibility_scope', '=', 'company_ai'),
        ]
        # Admins can inspect current/published docs; when querying history specifically with effective_on:
        historical_mode = False
        if effective_on:
            # Allow checking historical superseded version only if caller explicitly passes a reference date before current effective_date
            all_pub_or_old = Doc.search([('company_id', '=', company.id), ('visibility_scope', '=', 'company_ai'), ('state', 'in', ('published', 'superseded'))], order='version_number desc')
            docs = all_pub_or_old.filtered(lambda d: d.is_current or d.state == 'published')
            if not docs:
                docs = all_pub_or_old[:1]
            historical_mode = bool(docs and not docs[0].is_current)
        else:
            docs = Doc.search(doc_dom + [('is_current', '=', True)], order='version_number desc, id desc')
            if not docs:
                docs = Doc.search(doc_dom, order='version_number desc, id desc')

        if not docs:
            return {
                'has_source': False,
                'docs': [],
                'matches': [],
                'message': 'Hiện chưa có tài liệu Nội quy làm việc nào được xuất bản trong hệ thống cho công ty hiện tại.',
            }

        all_chunks = Chunk.search([('doc_id', 'in', docs.ids)], order='sequence asc, id asc')
        q_raw = ' '.join(p for p in (query, topic, section_code) if p).strip()
        q_fold = fold_text(q_raw)
        sec_req = fold_text(section_code or '')

        if include_all_sections:
            selected = all_chunks[:max(1, min(30, int(limit or 24)))]
            return {
                'has_source': True,
                'historical_mode': historical_mode,
                'docs': [self._tp_serialize_doc_meta(d) for d in docs],
                'matches': [self._tp_serialize_chunk(c, score=100) for c in selected],
                'total_sections': len(all_chunks),
            }

        # Expand query tokens + Vietnamese synonyms
        tokens = [t for t in re.findall(r'[a-z0-9]+(?:\.[0-9]+)?', q_fold) if len(t) >= 2 and t not in _STOP_WORDS]
        expanded = set(tokens)
        for phrase, syns in _POLICY_SYNONYMS.items():
            if phrase in q_fold:
                for syn in syns:
                    expanded.add(fold_text(syn))
                    for st in fold_text(syn).split():
                        if len(st) >= 2 and st not in _STOP_WORDS:
                            expanded.add(st)

        # Detect explicit section numbers like 12.1, 6.2, muc 13, dieu 4
        explicit_nums = re.findall(r'\b\d+(?:\.\d+)?\b', q_fold)

        scored = []
        for c in all_chunks:
            hay = c.search_folded or ''
            title_fold = fold_text(f'{c.part_title or ""} {c.section_code or ""} {c.title or ""}')
            kw_fold = fold_text(c.search_keywords or '')
            score = 0.0

            if sec_req and (sec_req in fold_text(c.section_code or '') or sec_req in fold_text(c.title or '')):
                score += 90.0
            for num in explicit_nums:
                if re.search(rf'\b{re.escape(num)}\b', fold_text(c.section_code or '')):
                    score += 70.0
                elif re.search(rf'\b{re.escape(num)}\b', hay):
                    score += 12.0

            for tok in tokens:
                if tok in title_fold:
                    score += 16.0
                elif tok in kw_fold:
                    score += 11.0
                elif tok in hay:
                    score += 5.0

            for syn_phrase in expanded:
                if ' ' in syn_phrase and syn_phrase in hay:
                    score += 14.0
                elif syn_phrase in kw_fold:
                    score += 7.0
                elif syn_phrase in hay:
                    score += 2.5

            if score > 0:
                scored.append((score, c))

        scored.sort(key=lambda item: (-item[0], item[1].sequence, item[1].id))
        top_n = [item for item in scored[:max(1, min(10, int(limit or 5)))] if item[0] >= 5.0]

        # Resolve lightweight cross-references (e.g. Phần B referencing Phần A) cleanly
        matched_ids = {c.id for _, c in top_n}
        cross_ref_chunks = []
        for _score, c in top_n[:3]:
            if c.cross_refs:
                ref_needle = fold_text(c.cross_refs)
                for candidate in all_chunks:
                    if candidate.id not in matched_ids and fold_text(candidate.section_code or '') in ref_needle:
                        matched_ids.add(candidate.id)
                        cross_ref_chunks.append(self._tp_serialize_chunk(candidate, score=4.0, is_cross_ref=True))
                        break

        return {
            'has_source': True,
            'historical_mode': historical_mode,
            'docs': [self._tp_serialize_doc_meta(d) for d in docs],
            'matches': [self._tp_serialize_chunk(c, score=round(sc, 1)) for sc, c in top_n],
            'cross_references': cross_ref_chunks[:2],
            'total_sections': len(all_chunks),
        }

    @api.model
    def _tp_serialize_doc_meta(self, doc):
        return {
            'id': doc.id,
            'name': doc.name,
            'code': doc.code,
            'version': doc.version,
            'version_number': doc.version_number,
            'is_current': bool(doc.is_current),
            'state': doc.state,
            'effective_date': doc.effective_date.strftime('%d/%m/%Y') if doc.effective_date else '',
            'approval_basis_state': doc.approval_basis_state,
            'effective_summary': doc._tp_effective_summary_label(),
            'issued_year': doc.issued_year or '',
            'page_count': doc.page_count,
            'source_filename': doc.source_filename or '',
            'checksum_sha256': doc.checksum_sha256 or '',
            'disclaimer_note': doc.disclaimer_note or '',
            'extraction_status': doc.extraction_status,
            'extraction_notes': doc.extraction_notes or '',
        }

    @api.model
    def _tp_serialize_chunk(self, chunk, *, score=0.0, is_cross_ref=False):
        return {
            'id': chunk.id,
            'doc_id': chunk.doc_id.id,
            'doc_name': chunk.doc_id.name,
            'doc_version': chunk.doc_id.version,
            'effective_summary': chunk.effective_summary,
            'chunk_uid': chunk.chunk_uid,
            'part_title': chunk.part_title or '',
            'section_code': chunk.section_code,
            'title': chunk.title,
            'page_number': chunk.page_number,
            'page_label': chunk.page_label,
            'content': chunk.content,
            'exceptions_text': chunk.exceptions_text or '',
            'cross_refs': chunk.cross_refs or '',
            'ocr_uncertain': bool(chunk.ocr_uncertain),
            'ocr_note': chunk.ocr_note or '',
            'score': score,
            'is_cross_ref': is_cross_ref,
        }
