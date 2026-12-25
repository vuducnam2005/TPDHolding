"""Readable audit descriptions, cascade deduplication and password-confirmed removal from the working list."""
from collections import defaultdict
import json
import re
from zoneinfo import ZoneInfo

from markupsafe import Markup, escape

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.http import request

from odoo.addons.tp_organization.models.employee_audit import TpHrEmployeeAudit
from .identity import _real_photo_ids

_HIDE = object()
_VN_TZ = ZoneInfo('Asia/Ho_Chi_Minh')
_TECH_REASON = re.compile(r'^Cập nhật tài khoản/hồ sơ qua [a-z_.]+ #\d+$')
_PUNCT_ONLY_REASON = re.compile(r'^[\s.,;:\-_]*$')
_CONSECUTIVE_DUP_WINDOW_SECONDS = 180
_AUDIT_MODEL_PRIO = {
    'hr.employee': 5,
    'res.users': 4,
    'hr.version': 3,
    'resource.resource': 2,
    'res.partner': 1,
}
_ACTION_TAG_META = {
    'account_profile_change': ('Cập nhật hồ sơ', 'info'),
    'identity': ('Đồng bộ danh tính', 'info'),
    'code_correction': ('Sửa mã nhân viên', 'info'),
    'department_transfer': ('Chuyển phòng ban', 'primary'),
    'role_change': ('Đổi vai trò', 'primary'),
    'login_change': ('Đổi tên đăng nhập', 'warning'),
    'account_lock': ('Khóa tài khoản', 'warning'),
    'account_unlock': ('Mở khóa tài khoản', 'success'),
    'delete': ('Xóa hồ sơ nhập nhầm', 'danger'),
    'permanent_delete': ('Xóa vĩnh viễn', 'danger'),
}
_ACCOUNT_ACTION_LABELS = {
    'none': 'Không có tài khoản liên kết',
    'kept': 'Giữ nguyên tài khoản',
    'locked': 'Đã khóa tài khoản liên kết',
    'already_locked': 'Tài khoản đã khóa từ trước',
}
_LABELS = {
    'name': 'họ và tên', 'login': 'tên đăng nhập', 'email': 'email', 'phone': 'số điện thoại',
    'mobile': 'điện thoại di động', 'active': 'tình trạng tài khoản', 'tp_hr_locked': 'khóa tài khoản',
    'department_id': 'phòng ban', 'job_id': 'chức vụ', 'job_title': 'chức danh',
    'company_id': 'công ty', 'company_ids': 'phạm vi công ty', 'lang': 'ngôn ngữ', 'tz': 'múi giờ',
    'user_id': 'tài khoản của nhân viên', 'partner_id': 'liên hệ tài khoản',
    'resource_id': 'liên kết hồ sơ làm việc', 'employee_id': 'liên kết nhân viên',
    'work_contact_id': 'liên hệ công việc', 'work_email': 'email công việc',
    'work_phone': 'điện thoại công việc', 'mobile_phone': 'điện thoại di động',
    'parent_id': 'quản lý trực tiếp', 'work_location_id': 'nơi làm việc',
    'tp_employment_kind': 'loại hình lao động', 'signature': 'chữ ký email',
    'private_phone': 'điện thoại cá nhân', 'private_email': 'email cá nhân',
    'private_street': 'địa chỉ thường trú', 'private_street2': 'địa chỉ chi tiết',
    'private_city': 'tỉnh / thành phố', 'private_state_id': 'tỉnh / thành',
    'private_country_id': 'quốc gia', 'emergency_contact': 'người liên hệ khẩn cấp',
    'emergency_phone': 'SĐT liên hệ khẩn cấp', 'marital': 'tình trạng hôn nhân',
    'spouse_complete_name': 'họ tên vợ / chồng', 'spouse_birthdate': 'ngày sinh vợ / chồng',
    'children': 'số con', 'sex': 'giới tính', 'birthday': 'ngày sinh',
    'place_of_birth': 'nơi sinh', 'country_of_birth': 'quốc gia sinh',
    'identification_id': 'số CCCD / CMND', 'ssnid': 'mã số BHXH', 'passport_id': 'số hộ chiếu',
    'certificate': 'trình độ học vấn', 'study_field': 'chuyên ngành', 'study_school': 'trường đào tạo',
    'distance_home_work': 'khoảng cách đi làm', 'additional_note': 'ghi chú bổ sung',
    'tp_personal_defaults_confirmed': 'xác nhận thông tin cá nhân',
}
_RELATIONAL_MODELS = {
    'department_id': 'hr.department',
    'job_id': 'hr.job',
    'company_id': 'res.company',
    'company_ids': 'res.company',
    'user_id': 'res.users',
    'partner_id': 'res.partner',
    'work_contact_id': 'res.partner',
    'parent_id': 'hr.employee',
    'employee_id': 'hr.employee',
    'work_location_id': 'hr.work.location',
    'private_country_id': 'res.country',
    'private_state_id': 'res.country.state',
}
_SELECTION_TRANSLATIONS = {
    'single': 'Độc thân',
    'married': 'Đã kết hôn',
    'cohabitant': 'Sống chung',
    'widower': 'Góa',
    'divorced': 'Ly hôn',
    'male': 'Nam',
    'female': 'Nữ',
    'other': 'Khác',
    'graduate': 'Đại học',
    'bachelor': 'Cử nhân / Kỹ sư',
    'master': 'Thạc sĩ',
    'doctor': 'Tiến sĩ',
    'long_term': 'Dài hạn',
    'short_term': 'Ngắn hạn',
    'outsourced': 'Thuê ngoài / Khoán',
}


