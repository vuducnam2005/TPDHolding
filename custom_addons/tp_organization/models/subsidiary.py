import logging
import re
import unicodedata

from odoo import api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

_logger = logging.getLogger(__name__)

DEFAULT_MOTHER_COMPANY_NAME = 'Công ty cổ phần Tấn Phát'
DEFAULT_MOTHER_SHORT_NAME = 'Tấn Phát'
_CODE_CLEAN_RE = re.compile(r'[^A-Z0-9._-]+')

CANONICAL_SUBSIDIARIES = (
    {
        'code': 'CONG_NGHE',
        'name': 'Công nghệ',
        'sequence': 10,
        'color': 2,
    },
    {
        'code': 'TACICO',
        'name': 'TACICO',
        'sequence': 20,
        'color': 9,
    },
    {
        'code': 'XN22.12',
        'name': 'XN22.12',
        'sequence': 30,
        'color': 4,
    },
)

CANONICAL_SUBSIDIARY_SEQUENCES = {
    spec['code']: spec['sequence']
    for spec in CANONICAL_SUBSIDIARIES
}


def _fold_vi(text):
    raw = str(text or '').strip()
    if not raw:
        return ''
    normalized = unicodedata.normalize('NFKD', raw)
    stripped = ''.join(ch for ch in normalized if not unicodedata.combining(ch))
    return ' '.join(stripped.replace('đ', 'd').replace('Đ', 'D').casefold().split())


def mother_company_short_name(company):
    """Compact display label for Mother Company ('Tấn Phát' instead of long legal name)."""
    name = (company.name if company else '') or ''
    folded = _fold_vi(name)
    if not folded or folded in ('cong ty co phan tan phat', 'cong ty cp tan phat', 'tan phat'):
        return DEFAULT_MOTHER_SHORT_NAME
    return name.strip()


def _normalize_subsidiary_code(raw_code):
    text = str(raw_code or '').strip()
    if not text:
        return ''
    normalized = unicodedata.normalize('NFKD', text)
    stripped = ''.join(ch for ch in normalized if not unicodedata.combining(ch))
    stripped = stripped.replace('đ', 'd').replace('Đ', 'D').upper()
    cleaned = _CODE_CLEAN_RE.sub('_', stripped).strip('_')
    return cleaned


def _initials_for_name(name):
    parts = [p for p in str(name or '').strip().split() if p]
    if not parts:
        return '?'
    if len(parts) == 1:
        return parts[0][:2].upper()
    return f'{parts[0][0]}{parts[-1][0]}'.upper()


def _department_matches_tokens(dept, tokens):
    """Check both active translation and stored en_US/vi_VN translations of hr.department.name."""
    candidates = set()
    for lang in (None, 'vi_VN', 'en_US'):
        rec = dept.with_context(lang=lang) if lang else dept
        folded = _fold_vi(rec.name)
        if folded:
            candidates.add(folded)
    return bool(candidates & tokens)


def _set_department_name_all_langs(dept, new_name):
    """Update department name cleanly across vi_VN and en_US translations."""
    dept.with_context(lang='en_US').write({'name': new_name})
    dept.with_context(lang='vi_VN').write({'name': new_name})


