"""Read-only KH-KD Excel partner importer with provenance, idempotency and batch rollback.

Never runs from install/upgrade hooks. Designed to be executed explicitly via
dry-run preview first and then apply (CLI runner ``scripts/tp_partner_import.py``
or manager RPC), targeting ``res.partner`` directly without a parallel model.
"""
from collections import defaultdict
import base64
import hashlib
import html
import io
import json
import os
import re
import unicodedata

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError

from .partner_role import ROLE_CUSTOMER, ROLE_INVESTOR, ROLE_SUBCONTRACTOR
from .res_partner import DIRECTORY_CONTEXT, directory_domain

# PostgreSQL transaction advisory lock key preventing concurrent import/rollback runs.
IMPORT_ADVISORY_LOCK_ID = 78246101

try:
    import openpyxl
except ImportError:  # pragma: no cover - declared in manifest external_dependencies
    openpyxl = None

EXCEL_ERROR_TOKENS = frozenset({
    "#REF!", "#NAME?", "#VALUE!", "#N/A", "#DIV/0!", "#NUM!", "#NULL!", "#GETTING_DATA",
})

# Exact mapping from KH-KD Excel specialty phrases to tp.partner.specialty names.
SPECIALTY_CATALOG = (
    ("Khảo sát", 4, 10),
    ("Thiết kế", 2, 20),
    ("Thẩm tra", 10, 30),
    ("Giám sát", 3, 40),
    ("Tư vấn QLDA", 9, 50),
    ("Thí nghiệm", 7, 60),
    ("Kiểm định", 6, 70),
    ("BIM", 11, 80),
    ("Dự toán", 8, 90),
)

SPECIALTY_RULES = (
    ("thí nghiệm", "Thí nghiệm"),
    ("kiểm định", "Kiểm định"),
    ("thẩm tra", "Thẩm tra"),
    ("giám sát", "Giám sát"),
    ("qlda", "Tư vấn QLDA"),
    ("quản lý dự án", "Tư vấn QLDA"),
    ("bim", "BIM"),
    ("dự toán", "Dự toán"),
    ("thiết kế", "Thiết kế"),
    ("kết cấu", "Thiết kế"),
    ("lập dự án", "Thiết kế"),
    ("bcnckt", "Thiết kế"),
    ("khảo sát", "Khảo sát"),
    ("khoan đc", "Khảo sát"),
    ("ksđc", "Khảo sát"),
    ("cắm cọc", "Khảo sát"),
    ("thủy văn", "Khảo sát"),
    ("mỏ vật liệu", "Khảo sát"),
)

ORG_STRONG_PATTERNS = (
    r"\bcty\b",
    r"\bcông\s+ty\b",
    r"\bctcp\b",
    r"\btnhh\b",
    r"\bmtv\b",
    r"\btrung\s+tâm\b",
    r"^tt\s+",
    r"\bviện\b",
    r"\btrường\s+(?:đại\s+học|cao\s+đẳng|đh|cđ|gtvt|xd)\b",
    r"\bnhóm\b",
    r"\bđội\b",
    r"\bban\s+quản\s+lý\b",
    r"\bbqlda\b",
    r"\bchi\s+nhánh\b",
    r"\btổng\s+công\s+ty\b",
    r"\btổng\s+cty\b",
    r"\blas[-\s]*xd\b",
    r"\blas[-\s]*\d+\b",
    r"\btư\s+vấn\b",
    r"\btvđtxd\b",
    r"\btvkđxd\b",
    r"\bhtx\b",
    r"\bhợp\s+tác\s+xã\b",
    r"\bdoanh\s+nghiệp\b",
    r"\bdntn\b",
    r"\bxí\s+nghiệp\b",
    r"\bphân\s+viện\b",
    r"\btecno\d*\b",
    r"\btafco\b",
    r"\bhytoco\b",
    r"\bheco\b",
    r"\btricc?\b",
    r"\busco\b",
    r"\bdelta\b",
    r"\bmitc\b",
)

ORG_STRONG_RE = re.compile("|".join(ORG_STRONG_PATTERNS), re.IGNORECASE)
PHONE_CANDIDATE_RE = re.compile(r"(?:\+?84|0)[\d\s.\-]{7,14}\d")
PURE_PHONE_RE = re.compile(r"^\s*(?:(?:\+?84|0)[\d\s.\-]{7,14}\d)(?:\s*[/,;]\s*(?:\+?84|0)[\d\s.\-]{7,14}\d)*\s*$")