def _cap_first(text):
    cleaned = (text or '').strip()
    return (cleaned[:1].upper() + cleaned[1:]) if cleaned else ''


def _extract_initials(name):
    tokens = [w for w in re.split(r'\s+', (name or '').strip()) if w and w != '—']
    if not tokens:
        return 'NV'
    if len(tokens) == 1:
        word = re.sub(r'[^0-9A-Za-zÀ-ỹ]', '', tokens[0]) or tokens[0]
        return word[:2].upper()
    first_ch = (re.sub(r'[^0-9A-Za-zÀ-ỹ]', '', tokens[-2]) or tokens[-2])[:1]
    last_ch = (re.sub(r'[^0-9A-Za-zÀ-ỹ]', '', tokens[-1]) or tokens[-1])[:1]
    return (first_ch + last_ch).upper() or 'NV'


def _palette_index(seed):
    if isinstance(seed, int) and seed > 0:
        return seed % 6
    raw = str(seed or '')
    return sum(ord(ch) for ch in raw) % 6


def _person_bucket_key(emp_ref, acc_ref, row_id, acc_to_emp):
    eff_emp = emp_ref or (acc_to_emp.get(acc_ref, 0) if acc_ref else 0)
    if eff_emp:
        return f'emp:{eff_emp}'
    if acc_ref:
        return f'usr:{acc_ref}'
    return f'id:{row_id}'


def _normalized_profile_signature(snap):
    data = snap or {}
    raw_changes = data.get('changes') or {}
    filtered_changes = {
        k: v
        for k, v in raw_changes.items()
        if not k.startswith('image_') and k != 'tp_personal_defaults_confirmed'
    }
    for primary_field, synced_field in (
        ('work_email', 'email'),
        ('work_phone', 'phone'),
        ('mobile_phone', 'mobile'),
    ):
        if (
            primary_field in filtered_changes
            and synced_field in filtered_changes
            and isinstance(filtered_changes[synced_field], dict)
            and isinstance(filtered_changes[primary_field], dict)
            and filtered_changes[synced_field].get('after') == filtered_changes[primary_field].get('after')
        ):
            filtered_changes.pop(synced_field, None)
    return (
        json.dumps(filtered_changes, sort_keys=True, ensure_ascii=False, default=str),
        bool(data.get('image_changed')),
        bool(data.get('credential_changed')),
        tuple(sorted(data.get('credential_kinds') or ())),
    )