class TpSubsidiary(models.Model):
    _name = 'tp.subsidiary'
    _table = 'tp_cong_ty_con'
    _description = 'Công ty thành viên hệ sinh thái TPD Holding'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _order = 'sequence, id'
    _check_company_auto = True

    name = fields.Char(string='Tên công ty thành viên', required=True, tracking=True)
    code = fields.Char(string='Mã đơn vị', required=True, index=True, copy=False, tracking=True)
    legal_name = fields.Char(string='Tên pháp lý đầy đủ', tracking=True)
    tax_code = fields.Char(string='Mã số thuế', tracking=True)
    address = fields.Char(string='Địa chỉ trụ sở / đơn vị', tracking=True)
    phone = fields.Char(string='Số điện thoại')
    email = fields.Char(string='Email liên hệ')
    director_employee_id = fields.Many2one(
        'hr.employee',
        string='Giám đốc / Người đứng đầu',
        check_company=True,
        ondelete='set null',
        tracking=True,
    )
    director_display_name = fields.Char(
        string='Giám đốc / Người đứng đầu',
        compute='_compute_director_display',
    )
    director_job_title = fields.Char(
        string='Chức danh người đứng đầu',
        compute='_compute_director_display',
    )
    color = fields.Integer(string='Màu nhận diện', default=4)
    sequence = fields.Integer(string='Thứ tự hiển thị', default=10, index=True)
    company_id = fields.Many2one(
        'res.company',
        string='Công ty mẹ',
        required=True,
        default=lambda self: self.env.company,
        index=True,
    )
    department_ids = fields.One2many(
        'hr.department',
        'tp_subsidiary_id',
        string='Phòng ban / Bộ phận trực thuộc',
    )
    employee_ids = fields.One2many(
        'hr.employee',
        'tp_subsidiary_id',
        string='Nhân sự trực thuộc',
    )
    department_count = fields.Integer(
        string='Số phòng ban',
        compute='_compute_counts',
    )
    employee_count = fields.Integer(
        string='Số nhân sự',
        compute='_compute_counts',
    )
    notes = fields.Text(string='Lĩnh vực hoạt động / Ghi chú')
    active = fields.Boolean(string='Đang hoạt động', default=True, tracking=True)

    _tp_company_code_unique = models.Constraint(
        'UNIQUE(company_id, code)',
        'Mã công ty thành viên phải là duy nhất trong cùng một công ty mẹ.',
    )

    @api.depends('director_employee_id')
    def _compute_director_display(self):
        for rec in self:
            director = rec.sudo().director_employee_id
            if director and director.active and director.company_id == rec.company_id:
                rec.director_display_name = director.name or ''
                rec.director_job_title = (director.job_title or '').strip() or (director.job_id.name if director.job_id else '') or ''
            else:
                rec.director_display_name = ''
                rec.director_job_title = ''

    @api.depends('department_ids.active', 'employee_ids.active')
    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_counts(self):
        if not self.ids:
            for rec in self:
                rec.department_count = 0
                rec.employee_count = 0
            return
        dept_groups = self.env['hr.department'].sudo()._read_group(
            [('tp_subsidiary_id', 'in', self.ids), ('active', '=', True)],
            ['tp_subsidiary_id'],
            ['__count'],
        )
        dept_map = {sub.id: cnt for sub, cnt in dept_groups if sub}
        emp_groups = self.env['hr.employee'].sudo()._read_group(
            [('tp_subsidiary_id', 'in', self.ids), ('active', '=', True)],
            ['tp_subsidiary_id'],
            ['__count'],
        )
        emp_map = {sub.id: cnt for sub, cnt in emp_groups if sub}
        for rec in self:
            rec.department_count = int(dept_map.get(rec.id, 0))
            rec.employee_count = int(emp_map.get(rec.id, 0))

    @api.model
    def _tp_can_manage_subsidiary(self, user=None):
        if self.env.su:
            return True
        user = user or self.env.user
        if not user or not user.active or user.share:
            return False
        if hasattr(user, '_tp_is_system_admin') and user._tp_is_system_admin():
            return True
        if hasattr(user, '_tp_is_granted_admin') and user._tp_is_granted_admin():
            return True
        return bool(
            user.has_group('hr.group_hr_manager')
            or user.has_group('base.group_system')
        )

    def _tp_check_manage_access(self):
        if not self._tp_can_manage_subsidiary():
            raise AccessError(self.env._(
                'Chỉ Quản lý nhân sự hoặc Quản trị viên mới được thêm, chỉnh sửa hoặc lưu trữ công ty thành viên.',
            ))

    @api.constrains('name', 'code', 'director_employee_id', 'company_id')
    def _check_subsidiary_values(self):
        for rec in self:
            if not (rec.name or '').strip():
                raise ValidationError(self.env._('Tên công ty thành viên không được để trống.'))
            if not (rec.code or '').strip():
                raise ValidationError(self.env._('Mã đơn vị công ty thành viên không được để trống.'))
            if rec.director_employee_id and rec.director_employee_id.company_id != rec.company_id:
                raise ValidationError(self.env._('Giám đốc / Người đứng đầu phải thuộc cùng hệ sinh thái công ty.'))

    def _tp_notify_org_bus(self):
        companies = self.sudo().mapped('company_id') or self.env.company
        if hasattr(companies, '_tp_notify_work_info_bus'):
            companies._tp_notify_work_info_bus()

    @api.model_create_multi
    def create(self, vals_list):
        self._tp_check_manage_access()
        cleaned = []
        for vals in vals_list:
            item = dict(vals)
            if 'name' in item and item['name']:
                item['name'] = ' '.join(str(item['name']).split())
            raw_code = item.get('code') or item.get('name') or ''
            item['code'] = _normalize_subsidiary_code(raw_code)
            if not item['code']:
                raise ValidationError(self.env._('Mã đơn vị công ty thành viên không hợp lệ.'))
            cleaned.append(item)
        records = super().create(cleaned)
        records._tp_notify_org_bus()
        return records

    def write(self, vals):
        self._tp_check_manage_access()
        item = dict(vals)
        if 'name' in item and item['name']:
            item['name'] = ' '.join(str(item['name']).split())
        if 'code' in item and item['code']:
            item['code'] = _normalize_subsidiary_code(item['code'])
            if not item['code']:
                raise ValidationError(self.env._('Mã đơn vị công ty thành viên không hợp lệ.'))
        res = super().write(item)
        self._tp_notify_org_bus()
        return res

    def unlink(self):
        self._tp_check_manage_access()
        Dept = self.env['hr.department'].sudo().with_context(active_test=False)
        Emp = self.env['hr.employee'].sudo().with_context(active_test=False)
        for rec in self:
            dept_cnt = Dept.search_count([('tp_subsidiary_id', '=', rec.id)])
            emp_cnt = Emp.search_count([('tp_subsidiary_id', '=', rec.id)])
            if dept_cnt or emp_cnt:
                raise UserError(self.env._(
                    'Không thể xóa vật lý công ty thành viên "%(name)s" vì đang còn %(depts)s phòng ban và %(emps)s nhân sự liên kết. '
                    'Vui lòng chuyển sang trạng thái "Ngưng hoạt động" để giữ lịch sử.',
                    name=rec.name,
                    depts=dept_cnt,
                    emps=emp_cnt,
                ))
        companies = self.sudo().mapped('company_id')
        res = super().unlink()
        if companies and hasattr(companies, '_tp_notify_work_info_bus'):
            companies._tp_notify_work_info_bus()
        return res

    # ------------------------------------------------------------------
    # Unit scope tabs & Subsidiaries Hub RPCs (public-safe + HR-aware)
    # ------------------------------------------------------------------
    @api.model
    def _tp_serialize_director(self, emp, is_hr=False):
        if not emp or not emp.active:
            return False
        source_model = 'hr.employee' if is_hr else 'hr.employee.public'
        has_avatar = bool(emp.avatar_128)
        av = ''
        if hasattr(emp, '_tp_get_avatar_version'):
            av = emp._tp_get_avatar_version() or ''
        elif hasattr(emp, 'tp_avatar_version'):
            av = emp.tp_avatar_version or ''
        if not av and emp.write_date:
            av = str(int(emp.write_date.timestamp()))
        avatar_url = f'/web/image/{source_model}/{emp.id}/avatar_128?unique={av}' if has_avatar else ''
        job_title = (emp.job_title or '').strip() or (emp.job_id.name if emp.job_id else '') or ''
        return {
            'id': emp.id,
            'name': emp.name or '',
            'job_title': job_title,
            'initials': _initials_for_name(emp.name),
            'has_avatar': has_avatar,
            'avatar_url': avatar_url,
            'avatar_version': av if has_avatar else '',
            'department_name': emp.department_id.name if emp.department_id else '',
            'is_dual_hat': bool(emp.tp_subsidiary_id != self.env['tp.subsidiary']),
        }

    @api.model
    def tp_get_unit_scope_tabs(self, model_name='hr.employee', mode='active', all_first=None):
        """Return Mother Company + active Subsidiaries + All Ecosystem tabs with live role-scoped counts."""
        user = self.env.user
        if not self.env.su and (not user or not user.active or user.share):
            raise AccessError(self.env._('Bạn không có quyền xem cơ cấu đơn vị.'))
        company = self.env.company
        is_hr = self.env.su or user.has_group('hr.group_hr_user')
        subsidiaries = self.sudo(False).search(
            [('company_id', '=', company.id), ('active', '=', True)],
            order='sequence, id',
        )

        counts_by_sub = {}
        mother_count = 0
        total_count = 0

        if model_name == 'hr.department':
            Dept = self.env['hr.department'].sudo(False)
            base_dom = [('company_id', 'in', [False, company.id]), ('active', '=', True)]
            groups = Dept._read_group(base_dom, ['tp_subsidiary_id'], ['__count'])
            for sub, cnt in groups:
                if sub:
                    counts_by_sub[sub.id] = int(cnt)
                else:
                    mother_count += int(cnt)
                total_count += int(cnt)
        else:
            use_public = (model_name == 'hr.employee.public') or not is_hr
            EmpModel = self.env['hr.employee.public' if use_public else 'hr.employee'].sudo(False)
            if not use_public and mode in ('archived', 'pending', 'all'):
                EmpModel = EmpModel.with_context(active_test=False)
            base_dom = [('company_id', '=', company.id)]
            if use_public:
                base_dom.append(('active', '=', True))
            elif mode == 'archived':
                base_dom.append(('active', '=', False))
            elif mode == 'missing':
                base_dom.append(('active', '=', True))
                base_dom += self.env['hr.employee']._tp_missing_domain()
            elif mode == 'pending':
                base_dom.append(('user_id', '=', False))
            elif mode == 'all':
                pass
            else:
                base_dom.append(('active', '=', True))

            groups = EmpModel._read_group(base_dom, ['tp_subsidiary_id'], ['__count'])
            for sub, cnt in groups:
                if sub:
                    counts_by_sub[sub.id] = int(cnt)
                else:
                    mother_count += int(cnt)
                total_count += int(cnt)

        mother_label = mother_company_short_name(company)
        mother_tab = {
            'key': 'mother',
            'kind': 'mother',
            'subsidiary_id': False,
            'name': mother_label,
            'short_name': mother_label,
            'code': 'MOTHER',
            'count': mother_count,
            'color': 0,
        }
        sub_tabs = [
            {
                'key': str(sub.id),
                'kind': 'subsidiary',
                'subsidiary_id': sub.id,
                'name': sub.name,
                'short_name': sub.name,
                'code': sub.code,
                'count': int(counts_by_sub.get(sub.id, 0)),
                'color': sub.color or 4,
            }
            for sub in subsidiaries
        ]
        all_tab = {
            'key': 'all',
            'kind': 'all',
            'subsidiary_id': False,
            'name': 'Toàn hệ sinh thái',
            'short_name': 'Toàn hệ sinh thái',
            'code': 'ALL',
            'count': total_count,
            'color': 0,
        }
        put_all_first = (model_name != 'hr.department') if all_first is None else bool(all_first)
        tabs = ([all_tab, mother_tab, *sub_tabs] if put_all_first else [mother_tab, *sub_tabs, all_tab])
        dept_sub_names = {}
        for d in self.env['hr.department'].sudo(False).search(
            [('company_id', 'in', [False, company.id]), ('active', '=', True), ('tp_subsidiary_id', '!=', False)],
        ):
            dept_sub_names[str(d.id)] = d.tp_subsidiary_id.name

        return {
            'company_id': company.id,
            'company_name': mother_label,
            'company_legal_name': company.name or DEFAULT_MOTHER_COMPANY_NAME,
            'tabs': tabs,
            'subsidiaries': [
                {'id': s.id, 'name': s.name, 'code': s.code, 'color': s.color or 4}
                for s in subsidiaries
            ],
            'dept_subsidiary_names': dept_sub_names,
        }

    @api.model
    def tp_get_subsidiaries_hub_data(self, include_archived=False, search=''):
        """Authoritative payload for Tổ chức › Công ty thành viên (/app/nhan-su/cong-ty-thanh-vien)."""
        user = self.env.user
        if not self.env.su and (not user or not user.active or user.share):
            raise AccessError(self.env._('Bạn không có quyền truy cập danh mục Công ty thành viên.'))
        company = self.env.company
        is_hr = self.env.su or user.has_group('hr.group_hr_user')
        can_manage = self._tp_can_manage_subsidiary(user)
        show_archived = bool(include_archived) and can_manage

        domain = [('company_id', '=', company.id)]
        if not show_archived:
            domain.append(('active', '=', True))
        subs = self.sudo(False).with_context(active_test=not show_archived).search(domain, order='sequence, id')

        Dept = self.env['hr.department'].sudo()
        Emp = self.env['hr.employee'].sudo()

        dept_groups = Dept._read_group(
            [('company_id', 'in', [False, company.id]), ('active', '=', True)],
            ['tp_subsidiary_id'],
            ['__count'],
        )
        dept_counts = {}
        mother_depts = 0
        for sub, cnt in dept_groups:
            if sub:
                dept_counts[sub.id] = int(cnt)
            else:
                mother_depts += int(cnt)

        emp_groups = Emp._read_group(
            [('company_id', '=', company.id), ('active', '=', True)],
            ['tp_subsidiary_id'],
            ['__count'],
        )
        emp_counts = {}
        mother_emps = 0
        for sub, cnt in emp_groups:
            if sub:
                emp_counts[sub.id] = int(cnt)
            else:
                mother_emps += int(cnt)

        # Department names preview per subsidiary (top 5 active)
        sub_depts_map = {s.id: [] for s in subs}
        if subs:
            all_sub_depts = Dept.search(
                [('tp_subsidiary_id', 'in', subs.ids), ('active', '=', True)],
                order='tp_sequence, id',
            )
            for d in all_sub_depts:
                sub_depts_map.setdefault(d.tp_subsidiary_id.id, []).append({
                    'id': d.id,
                    'name': d.complete_name or d.name,
                })

        folded_q = _fold_vi(search)
        items = []
        active_sub_count = 0
        sub_total_depts = 0
        sub_total_emps = 0

        for sub in subs:
            d_cnt = dept_counts.get(sub.id, 0)
            e_cnt = emp_counts.get(sub.id, 0)
            if sub.active:
                active_sub_count += 1
                sub_total_depts += d_cnt
                sub_total_emps += e_cnt

            director = sub.sudo().director_employee_id
            director_data = False
            if director and director.active and director.company_id == company:
                director_data = self._tp_serialize_director(director, is_hr=is_hr)
                if director_data:
                    director_data['is_dual_hat'] = bool(director.tp_subsidiary_id.id != sub.id)

            haystack = ' '.join([
                _fold_vi(sub.name),
                _fold_vi(sub.code),
                _fold_vi(sub.legal_name),
                _fold_vi(sub.address),
                _fold_vi(sub.tax_code),
                _fold_vi(director_data['name'] if director_data else ''),
            ])
            if folded_q and folded_q not in haystack:
                continue

            items.append({
                'id': sub.id,
                'name': sub.name,
                'code': sub.code,
                'legal_name': sub.legal_name or '',
                'tax_code': sub.tax_code or '',
                'address': sub.address or '',
                'phone': sub.phone or '',
                'email': sub.email or '',
                'color': sub.color or 4,
                'sequence': sub.sequence,
                'active': sub.active,
                'notes': sub.notes or '',
                'director': director_data,
                'department_count': d_cnt,
                'employee_count': e_cnt,
                'departments_preview': sub_depts_map.get(sub.id, [])[:6],
            })

        return {
            'company': {
                'id': company.id,
                'name': mother_company_short_name(company),
                'legal_name': company.name or DEFAULT_MOTHER_COMPANY_NAME,
                'shared_work_address': company.tp_shared_work_address or '',
                'department_count': mother_depts,
                'employee_count': mother_emps,
            },
            'summary': {
                'subsidiary_count': active_sub_count,
                'subsidiary_department_count': sub_total_depts,
                'subsidiary_employee_count': sub_total_emps,
                'ecosystem_department_count': mother_depts + sub_total_depts,
                'ecosystem_employee_count': mother_emps + sub_total_emps,
            },
            'permissions': {
                'is_hr': is_hr,
                'can_manage': can_manage,
                'can_view_departments': is_hr,
            },
            'subsidiaries': items,
        }

    @api.model
    def tp_quick_create_subsidiary(self, payload):
        """Validated backend creation for the Công ty thành viên hub modal (InlineErrors + saveError compliant)."""
        self._tp_check_manage_access()
        data = dict(payload or {})
        name = ' '.join(str(data.get('name') or '').split())
        if not name:
            raise ValidationError(self.env._('Vui lòng nhập Tên công ty thành viên.'))
        raw_code = str(data.get('code') or '').strip()
        if not raw_code:
            raise ValidationError(self.env._('Vui lòng nhập Mã đơn vị công ty thành viên.'))
        code = _normalize_subsidiary_code(raw_code)
        if not code:
            raise ValidationError(self.env._('Mã đơn vị chỉ gồm chữ cái không dấu, chữ số và ký tự ".", "-", "_".'))
        company = self.env.company
        dup = self.sudo().with_context(active_test=False).search([
            ('company_id', '=', company.id),
            ('code', '=', code),
        ], limit=1)
        if dup:
            raise ValidationError(self.env._('Mã đơn vị "%(code)s" đã tồn tại trong hệ sinh thái.', code=code))

        director_id = int(data.get('director_employee_id') or 0) or False
        if director_id:
            emp = self.env['hr.employee'].sudo().browse(director_id).exists()
            if not emp or emp.company_id != company:
                raise ValidationError(self.env._('Giám đốc được chọn không thuộc hệ sinh thái công ty.'))

        max_seq = self.sudo().with_context(active_test=False).search(
            [('company_id', '=', company.id)],
            order='sequence desc, id desc',
            limit=1,
        )
        next_seq = (max_seq.sequence + 10) if max_seq else 10
        sub = self.create({
            'name': name,
            'code': code,
            'legal_name': (data.get('legal_name') or '').strip() or False,
            'tax_code': (data.get('tax_code') or '').strip() or False,
            'address': (data.get('address') or '').strip() or False,
            'phone': (data.get('phone') or '').strip() or False,
            'email': (data.get('email') or '').strip() or False,
            'director_employee_id': director_id,
            'color': int(data.get('color') or 4),
            'sequence': int(data.get('sequence') or next_seq),
            'notes': (data.get('notes') or '').strip() or False,
            'company_id': company.id,
        })
        return {'id': sub.id, 'name': sub.name, 'code': sub.code}

    @api.model
    def tp_toggle_subsidiary_active(self, subsidiary_id, active):
        self._tp_check_manage_access()
        sub = self.with_context(active_test=False).browse(int(subsidiary_id or 0)).exists()
        if not sub or sub.company_id != self.env.company:
            raise UserError(self.env._('Không tìm thấy công ty thành viên trong phạm vi hiện tại.'))
        sub.write({'active': bool(active)})
        return {'id': sub.id, 'active': sub.active}

    # ------------------------------------------------------------------
    # Idempotent data migration for SUBSIDIARY-ORG-001 (0% data loss)
    # ------------------------------------------------------------------
    @api.model
    def _tp_pick_subsidiary_director(self, company, sub, preferred_emp=None):
        if sub.director_employee_id and sub.director_employee_id.active:
            return sub.director_employee_id
        if preferred_emp and preferred_emp.active and preferred_emp.company_id == company:
            return preferred_emp
        Emp = self.env['hr.employee'].sudo()
        sub_emps = Emp.search([
            ('company_id', '=', company.id),
            ('tp_subsidiary_id', '=', sub.id),
            ('active', '=', True),
        ], order='sequence, id')
        for emp in sub_emps:
            combined = f"{_fold_vi(emp.job_title)} {_fold_vi(emp.job_id.name if emp.job_id else '')}".strip()
            if 'giam doc' in combined and 'pho giam doc' not in combined and 'p. giam doc' not in combined and 'p giam doc' not in combined:
                return emp
        return self.env['hr.employee']

    @api.model
    def _tp_migrate_department_to_subsidiary(
        self,
        company,
        sub,
        match_tokens,
        *,
        leaf_rename=None,
    ):
        """Detach a subsidiary shell department (with children) or convert a single unit department cleanly."""
        Dept = self.env['hr.department'].sudo().with_context(active_test=False)
        Emp = self.env['hr.employee'].sudo().with_context(active_test=False)

        candidates = Dept.search([
            ('company_id', 'in', [False, company.id]),
            ('tp_subsidiary_id', '=', False),
            ('active', '=', True),
        ], order='id asc')
        matched = candidates.filtered(lambda d: _department_matches_tokens(d, match_tokens))
        if not matched:
            return {'migrated_depts': 0, 'migrated_emps': 0, 'archived_shells': 0}

        migrated_depts = 0
        migrated_emps = 0
        archived_shells = 0
        preferred_director = self.env['hr.employee']

        for dept in matched:
            if not preferred_director and dept.manager_id and dept.manager_id.active:
                preferred_director = dept.manager_id

            direct_children = Dept.search([('parent_id', '=', dept.id)], order='id asc')
            if direct_children:
                # Shell department holding child/grandchild departments (e.g., XN22.12)
                all_descendants = Dept.search([('id', 'child_of', dept.id), ('id', '!=', dept.id)], order='id asc')
                # 1. Detach direct children from the shell first so complete_name loses the shell prefix
                direct_children.write({'parent_id': False})
                # 2. Move the entire descendant subtree atomically to the subsidiary (preserves grandchild links!)
                all_descendants.with_context(_tp_subsidiary_sync=True).write({'tp_subsidiary_id': sub.id})
                all_descendants._compute_complete_name()
                migrated_depts += len(all_descendants)

                # 3. Handle any employees attached directly to the shell itself
                shell_emps = Emp.search([('department_id', '=', dept.id)])
                if shell_emps:
                    office_dept = direct_children.filtered(
                        lambda c: 'van phong' in _fold_vi(c.name)
                    )[:1] or direct_children[:1]
                    for emp in shell_emps:
                        cur_ver = emp.current_version_id
                        if office_dept and cur_ver:
                            self.env.cr.execute(
                                'UPDATE hr_version SET department_id = %s WHERE id = %s',
                                (office_dept.id, cur_ver.id),
                            )
                        emp.invalidate_recordset()
                        emp.write({'tp_subsidiary_id': sub.id})
                        migrated_emps += 1

                # 4. Sync all employees in every descendant department
                desc_emps = Emp.search([('department_id', 'in', all_descendants.ids)])
                to_sync = desc_emps.filtered(lambda e: e.tp_subsidiary_id != sub)
                if to_sync:
                    to_sync.write({'tp_subsidiary_id': sub.id})
                    migrated_emps += len(to_sync)

                # 5. Archive the empty shell department so it disappears from Mother Company
                remaining_emps = Emp.search_count([('department_id', '=', dept.id)])
                remaining_children = Dept.search_count([('parent_id', '=', dept.id), ('active', '=', True)])
                if remaining_emps == 0 and remaining_children == 0:
                    dept.write({'active': False})
                    archived_shells += 1
            else:
                # Single department directly holding subsidiary staff (e.g., TADIC/Công nghệ or TACICO)
                dept.with_context(_tp_subsidiary_sync=True).write({'tp_subsidiary_id': sub.id})
                if leaf_rename:
                    _set_department_name_all_langs(dept, leaf_rename)
                dept._compute_complete_name()
                migrated_depts += 1

                dept_emps = Emp.search([('department_id', '=', dept.id)])
                to_sync = dept_emps.filtered(lambda e: e.tp_subsidiary_id != sub)
                if to_sync:
                    to_sync.write({'tp_subsidiary_id': sub.id})
                    migrated_emps += len(to_sync)

        if not sub.director_employee_id:
            director = self._tp_pick_subsidiary_director(company, sub, preferred_emp=preferred_director)
            if director:
                sub.write({'director_employee_id': director.id})

        return {
            'migrated_depts': migrated_depts,
            'migrated_emps': migrated_emps,
            'archived_shells': archived_shells,
        }

    @api.model
    def _tp_run_subsidiary_migration(self, company=None):
        """Idempotent SUBSIDIARY-ORG-001 migration: normalize Mother Company + 3 Subsidiaries with 0% data loss."""
        Companies = self.env['res.company'].sudo().with_context(active_test=False)
        if company is None:
            main_company = self.env.ref('base.main_company', raise_if_not_found=False)
            if main_company and main_company.exists():
                target_company = main_company.sudo()
            else:
                target_company = Companies.search([], order='id asc', limit=1)
        else:
            target_company = company.sudo()

        if not target_company:
            return {'status': 'skipped', 'reason': 'no_company'}

        # 0. Restore accidental Mother Company rename (e.g. if res.company #1 was overwritten to 'XN22.12')
        sub_name_tokens = {'xn22.12', 'tadic', 'tacico', 'cong nghe'}
        if _fold_vi(target_company.name) in sub_name_tokens:
            name_taken = Companies.search([
                ('id', '!=', target_company.id),
                ('name', '=', DEFAULT_MOTHER_COMPANY_NAME),
            ], limit=1)
            if not name_taken:
                _logger.info(
                    'SUBSIDIARY-ORG-001: Restoring res.company(%s).name from "%s" to "%s"',
                    target_company.id, target_company.name, DEFAULT_MOTHER_COMPANY_NAME,
                )
                target_company.write({'name': DEFAULT_MOTHER_COMPANY_NAME})

        Sub = self.sudo().with_context(active_test=False)

        # 1. Normalize any legacy TADIC subsidiary record into CONG_NGHE / Công nghệ
        legacy_tadic = Sub.search([
            ('company_id', '=', target_company.id),
            '|', ('code', '=', 'TADIC'), ('name', 'ilike', 'TADIC'),
        ], limit=1)
        existing_cn = Sub.search([
            ('company_id', '=', target_company.id),
            ('code', '=', 'CONG_NGHE'),
        ], limit=1)
        if legacy_tadic and not existing_cn:
            legacy_tadic.write({
                'code': 'CONG_NGHE',
                'name': 'Công nghệ',
                'sequence': CANONICAL_SUBSIDIARY_SEQUENCES['CONG_NGHE'],
                'active': True,
            })

        # 2. Ensure the 3 canonical subsidiaries exist & enforce canonical sequence order
        subs_by_code = {}
        for spec in CANONICAL_SUBSIDIARIES:
            rec = Sub.search([
                ('company_id', '=', target_company.id),
                ('code', '=', spec['code']),
            ], limit=1)
            if not rec:
                rec = Sub.create({
                    'company_id': target_company.id,
                    'code': spec['code'],
                    'name': spec['name'],
                    'sequence': spec['sequence'],
                    'color': spec['color'],
                    'active': True,
                })
            elif rec.sequence != spec['sequence']:
                rec.write({'sequence': spec['sequence']})
            subs_by_code[spec['code']] = rec

        # 3. Migrate XN22.12 subtree cleanly out of Mother Company
        res_xn = self._tp_migrate_department_to_subsidiary(
            target_company,
            subs_by_code['XN22.12'],
            {'xn22.12', 'xn 22.12', 'xi nghiep 22.12'},
        )

        # 4. Migrate Công nghệ (ex-TADIC) cleanly out of Mother Company (keep clean name 'Công nghệ')
        res_cn = self._tp_migrate_department_to_subsidiary(
            target_company,
            subs_by_code['CONG_NGHE'],
            {'tadic', 'cong nghe', 'phong cong nghe'},
            leaf_rename='Công nghệ',
        )

        # 5. Migrate TACICO cleanly out of Mother Company (keep clean name 'TACICO')
        res_tacico = self._tp_migrate_department_to_subsidiary(
            target_company,
            subs_by_code['TACICO'],
            {'tacico'},
            leaf_rename='TACICO',
        )

        # 5b. Normalize legacy redundant 'Bộ phận Công nghệ' / 'Bộ phận TACICO' names cleanly
        Dept = self.env['hr.department'].sudo().with_context(active_test=False)
        renamed_clean = 0
        for code, redundant_tokens, clean_name in (
            ('CONG_NGHE', {'bo phan cong nghe', 'phong cong nghe'}, 'Công nghệ'),
            ('TACICO', {'bo phan tacico'}, 'TACICO'),
        ):
            sub = subs_by_code[code]
            sub_depts = Dept.search([
                ('company_id', 'in', [False, target_company.id]),
                ('tp_subsidiary_id', '=', sub.id),
                ('parent_id', '=', False),
            ])
            for d in sub_depts:
                if _department_matches_tokens(d, redundant_tokens):
                    _set_department_name_all_langs(d, clean_name)
                    d._compute_complete_name()
                    renamed_clean += 1

        # 6. Consistency pass: ensure every employee with a department matches its department's subsidiary
        Emp = self.env['hr.employee'].sudo().with_context(active_test=False)
        all_emps = Emp.search([('company_id', '=', target_company.id)])
        synced_extra = 0
        for emp in all_emps:
            if emp.department_id:
                expected_sub = emp.department_id.tp_subsidiary_id
                if emp.tp_subsidiary_id != expected_sub:
                    emp.write({'tp_subsidiary_id': expected_sub.id or False})
                    synced_extra += 1

        # 7. Ensure directors are filled for any subsidiary still missing one
        for code in ('CONG_NGHE', 'TACICO', 'XN22.12'):
            sub = subs_by_code[code]
            if not sub.director_employee_id:
                director = self._tp_pick_subsidiary_director(target_company, sub)
                if director:
                    sub.write({'director_employee_id': director.id})

        summary = {
            'status': 'ok',
            'company_id': target_company.id,
            'company_name': target_company.name,
            'subsidiary_ids': {k: v.id for k, v in subs_by_code.items()},
            'xn2212': res_xn,
            'cong_nghe': res_cn,
            'tacico': res_tacico,
            'renamed_clean': renamed_clean,
            'synced_extra': synced_extra,
        }
        _logger.info('SUBSIDIARY-ORG-001 migration summary: %s', summary)
        return summary

    @api.model
    def _tp_sync_canonical_subsidiary_sequences(self, company=None):
        """Idempotently align canonical subsidiary display order: Công nghệ (10) -> TACICO (20) -> XN22.12 (30)."""
        Sub = self.sudo().with_context(active_test=False)
        dom = [('code', 'in', list(CANONICAL_SUBSIDIARY_SEQUENCES))]
        if company is not None:
            dom.append(('company_id', '=', company.id))
        records = Sub.search(dom, order='id asc')
        updated = []
        for rec in records:
            target_seq = CANONICAL_SUBSIDIARY_SEQUENCES.get(rec.code)
            if target_seq is not None and rec.sequence != target_seq:
                rec.write({'sequence': target_seq})
                updated.append((rec.id, rec.code, target_seq))
        _logger.info('ORG-ORDER-001: synced canonical subsidiary sequences: %s', updated)
        return {'updated': updated}