def _clean_text(value):
    """Normalize whitespace while preserving Vietnamese characters and meaningful newlines."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    text = str(value).replace("\r\n", "\n").replace("\r", "\n")
    lines = [re.sub(r"[ \t]+", " ", line).strip() for line in text.split("\n")]
    return "\n".join(line for line in lines if line).strip()


def _norm_key(text):
    """Case-insensitive, whitespace-normalized key preserving Vietnamese diacritics."""
    return re.sub(r"\s+", " ", (text or "").strip()).casefold()


def _fold_ascii(text):
    """Diacritic-folded lowercase key for internal-identity safety checks only."""
    cleaned = _norm_key(text).replace("đ", "d")
    decomposed = unicodedata.normalize("NFD", cleaned)
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _normalize_phone(raw_phone):
    """Normalize a Vietnamese phone string while strictly preserving leading zeros."""
    if not raw_phone:
        return ""
    s = str(raw_phone).strip()
    plus = s.startswith("+")
    digits = re.sub(r"\D", "", s)
    if not digits:
        return ""
    if plus and digits.startswith("84") and len(digits) >= 10:
        return "+84" + digits[2:]
    return digits


def _extract_phones(text):
    """Return ordered unique normalized phone strings found in text."""
    seen = set()
    result = []
    for match in PHONE_CANDIDATE_RE.finditer(text or ""):
        norm = _normalize_phone(match.group(0))
        if norm and norm not in seen:
            seen.add(norm)
            result.append(norm)
    return result


def _is_organization(name, notes=""):
    """Classify organization vs individual using explicit legal/business signals."""
    name_clean = _clean_text(name)
    notes_clean = _clean_text(notes)
    if ORG_STRONG_RE.search(name_clean):
        return True
    if notes_clean and re.search(r"\b(?:cty|công\s+ty|ctcp|tnhh|las[-\s]*xd)\b", notes_clean, re.IGNORECASE):
        return True
    # Short all-uppercase acronyms (e.g. TAFCO, VNC) without spaces
    if len(name_clean) >= 3 and name_clean.isupper() and " " not in name_clean and name_clean.isalpha():
        return True
    return False


def _parse_contact_segment(segment):
    """Parse one contact chunk such as 'Giám đốc Nguyễn Quốc Trí: 0918505383'."""
    seg = _clean_text(segment)
    if not seg:
        return None
    if PURE_PHONE_RE.match(seg):
        phones = _extract_phones(seg)
        return {"name": "", "function": "", "phone": phones[0] if phones else "", "extra_phones": phones[1:], "raw": seg}

    if ":" in seg:
        left, right = seg.split(":", 1)
        left = left.strip()
        right = right.strip()
        phones = _extract_phones(right) or _extract_phones(seg)
        name_part = left
    else:
        phones = _extract_phones(seg)
        name_part = PHONE_CANDIDATE_RE.sub("", seg).strip(" :-;,/")

    function = ""
    # Extract leading or trailing role titles cleanly
    prefix_titles = (
        (r"^giám\s+đốc\s+", "Giám đốc"),
        (r"^phó\s+giám\s+đốc\s+", "Phó Giám đốc"),
        (r"^pgđ\s+", "Phó Giám đốc"),
        (r"^gđ\s+", "Giám đốc"),
        (r"^trưởng\s+phòng\s+", "Trưởng phòng"),
    )
    for pat, label in prefix_titles:
        if re.match(pat, name_part, re.IGNORECASE):
            function = label
            name_part = re.sub(pat, "", name_part, count=1, flags=re.IGNORECASE).strip()
            break

    suffix_titles = (
        (r"\s+pgđ$", "Phó Giám đốc"),
        (r"\s+gđ$", "Giám đốc"),
        (r"\s+tp$", "Trưởng phòng"),
    )
    if not function:
        for pat, label in suffix_titles:
            if re.search(pat, name_part, re.IGNORECASE):
                function = label
                name_part = re.sub(pat, "", name_part, count=1, flags=re.IGNORECASE).strip()
                break

    name_part = name_part.strip(" :-;,")
    return {
        "name": name_part,
        "function": function,
        "phone": phones[0] if phones else "",
        "extra_phones": phones[1:],
        "raw": seg,
    }


def _parse_contacts(contact_raw, is_company):
    """Parse contact_raw into parent phone, structured child contacts, and note additions."""
    raw = _clean_text(contact_raw)
    if not raw:
        return {"phone": "", "contacts": [], "extra_note": ""}

    if not is_company:
        phones = _extract_phones(raw)
        if phones:
            extra_note = ""
            if len(phones) > 1:
                extra_note = f"SĐT phụ nguồn: {', '.join(phones[1:])}"
            return {"phone": phones[0], "contacts": [], "extra_note": extra_note}
        # Individual row whose contact_raw names a referral contact without phone (e.g. 'Anh Kiên')
        return {"phone": "", "contacts": [], "extra_note": f"Liên hệ nguồn: {raw}"}

    # Organization row
    if PURE_PHONE_RE.match(raw):
        phones = _extract_phones(raw)
        extra_note = f"SĐT phụ nguồn: {', '.join(phones[1:])}" if len(phones) > 1 else ""
        return {"phone": phones[0] if phones else "", "contacts": [], "extra_note": extra_note}

    segments = [s.strip() for s in re.split(r"[;\n]+", raw) if s.strip()]
    contacts = []
    primary_phone = ""
    for seg in segments:
        parsed = _parse_contact_segment(seg)
        if not parsed:
            continue
        if parsed["phone"] and not primary_phone:
            primary_phone = parsed["phone"]
        if parsed["name"]:
            contacts.append(parsed)
    return {"phone": primary_phone, "contacts": contacts, "extra_note": ""}


def _map_specialties(group_raw):
    """Map comma-separated specialty text to canonical tp.partner.specialty names."""
    if not group_raw:
        return []
    found = []
    for token in re.split(r"[,;/\n]+", group_raw):
        low = _norm_key(token)
        if not low or low == "chưa rõ" or low == "nội bộ":
            continue
        for needle, spec_name in SPECIALTY_RULES:
            if needle in low:
                if spec_name not in found:
                    found.append(spec_name)
                break
    return found


def _compute_sha256(filepath):
    digest = hashlib.sha256()
    with open(filepath, "rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_khkd_workbook(filepath):
    """Read-only parser for the 13-sheet KH-KD Excel workbook (DA Temp.xlsm / S04.xlsm).

    Strictly read-only; never runs macros, never refreshes external links, and inspects
    both cached values and raw formulas to detect formula errors or missing cache.
    """
    if not filepath or not os.path.isfile(filepath):
        raise UserError(f"Không tìm thấy tệp Excel nguồn: {filepath}")
    with open(filepath, "rb") as handle:
        raw_bytes = handle.read()
    return parse_khkd_workbook_bytes(raw_bytes, os.path.basename(filepath), filepath=filepath)


def parse_khkd_workbook_bytes(raw_bytes, filename, filepath=""):
    """Read-only parser operating directly on raw workbook bytes (no macros, no external links)."""
    if openpyxl is None:
        raise UserError("Thư viện openpyxl chưa được cài đặt trong môi trường Python.")
    if not raw_bytes:
        raise UserError("Tệp Excel nguồn rỗng hoặc chưa được tải lên.")

    file_size = len(raw_bytes)
    sha256 = hashlib.sha256(raw_bytes).hexdigest()
    filename = os.path.basename(filename or "workbook.xlsm")

    try:
        wb_val = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=True)
        wb_raw = openpyxl.load_workbook(io.BytesIO(raw_bytes), read_only=True, data_only=False)
    except Exception as exc:
        raise UserError(f"Không đọc được tệp Excel '{filename}' (.xlsx/.xlsm hợp lệ): {exc}") from exc
    try:
        sheets_info = [
            {"name": s, "state": wb_val[s].sheet_state}
            for s in wb_val.sheetnames
        ]
        formula_issues = []

        # Inspect formula errors / missing cached values on sheets we read from
        for check_sheet in ("DATA", "DanhBa_ThauPhu"):
            if check_sheet not in wb_val.sheetnames:
                continue
            ws_v = wb_val[check_sheet]
            ws_r = wb_raw[check_sheet]
            for r_idx, (row_v, row_r) in enumerate(zip(
                ws_v.iter_rows(values_only=True),
                ws_r.iter_rows(values_only=True),
            ), start=1):
                for c_idx, (val, raw) in enumerate(zip(row_v, row_r), start=1):
                    if isinstance(val, str) and val.strip() in EXCEL_ERROR_TOKENS:
                        formula_issues.append({
                            "sheet": check_sheet, "row": r_idx, "col": c_idx,
                            "kind": "formula_error", "value": val.strip(),
                            "formula": raw if isinstance(raw, str) else "",
                        })
                    elif isinstance(raw, str) and raw.startswith("=") and val is None and c_idx <= 6:
                        formula_issues.append({
                            "sheet": check_sheet, "row": r_idx, "col": c_idx,
                            "kind": "missing_cache", "value": None, "formula": raw,
                        })

        records = []
        skipped_internal = []
        rows_read_by_sheet = {}

        # 1. Extract Chủ đầu tư from DATA sheet (search label row containing 'Chủ đầu tư')
        if "DATA" in wb_val.sheetnames:
            ws_data = wb_val["DATA"]
            data_rows_read = 0
            project_code = ""
            project_name = ""
            investor_name = ""
            investor_row = None
            for r_idx, row in enumerate(ws_data.iter_rows(max_row=20, max_col=8, values_only=True), start=1):
                if any(v not in (None, "") for v in row):
                    data_rows_read += 1
                non_empty = [(idx, _clean_text(v)) for idx, v in enumerate(row) if _clean_text(v)]
                if len(non_empty) >= 2:
                    label = _norm_key(non_empty[0][1])
                    value = non_empty[1][1]
                    if "mã dự án" in label and not project_code:
                        project_code = value
                    elif "tên dự án" in label and not project_name:
                        project_name = value
                    elif "chủ đầu tư" in label and not investor_name:
                        investor_name = value
                        investor_row = r_idx
            rows_read_by_sheet["DATA"] = data_rows_read

            # Check if ChuDauTu has confirmed activity for this investor
            chu_dau_tu_active = False
            if "ChuDauTu" in wb_val.sheetnames:
                ws_cdt = wb_val["ChuDauTu"]
                for row in ws_cdt.iter_rows(max_row=30, max_col=10, values_only=True):
                    if any(isinstance(v, (int, float)) and v > 0 for v in row[2:8] if v is not None):
                        chu_dau_tu_active = True
                        break

            if investor_name:
                proj_desc = " — ".join(p for p in (project_code, project_name) if p)
                note_parts = ["Nguồn nhập: Excel KH-KD (sheet DATA, mục Chủ đầu tư)."]
                records.append({
                    "sheet_name": "DATA",
                    "source_row": investor_row or 8,
                    "source_key": "DATA-D8-CDT",
                    "name": investor_name,
                    "is_company": True,
                    "role_codes": [ROLE_CUSTOMER, ROLE_INVESTOR],
                    "specialties": [],
                    "phone": "",
                    "contacts": [],
                    "vat": "",
                    "email": "",
                    "cooperation_state": "active" if chu_dau_tu_active else "potential",
                    "source_projects": proj_desc,
                    "tax_note": "",
                    "comment": "\n".join(note_parts),
                    "raw_group": "Chủ đầu tư",
                })

        # 2. Extract DanhBa_ThauPhu
        if "DanhBa_ThauPhu" not in wb_val.sheetnames:
            raise UserError("Workbook nguồn thiếu sheet bắt buộc 'DanhBa_ThauPhu'.")

        # Identify active subcontractors referenced on Thauphu sheet
        active_tp_names = set()
        if "Thauphu" in wb_val.sheetnames:
            ws_tp = wb_val["Thauphu"]
            for row in ws_tp.iter_rows(min_row=10, max_row=200, max_col=12, values_only=True):
                if row and row[1] and isinstance(row[1], str) and _clean_text(row[1]):
                    # Confirm row has numeric contract/output value
                    has_num = any(isinstance(v, (int, float)) and v > 0 for v in row[2:12] if v is not None)
                    if has_num:
                        active_tp_names.add(_norm_key(_clean_text(row[1])))

        ws_db = wb_val["DanhBa_ThauPhu"]
        header_row_idx = None
        col_map = {}
        db_rows_read = 0
        for r_idx, row in enumerate(ws_db.iter_rows(max_col=12, values_only=True), start=1):
            if header_row_idx is None:
                norm_cells = [_norm_key(str(c)) if c is not None else "" for c in row]
                if "id" in norm_cells and any("tên thầu phụ" in c for c in norm_cells):
                    header_row_idx = r_idx
                    for ci, cell_txt in enumerate(norm_cells):
                        if cell_txt == "id":
                            col_map["id"] = ci
                        elif "tên thầu phụ" in cell_txt:
                            col_map["name"] = ci
                        elif "nhóm" in cell_txt or "lĩnh vực" in cell_txt:
                            col_map["group"] = ci
                        elif "liên hệ" in cell_txt:
                            col_map["contact"] = ci
                        elif "dự án" in cell_txt:
                            col_map["projects"] = ci
                        elif "ghi chú" in cell_txt:
                            col_map["notes"] = ci
                continue

            if not any(v not in (None, "") for v in row[:6]):
                continue
            src_id = _clean_text(row[col_map.get("id", 0)])
            src_name = _clean_text(row[col_map.get("name", 1)])
            if not src_id and not src_name:
                continue
            db_rows_read += 1

            raw_group = _clean_text(row[col_map.get("group", 2)])
            raw_contact = _clean_text(row[col_map.get("contact", 3)])
            raw_projects = _clean_text(row[col_map.get("projects", 4)])
            raw_notes = _clean_text(row[col_map.get("notes", 5)])

            # Skip internal departments / employees strictly
            if (
                src_id.upper().startswith("NB-")
                or _norm_key(raw_group) == "nội bộ"
                or "(nội bộ)" in _norm_key(src_name)
                or "đơn vị nội bộ" in _norm_key(raw_notes)
            ):
                skipped_internal.append({
                    "sheet_name": "DanhBa_ThauPhu",
                    "source_row": r_idx,
                    "source_key": src_id,
                    "name": src_name,
                    "reason": "Đơn vị/nhân sự nội bộ trong nguồn (NB-*/Nội bộ) — không nhập vào danh bạ đối tác ngoài.",
                })
                continue

            is_company = _is_organization(src_name, raw_notes)
            parsed_contact = _parse_contacts(raw_contact, is_company)
            specialties = _map_specialties(raw_group)

            note_lines = [f"Nguồn nhập: Excel KH-KD (DanhBa_ThauPhu, mã {src_id})."]
            if raw_group:
                note_lines.append(f"Nhóm / lĩnh vực nguồn: {raw_group}")
            if parsed_contact["extra_note"]:
                note_lines.append(parsed_contact["extra_note"])

            is_active = bool(raw_projects) or (_norm_key(src_name) in active_tp_names)
            records.append({
                "sheet_name": "DanhBa_ThauPhu",
                "source_row": r_idx,
                "source_key": src_id,
                "name": src_name,
                "is_company": is_company,
                "role_codes": [ROLE_SUBCONTRACTOR],
                "specialties": specialties,
                "phone": parsed_contact["phone"],
                "contacts": parsed_contact["contacts"],
                "vat": "",
                "email": "",
                "cooperation_state": "active" if is_active else "potential",
                "source_projects": raw_projects,
                "tax_note": raw_notes,
                "comment": "\n".join(note_lines),
                "raw_group": raw_group,
            })

        rows_read_by_sheet["DanhBa_ThauPhu"] = db_rows_read

        # Detect in-file ambiguous duplicates: same normalized name across different source keys
        by_name = defaultdict(list)
        by_key = defaultdict(list)
        for rec in records:
            by_name[_norm_key(rec["name"])].append(rec)
            by_key[rec["source_key"]].append(rec)

        ambiguous_keys = {}
        for key_val, items in by_key.items():
            if len(items) > 1 or not key_val:
                for it in items:
                    ambiguous_keys[(it["sheet_name"], it["source_row"])] = (
                        f"Trùng hoặc thiếu mã nguồn '{key_val}' trong workbook — cần đối chiếu thủ công."
                    )
        for _norm_name, items in by_name.items():
            if len(items) > 1:
                codes = ", ".join(f"{it['source_key']} (dòng {it['source_row']})" for it in items)
                for it in items:
                    ambiguous_keys[(it["sheet_name"], it["source_row"])] = (
                        f"Trùng tên '{it['name']}' giữa các mã nguồn {codes} — không tự gộp, cần đối chiếu thủ công."
                    )

        return {
            "file_info": {
                "filename": filename,
                "filepath": filepath,
                "size_bytes": file_size,
                "sha256": sha256,
                "sheet_count": len(sheets_info),
            },
            "sheets": sheets_info,
            "formula_issues": formula_issues,
            "rows_read_by_sheet": rows_read_by_sheet,
            "rows_read_total": sum(rows_read_by_sheet.values()),
            "skipped_internal": skipped_internal,
            "candidates": records,
            "ambiguous_in_file": ambiguous_keys,
        }
    finally:
        wb_val.close()
        wb_raw.close()


class PartnerImportBatch(models.Model):
    _name = "tp.partner.import.batch"
    _table = "tp_dot_nhap_doi_tac"
    _description = "Đợt nhập danh bạ CRM từ Excel"
    _order = "create_date desc, id desc"
    _rec_name = "batch_code"

    batch_code = fields.Char("Mã đợt nhập", required=True, copy=False, index=True)
    source_filename = fields.Char("Tên tệp nguồn", required=True)
    source_sha256 = fields.Char("SHA-256 tệp nguồn", required=True, index=True)
    source_size = fields.Integer("Kích thước (bytes)")
    sheet_names = fields.Text("Danh sách sheet")
    state = fields.Selection([
        ("dry_run", "Xem trước (Dry-run)"),
        ("applied", "Đã nhập"),
        ("rolled_back", "Đã hoàn tác"),
    ], string="Trạng thái", default="dry_run", required=True, index=True)
    applied_at = fields.Datetime("Thời điểm áp dụng")
    rolled_back_at = fields.Datetime("Thời điểm hoàn tác")
    rows_read = fields.Integer("Số dòng đọc")
    entities_unique = fields.Integer("Thực thể hợp lệ duy nhất")
    created_count = fields.Integer("Tạo mới")
    linked_count = fields.Integer("Liên kết sẵn có")
    updated_count = fields.Integer("Bổ sung trường trống")
    skipped_count = fields.Integer("Bỏ qua (nội bộ)")
    unresolved_count = fields.Integer("Chưa giải quyết / cần đối chiếu")
    error_count = fields.Integer("Lỗi")
    summary_json = fields.Text("Báo cáo tổng hợp (JSON)")
    rollback_summary_json = fields.Text("Báo cáo hoàn tác (JSON)")
    line_ids = fields.One2many("tp.partner.import.line", "batch_id", string="Chi tiết dòng nhập")

    _batch_code_unique = models.UniqueIndex("(batch_code)", "Mã đợt nhập đã tồn tại.")

    def _check_import_access(self):
        if not (self.env.su or self.env.user.has_group("tp_partner.group_partner_manager") or self.env.user.has_group("base.group_system")):
            raise AccessError(self.env._("Chỉ lãnh đạo hoặc quản trị được chạy nhập/hoàn tác danh bạ CRM."))

    @api.model
    def _acquire_import_lock(self):
        """Prevent two concurrent import or rollback transactions from racing on res.partner."""
        self.env.cr.execute("SELECT pg_try_advisory_xact_lock(%s)", (IMPORT_ADVISORY_LOCK_ID,))
        row = self.env.cr.fetchone()
        if not row or not row[0]:
            raise UserError(self.env._(
                "Đang có một phiên nhập hoặc hoàn tác CRM khác đang xử lý. Vui lòng đợi hoàn tất rồi thử lại."
            ))

    def action_open_unresolved_lines(self):
        self._check_import_access()
        self.ensure_one()
        return {
            "type": "ir.actions.act_window",
            "name": f"Dòng cần đối chiếu — {self.batch_code}",
            "res_model": "tp.partner.import.line",
            "view_mode": "list,form",
            "domain": [("batch_id", "=", self.id), ("action", "=", "unresolved")],
            "context": {"tp_partner_leaf": "tp_partner.menu_import_unresolved", "create": False},
            "target": "current",
        }

    def action_open_import_wizard(self):
        self._check_import_access()
        return {
            "type": "ir.actions.act_window",
            "name": "Nhập danh bạ CRM từ Excel",
            "res_model": "tp.partner.import.wizard",
            "view_mode": "form",
            "target": "new",
        }

    @api.model
    def _collect_internal_guards(self):
        """Return internal partner IDs and normalized internal employee/user/company names."""
        Partner = self.env["res.partner"].sudo().with_context(active_test=False)
        internal_ids = Partner._tp_internal_partner_ids()
        internal_names = set()
        internal_folded = set()

        def add_name(val):
            nk = _norm_key(val)
            if nk and len(nk) >= 4:
                internal_names.add(nk)
                internal_folded.add(_fold_ascii(nk))

        for p in Partner.browse(list(internal_ids)):
            add_name(p.name)
        if "hr.employee" in self.env:
            for emp in self.env["hr.employee"].sudo().with_context(active_test=False).search([]):
                add_name(emp.name)
        for comp in self.env["res.company"].sudo().with_context(active_test=False).search([]):
            add_name(comp.name)
        return internal_ids, internal_names, internal_folded

    @api.model
    def _ensure_specialties(self):
        """Ensure canonical engineering specialties exist; returns {name: record}."""
        Specialty = self.env["tp.partner.specialty"].sudo().with_context(active_test=False)
        existing = {s.name: s for s in Specialty.search([])}
        for name, color, sequence in SPECIALTY_CATALOG:
            if name not in existing:
                existing[name] = Specialty.create({
                    "name": name,
                    "color": color,
                    "sequence": sequence,
                    "active": True,
                })
        return existing

    @api.model
    def _classify_candidate(self, rec, internal_ids, internal_names, internal_folded, prev_by_key, external_partners):
        """Decide deterministic import action for one candidate record."""
        key = rec["source_key"]
        norm_name = _norm_key(rec["name"])
        folded_name = _fold_ascii(rec["name"])

        # 1. Internal identity guard — never touch or collide with internal users/employees/company
        if norm_name in internal_names or folded_name in internal_folded:
            return ("unresolved", None, f"Tên '{rec['name']}' trùng danh tính nhân sự/tài khoản nội bộ — chặn tự động, không đụng hồ sơ nội bộ.")

        # 2. Match via prior provenance line (strongest link)
        prior_partner = prev_by_key.get(key)
        if prior_partner and prior_partner.exists() and prior_partner.id not in internal_ids and not prior_partner.parent_id:
            return ("existing", prior_partner, "Khớp mã nguồn từ đợt nhập trước.")

        # 3. Match via exact ref == source_key among external top-level partners
        ref_matches = [p for p in external_partners if (p.ref or "").strip().casefold() == key.casefold()]
        if len(ref_matches) == 1:
            return ("existing", ref_matches[0], "Khớp chính xác mã tham chiếu (ref) sẵn có.")
        if len(ref_matches) > 1:
            return ("unresolved", None, f"Có {len(ref_matches)} hồ sơ cùng mã tham chiếu '{key}' — cần đối chiếu thủ công.")

        # 4. Match via exact VAT if provided
        vat_clean = (rec.get("vat") or "").strip()
        if vat_clean:
            vat_matches = [p for p in external_partners if (p.vat or "").strip().casefold() == vat_clean.casefold()]
            if len(vat_matches) == 1:
                return ("existing", vat_matches[0], "Khớp chính xác mã số thuế (VAT).")
            if len(vat_matches) > 1:
                return ("unresolved", None, f"Có {len(vat_matches)} hồ sơ cùng MST '{vat_clean}' — cần đối chiếu thủ công.")

        # 5. Check exact normalized name collisions with existing external partners (never fuzzy-merge)
        name_matches = [p for p in external_partners if _norm_key(p.name) == norm_name]
        if len(name_matches) > 1:
            return ("unresolved", None, f"Trùng tên với {len(name_matches)} hồ sơ đối tác hiện có — không tự gộp.")
        if len(name_matches) == 1:
            cand = name_matches[0]
            if (cand.ref or "").strip() and (cand.ref or "").strip().casefold() != key.casefold():
                return ("unresolved", None, f"Trùng tên với hồ sơ hiện có ({cand.tp_partner_code or cand.id}) nhưng khác mã nguồn '{cand.ref}' — cần đối chiếu.")
            if vat_clean and (cand.vat or "").strip() and (cand.vat or "").strip().casefold() != vat_clean.casefold():
                return ("unresolved", None, f"Trùng tên với hồ sơ hiện có ({cand.tp_partner_code or cand.id}) nhưng khác MST — cần đối chiếu.")
            return ("existing", cand, "Khớp tên chính xác với hồ sơ đối tác bên ngoài hiện có (chưa có mã nguồn khác).")

        return ("create", None, "Tạo mới hồ sơ đối tác hợp lệ từ nguồn Excel.")

    @api.model
    def _plan_existing_updates(self, partner, rec, role_by_code, spec_by_name):
        """Compute safe fill-blank-only updates and preserved conflicts for an existing partner."""
        vals = {}
        prev = {}
        conflicts = []

        if not (partner.ref or "").strip() and rec["source_key"]:
            prev["ref"] = partner.ref or False
            vals["ref"] = rec["source_key"]
        if not (partner.phone or "").strip() and rec["phone"]:
            prev["phone"] = partner.phone or False
            vals["phone"] = rec["phone"]
        elif (partner.phone or "").strip() and rec["phone"] and _normalize_phone(partner.phone) != rec["phone"]:
            conflicts.append({"field": "phone", "existing": partner.phone, "source": rec["phone"]})

        if not (partner.comment or "").strip() and rec["comment"]:
            prev["comment"] = partner.comment or False
            vals["comment"] = rec["comment"]

        if not (partner.tp_source_projects or "").strip() and rec.get("source_projects"):
            prev["tp_source_projects"] = partner.tp_source_projects or False
            vals["tp_source_projects"] = rec["source_projects"]

        if not (partner.tp_tax_note or "").strip() and rec.get("tax_note"):
            prev["tp_tax_note"] = partner.tp_tax_note or False
            vals["tp_tax_note"] = rec["tax_note"]

        missing_roles = [role_by_code[c].id for c in rec["role_codes"] if c in role_by_code and role_by_code[c] not in partner.tp_partner_role_ids]
        if missing_roles:
            prev["added_role_ids"] = missing_roles
            vals["tp_partner_role_ids"] = [fields.Command.link(rid) for rid in missing_roles]

        missing_specs = [spec_by_name[s].id for s in rec["specialties"] if s in spec_by_name and spec_by_name[s] not in partner.tp_specialty_ids]
        if missing_specs:
            prev["added_specialty_ids"] = missing_specs
            vals["tp_specialty_ids"] = [fields.Command.link(sid) for sid in missing_specs]

        # Check missing child contacts for company partners
        existing_children = partner.child_ids.filtered(lambda c: c.type == "contact" and c.active)
        existing_child_keys = {
            (_norm_key(c.name), _normalize_phone(c.phone)) for c in existing_children
        }
        existing_child_refs = {(c.ref or "").strip().casefold() for c in existing_children if c.ref}
        contacts_to_add = []
        for idx, c in enumerate(rec["contacts"], start=1):
            cref = f"{rec['source_key']}-C{idx}"
            if cref.casefold() in existing_child_refs:
                continue
            if (_norm_key(c["name"]), _normalize_phone(c["phone"])) in existing_child_keys:
                continue
            # Also match by same name when source phone is empty
            if not c["phone"] and any(_norm_key(ec.name) == _norm_key(c["name"]) for ec in existing_children):
                continue
            contacts_to_add.append((cref, c))

        return vals, prev, contacts_to_add, conflicts

    @api.private
    @api.model
    def preview_excel_import(self, filepath):
        """Run a full zero-write dry-run preview against the current database from a file path."""
        self._check_import_access()
        parsed = parse_khkd_workbook(filepath)
        return self._preview_parsed_workbook(parsed)

    @api.private
    @api.model
    def preview_excel_bytes(self, raw_bytes, filename):
        """Run a full zero-write dry-run preview from uploaded workbook bytes."""
        self._check_import_access()
        if len(raw_bytes or b"") > 25 * 1024 * 1024:
            raise UserError("Tệp Excel nhập danh bạ vượt quá giới hạn an toàn 25 MB.")
        parsed = parse_khkd_workbook_bytes(raw_bytes, filename)
        return self._preview_parsed_workbook(parsed)

    @api.model
    def _preview_parsed_workbook(self, parsed):
        """Core zero-write dry-run analysis shared by CLI and UI import wizard."""
        internal_ids, internal_names, internal_folded = self._collect_internal_guards()

        Partner = self.env["res.partner"].sudo().with_context(active_test=False)
        external_partners = Partner.search([
            ("parent_id", "=", False),
            ("active", "=", True),
            ("id", "not in", list(internal_ids)),
        ])
        Role = self.env["tp.partner.role"].sudo().with_context(active_test=False)
        role_by_code = {r.code: r for r in Role.search([])}
        Specialty = self.env["tp.partner.specialty"].sudo().with_context(active_test=False)
        spec_by_name = {s.name: s for s in Specialty.search([])}

        # Recognize previously applied batches with the exact same file SHA-256
        existing_batches = [
            {
                "id": b.id,
                "batch_code": b.batch_code,
                "applied_at": fields.Datetime.to_string(b.applied_at) if b.applied_at else "",
                "created_count": b.created_count,
                "linked_count": b.linked_count,
                "updated_count": b.updated_count,
                "unresolved_count": b.unresolved_count,
            }
            for b in self.sudo().search([
                ("source_sha256", "=", parsed["file_info"]["sha256"]),
                ("state", "=", "applied"),
            ], order="id desc", limit=5)
        ]

        # Prior active provenance links
        prev_lines = self.env["tp.partner.import.line"].sudo().search([
            ("batch_id.state", "=", "applied"),
            ("target_partner_id", "!=", False),
        ], order="id desc")
        prev_by_key = {}
        for pl in prev_lines:
            if pl.source_key and pl.source_key not in prev_by_key and pl.target_partner_id.active:
                prev_by_key[pl.source_key] = pl.target_partner_id

        counts = {
            "rows_read": parsed["rows_read_total"],
            "entities_unique": 0,
            "to_create": 0,
            "to_link": 0,
            "to_update": 0,
            "skipped_internal": len(parsed["skipped_internal"]),
            "unresolved": 0,
            "errors": 0,
            "contacts_to_create": 0,
        }
        proposed_updates = []
        unresolved_items = []
        preserved_conflicts = []

        for rec in parsed["candidates"]:
            ambig = parsed["ambiguous_in_file"].get((rec["sheet_name"], rec["source_row"]))
            if ambig:
                counts["unresolved"] += 1
                unresolved_items.append({
                    "sheet": rec["sheet_name"], "row": rec["source_row"],
                    "source_key": rec["source_key"], "name": rec["name"], "reason": ambig,
                })
                continue

            mode, partner, reason = self._classify_candidate(
                rec, internal_ids, internal_names, internal_folded, prev_by_key, external_partners,
            )
            if mode == "unresolved":
                counts["unresolved"] += 1
                unresolved_items.append({
                    "sheet": rec["sheet_name"], "row": rec["source_row"],
                    "source_key": rec["source_key"], "name": rec["name"], "reason": reason,
                })
                continue

            counts["entities_unique"] += 1
            if mode == "create":
                counts["to_create"] += 1
                counts["contacts_to_create"] += len(rec["contacts"])
            else:
                vals, _prev, contacts_to_add, conflicts = self._plan_existing_updates(
                    partner, rec, role_by_code, spec_by_name,
                )
                if conflicts:
                    preserved_conflicts.append({
                        "source_key": rec["source_key"], "partner_id": partner.id,
                        "partner_code": partner.tp_partner_code, "conflicts": conflicts,
                    })
                if vals or contacts_to_add:
                    counts["to_update"] += 1
                    counts["contacts_to_create"] += len(contacts_to_add)
                    proposed_updates.append({
                        "source_key": rec["source_key"],
                        "partner_id": partner.id,
                        "partner_code": partner.tp_partner_code,
                        "fields": sorted(vals.keys()),
                        "new_contacts": len(contacts_to_add),
                    })
                else:
                    counts["to_link"] += 1

        return {
            "mode": "preview",
            "file_info": parsed["file_info"],
            "sheets": parsed["sheets"],
            "formula_issues": parsed["formula_issues"],
            "rows_read_by_sheet": parsed["rows_read_by_sheet"],
            "existing_batches": existing_batches,
            "counts": counts,
            "skipped_internal": parsed["skipped_internal"],
            "unresolved_items": unresolved_items,
            "proposed_updates": proposed_updates,
            "preserved_conflicts": preserved_conflicts,
        }

    @api.private
    @api.model
    def apply_excel_import(self, filepath, batch_code=None, owner_user_id=None):
        """Apply verified partner import idempotently with advisory lock, savepoints and provenance."""
        self._check_import_access()
        parsed = parse_khkd_workbook(filepath)
        return self._apply_parsed_workbook(parsed, batch_code=batch_code, owner_user_id=owner_user_id)

    @api.private
    @api.model
    def apply_excel_bytes(self, raw_bytes, filename, batch_code=None, owner_user_id=None):
        """Apply verified partner import from uploaded bytes (UI wizard)."""
        self._check_import_access()
        if len(raw_bytes or b"") > 25 * 1024 * 1024:
            raise UserError("Tệp Excel nhập danh bạ vượt quá giới hạn an toàn 25 MB.")
        parsed = parse_khkd_workbook_bytes(raw_bytes, filename)
        return self._apply_parsed_workbook(parsed, batch_code=batch_code, owner_user_id=owner_user_id)

    @api.model
    def _apply_parsed_workbook(self, parsed, batch_code=None, owner_user_id=None):
        """Core apply engine shared by CLI runner and UI import wizard."""
        self._acquire_import_lock()
        now = fields.Datetime.now()
        code = batch_code or f"IMP-PT-{now.strftime('%Y%m%d-%H%M%S')}"
        if self.sudo().search_count([("batch_code", "=", code)]):
            raise UserError(f"Mã đợt nhập '{code}' đã tồn tại.")

        internal_ids, internal_names, internal_folded = self._collect_internal_guards()
        spec_by_name = self._ensure_specialties()
        Role = self.env["tp.partner.role"].sudo().with_context(active_test=False)
        role_by_code = {r.code: r for r in Role.search([])}

        # Strict no-notification, no-subscribe context so zero emails/invites are ever triggered
        safe_ctx = {
            DIRECTORY_CONTEXT: True,
            "mail_create_nosubscribe": True,
            "mail_auto_subscribe_no_notify": True,
            "mail_notrack": True,
            "tracking_disable": True,
            "no_reset_password": True,
        }
        Partner = self.env["res.partner"].sudo().with_context(**safe_ctx)
        external_partners = list(self.env["res.partner"].sudo().with_context(active_test=False).search([
            ("parent_id", "=", False),
            ("active", "=", True),
            ("id", "not in", list(internal_ids)),
        ]))

        prev_lines = self.env["tp.partner.import.line"].sudo().search([
            ("batch_id.state", "=", "applied"),
            ("target_partner_id", "!=", False),
        ], order="id desc")
        prev_by_key = {}
        for pl in prev_lines:
            if pl.source_key and pl.source_key not in prev_by_key and pl.target_partner_id.active:
                prev_by_key[pl.source_key] = pl.target_partner_id

        batch = self.sudo().create({
            "batch_code": code,
            "source_filename": parsed["file_info"]["filename"],
            "source_sha256": parsed["file_info"]["sha256"],
            "source_size": parsed["file_info"]["size_bytes"],
            "sheet_names": ", ".join(s["name"] for s in parsed["sheets"]),
            "state": "applied",
            "applied_at": now,
            "rows_read": parsed["rows_read_total"],
        })
        Line = self.env["tp.partner.import.line"].sudo()

        counts = {
            "rows_read": parsed["rows_read_total"],
            "entities_unique": 0,
            "created": 0,
            "linked": 0,
            "updated": 0,
            "skipped_internal": 0,
            "unresolved": 0,
            "errors": 0,
            "contacts_created": 0,
        }
        unresolved_items = []
        preserved_conflicts = []
        error_items = []

        # Track existing unresolved rows for this exact file hash so re-runs do not duplicate pending reconciliation items.
        existing_unresolved_keys = set(
            self.env["tp.partner.import.line"].sudo().search([
                ("batch_id.state", "=", "applied"),
                ("batch_id.source_sha256", "=", parsed["file_info"]["sha256"]),
                ("action", "=", "unresolved"),
                ("resolution_state", "in", ["pending", "linked", "created_separate", "ignored"]),
            ]).mapped(lambda l: (l.sheet_name, l.source_key or ""))
        )

        # Record skipped internal rows in provenance
        for sk in parsed["skipped_internal"]:
            counts["skipped_internal"] += 1
            Line.create({
                "batch_id": batch.id,
                "sheet_name": sk["sheet_name"],
                "source_row": sk["source_row"],
                "source_key": sk["source_key"],
                "source_name": sk["name"],
                "action": "skip_internal",
                "resolution_state": "not_applicable",
                "reason": sk["reason"],
            })

        for rec in parsed["candidates"]:
            payload_json = json.dumps({
                "is_company": rec["is_company"],
                "role_codes": rec["role_codes"],
                "specialties": rec["specialties"],
                "phone": rec["phone"],
                "contacts": rec["contacts"],
                "vat": rec.get("vat", ""),
                "email": rec.get("email", ""),
                "cooperation_state": rec["cooperation_state"],
                "source_projects": rec.get("source_projects", ""),
                "tax_note": rec.get("tax_note", ""),
                "comment": rec["comment"],
                "raw_group": rec.get("raw_group", ""),
            }, ensure_ascii=False)

            ambig = parsed["ambiguous_in_file"].get((rec["sheet_name"], rec["source_row"]))
            if ambig:
                counts["unresolved"] += 1
                unresolved_items.append({
                    "sheet": rec["sheet_name"], "row": rec["source_row"],
                    "source_key": rec["source_key"], "name": rec["name"], "reason": ambig,
                })
                dup_key = (rec["sheet_name"], rec["source_key"] or "")
                res_state = "not_applicable" if dup_key in existing_unresolved_keys else "pending"
                existing_unresolved_keys.add(dup_key)
                Line.create({
                    "batch_id": batch.id,
                    "sheet_name": rec["sheet_name"],
                    "source_row": rec["source_row"],
                    "source_key": rec["source_key"],
                    "source_name": rec["name"],
                    "action": "unresolved",
                    "resolution_state": res_state,
                    "source_payload_json": payload_json,
                    "reason": ambig,
                })
                continue

            mode, partner, reason = self._classify_candidate(
                rec, internal_ids, internal_names, internal_folded, prev_by_key, external_partners,
            )
            if mode == "unresolved":
                counts["unresolved"] += 1
                unresolved_items.append({
                    "sheet": rec["sheet_name"], "row": rec["source_row"],
                    "source_key": rec["source_key"], "name": rec["name"], "reason": reason,
                })
                dup_key = (rec["sheet_name"], rec["source_key"] or "")
                res_state = "not_applicable" if dup_key in existing_unresolved_keys else "pending"
                existing_unresolved_keys.add(dup_key)
                Line.create({
                    "batch_id": batch.id,
                    "sheet_name": rec["sheet_name"],
                    "source_row": rec["source_row"],
                    "source_key": rec["source_key"],
                    "source_name": rec["name"],
                    "action": "unresolved",
                    "resolution_state": res_state,
                    "source_payload_json": payload_json,
                    "reason": reason,
                })
                continue

            counts["entities_unique"] += 1
            try:
                with self.env.cr.savepoint():
                    if mode == "create":
                        role_ids = [role_by_code[c].id for c in rec["role_codes"] if c in role_by_code]
                        spec_ids = [spec_by_name[s].id for s in rec["specialties"] if s in spec_by_name]
                        create_vals = {
                            "name": rec["name"],
                            "is_company": rec["is_company"],
                            "ref": rec["source_key"],
                            "phone": rec["phone"] or False,
                            "email": rec["email"] or False,
                            "vat": rec["vat"] or False,
                            "comment": rec["comment"] or False,
                            "tp_source_projects": rec.get("source_projects") or False,
                            "tp_tax_note": rec.get("tax_note") or False,
                            "tp_partner_role_ids": [fields.Command.set(role_ids)],
                            "tp_specialty_ids": [fields.Command.set(spec_ids)],
                            "tp_cooperation_state": rec["cooperation_state"],
                        }
                        if owner_user_id:
                            create_vals["tp_owner_user_id"] = owner_user_id
                        created_partner = Partner.create(create_vals)
                        # In Odoo 20, is_company is computed from (has_vat, commercial_partner_id) on create;
                        # explicitly persist is_company=True after commercial_partner_id computes for organizations without VAT.
                        if rec["is_company"]:
                            created_partner.flush_recordset(["commercial_partner_id", "has_vat"])
                            if not created_partner.is_company:
                                created_partner.write({"is_company": True})

                        created_contact_ids = []
                        first_contact = False
                        for idx, c in enumerate(rec["contacts"], start=1):
                            c_note = ""
                            if c.get("extra_phones"):
                                c_note = f"SĐT phụ nguồn: {', '.join(c['extra_phones'])}"
                            child = Partner.create({
                                "parent_id": created_partner.id,
                                "type": "contact",
                                "is_company": False,
                                "name": c["name"],
                                "function": c["function"] or False,
                                "phone": c["phone"] or False,
                                "ref": f"{rec['source_key']}-C{idx}",
                                "comment": c_note or False,
                            })
                            created_contact_ids.append(child.id)
                            if not first_contact:
                                first_contact = child
                        if first_contact:
                            created_partner.write({"tp_main_contact_id": first_contact.id})

                        external_partners.append(created_partner)
                        prev_by_key[rec["source_key"]] = created_partner
                        counts["created"] += 1
                        counts["contacts_created"] += len(created_contact_ids)
                        Line.create({
                            "batch_id": batch.id,
                            "sheet_name": rec["sheet_name"],
                            "source_row": rec["source_row"],
                            "source_key": rec["source_key"],
                            "source_name": rec["name"],
                            "action": "create",
                            "resolution_state": "not_applicable",
                            "target_partner_id": created_partner.id,
                            "created_partner_id": created_partner.id,
                            "created_contact_ids_json": json.dumps(created_contact_ids),
                            "reason": reason,
                        })
                    else:
                        vals, prev_vals, contacts_to_add, conflicts = self._plan_existing_updates(
                            partner, rec, role_by_code, spec_by_name,
                        )
                        if conflicts:
                            preserved_conflicts.append({
                                "source_key": rec["source_key"], "partner_id": partner.id,
                                "partner_code": partner.tp_partner_code, "conflicts": conflicts,
                            })
                        created_contact_ids = []
                        if vals:
                            partner.with_context(**safe_ctx).write(vals)
                        for cref, c in contacts_to_add:
                            c_note = ""
                            if c.get("extra_phones"):
                                c_note = f"SĐT phụ nguồn: {', '.join(c['extra_phones'])}"
                            child = Partner.create({
                                "parent_id": partner.id,
                                "type": "contact",
                                "is_company": False,
                                "name": c["name"],
                                "function": c["function"] or False,
                                "phone": c["phone"] or False,
                                "ref": cref,
                                "comment": c_note or False,
                            })
                            created_contact_ids.append(child.id)
                            if not partner.tp_main_contact_id:
                                prev_vals["tp_main_contact_id"] = False
                                partner.with_context(**safe_ctx).write({"tp_main_contact_id": child.id})

                        prev_by_key[rec["source_key"]] = partner
                        if vals or created_contact_ids:
                            counts["updated"] += 1
                            counts["contacts_created"] += len(created_contact_ids)
                            action_code = "update"
                            line_reason = f"{reason} Bổ sung trường trống / người liên hệ còn thiếu."
                        else:
                            counts["linked"] += 1
                            action_code = "link"
                            line_reason = reason + (" (Giữ nguyên giá trị người dùng đã chỉnh khác nguồn.)" if conflicts else "")
                        Line.create({
                            "batch_id": batch.id,
                            "sheet_name": rec["sheet_name"],
                            "source_row": rec["source_row"],
                            "source_key": rec["source_key"],
                            "source_name": rec["name"],
                            "action": action_code,
                            "resolution_state": "not_applicable",
                            "target_partner_id": partner.id,
                            "created_contact_ids_json": json.dumps(created_contact_ids),
                            "changed_fields_json": json.dumps(prev_vals, ensure_ascii=False) if prev_vals else False,
                            "reason": line_reason,
                        })
            except Exception as exc:
                counts["errors"] += 1
                error_items.append({
                    "sheet": rec["sheet_name"], "row": rec["source_row"],
                    "source_key": rec["source_key"], "name": rec["name"], "error": str(exc),
                })
                Line.create({
                    "batch_id": batch.id,
                    "sheet_name": rec["sheet_name"],
                    "source_row": rec["source_row"],
                    "source_key": rec["source_key"],
                    "source_name": rec["name"],
                    "action": "error",
                    "resolution_state": "not_applicable",
                    "reason": str(exc),
                })

        summary = {
            "mode": "apply",
            "batch_id": batch.id,
            "batch_code": batch.batch_code,
            "file_info": parsed["file_info"],
            "sheets": parsed["sheets"],
            "formula_issues": parsed["formula_issues"],
            "rows_read_by_sheet": parsed["rows_read_by_sheet"],
            "counts": counts,
            "unresolved_items": unresolved_items,
            "preserved_conflicts": preserved_conflicts,
            "error_items": error_items,
        }
        batch.write({
            "entities_unique": counts["entities_unique"],
            "created_count": counts["created"],
            "linked_count": counts["linked"],
            "updated_count": counts["updated"],
            "skipped_count": counts["skipped_internal"],
            "unresolved_count": counts["unresolved"],
            "error_count": counts["errors"],
            "summary_json": json.dumps(summary, ensure_ascii=False),
        })
        return summary

    def _partner_has_business_references(self, partner):
        """Return True if partner is referenced by contracts, projects, subcontracts, CRM, docs or evaluations."""
        checks = (
            ("tp.contract", "partner_id"),
            ("project.project", "partner_id"),
            ("crm.lead", "partner_id"),
            ("tp.partner.document", "partner_id"),
            ("tp.partner.evaluation", "partner_id"),
        )
        for model_name, field_name in checks:
            if model_name in self.env:
                if self.env[model_name].sudo().with_context(active_test=False).search_count([(field_name, "=", partner.id)], limit=1):
                    return True
        return False

    def action_rollback_batch(self):
        """Safely roll back one applied import batch without disturbing business-referenced records."""
        self._check_import_access()
        self._acquire_import_lock()
        self.ensure_one()
        if self.state != "applied":
            raise UserError(f"Đợt nhập '{self.batch_code}' đang ở trạng thái '{self.state}', không thể hoàn tác.")

        safe_ctx = {
            "mail_notrack": True,
            "tracking_disable": True,
            "active_test": False,
        }
        Partner = self.env["res.partner"].sudo().with_context(**safe_ctx)
        summary = {
            "batch_code": self.batch_code,
            "deleted_partners": 0,
            "deleted_contacts": 0,
            "reverted_updates": 0,
            "kept_referenced": [],
        }

        for line in self.line_ids.sudo().sorted("id", reverse=True):
            # 1. Remove newly created contacts for this line if unreferenced
            contact_ids = json.loads(line.created_contact_ids_json or "[]")
            if contact_ids:
                contacts = Partner.browse(contact_ids).exists()
                for c in contacts:
                    if c.parent_id and c.parent_id.tp_main_contact_id == c:
                        c.parent_id.write({"tp_main_contact_id": False})
                    c.unlink()
                    summary["deleted_contacts"] += 1

            # 2. Revert field updates made by this batch
            if line.action == "update" and line.target_partner_id and line.changed_fields_json:
                prev_vals = json.loads(line.changed_fields_json)
                revert = {}
                for fname in ("ref", "phone", "comment", "tp_main_contact_id", "tp_source_projects", "tp_tax_note"):
                    if fname in prev_vals:
                        revert[fname] = prev_vals[fname]
                if prev_vals.get("added_role_ids"):
                    revert["tp_partner_role_ids"] = [fields.Command.unlink(rid) for rid in prev_vals["added_role_ids"]]
                if prev_vals.get("added_specialty_ids"):
                    revert["tp_specialty_ids"] = [fields.Command.unlink(sid) for sid in prev_vals["added_specialty_ids"]]
                if revert and line.target_partner_id.exists():
                    line.target_partner_id.with_context(**safe_ctx).write(revert)
                    summary["reverted_updates"] += 1

            # 3. Unlink newly created partner ONLY if not referenced by any business workflow
            if line.action in ("create", "unresolved") and line.created_partner_id and line.created_partner_id.exists():
                partner = line.created_partner_id
                if self._partner_has_business_references(partner):
                    summary["kept_referenced"].append({
                        "partner_id": partner.id,
                        "partner_code": partner.tp_partner_code,
                        "name": partner.name,
                        "source_key": line.source_key,
                    })
                else:
                    # Detach provenance FKs before unlink so delete succeeds cleanly
                    line.write({"target_partner_id": False, "created_partner_id": False})
                    partner.unlink()
                    summary["deleted_partners"] += 1

        self.sudo().write({
            "state": "rolled_back",
            "rolled_back_at": fields.Datetime.now(),
            "rollback_summary_json": json.dumps(summary, ensure_ascii=False),
        })
        return summary


class PartnerImportLine(models.Model):
    _name = "tp.partner.import.line"
    _table = "tp_dong_nhap_doi_tac"
    _description = "Dòng truy vết nhập danh bạ CRM"
    _order = "id asc"
    _rec_name = "source_key"

    batch_id = fields.Many2one("tp.partner.import.batch", string="Đợt nhập", required=True, ondelete="cascade", index=True)
    source_filename = fields.Char(related="batch_id.source_filename", string="Tệp nguồn", readonly=True)
    source_sha256 = fields.Char(related="batch_id.source_sha256", string="SHA-256 nguồn", readonly=True)
    sheet_name = fields.Char("Sheet nguồn", required=True)
    source_row = fields.Integer("Dòng nguồn")
    source_key = fields.Char("Mã khóa nguồn", index=True)
    source_name = fields.Char("Tên nguồn")
    action = fields.Selection([
        ("create", "Tạo mới"),
        ("link", "Liên kết"),
        ("update", "Bổ sung"),
        ("skip_internal", "Bỏ qua (nội bộ)"),
        ("unresolved", "Cần đối chiếu"),
        ("error", "Lỗi"),
    ], string="Kết quả", required=True, index=True)
    resolution_state = fields.Selection([
        ("not_applicable", "Không cần đối chiếu"),
        ("pending", "Chờ đối chiếu"),
        ("linked", "Đã liên kết hồ sơ có sẵn"),
        ("created_separate", "Đã tạo hồ sơ riêng"),
        ("ignored", "Bỏ qua dòng nguồn"),
    ], string="Trạng thái đối chiếu", default="not_applicable", required=True, index=True)
    target_partner_id = fields.Many2one("res.partner", string="Hồ sơ CRM đích", ondelete="set null", index=True)
    created_partner_id = fields.Many2one("res.partner", string="Hồ sơ tạo mới", ondelete="set null")
    resolve_target_partner_id = fields.Many2one(
        "res.partner", string="Chọn hồ sơ liên kết", ondelete="set null",
        domain="[('tp_partner_code', '!=', False), ('parent_id', '=', False), ('tp_is_internal', '=', False)]",
    )
    candidate_partner_ids = fields.Many2many(
        "res.partner", compute="_compute_candidate_partner_ids", string="Ứng viên hiện có (tham khảo)",
    )
    resolved_by_id = fields.Many2one("res.users", string="Người đối chiếu", readonly=True, ondelete="set null")
    resolved_at = fields.Datetime("Thời điểm đối chiếu", readonly=True)
    resolution_note = fields.Text("Ghi chú đối chiếu")
    source_payload_json = fields.Text("Dữ liệu nguồn đã phân tích (JSON)")
    created_contact_ids_json = fields.Text("IDs liên hệ tạo mới")
    changed_fields_json = fields.Text("Giá trị trước cập nhật")
    reason = fields.Text("Diễn giải / Lý do")

    def _check_reconcile_access(self):
        if not (self.env.su or self.env.user.has_group("tp_partner.group_partner_manager") or self.env.user.has_group("base.group_system")):
            raise AccessError(self.env._("Chỉ lãnh đạo hoặc quản trị được xử lý dòng đối chiếu nhập liệu."))

    def _compute_candidate_partner_ids(self):
        Partner = self.env["res.partner"].sudo()
        ext_partners = Partner.search(directory_domain()) if self else Partner.browse()
        by_norm = defaultdict(list)
        by_folded = defaultdict(list)
        by_ref = defaultdict(list)
        for p in ext_partners:
            by_norm[_norm_key(p.name)].append(p.id)
            by_folded[_fold_ascii(p.name)].append(p.id)
            if p.ref:
                by_ref[p.ref.strip().casefold()].append(p.id)
        for line in self:
            ids = set()
            if line.source_name:
                ids.update(by_norm.get(_norm_key(line.source_name), ()))
                ids.update(by_folded.get(_fold_ascii(line.source_name), ()))
            if line.source_key:
                ids.update(by_ref.get(line.source_key.strip().casefold(), ()))
            line.candidate_partner_ids = Partner.browse(sorted(ids))

    def action_resolve_link(self):
        """Link a pending unresolved line to an existing verified external partner."""
        self._check_reconcile_access()
        self.ensure_one()
        if self.action != "unresolved" or self.resolution_state != "pending":
            raise UserError(self.env._("Chỉ dòng đang ở trạng thái 'Chờ đối chiếu' mới được xử lý."))
        target = self.resolve_target_partner_id
        if not target:
            raise UserError(self.env._("Vui lòng chọn hồ sơ CRM cần liên kết trước khi xác nhận."))
        if target.tp_is_internal or target.parent_id or not target.tp_partner_code:
            raise UserError(self.env._("Chỉ được liên kết với hồ sơ đối tác bên ngoài hợp lệ trong danh bạ CRM."))

        safe_ctx = {
            "mail_notrack": True,
            "tracking_disable": True,
            "mail_create_nosubscribe": True,
            "mail_auto_subscribe_no_notify": True,
        }
        if self.source_key and not (target.ref or "").strip():
            target.sudo().with_context(**safe_ctx).write({"ref": self.source_key})

        self.sudo().write({
            "target_partner_id": target.id,
            "resolution_state": "linked",
            "resolved_by_id": self.env.uid,
            "resolved_at": fields.Datetime.now(),
        })
        return True

    def action_resolve_create_separate(self):
        """Create a distinct external CRM partner from a pending unresolved source row."""
        self._check_reconcile_access()
        self.ensure_one()
        if self.action != "unresolved" or self.resolution_state != "pending":
            raise UserError(self.env._("Chỉ dòng đang ở trạng thái 'Chờ đối chiếu' mới được tạo hồ sơ riêng."))

        payload = {}
        if self.source_payload_json:
            try:
                payload = json.loads(self.source_payload_json)
            except ValueError:
                payload = {}

        name = _clean_text(self.source_name)
        if not name:
            raise UserError(self.env._("Dòng nguồn thiếu tên đối tác, không thể tạo hồ sơ riêng."))

        _internal_ids, internal_names, internal_folded = self.env["tp.partner.import.batch"]._collect_internal_guards()
        if (_norm_key(name) in internal_names or _fold_ascii(name) in internal_folded) and not (self.resolution_note or "").strip():
            raise UserError(self.env._(
                "Tên '%(name)s' trùng nhân sự/đơn vị nội bộ. Nếu đây chắc chắn là đối tác bên ngoài khác người nội bộ, vui lòng nhập rõ căn cứ vào ô 'Ghi chú đối chiếu' trước khi tạo.",
                name=name,
            ))

        Batch = self.env["tp.partner.import.batch"]
        spec_by_name = Batch._ensure_specialties()
        Role = self.env["tp.partner.role"].sudo().with_context(active_test=False)
        role_by_code = {r.code: r for r in Role.search([])}

        role_codes = payload.get("role_codes") or [ROLE_SUBCONTRACTOR]
        role_ids = [role_by_code[c].id for c in role_codes if c in role_by_code]
        spec_ids = [spec_by_name[s].id for s in (payload.get("specialties") or []) if s in spec_by_name]
        is_company = bool(payload.get("is_company", False))

        safe_ctx = {
            DIRECTORY_CONTEXT: True,
            "mail_create_nosubscribe": True,
            "mail_auto_subscribe_no_notify": True,
            "mail_notrack": True,
            "tracking_disable": True,
            "no_reset_password": True,
        }
        Partner = self.env["res.partner"].sudo().with_context(**safe_ctx)
        created = Partner.create({
            "name": name,
            "is_company": is_company,
            "ref": self.source_key or False,
            "phone": payload.get("phone") or False,
            "email": payload.get("email") or False,
            "vat": payload.get("vat") or False,
            "comment": payload.get("comment") or f"Tạo riêng từ đối chiếu nguồn ({self.sheet_name} dòng {self.source_row}, mã {self.source_key}).",
            "tp_source_projects": payload.get("source_projects") or False,
            "tp_tax_note": payload.get("tax_note") or False,
            "tp_partner_role_ids": [fields.Command.set(role_ids)],
            "tp_specialty_ids": [fields.Command.set(spec_ids)],
            "tp_cooperation_state": payload.get("cooperation_state") or "potential",
        })
        if is_company:
            created.flush_recordset(["commercial_partner_id", "has_vat"])
            if not created.is_company:
                created.write({"is_company": True})

        self.sudo().write({
            "target_partner_id": created.id,
            "created_partner_id": created.id,
            "resolution_state": "created_separate",
            "resolved_by_id": self.env.uid,
            "resolved_at": fields.Datetime.now(),
        })
        return True

    def action_resolve_ignore(self):
        """Mark a pending unresolved line as intentionally skipped with a mandatory reason."""
        self._check_reconcile_access()
        self.ensure_one()
        if self.action != "unresolved" or self.resolution_state != "pending":
            raise UserError(self.env._("Chỉ dòng đang ở trạng thái 'Chờ đối chiếu' mới được bỏ qua."))
        if not (self.resolution_note or "").strip():
            raise UserError(self.env._("Vui lòng nhập lý do vào ô 'Ghi chú đối chiếu' trước khi bỏ qua dòng nguồn."))
        self.sudo().write({
            "resolution_state": "ignored",
            "resolved_by_id": self.env.uid,
            "resolved_at": fields.Datetime.now(),
        })
        return True


class PartnerImportWizard(models.TransientModel):
    _name = "tp.partner.import.wizard"
    _table = "tp_tam_nhap_doi_tac"
    _description = "Trợ lý nhập danh bạ CRM từ Excel (xem trước & áp dụng an toàn)"

    state = fields.Selection([
        ("upload", "1. Chọn tệp Excel"),
        ("preview", "2. Xem trước & kiểm tra"),
        ("done", "3. Hoàn tất"),
    ], default="upload", required=True)
    file_data = fields.Binary("Tệp Excel (.xlsx / .xlsm)", attachment=False)
    file_name = fields.Char("Tên tệp")
    batch_code = fields.Char("Mã đợt nhập (tùy chọn)", help="Để trống để hệ thống tự sinh mã theo ngày giờ.")
    source_sha256 = fields.Char("SHA-256 tệp nguồn", readonly=True)
    sheet_count = fields.Integer("Số sheet", readonly=True)
    sheet_names = fields.Text("Danh sách sheet", readonly=True)
    already_imported = fields.Boolean("Tệp đã từng được nhập", readonly=True)
    existing_batch_id = fields.Many2one("tp.partner.import.batch", string="Đợt nhập gần nhất cùng tệp", readonly=True)
    rows_read = fields.Integer("Số dòng đọc", readonly=True)
    entities_unique = fields.Integer("Thực thể duy nhất", readonly=True)
    to_create = fields.Integer("Sẽ tạo mới", readonly=True)
    to_link = fields.Integer("Đã tồn tại (liên kết)", readonly=True)
    to_update = fields.Integer("Sẽ bổ sung trường trống", readonly=True)
    skipped_internal = fields.Integer("Bỏ qua (nội bộ)", readonly=True)
    unresolved_count = fields.Integer("Cần đối chiếu thủ công", readonly=True)
    formula_issue_count = fields.Integer("Cảnh báo công thức / thiếu cache", readonly=True)
    preview_html = fields.Html("Chi tiết xem trước", readonly=True, sanitize=True)
    applied_batch_id = fields.Many2one("tp.partner.import.batch", string="Đợt nhập vừa tạo", readonly=True)

    def _check_access(self):
        self.env["tp.partner.import.batch"]._check_import_access()

    def _decode_bytes(self):
        self.ensure_one()
        data = self.file_data
        if not data:
            raise UserError(self.env._("Vui lòng chọn tệp Excel (.xlsx hoặc .xlsm) cần kiểm tra."))
        # Odoo 20 fields.Binary yields a BinaryValue proxy whose `.content` is already raw bytes.
        if hasattr(data, "content"):
            raw = bytes(data.content)
        elif isinstance(data, str):
            raw = base64.b64decode(data)
        else:
            raw = bytes(data)
        if not raw:
            raise UserError(self.env._("Vui lòng chọn tệp Excel (.xlsx hoặc .xlsm) cần kiểm tra."))
        return raw

    def action_preview(self):
        self._check_access()
        self.ensure_one()
        raw_bytes = self._decode_bytes()
        filename = self.file_name or getattr(self.file_data, "filename", "") or "workbook.xlsm"
        preview = self.env["tp.partner.import.batch"].preview_excel_bytes(raw_bytes, filename)
        counts = preview["counts"]
        existing = preview.get("existing_batches") or []
        parts = []
        if existing:
            latest = existing[0]
            parts.append(
                "<div class='alert alert-info' role='status'>"
                f"<strong>Tệp này đã từng được nhập</strong> (đợt <code>{html.escape(latest['batch_code'])}</code>). "
                "Bạn có thể mở thẳng đợt cũ hoặc xem phần chênh lệch bên dưới; chạy lại sẽ không tạo bản ghi trùng."
                "</div>"
            )
        if preview.get("unresolved_items"):
            items = "".join(
                f"<li><b>{html.escape(it['source_key'] or '—')}</b> ({html.escape(it['sheet'])} dòng {it['row']}): "
                f"{html.escape(it['name'] or '')} — {html.escape(it['reason'] or '')}</li>"
                for it in preview["unresolved_items"][:20]
            )
            parts.append(f"<h6>Dòng cần đối chiếu thủ công ({len(preview['unresolved_items'])})</h6><ul>{items}</ul>")
        if preview.get("proposed_updates"):
            upd_items = "".join(
                f"<li><code>{html.escape(it['source_key'])}</code> → {html.escape(it['partner_code'] or '')}: "
                f"bổ sung {', '.join(it['fields']) or 'người liên hệ'} (+{it['new_contacts']} liên hệ)</li>"
                for it in preview["proposed_updates"][:20]
            )
            parts.append(f"<h6>Đề xuất bổ sung trường trống ({len(preview['proposed_updates'])})</h6><ul>{upd_items}</ul>")
        if preview.get("preserved_conflicts"):
            parts.append(
                f"<p class='text-muted'>Có {len(preview['preserved_conflicts'])} hồ sơ đã được người dùng chỉnh khác nguồn; "
                "hệ thống sẽ giữ nguyên giá trị hiện tại và không ghi đè.</p>"
            )
        if not parts:
            parts.append("<p class='text-success'>Cấu trúc tệp hợp lệ, không phát sinh xung đột bất thường.</p>")

        self.write({
            "state": "preview",
            "source_sha256": preview["file_info"]["sha256"],
            "sheet_count": preview["file_info"]["sheet_count"],
            "sheet_names": ", ".join(s["name"] for s in preview["sheets"]),
            "already_imported": bool(existing),
            "existing_batch_id": existing[0]["id"] if existing else False,
            "rows_read": counts["rows_read"],
            "entities_unique": counts["entities_unique"],
            "to_create": counts["to_create"],
            "to_link": counts["to_link"],
            "to_update": counts["to_update"],
            "skipped_internal": counts["skipped_internal"],
            "unresolved_count": counts["unresolved"],
            "formula_issue_count": len(preview.get("formula_issues") or ()),
            "preview_html": "".join(parts),
        })
        return {
            "type": "ir.actions.act_window",
            "name": "Xem trước nhập danh bạ CRM",
            "res_model": self._name,
            "res_id": self.id,
            "view_mode": "form",
            "target": "new",
        }

    def action_open_existing_batch(self):
        self._check_access()
        self.ensure_one()
        if not self.existing_batch_id:
            raise UserError(self.env._("Chưa có đợt nhập cũ cho tệp này."))
        return {
            "type": "ir.actions.act_window",
            "name": self.existing_batch_id.batch_code,
            "res_model": "tp.partner.import.batch",
            "res_id": self.existing_batch_id.id,
            "view_mode": "form",
            "target": "current",
        }

    def action_apply(self):
        self._check_access()
        self.ensure_one()
        if self.state != "preview" or self.applied_batch_id:
            raise UserError(self.env._("Đợt nhập này đã được áp dụng hoặc chưa qua bước xem trước."))
        raw_bytes = self._decode_bytes()
        filename = self.file_name or getattr(self.file_data, "filename", "") or "workbook.xlsm"
        summary = self.env["tp.partner.import.batch"].apply_excel_bytes(
            raw_bytes,
            filename,
            batch_code=(self.batch_code or "").strip() or None,
            owner_user_id=self.env.uid,
        )
        batch_id = summary["batch_id"]
        self.write({"state": "done", "applied_batch_id": batch_id})
        return {
            "type": "ir.actions.act_window",
            "name": summary["batch_code"],
            "res_model": "tp.partner.import.batch",
            "res_id": batch_id,
            "view_mode": "form",
            "target": "current",
        }