class AuditCleanup(models.Model):
    _inherit = 'tp.hr.employee.audit'

    active = fields.Boolean(default=True, readonly=True)
    hidden_by_id = fields.Many2one('res.users', readonly=True, ondelete='set null')
    hidden_at = fields.Datetime(readonly=True)
    time_display = fields.Char('Thời gian', compute='_compute_time_display')
    person_display = fields.Char('Nhân viên', compute='_compute_person_display')
    reason_display = fields.Text('Nội dung thay đổi', compute='_compute_reason_display')
    audit_ui_payload = fields.Json('Dữ liệu hiển thị nhật ký', compute='_compute_audit_ui')
    detail_header_html = fields.Html('Đầu trang chi tiết', compute='_compute_audit_ui', sanitize=False)
    detail_meta_html = fields.Html('Thông tin thực hiện', compute='_compute_audit_ui', sanitize=False)
    change_details_html = fields.Html(
        'Chi tiết thay đổi',
        compute='_compute_audit_ui',
        sanitize=False,
    )

    @api.depends('create_date')
    def _compute_time_display(self):
        for row in self:
            if not row.create_date:
                row.time_display = ''
                continue
            dt_utc = row.create_date.replace(tzinfo=ZoneInfo('UTC'))
            row.time_display = dt_utc.astimezone(_VN_TZ).strftime('%d/%m/%Y %H:%M')

    @api.depends('employee_name', 'account_ref', 'account_login')
    def _compute_person_display(self):
        missing_acc_ids = list({
            int(r.account_ref)
            for r in self
            if not (r.employee_name or '').strip() and r.account_ref
        })
        user_names = {}
        if missing_acc_ids:
            users = self.env['res.users'].sudo().with_context(active_test=False).browse(missing_acc_ids).exists()
            user_names = {u.id: (u.name or u.login or '') for u in users}
        for row in self:
            name = (row.employee_name or '').strip()
            if not name and row.account_ref:
                name = (user_names.get(int(row.account_ref)) or '').strip()
            if not name and row.account_login:
                name = row.account_login.strip()
            row.person_display = name or '—'

    def _merged_profile_snapshots_by_id(self):
        """Return merged snapshot dicts across same-transaction cascade siblings (including hidden ones)."""
        profile_rows = [r for r in self if r.action == 'account_profile_change']
        if not profile_rows:
            return {}
        timestamps = list({r.create_date for r in profile_rows if r.create_date})
        sibling_by_ts = defaultdict(list)
        if timestamps:
            siblings = self.sudo().with_context(active_test=False).search_read(
                [
                    ('action', '=', 'account_profile_change'),
                    ('create_date', 'in', timestamps),
                ],
                ['id', 'create_date', 'company_id', 'actor_id', 'employee_ref', 'account_ref', 'snapshot'],
            )
            for s in siblings:
                comp_id = s['company_id'][0] if isinstance(s['company_id'], (list, tuple)) else (s['company_id'] or 0)
                act_id = s['actor_id'][0] if isinstance(s['actor_id'], (list, tuple)) else (s['actor_id'] or 0)
                sibling_by_ts[(s['create_date'], comp_id, act_id)].append(s)

        acc_maps = {}
        grouped = defaultdict(list)
        for ts_key, items in sibling_by_ts.items():
            acc_to_emp = {
                int(it['account_ref']): int(it['employee_ref'])
                for it in items
                if it.get('account_ref') and it.get('employee_ref')
            }
            acc_maps[ts_key] = acc_to_emp
            for it in items:
                pkey = _person_bucket_key(
                    int(it.get('employee_ref') or 0),
                    int(it.get('account_ref') or 0),
                    it['id'],
                    acc_to_emp,
                )
                grouped[(ts_key, pkey)].append(it)

        result = {}
        for row in profile_rows:
            own_snap = dict(row.snapshot or {})
            if not row.create_date:
                result[row.id] = own_snap
                continue
            ts_key = (row.create_date, row.company_id.id or 0, row.actor_id.id or 0)
            acc_to_emp = acc_maps.get(ts_key, {})
            pkey = _person_bucket_key(row.employee_ref or 0, row.account_ref or 0, row.id, acc_to_emp)
            cluster = grouped.get((ts_key, pkey))
            if not cluster or len(cluster) <= 1:
                result[row.id] = own_snap
                continue
            ordered = sorted(
                cluster,
                key=lambda it: (
                    _AUDIT_MODEL_PRIO.get((it.get('snapshot') or {}).get('model', ''), 0),
                    it['id'],
                ),
            )
            merged_changes = {}
            image_changed = False
            credential_changed = False
            cred_kinds = set()
            primary_model = own_snap.get('model', '')
            for it in ordered:
                snap = it.get('snapshot') or {}
                image_changed = image_changed or bool(snap.get('image_changed'))
                credential_changed = credential_changed or bool(snap.get('credential_changed'))
                cred_kinds.update(snap.get('credential_kinds') or ())
                if snap.get('model'):
                    primary_model = snap['model']
                for k, diff in (snap.get('changes') or {}).items():
                    if k.startswith('image_') or k == 'tp_personal_defaults_confirmed':
                        continue
                    if k not in merged_changes:
                        merged_changes[k] = dict(diff) if isinstance(diff, dict) else {'before': None, 'after': diff}
                    elif isinstance(diff, dict):
                        merged_changes[k]['before'] = diff.get('before')
                        merged_changes[k]['after'] = diff.get('after')
            for primary_field, synced_field in (
                ('work_email', 'email'),
                ('work_phone', 'phone'),
                ('mobile_phone', 'mobile'),
            ):
                if (
                    primary_field in merged_changes
                    and synced_field in merged_changes
                    and merged_changes[synced_field].get('after') == merged_changes[primary_field].get('after')
                ):
                    merged_changes.pop(synced_field, None)
            merged_payload = {
                **own_snap,
                'model': primary_model,
                'changes': merged_changes,
                'image_changed': image_changed,
                'credential_changed': credential_changed,
            }
            if cred_kinds:
                merged_payload['credential_kinds'] = sorted(cred_kinds)
            result[row.id] = merged_payload
        return result

    def _field_label(self, key, model_name=''):
        label = _LABELS.get(key)
        if label:
            return label
        model = self.env.get(model_name or '')
        field = model._fields.get(key) if model is not None else None
        return field.string if field else 'thông tin hồ sơ'

    def _credential_audit_spec(self, row, snap):
        cred_kinds = set((snap or {}).get('credential_kinds') or ())
        login_note = f' ({row.account_login})' if row.account_login else ''
        if 'totp' in cred_kinds and 'password' not in cred_kinds:
            return {
                'noun': 'xác thực hai lớp (2FA)',
                'field': 'Xác thực 2 lớp (2FA)',
                'before': 'Thiết lập trước đó',
                'after': f'Đã cập nhật xác thực 2FA{login_note}',
            }
        return {
            'noun': 'mật khẩu đăng nhập',
            'field': 'Mật khẩu đăng nhập',
            'before': '•••••••• (mật khẩu cũ)',
            'after': f'Đã đặt mật khẩu mới{login_note}',
        }

    @api.depends('reason', 'snapshot', 'action', 'account_login')
    def _compute_reason_display(self):
        merged_map = self._merged_profile_snapshots_by_id()
        for row in self:
            raw_reason = (row.reason or '').strip()
            if row.action != 'account_profile_change' or not _TECH_REASON.fullmatch(raw_reason):
                if _PUNCT_ONLY_REASON.fullmatch(raw_reason):
                    if row.action == 'account_lock':
                        login_note = f' ({row.account_login})' if row.account_login else ''
                        row.reason_display = f'Khóa tài khoản đăng nhập{login_note}.'
                    elif row.action == 'account_unlock':
                        login_note = f' ({row.account_login})' if row.account_login else ''
                        row.reason_display = f'Mở khóa tài khoản đăng nhập{login_note}.'
                    else:
                        row.reason_display = raw_reason or '—'
                else:
                    row.reason_display = row.reason
                continue
            data = merged_map.get(row.id) if row.id else (row.snapshot or {})
            if data is None:
                data = row.snapshot or {}
            changes = data.get('changes') or {}
            labels = []
            for key in changes:
                if key.startswith('image_') or key == 'tp_personal_defaults_confirmed':
                    continue
                label = self._field_label(key, data.get('model', ''))
                if label not in labels:
                    labels.append(label)
            if data.get('image_changed') and 'ảnh đại diện' not in labels:
                labels.append('ảnh đại diện')
            if data.get('credential_changed'):
                cred_noun = self._credential_audit_spec(row, data)['noun']
                if cred_noun not in labels:
                    labels.append(cred_noun)
            row.reason_display = (
                'Cập nhật ' + ', '.join(labels) + '.'
                if labels
                else 'Đồng bộ thông tin giữa hồ sơ nhân viên và tài khoản.'
            )

    def _format_audit_value(self, key, val):
        if isinstance(val, bool):
            if key == 'active':
                return 'Đang hoạt động' if val else 'Ngừng hoạt động'
            if key == 'tp_hr_locked':
                return 'Đã khóa' if val else 'Không khóa'
            if val is True:
                return 'Có'
        if val is None or val is False or val == '' or val == []:
            return 'Chưa khai báo'
        rel_model = _RELATIONAL_MODELS.get(key)
        if rel_model and rel_model in self.env:
            ids = [int(x) for x in val if isinstance(x, int) or (isinstance(x, str) and x.isdigit())] if isinstance(val, list) else (
                [int(val)] if isinstance(val, int) else []
            )
            if not ids:
                return 'Chưa khai báo'
            recs = self.env[rel_model].sudo().with_context(active_test=False).browse(ids).exists()
            names = [r.display_name or getattr(r, 'name', '') or f'#{r.id}' for r in recs]
            return ', '.join(names) if names else ', '.join(f'#{i}' for i in ids)
        if isinstance(val, list):
            return ', '.join(str(x) for x in val) if val else 'Chưa khai báo'
        sval = str(val)
        return _SELECTION_TRANSLATIONS.get(sval, sval)

    def _build_audit_change_items(self, row, snap):
        """Build structured list of edited items [{field, kind, before, after}] + optional human note."""
        items = []
        note = ''
        raw_reason = (row.reason or '').strip()
        is_tech_reason = bool(_TECH_REASON.fullmatch(raw_reason))
        is_punct_reason = bool(_PUNCT_ONLY_REASON.fullmatch(raw_reason))

        if row.action == 'account_profile_change':
            changes = snap.get('changes') or {}
            model_name = snap.get('model', '')
            for key, diff in changes.items():
                if key.startswith('image_') or key == 'tp_personal_defaults_confirmed':
                    continue
                label = _cap_first(self._field_label(key, model_name))
                before_txt = self._format_audit_value(key, diff.get('before') if isinstance(diff, dict) else None)
                after_txt = self._format_audit_value(key, diff.get('after') if isinstance(diff, dict) else diff)
                items.append({
                    'field': label,
                    'kind': 'diff',
                    'before': before_txt,
                    'after': after_txt,
                })
            if snap.get('image_changed'):
                items.append({
                    'field': 'Ảnh đại diện',
                    'kind': 'event',
                    'before': 'Ảnh trước đó',
                    'after': 'Đã cập nhật ảnh mới',
                })
            if snap.get('credential_changed'):
                cred = self._credential_audit_spec(row, snap)
                items.append({
                    'field': cred['field'],
                    'kind': 'event',
                    'before': cred['before'],
                    'after': cred['after'],
                })
            if not is_tech_reason and not is_punct_reason and raw_reason:
                note = raw_reason
        elif row.action == 'login_change':
            old_login = snap.get('old_login') or '—'
            new_login = snap.get('new_login') or row.account_login or '—'
            items.append({
                'field': 'Tên đăng nhập',
                'kind': 'diff',
                'before': str(old_login),
                'after': str(new_login),
            })
            if raw_reason and not is_punct_reason and not raw_reason.startswith('Đổi tên đăng nhập'):
                note = raw_reason
        elif row.action == 'code_correction':
            items.append({
                'field': 'Mã nhân viên',
                'kind': 'diff',
                'before': row.employee_code or '—',
                'after': row.new_code or '—',
            })
            if raw_reason and not is_punct_reason:
                note = raw_reason
        elif row.action in ('account_lock', 'account_unlock'):
            before_dict = snap.get('before') or {}
            if before_dict.get('tp_hr_locked'):
                before_state = 'Đã khóa'
            elif before_dict.get('active') is False:
                before_state = 'Ngừng hoạt động'
            else:
                before_state = 'Đang hoạt động'
            after_state = 'Đã khóa' if row.action == 'account_lock' else 'Đang hoạt động'
            field_lbl = f'Tài khoản ({row.account_login})' if row.account_login else 'Trạng thái tài khoản'
            items.append({
                'field': field_lbl,
                'kind': 'diff',
                'before': before_state,
                'after': after_state,
            })
            if raw_reason and not is_punct_reason:
                note = raw_reason
        elif row.action == 'department_transfer':
            old_dept = self._format_audit_value('department_id', (snap.get('before') or {}).get('department'))
            new_dept = self._format_audit_value('department_id', (snap.get('after') or {}).get('department'))
            items.append({
                'field': 'Phòng ban',
                'kind': 'diff',
                'before': old_dept,
                'after': new_dept,
            })
            if raw_reason and not is_punct_reason:
                note = raw_reason
        elif row.action == 'role_change':
            role_map = {'head': 'Trưởng phòng', 'staff': 'Nhân viên'}
            old_raw = (snap.get('before') or {}).get('role') or snap.get('old_role')
            old_role = role_map.get(old_raw, old_raw or 'Trước khi đổi')
            new_role = role_map.get(snap.get('new_role'), snap.get('new_role') or 'Đã cập nhật')
            items.append({
                'field': 'Vai trò nghiệp vụ',
                'kind': 'diff',
                'before': str(old_role),
                'after': str(new_role),
            })
            if raw_reason and not is_punct_reason:
                note = raw_reason
        elif row.action == 'identity':
            items.append({
                'field': 'Danh tính hồ sơ',
                'kind': 'event',
                'before': 'Trước đồng bộ',
                'after': 'Đã đồng bộ họ tên & ảnh đại diện với tài khoản',
            })
            if raw_reason and not is_punct_reason:
                note = raw_reason
        elif row.action in ('delete', 'permanent_delete'):
            target_label = (
                f'{row.person_display} ({row.employee_code})'
                if row.employee_code
                else row.person_display
            )
            after_del = 'Đã xóa vĩnh viễn hồ sơ' if row.action == 'permanent_delete' else 'Đã xóa hồ sơ nhập nhầm'
            if row.account_action and row.account_action in _ACCOUNT_ACTION_LABELS:
                after_del = f"{after_del} · {_ACCOUNT_ACTION_LABELS[row.account_action]}"
            items.append({
                'field': 'Hồ sơ nhân sự',
                'kind': 'diff',
                'before': target_label,
                'after': after_del,
            })
            if raw_reason and not is_punct_reason:
                note = raw_reason
        elif raw_reason and not is_punct_reason:
            note = raw_reason

        return items, note

    def _batch_identity_directory(self):
        """Batch-resolve safe avatar URLs, initials and department/job info without N+1 queries."""
        Emp = self.env['hr.employee'].sudo().with_context(active_test=False)
        Users = self.env['res.users'].sudo().with_context(active_test=False)
        allowed_company_ids = set(self.env.companies.ids)
        can_read_emp = bool(
            self.env.uid == SUPERUSER_ID
            or self.env(su=False)['hr.employee'].has_access('read')
        )
        can_read_partner = bool(
            self.env.uid == SUPERUSER_ID
            or self.env(su=False)['res.partner'].has_access('read')
        )

        emp_ids = {int(r.employee_ref) for r in self if r.employee_ref and r.employee_ref > 0}
        user_ids = {int(r.account_ref) for r in self if r.account_ref and r.account_ref > 0}
        user_ids |= {r.actor_id.id for r in self if r.actor_id}

        emps = Emp.browse(list(emp_ids)).exists() if emp_ids else Emp.browse()
        if user_ids:
            actor_emps = Emp.search([('user_id', 'in', list(user_ids))])
            emps |= actor_emps
        emp_by_id = {e.id: e for e in emps}
        emp_by_uid = {}
        for e in emps:
            if e.user_id and e.user_id.id not in emp_by_uid:
                emp_by_uid[e.user_id.id] = e

        users = Users.browse(list(user_ids)).exists() if user_ids else Users.browse()
        user_by_id = {u.id: u for u in users}

        real_emp_photos = Emp._tp_real_avatar_ids(emps.ids) if emps else set()
        partner_ids = [u.partner_id.id for u in users if u.partner_id]
        real_partner_photos = _real_photo_ids(self.env, 'res.partner', partner_ids) if partner_ids else set()

        def emp_avatar_urls(emp):
            if not emp or not can_read_emp or emp.id not in real_emp_photos:
                return '', ''
            if emp.company_id and emp.company_id.id not in allowed_company_ids:
                return '', ''
            ver = emp._tp_get_avatar_version()
            return (
                f'/web/image/hr.employee/{emp.id}/avatar_128?unique={ver}',
                f'/web/image/hr.employee/{emp.id}/avatar_1920?unique={ver}',
            )

        def user_avatar_urls(user):
            if not user:
                return '', ''
            linked_emp = emp_by_uid.get(user.id)
            if linked_emp:
                url128, url1920 = emp_avatar_urls(linked_emp)
                if url128:
                    return url128, url1920
            partner = user.partner_id
            if not partner or not can_read_partner or partner.id not in real_partner_photos:
                return '', ''
            if partner.company_id and partner.company_id.id not in allowed_company_ids:
                return '', ''
            ver = partner.tp_avatar_version or (
                str(int(partner.write_date.timestamp())) if partner.write_date else '0'
            )
            return (
                f'/web/image/res.partner/{partner.id}/avatar_128?unique={ver}',
                f'/web/image/res.partner/{partner.id}/avatar_1920?unique={ver}',
            )

        return emp_by_id, emp_by_uid, user_by_id, emp_avatar_urls, user_avatar_urls

    @staticmethod
    def _render_avatar_html(avatar_url, initials, palette, size_cls='o_tp_ant_av_md'):
        p_cls = f'o_tp_ant_av_p{int(palette) % 6}'
        if avatar_url:
            return Markup(
                '<span class="o_tp_ant_avatar {size_cls} {p_cls}">'
                '<img src="{url}" alt="" loading="lazy"/>'
                '</span>'
            ).format(size_cls=size_cls, p_cls=p_cls, url=escape(avatar_url))
        return Markup(
            '<span class="o_tp_ant_avatar o_tp_ant_avatar_text {size_cls} {p_cls}">{ini}</span>'
        ).format(size_cls=size_cls, p_cls=p_cls, ini=escape(initials))

    @api.depends(
        'reason', 'snapshot', 'action', 'employee_ref', 'employee_name', 'employee_code',
        'new_code', 'account_ref', 'account_login', 'account_action', 'actor_id', 'actor_name',
        'request_id', 'verification', 'create_date',
    )
    def _compute_audit_ui(self):
        merged_map = self._merged_profile_snapshots_by_id()
        emp_by_id, emp_by_uid, user_by_id, emp_avatar_urls, user_avatar_urls = self._batch_identity_directory()

        for row in self:
            snap = (
                merged_map.get(row.id, row.snapshot or {})
                if row.action == 'account_profile_change'
                else (row.snapshot or {})
            )
            emp = emp_by_id.get(row.employee_ref) if row.employee_ref else None
            if not emp and row.account_ref:
                emp = emp_by_uid.get(row.account_ref)
            target_user = user_by_id.get(row.account_ref) if row.account_ref else (emp.user_id if emp else None)

            p_url128, p_url1920 = emp_avatar_urls(emp)
            if not p_url128 and target_user:
                p_url128, p_url1920 = user_avatar_urls(target_user)

            person_name = row.person_display or '—'
            person_seed = row.employee_ref or row.account_ref or person_name
            person_initials = _extract_initials(person_name)
            person_palette = _palette_index(person_seed)
            dept_name = emp.department_id.name if (emp and emp.department_id) else ''
            job_name = (emp.job_id.name or emp.job_title or '') if emp else ''
            eff_login = row.account_login or (target_user.login if target_user else '') or ''

            actor_user = user_by_id.get(row.actor_id.id) if row.actor_id else None
            actor_name = (row.actor_name or (actor_user.name if actor_user else '') or 'Hệ thống').strip()
            a_url128, _a_url1920 = user_avatar_urls(actor_user) if actor_user else ('', '')
            actor_initials = _extract_initials(actor_name)
            actor_palette = _palette_index(row.actor_id.id if row.actor_id else actor_name)

            items, note = self._build_audit_change_items(row, snap)
            headline = ''
            if not items:
                headline = note or row.reason_display or 'Đồng bộ thông tin hồ sơ.'

            row.audit_ui_payload = {
                'person': {
                    'name': person_name,
                    'code': row.employee_code or '',
                    'login': eff_login,
                    'dept': dept_name,
                    'job': job_name,
                    'initials': person_initials,
                    'palette': person_palette,
                    'avatar_url': p_url128,
                    'avatar_full_url': p_url1920 or p_url128,
                },
                'actor': {
                    'name': actor_name,
                    'initials': actor_initials,
                    'palette': actor_palette,
                    'avatar_url': a_url128,
                },
                'items': items,
                'note': note,
                'headline': headline,
            }

            # 1. Detail Header HTML (Avatar 56px + Name + Code Tag + Semantic Action Tag + Role/Account Subtitle)
            action_label, action_tone = _ACTION_TAG_META.get(
                row.action, (dict(self._fields['action']._description_selection(self.env)).get(row.action, row.action), 'default'),
            )
            person_av_lg = self._render_avatar_html(p_url128, person_initials, person_palette, 'o_tp_ant_av_lg')
            code_badge = (
                Markup('<span class="o_tp_ant_code_tag">{code}</span>').format(code=escape(row.employee_code))
                if row.employee_code
                else Markup('')
            )
            action_badge = Markup(
                '<span class="o_tp_ant_tag o_tp_ant_tag_{tone}">{label}</span>'
            ).format(tone=escape(action_tone), label=escape(action_label))

            sub_parts = [p for p in (dept_name, job_name) if p]
            if eff_login:
                sub_parts.append(f'Tài khoản: {eff_login}')
            if not emp and row.action in ('delete', 'permanent_delete'):
                sub_parts.append('Hồ sơ đã ngừng tồn tại trên danh sách nhân sự')
            subtitle_html = (
                Markup('<div class="o_tp_ant_hero_meta">{meta}</div>').format(meta=escape(' · '.join(sub_parts)))
                if sub_parts
                else Markup('')
            )

            row.detail_header_html = Markup(
                '<div class="o_tp_ant_hero">'
                '{avatar}'
                '<div class="o_tp_ant_hero_body">'
                '<div class="o_tp_ant_audit_title_row">'
                '<h2 class="o_tp_ant_audit_name">{name}</h2>'
                '{code_badge}{action_badge}'
                '</div>'
                '{subtitle}'
                '</div>'
                '</div>'
            ).format(
                avatar=person_av_lg,
                name=escape(person_name),
                code_badge=code_badge,
                action_badge=action_badge,
                subtitle=subtitle_html,
            )

            # 2. Detail Metadata HTML (Clean Ant Design Descriptions — zero technical noise)
            actor_av_sm = self._render_avatar_html(a_url128, actor_initials, actor_palette, 'o_tp_ant_av_xs')
            meta_cells = [
                (
                    'Thời điểm thực hiện',
                    Markup('<span class="o_tp_ant_mono_val">{t}</span>').format(t=escape(row.time_display or '—')),
                ),
                (
                    'Người thực hiện',
                    Markup('<span class="o_tp_ant_inline_actor">{av}<span>{nm}</span></span>').format(
                        av=actor_av_sm, nm=escape(actor_name),
                    ),
                ),
                (
                    'Tài khoản liên kết',
                    Markup('<span class="o_tp_ant_login_pill">{lg}</span>').format(lg=escape(eff_login))
                    if eff_login
                    else Markup('<span class="text-muted">Chưa liên kết</span>'),
                ),
            ]
            if row.new_code:
                meta_cells.append(('Mã sau khi sửa', Markup('<span class="o_tp_ant_code_tag">{c}</span>').format(c=escape(row.new_code))))
            if row.account_action and row.action in ('delete', 'permanent_delete'):
                acc_act_txt = _ACCOUNT_ACTION_LABELS.get(row.account_action, row.account_action)
                meta_cells.append(('Xử lý tài khoản', escape(acc_act_txt)))
            if row.request_id and row.action in ('delete', 'permanent_delete'):
                meta_cells.append(('Mã yêu cầu xác nhận', Markup('<span class="o_tp_ant_mono_val">{r}</span>').format(r=escape(row.request_id))))
            if note:
                meta_cells.append(('Lý do / Ghi chú', escape(note)))

            cell_html = Markup('').join(
                Markup(
                    '<div class="o_tp_ant_meta_item">'
                    '<div class="o_tp_ant_meta_label">{lbl}</div>'
                    '<div class="o_tp_ant_meta_value">{val}</div>'
                    '</div>'
                ).format(lbl=escape(lbl), val=val)
                for lbl, val in meta_cells
            )
            row.detail_meta_html = Markup('<div class="o_tp_ant_meta_grid">{cells}</div>').format(cells=cell_html)

            # 3. Detail Change Breakdown HTML (Specific Field | Old Value | New Value)
            if not items:
                row.change_details_html = Markup(
                    '<div class="o_tp_ant_diff_empty">{msg}</div>'
                ).format(msg=escape(headline))
                continue

            body_parts = []
            for item in items:
                after_cell = Markup('<span class="o_tp_ant_pill_new">{after}</span>').format(
                    after=escape(item['after']),
                )
                if item['field'] == 'Ảnh đại diện' and p_url128:
                    after_cell = Markup(
                        '<span class="o_tp_ant_diff_img_preview">'
                        '<img src="{url}" alt="" loading="lazy"/>'
                        '<span class="o_tp_ant_pill_new">{after}</span>'
                        '</span>'
                    ).format(url=escape(p_url128), after=escape(item['after']))
                body_parts.append(
                    Markup(
                        '<tr>'
                        '<td class="o_tp_ant_diff_field">{field}</td>'
                        '<td class="o_tp_ant_diff_before"><span class="o_tp_ant_pill_old">{before}</span></td>'
                        '<td class="o_tp_ant_diff_after">{after_cell}</td>'
                        '</tr>'
                    ).format(
                        field=escape(item['field']),
                        before=escape(item['before']),
                        after_cell=after_cell,
                    )
                )
            row.change_details_html = (
                Markup(
                    '<div class="o_tp_ant_diff_wrap">'
                    '<table class="o_tp_ant_diff_table">'
                    '<thead><tr>'
                    '<th>Mục chỉnh sửa</th>'
                    '<th>Giá trị trước khi sửa</th>'
                    '<th>Giá trị sau khi sửa</th>'
                    '</tr></thead>'
                    '<tbody>'
                )
                + Markup('').join(body_parts)
                + Markup('</tbody></table></div>')
            )

    @api.model
    def _tp_deduplicate_cascade_audit(self):
        """Idempotently hide redundant cascade and consecutive identical account_profile_change rows.

        Never physically deletes audit rows or alters immutable fields/tombstones.
        """
        active_rows = self.sudo().search([('active', '=', True)], order='id asc')
        if not active_rows:
            return 0

        to_hide = self.sudo().browse()

        # Pass 1: exact same-transaction timestamp cascade clusters
        by_ts = defaultdict(list)
        for row in active_rows:
            by_ts[(row.create_date, row.company_id.id or 0, row.actor_id.id or 0)].append(row)

        for _ts_key, ts_rows in by_ts.items():
            if len(ts_rows) <= 1:
                continue
            acc_to_emp = {
                r.account_ref: r.employee_ref
                for r in ts_rows
                if r.account_ref and r.employee_ref
            }
            by_person = defaultdict(list)
            for r in ts_rows:
                pkey = _person_bucket_key(r.employee_ref or 0, r.account_ref or 0, r.id, acc_to_emp)
                by_person[pkey].append(r)

            for _pkey, cluster in by_person.items():
                if len(cluster) <= 1:
                    continue
                dedicated = [r for r in cluster if r.action != 'account_profile_change']
                profiles = [r for r in cluster if r.action == 'account_profile_change']
                if dedicated:
                    for r in profiles:
                        to_hide |= r
                elif len(profiles) > 1:
                    winner = max(
                        profiles,
                        key=lambda r: (
                            _AUDIT_MODEL_PRIO.get((r.snapshot or {}).get('model', ''), 0),
                            bool(r.employee_ref),
                            len((r.snapshot or {}).get('changes') or {}),
                            r.id,
                        ),
                    )
                    for r in profiles:
                        if r.id != winner.id:
                            to_hide |= r

        # Pass 2: consecutive identical technical account_profile_change rows for the same person
        # within _CONSECUTIVE_DUP_WINDOW_SECONDS (e.g. legacy avatar upload followed by form save 15-120s later).
        surviving = [r for r in active_rows if r.id not in set(to_hide.ids)]
        global_acc_to_emp = {
            r.account_ref: r.employee_ref
            for r in surviving
            if r.account_ref and r.employee_ref
        }
        missing_accs = {r.account_ref for r in surviving if r.account_ref and r.account_ref not in global_acc_to_emp}
        if missing_accs:
            for emp in self.env['hr.employee'].sudo().with_context(active_test=False).search([
                ('user_id', 'in', list(missing_accs)),
            ]):
                if emp.user_id:
                    global_acc_to_emp.setdefault(emp.user_id.id, emp.id)

        merged_map = self.sudo().browse([r.id for r in surviving])._merged_profile_snapshots_by_id()
        by_actor_person = defaultdict(list)
        for r in surviving:
            pkey = _person_bucket_key(r.employee_ref or 0, r.account_ref or 0, r.id, global_acc_to_emp)
            by_actor_person[(r.company_id.id or 0, r.actor_id.id or 0, pkey)].append(r)

        for _ap_key, timeline in by_actor_person.items():
            if len(timeline) <= 1:
                continue
            ordered = sorted(timeline, key=lambda r: (r.create_date or fields.Datetime.now(), r.id))
            prev_kept = None
            for curr in ordered:
                if (
                    prev_kept is not None
                    and prev_kept.action == 'account_profile_change'
                    and curr.action == 'account_profile_change'
                    and prev_kept.create_date
                    and curr.create_date
                    and _TECH_REASON.fullmatch((prev_kept.reason or '').strip())
                    and _TECH_REASON.fullmatch((curr.reason or '').strip())
                    and 0 <= (curr.create_date - prev_kept.create_date).total_seconds() <= _CONSECUTIVE_DUP_WINDOW_SECONDS
                ):
                    sig_prev = _normalized_profile_signature(merged_map.get(prev_kept.id, prev_kept.snapshot or {}))
                    sig_curr = _normalized_profile_signature(merged_map.get(curr.id, curr.snapshot or {}))
                    if sig_prev == sig_curr:
                        prio_prev = (
                            _AUDIT_MODEL_PRIO.get((prev_kept.snapshot or {}).get('model', ''), 0),
                            bool(prev_kept.employee_ref),
                        )
                        prio_curr = (
                            _AUDIT_MODEL_PRIO.get((curr.snapshot or {}).get('model', ''), 0),
                            bool(curr.employee_ref),
                        )
                        if prio_curr >= prio_prev:
                            to_hide |= prev_kept
                            prev_kept = curr
                        else:
                            to_hide |= curr
                        continue
                prev_kept = curr

        if to_hide:
            to_hide.with_context(_tp_hide_audit=_HIDE).write({
                'active': False,
                'hidden_at': fields.Datetime.now(),
            })
        return len(to_hide)

    @api.model
    def _tp_removed_identities(self, company_id, source_codes=(), employee_codes=()):
        # Hidden deletion rows remain tombstones: imports must not recreate deleted people.
        return super(AuditCleanup, self.with_context(active_test=False))._tp_removed_identities(company_id, source_codes, employee_codes)

    def _tp_cleanup_rights(self):
        actor = self.env.user
        if not actor.active or actor.share or not actor.has_group('base.group_system'):
            raise AccessError(self.env._('Chỉ admin được xóa nhật ký khỏi danh sách.'))
        if hasattr(actor, '_tp_has_live_admin_grant') and not (
                actor._tp_is_original_admin() or actor._tp_has_live_admin_grant()):
            raise AccessError(self.env._('Quyền quản trị không còn hiệu lực.'))
        self.check_access('read')
        if any(row.company_id not in self.env.companies for row in self):
            raise AccessError(self.env._('Có nhật ký ngoài phạm vi công ty được phép.'))

    def action_hide_from_list(self):
        self._tp_cleanup_rights()
        if not self:
            raise UserError(self.env._('Vui lòng chọn ít nhất một dòng nhật ký.'))
        wizard = self.env['tp.hr.audit.cleanup'].create({'audit_ids': [fields.Command.set(self.ids)]})
        return {'type': 'ir.actions.act_window', 'name': 'Xóa nhật ký khỏi danh sách',
                'res_model': wizard._name, 'res_id': wizard.id, 'view_mode': 'form', 'target': 'new',
                'context': {'dialog_size': 'medium'}}

    def write(self, vals):
        if self.env.context.get('_tp_hide_audit') is _HIDE and set(vals) <= {'active', 'hidden_by_id', 'hidden_at'}:
            # Skip only the immutable base audit write, preserving native ORM validation.
            return super(TpHrEmployeeAudit, self).write(vals)
        return super().write(vals)


