# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Temporary approval delegation model, runtime resolution helpers, and strict governance checks."""

import json

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

from .request_common import (
    DEFAULT_CATEGORY_BY_HANDLER,
    REQUEST_CATEGORIES,
    active_internal_users,
    format_dt_local,
    is_live_admin_user,
    is_original_admin_user,
    lock_rows,
)
from .request_type import CATEGORY_LABELS

_DELEGATION_INTERNAL = object()

DELEGATION_SCOPE_MODES = [
    ('all_permitted', 'Toàn bộ loại tôi có quyền duyệt'),
    ('categories', 'Theo nhóm danh mục'),
    ('types', 'Theo loại đề nghị cụ thể'),
]

DELEGATION_STATES = [
    ('active', 'Đang hiệu lực'),
    ('revoked', 'Đã thu hồi'),
]


class TpRequestDelegation(models.Model):
    _name = 'tp.request.delegation'
    _table = 'tp_uy_quyen_phe_duyet'
    _description = 'Ủy quyền phê duyệt tạm thời'
    _order = 'date_from desc, id desc'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', string='Công ty', required=True,
                                 default=lambda self: self.env.company, index=True, readonly=True)
    delegator_id = fields.Many2one('res.users', string='Người ủy quyền', required=True,
                                   default=lambda self: self.env.user, ondelete='restrict', index=True, readonly=True)
    delegate_id = fields.Many2one('res.users', string='Người được ủy quyền', required=True,
                                  ondelete='restrict', index=True)
    scope_mode = fields.Selection(DELEGATION_SCOPE_MODES, string='Phạm vi mẫu đề nghị',
                                  required=True, default='all_permitted')
    category_keys_json = fields.Text(string='Nhóm danh mục áp dụng (JSON)')
    type_ids = fields.Many2many(
        'tp.request.type', 'tp_lk_uy_quyen_phe_duyet_loai_yeu_cau', 'delegation_id', 'type_id',
        string='Loại đề nghị áp dụng',
    )
    department_ids = fields.Many2many(
        'hr.department', 'tp_lk_uy_quyen_phe_duyet_phong_ban', 'delegation_id', 'department_id',
        string='Phòng ban áp dụng (tùy chọn)',
    )
    date_from = fields.Datetime(string='Hiệu lực từ', required=True, index=True)
    date_to = fields.Datetime(string='Hiệu lực đến', required=True, index=True)
    reason = fields.Text(string='Lý do ủy quyền', required=True)
    state = fields.Selection(DELEGATION_STATES, string='Trạng thái', required=True, default='active', index=True)
    revoked_at = fields.Datetime(string='Thời điểm thu hồi', readonly=True)
    revoked_by_id = fields.Many2one('res.users', string='Người thu hồi', ondelete='restrict', readonly=True)
    revoke_reason = fields.Text(string='Lý do thu hồi', readonly=True)
    decision_ids = fields.One2many('tp.request.step.decision', 'delegation_id', string='Hồ sơ đã xử lý thay mặt')

    # ------------------------------------------------------------------ Constraints (Backend Source of Truth)
    @api.constrains('delegator_id', 'delegate_id', 'company_id', 'date_from', 'date_to',
                    'scope_mode', 'category_keys_json', 'type_ids', 'reason')
    def _check_delegation_rules(self):
        cat_keys = {k for k, _lbl in REQUEST_CATEGORIES}
        for rec in self:
            if not (rec.reason or '').strip():
                raise ValidationError(_('Bắt buộc nhập lý do khi tạo ủy quyền duyệt.'))
            if not rec.date_from or not rec.date_to or rec.date_to <= rec.date_from:
                raise ValidationError(_('Thời điểm kết thúc ủy quyền phải sau thời điểm bắt đầu.'))
            delegator = rec.delegator_id.sudo().with_context(active_test=False)
            delegate = rec.delegate_id.sudo().with_context(active_test=False)
            if delegator == delegate:
                raise ValidationError(_('Không thể tự ủy quyền duyệt cho chính bản thân mình.'))
            for usr, role_lbl in ((delegator, 'Người ủy quyền'), (delegate, 'Người được ủy quyền')):
                if not usr.active or usr.share or not usr.has_group('base.group_user'):
                    raise ValidationError(_('%s phải là tài khoản nhân sự nội bộ đang hoạt động.', role_lbl))
                if rec.company_id not in usr.company_ids:
                    raise ValidationError(_('%s phải thuộc cùng công ty với phạm vi ủy quyền.', role_lbl))
            if rec.scope_mode == 'types' and not rec.type_ids:
                raise ValidationError(_('Vui lòng chọn ít nhất một loại đề nghị cụ thể cho phạm vi ủy quyền.'))
            if rec.scope_mode == 'categories':
                try:
                    cats = json.loads(rec.category_keys_json or '[]')
                except (json.JSONDecodeError, TypeError):
                    cats = []
                valid_cats = [c for c in cats if c in cat_keys]
                if not valid_cats:
                    raise ValidationError(_('Vui lòng chọn ít nhất một nhóm danh mục áp dụng cho phạm vi ủy quyền.'))
            if rec.state == 'active':
                rec._tp_assert_no_circular_delegation()

    def _tp_scope_signature(self):
        """Return (mode, categories_set, type_ids_set, type_categories_set) for scope intersection."""
        self.ensure_one()
        mode = self.scope_mode or 'all_permitted'
        if mode == 'all_permitted':
            return ('all_permitted', set(), set(), set())
        if mode == 'categories':
            try:
                cats = set(json.loads(self.category_keys_json or '[]') or [])
            except (json.JSONDecodeError, TypeError):
                cats = set()
            return ('categories', cats, set(), set())
        t_ids = set(self.type_ids.ids)
        t_cats = {
            (t.category or DEFAULT_CATEGORY_BY_HANDLER.get(t.handler_kind, 'admin'))
            for t in self.type_ids.sudo()
        }
        return ('types', set(), t_ids, t_cats)

    @staticmethod
    def _tp_scopes_intersect(sig_a, sig_b):
        mode_a, cats_a, types_a, tcats_a = sig_a
        mode_b, cats_b, types_b, tcats_b = sig_b
        if mode_a == 'all_permitted' or mode_b == 'all_permitted':
            return True
        if mode_a == 'categories' and mode_b == 'categories':
            return bool(cats_a & cats_b)
        if mode_a == 'types' and mode_b == 'types':
            return bool(types_a & types_b)
        if mode_a == 'categories' and mode_b == 'types':
            return bool(cats_a & tcats_b)
        return bool(cats_b & tcats_a)

    def _tp_assert_no_circular_delegation(self):
        """Detect directed cycles (A -> B -> A or A -> B -> C -> A) over active overlapping delegations."""
        self.ensure_one()
        active_peers = self.sudo().search([
            ('company_id', '=', self.company_id.id),
            ('state', '=', 'active'),
            ('id', '!=', self.id),
            ('date_from', '<', self.date_to),
            ('date_to', '>', self.date_from),
        ])
        if not active_peers:
            return
        my_sig = self._tp_scope_signature()
        my_depts = set(self.department_ids.ids)
        edges = {}
        for peer in active_peers:
            if not self._tp_scopes_intersect(my_sig, peer._tp_scope_signature()):
                continue
            peer_depts = set(peer.department_ids.ids)
            if my_depts and peer_depts and not (my_depts & peer_depts):
                continue
            edges.setdefault(peer.delegator_id.id, []).append(peer.delegate_id.id)

        target_start = self.delegator_id.id
        queue = [(self.delegate_id.id, [target_start, self.delegate_id.id])]
        visited = {self.delegate_id.id}
        while queue:
            curr, path = queue.pop(0)
            for nxt in edges.get(curr, ()):
                if nxt == target_start:
                    cycle_uids = path + [target_start]
                    names_by_id = {
                        u.id: u.name
                        for u in self.env['res.users'].sudo().browse(list(set(cycle_uids)))
                    }
                    chain = ' → '.join(names_by_id.get(uid, f'#{uid}') for uid in cycle_uids)
                    raise ValidationError(_(
                        'Không thể tạo ủy quyền phê duyệt vòng tròn (%s) trong cùng khoảng thời gian hiệu lực.',
                        chain,
                    ))
                if nxt not in visited:
                    visited.add(nxt)
                    queue.append((nxt, path + [nxt]))

    def _tp_push_delegation_bus(self, event_type='delegation_updated'):
        if 'bus.bus' not in self.env or not self:
            return
        bus = self.env['bus.bus'].sudo()
        for rec in self.sudo():
            users = active_internal_users(
                rec.delegator_id | rec.delegate_id | self.env.user,
                company=rec.company_id,
            )
            payload = {
                'delegation_id': rec.id,
                'event': event_type,
                'state': rec.state,
                'company_id': rec.company_id.id,
            }
            for u in users:
                bus._sendone(u, 'tp_request/updated', payload)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            for vals in vals_list:
                target_del = self.env['res.users'].browse(int(vals.get('delegator_id') or self.env.uid)).exists()
                comp = self.env['res.company'].browse(int(vals.get('company_id') or self.env.company.id)).exists()
                is_orig = is_original_admin_user(self.env.user, company=comp, lock=True)
                if target_del != self.env.user and not is_orig:
                    raise AccessError(_('Bạn chỉ được tạo ủy quyền cho chính mình.'))
        records = super().create(vals_list)
        records._tp_push_delegation_bus('delegation_created')
        return records

    def write(self, vals):
        is_trusted = self.env.su or (self.env.context.get('_tp_delegation_internal') is _DELEGATION_INTERNAL)
        if not is_trusted:
            for rec in self:
                is_orig = is_original_admin_user(self.env.user, company=rec.company_id, lock=True)
                if rec.delegator_id != self.env.user and not is_orig:
                    raise AccessError(_('Bạn không có quyền chỉnh sửa bản ghi ủy quyền này.'))
        forbidden = set(vals) & {'delegator_id', 'delegate_id', 'company_id'}
        if forbidden:
            raise AccessError(_('Không được thay đổi người ủy quyền, người nhận hoặc công ty trên ủy quyền đã tạo; hãy thu hồi và tạo mới.'))
        res = super().write(vals)
        if set(vals) & {'state', 'date_from', 'date_to', 'scope_mode'}:
            self._tp_push_delegation_bus('delegation_updated')
        return res

    def unlink(self):
        raise AccessError(_('Ủy quyền phê duyệt không được xóa vật lý để giữ dấu vết kiểm toán; hãy dùng thao tác Thu hồi.'))

    def action_revoke(self, reason=''):
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        is_orig = is_original_admin_user(self.env.user, company=self.company_id, lock=True)
        if self.delegator_id != self.env.user and not is_orig:
            raise AccessError(_('Chỉ người ủy quyền hoặc Admin hệ thống mới có thể thu hồi ủy quyền này.'))
        if self.state == 'revoked':
            return True
        clean = (reason or '').strip()
        if not clean:
            raise UserError(_('Bắt buộc nhập lý do thu hồi ủy quyền.'))
        self.with_context(_tp_delegation_internal=_DELEGATION_INTERNAL).write({
            'state': 'revoked',
            'revoked_at': fields.Datetime.now(),
            'revoked_by_id': self.env.uid,
            'revoke_reason': clean,
        })
        self._tp_push_delegation_bus('delegation_revoked')
        return True

    # ------------------------------------------------------------------ Runtime Matching Engine
    def _tp_matches_request(self, req):
        self.ensure_one()
        now = fields.Datetime.now()
        if self.state != 'active' or not self.date_from or not self.date_to:
            return False
        if not (self.date_from <= now <= self.date_to):
            return False
        if self.company_id != req.company_id:
            return False
        if self.department_ids and req.department_id not in self.department_ids:
            return False
        if self.scope_mode == 'types':
            return req.type_id in self.type_ids
        if self.scope_mode == 'categories':
            try:
                cats = set(json.loads(self.category_keys_json or '[]'))
            except (json.JSONDecodeError, TypeError):
                cats = set()
            req_cat = req.category or DEFAULT_CATEGORY_BY_HANDLER.get(req.handler_kind, 'admin')
            return req_cat in cats
        return True

    def _tp_effective_status(self, now=None):
        self.ensure_one()
        now = now or fields.Datetime.now()
        if self.state == 'revoked':
            return 'revoked', 'Đã thu hồi'
        if self.date_to and now > self.date_to:
            return 'expired', 'Đã hết hạn'
        if self.date_from and now < self.date_from:
            return 'upcoming', 'Chưa đến giờ hiệu lực'
        return 'active', 'Đang hiệu lực'

    def _tp_serialize_row(self):
        self.ensure_one()
        eff_key, eff_label = self._tp_effective_status()
        try:
            cats = json.loads(self.category_keys_json or '[]')
        except (json.JSONDecodeError, TypeError):
            cats = []
        cat_names = [CATEGORY_LABELS.get(c, c) for c in cats if c in CATEGORY_LABELS]
        type_names = [t.name for t in self.type_ids.sudo()]
        dept_names = [d.name for d in self.department_ids.sudo()]
        decs = self.decision_ids.sudo().filtered(lambda d: d.decision != 'skipped').sorted('decided_at', reverse=True)
        acted_reqs = []
        seen_req = set()
        for dec in decs:
            r = dec.request_id.sudo()
            if not r or r.id in seen_req:
                continue
            seen_req.add(r.id)
            can_read = False
            try:
                r.with_user(self.env.user).check_access('read')
                can_read = True
            except AccessError:
                can_read = False
            acted_reqs.append({
                'request_id': r.id if can_read else 0,
                'code': r.code,
                'title': r.title if can_read else 'Hồ sơ giới hạn quyền truy cập',
                'decision': dec.decision,
                'decided_at': format_dt_local(dec.decided_at),
                'can_open': can_read,
            })

        return {
            'id': self.id,
            'delegator_id': self.delegator_id.id,
            'delegator_name': self.delegator_id.sudo().name,
            'delegate_id': self.delegate_id.id,
            'delegate_name': self.delegate_id.sudo().name,
            'scope_mode': self.scope_mode,
            'scope_label': dict(DELEGATION_SCOPE_MODES).get(self.scope_mode, self.scope_mode),
            'category_keys': cats,
            'category_names': cat_names,
            'type_ids': self.type_ids.ids,
            'type_names': type_names,
            'department_ids': self.department_ids.ids,
            'department_names': dept_names,
            'date_from': self.date_from.strftime('%Y-%m-%dT%H:%M') if self.date_from else '',
            'date_to': self.date_to.strftime('%Y-%m-%dT%H:%M') if self.date_to else '',
            'date_from_display': format_dt_local(self.date_from),
            'date_to_display': format_dt_local(self.date_to),
            'reason': self.reason or '',
            'state': self.state,
            'effective_status': eff_key,
            'effective_label': eff_label,
            'revoked_at': format_dt_local(self.revoked_at),
            'revoked_by': self.revoked_by_id.sudo().name if self.revoked_by_id else '',
            'revoke_reason': self.revoke_reason or '',
            'acted_count': len(acted_reqs),
            'acted_requests': acted_reqs,
            'can_revoke': bool(
                self.state == 'active' and (
                    self.delegator_id == self.env.user
                    or is_original_admin_user(self.env.user, company=self.company_id)
                )
            ),
        }

    # ------------------------------------------------------------------ Frontend Workspace RPCs (/app/de-nghi/uy-quyen)
    @api.model
    def tp_delegation_data(self):
        user = self.env.user
        company = self.env.company
        is_orig = is_original_admin_user(user, company=company)
        outgoing = self.search([
            ('company_id', '=', company.id),
            ('delegator_id', '=', user.id),
        ], order='date_from desc, id desc')
        incoming = self.search([
            ('company_id', '=', company.id),
            ('delegate_id', '=', user.id),
        ], order='date_from desc, id desc')
        company_all = self.env['tp.request.delegation']
        if is_orig:
            company_all = self.search([('company_id', '=', company.id)], order='date_from desc, id desc', limit=200)

        colleagues = self.env['res.users'].sudo().search([
            ('active', '=', True), ('share', '=', False), ('company_ids', 'in', company.id),
            ('id', '!=', user.id),
        ], order='name')
        colleagues = active_internal_users(colleagues, company=company)
        colleague_opts = [{'id': u.id, 'name': u.name, 'is_admin': is_live_admin_user(u, company=company)} for u in colleagues]
        types = self.env['tp.request.type'].search([('active', '=', True)], order='sequence, id')
        type_opts = [{'id': t.id, 'name': t.name, 'code': t.code, 'category': t.category} for t in types]
        depts = self.env['hr.department'].sudo().search([('company_id', '=', company.id), ('active', '=', True)], order='name')
        dept_opts = [{'id': d.id, 'name': d.name} for d in depts]

        return {
            'is_original_admin': is_orig,
            'is_live_admin': is_live_admin_user(user, company=company),
            'outgoing': [d._tp_serialize_row() for d in outgoing],
            'incoming': [d._tp_serialize_row() for d in incoming],
            'company_all': [d._tp_serialize_row() for d in company_all] if is_orig else [],
            'options': {
                'colleagues': colleague_opts,
                'categories': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
                'types': type_opts,
                'departments': dept_opts,
                'scope_modes': [{'key': k, 'label': v} for k, v in DELEGATION_SCOPE_MODES],
            },
        }

    @api.model
    def tp_save_delegation(self, payload):
        payload = payload or {}
        user = self.env.user
        company = self.env.company
        delegate_id = int(payload.get('delegate_id') or 0)
        if not delegate_id:
            raise UserError(_('Vui lòng chọn người nhận ủy quyền.'))
        scope_mode = payload.get('scope_mode') or 'all_permitted'
        if scope_mode not in dict(DELEGATION_SCOPE_MODES):
            scope_mode = 'all_permitted'

        def _parse_dt(raw):
            txt = str(raw or '').strip()
            if not txt:
                return False
            # Handle HTML5 datetime-local ("YYYY-MM-DDTHH:MM" in local Asia/Ho_Chi_Minh) or Odoo datetime string
            if 'T' in txt:
                txt = txt.replace('T', ' ')
                if len(txt) == 16:
                    txt += ':00'
                from datetime import UTC, datetime
                from zoneinfo import ZoneInfo
                tz_name = self.env['tp.request']._tp_tz_name()
                local_dt = datetime.strptime(txt[:19], '%Y-%m-%d %H:%M:%S').replace(tzinfo=ZoneInfo(tz_name))
                return local_dt.astimezone(UTC).replace(tzinfo=None)
            return fields.Datetime.from_string(txt)

        dt_from = _parse_dt(payload.get('date_from'))
        dt_to = _parse_dt(payload.get('date_to'))
        if not dt_from or not dt_to:
            raise UserError(_('Vui lòng chọn đầy đủ thời điểm bắt đầu và kết thúc ủy quyền.'))

        cat_keys = [c for c in (payload.get('category_keys') or []) if c in CATEGORY_LABELS]
        type_ids = [int(x) for x in (payload.get('type_ids') or []) if str(x).isdigit()]
        dept_ids = [int(x) for x in (payload.get('department_ids') or []) if str(x).isdigit()]
        reason = (payload.get('reason') or '').strip()
        if not reason:
            raise UserError(_('Vui lòng nhập lý do ủy quyền duyệt.'))

        rec = self.create({
            'company_id': company.id,
            'delegator_id': user.id,
            'delegate_id': delegate_id,
            'scope_mode': scope_mode,
            'category_keys_json': json.dumps(cat_keys, ensure_ascii=False) if scope_mode == 'categories' else False,
            'type_ids': [(6, 0, type_ids)] if scope_mode == 'types' else [(5,)],
            'department_ids': [(6, 0, dept_ids)],
            'date_from': dt_from,
            'date_to': dt_to,
            'reason': reason,
            'state': 'active',
        })
        return {'ok': True, 'delegation': rec._tp_serialize_row()}

    @api.model
    def tp_revoke_delegation(self, delegation_id, reason=''):
        rec = self.browse(int(delegation_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy bản ghi ủy quyền.'))
        rec.action_revoke(reason=reason)
        return {'ok': True, 'delegation': rec._tp_serialize_row()}