class AuditCleanupWizard(models.TransientModel):
    _name = 'tp.hr.audit.cleanup'
    _table = 'tp_tam_xoa_nhat_ky_nhan_su'
    _description = 'Xác nhận xóa nhật ký khỏi danh sách'

    audit_ids = fields.Many2many('tp.hr.employee.audit', readonly=True, relation='tp_lk_tam_xoa_nhat_ky_nhan_su_nhat_ky', column1='tp_hr_audit_cleanup_id', column2='tp_hr_employee_audit_id')
    count = fields.Integer(compute='_compute_count', string='Số dòng đã chọn')
    password = fields.Char(store=False, string='Mật khẩu của bạn')

    @api.depends('audit_ids')
    def _compute_count(self):
        for wizard in self:
            wizard.count = len(wizard.audit_ids)

    def action_confirm(self):
        self.ensure_one()
        if not request or request.session.uid != self.env.uid:
            raise AccessError(self.env._('Phiên đăng nhập không hợp lệ.'))
        self.check_access('write')
        if self.create_uid.id != self.env.uid:
            raise AccessError(self.env._('Chỉ được xác nhận yêu cầu do chính bạn tạo.'))
        rows = self.audit_ids.exists()
        rows._tp_cleanup_rights()
        password = self.env.context.get('password')
        if not isinstance(password, str) or not password:
            raise UserError(self.env._('Vui lòng nhập mật khẩu của tài khoản đang đăng nhập.'))
        failure = self.env['hr.employee']._tp_verify_admin_password(password)
        if failure:
            raise UserError(failure)
        rows._tp_cleanup_rights()
        rows.sudo().with_context(_tp_hide_audit=_HIDE).write({
            'active': False, 'hidden_by_id': self.env.uid, 'hidden_at': fields.Datetime.now(),
        })
        return {'type': 'ir.actions.client', 'tag': 'reload'}
