# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
import json
import math
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.fields import Command

from .request_common import (
    APPROVER_RULES,
    APPROVAL_POLICIES,
    EXECUTOR_MODES,
    SUBMITTER_SCOPES,
    format_dt_local,
    internal,
    is_live_admin_user,
    lock_rows,
    require_request_manager,
)
from .request_history import TYPE_HISTORY_ACTIONS
from .request_type import CATEGORY_LABELS

FILLED_BY_CHOICES = [
    ('requester', 'Người gửi (khi tạo/gửi)'),
    ('approver_step', 'Người phê duyệt (theo bước)'),
    ('executor', 'Bộ phận thực hiện sau duyệt'),
]
FILLED_BY_KEYS = {k for k, _v in FILLED_BY_CHOICES}


class TpRequestTypeFieldStepExt(models.Model):
    _inherit = 'tp.request.type.field'

    filled_by = fields.Selection(
        FILLED_BY_CHOICES,
        string='Ai điền',
        default='requester',
        required=True,
    )
    step_sequence = fields.Integer(
        string='Bước duyệt áp dụng',
        default=0,
        help='0 = mọi bước duyệt khi chọn Ai điền = Người phê duyệt; >0 = khớp theo thứ tự bước duyệt',
    )

    @api.constrains('filled_by', 'step_sequence')
    def _check_step_sequence(self):
        for rec in self:
            if (rec.step_sequence or 0) < 0:
                raise ValidationError(_('Thứ tự bước duyệt cho trường "%s" không được nhỏ hơn 0.', rec.label or rec.code))


class TpRequestTypeStepFieldExt(models.Model):
    _inherit = 'tp.request.type'

    allow_approved_amount = fields.Boolean(
        string='Cho phép chốt số tiền được duyệt',
        default=False,
    )

    def _tp_serialize_fields(self, fields_recset=None):
        recs = fields_recset if fields_recset is not None else self.field_ids.filtered('active')
        items = super()._tp_serialize_fields(recs)
        by_id = {f.id: f for f in recs}
        for item in items:
            fobj = by_id.get(item.get('id'))
            item['filled_by'] = (fobj.filled_by if fobj else None) or item.get('filled_by') or 'requester'
            item['step_sequence'] = int((fobj.step_sequence if fobj else item.get('step_sequence')) or 0)
        return items

    def _tp_config_audit_snapshot(self):
        snap = super()._tp_config_audit_snapshot()
        snap.update({
            'allow_approved_amount': bool(self.allow_approved_amount),
            'allow_recall_to_draft': bool(self.allow_recall_to_draft),
            'allow_duplicate': bool(self.allow_duplicate),
        })
        return snap


class TpRequestStepFieldValue(models.Model):
    _name = 'tp.request.step.field.value'
    _table = 'tp_gia_tri_truong_buoc_duyet'
    _description = 'Giá trị trường dữ liệu do người duyệt / thực hiện nhập'
    _order = 'id asc'

    request_id = fields.Many2one('tp.request', string='Hồ sơ', required=True, ondelete='cascade', index=True)
    company_id = fields.Many2one(related='request_id.company_id', store=True, index=True)
    step_id = fields.Many2one('tp.request.step', string='Bước duyệt', ondelete='set null', index=True)
    step_name_snap = fields.Char(string='Tên bước')
    submission_cycle = fields.Integer(string='Chu kỳ duyệt', default=1, index=True)
    phase = fields.Selection(
        [('approver_step', 'Phê duyệt'), ('executor', 'Thực hiện')],
        string='Giai đoạn',
        required=True,
        index=True,
    )
    author_user_id = fields.Many2one('res.users', string='Người nhập', required=True, ondelete='restrict', index=True)
    author_name_snap = fields.Char(string='Tên người nhập')
    field_code = fields.Char(string='Mã trường', required=True, index=True)
    field_label = fields.Char(string='Nhãn trường', required=True)
    field_type = fields.Char(string='Kiểu trường', default='char')
    relation_model = fields.Char(string='Model liên kết')
    value_json = fields.Text(string='Giá trị thô JSON', default='')
    value_display = fields.Text(string='Giá trị hiển thị', default='')
    updated_at = fields.Datetime(string='Thời điểm cập nhật', default=fields.Datetime.now, required=True)

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.su:
            from .request_common import is_internal
            if not is_internal(self):
                raise AccessError(_('Trường theo bước chỉ được ghi qua thao tác phê duyệt hoặc thực hiện hợp lệ.'))
        return super().create(vals_list)


class TpRequestStepFieldsAndExec(models.Model):
    _inherit = 'tp.request'

    approved_amount = fields.Monetary(
        string='Số tiền được duyệt',
        currency_field='currency_id',
        copy=False,
        tracking=True,
    )
    approved_amount_set = fields.Boolean(string='Đã chốt số tiền duyệt', default=False, copy=False)
    approved_amount_by_id = fields.Many2one('res.users', string='Người chốt tiền duyệt', copy=False, ondelete='restrict')
    approved_amount_at = fields.Datetime(string='Thời điểm chốt tiền duyệt', copy=False)
    approved_amount_note = fields.Char(string='Ghi chú chốt tiền duyệt', copy=False)
    step_field_value_ids = fields.One2many('tp.request.step.field.value', 'request_id', string='Thông tin nhập theo bước')

    # ------------------------------------------------------------------ Schema Partitioning & Filtering
    def _tp_effective_request_schema(self):
        self.ensure_one()
        current_schema = self.type_id._tp_effective_schema()
        if self.approval_state in ('draft', 'returned'):
            return current_schema
        if self.schema_snapshot_json:
            try:
                loaded = json.loads(self.schema_snapshot_json)
                if isinstance(loaded, list):
                    by_code = {f.get('code'): f for f in current_schema if isinstance(f, dict) and f.get('code')}
                    for item in loaded:
                        if isinstance(item, dict) and 'filled_by' not in item:
                            cur = by_code.get(item.get('code')) or {}
                            item['filled_by'] = cur.get('filled_by') or 'requester'
                            item['step_sequence'] = int(cur.get('step_sequence') or 0)
                    return loaded
            except json.JSONDecodeError:
                pass
        return current_schema

    def _tp_step_fields_for_step(self, step):
        self.ensure_one()
        if not step:
            return []
        seq = int(step.sequence or 0)
        out = []
        for f in self._tp_effective_request_schema():
            if not f.get('active', True):
                continue
            if (f.get('filled_by') or 'requester') != 'approver_step':
                continue
            target_seq = int(f.get('step_sequence') or 0)
            if target_seq in (0, seq):
                out.append(f)
        return out

    def _tp_exec_fields_schema(self):
        self.ensure_one()
        return [
            f for f in self._tp_effective_request_schema()
            if f.get('active', True) and (f.get('filled_by') or 'requester') == 'executor'
        ]

    def _tp_parse_and_validate_custom_values(self, rtype, raw_values, schema=None, is_submit=True,
                                             existing_values=None, company=None):
        """Restrict requester input/validation to ``filled_by == 'requester'`` fields unless validating a step/exec phase."""
        from .request_common import INTERNAL
        if self.env.context.get('_tp_phase_validation') is INTERNAL:
            return super()._tp_parse_and_validate_custom_values(
                rtype, raw_values, schema=schema, is_submit=is_submit,
                existing_values=existing_values, company=company,
            )
        full_schema = schema if schema is not None else rtype._tp_effective_schema()
        req_schema = [f for f in full_schema if (f.get('filled_by') or 'requester') == 'requester']
        non_req_codes = {
            f.get('code') for f in full_schema
            if isinstance(f, dict) and f.get('code') and (f.get('filled_by') or 'requester') != 'requester'
        }
        incoming = self._tp_load_json_dict(raw_values)
        clean_existing = self._tp_load_json_dict(existing_values)
        if non_req_codes:
            if incoming:
                incoming = {k: v for k, v in incoming.items() if k not in non_req_codes}
            if clean_existing:
                clean_existing = {k: v for k, v in clean_existing.items() if k not in non_req_codes}
        return super()._tp_parse_and_validate_custom_values(
            rtype, incoming, schema=req_schema, is_submit=is_submit,
            existing_values=clean_existing, company=company,
        )

    def _tp_load_relation_options_for_schema(self, schema_list, company=None):
        company = company or self.company_id or self.env.company
        out = {}
        if not schema_list:
            return out
        rel_models = {f.get('relation_model') for f in schema_list if f.get('field_type') == 'relation'}
        if 'hr.department' in rel_models:
            depts = self.env['hr.department'].sudo().search([
                ('company_id', '=', company.id), ('active', '=', True),
            ], order='name')
            out['hr.department'] = [{'id': d.id, 'name': d.name} for d in depts]
        if 'tp_safe_colleagues' in rel_models:
            emps = self.env['hr.employee'].sudo().search([
                ('company_id', '=', company.id), ('active', '=', True),
                ('user_id', '!=', False), ('user_id.active', '=', True), ('user_id.share', '=', False),
            ], order='name')
            seen_u = set()
            cols = []
            for ce in emps:
                if ce.user_id.id not in seen_u:
                    seen_u.add(ce.user_id.id)
                    cols.append({
                        'id': ce.user_id.id,
                        'name': ce.name,
                        'department': ce.department_id.name if ce.department_id else '',
                    })
            out['tp_safe_colleagues'] = cols
        if 'project.project' in rel_models:
            projs = self.env['project.project'].search([('tp_managed', '=', True)], order='name', limit=200)
            out['project.project'] = [
                {'id': p.id, 'name': f'{p.tp_code} · {p.name}' if p.tp_code else p.name}
                for p in projs
            ]
        if 'own_equipment' in rel_models:
            out['own_equipment'] = self.tp_my_equipment_options()
        return out

    # ------------------------------------------------------------------ Validation & Storage for Step/Executor Inputs
    def _tp_validate_phase_inputs(self, schema_list, raw_values, is_submit=True):
        """Validate step/executor field values cleanly BEFORE executing workflow state mutations."""
        if not schema_list and not raw_values:
            return {}
        incoming = self._tp_load_json_dict(raw_values)
        allowed_codes = {f.get('code') for f in schema_list if f.get('code')}
        clean_in = {k: v for k, v in incoming.items() if k in allowed_codes}
        from .request_common import INTERNAL
        parsed, errors = super(TpRequestStepFieldsAndExec, self.with_context(_tp_phase_validation=INTERNAL))._tp_parse_and_validate_custom_values(
            self.type_id,
            clean_in,
            schema=schema_list,
            is_submit=is_submit,
            existing_values={},
            company=self.company_id,
        )
        if errors:
            raise ValidationError('\n'.join(e['message'] for e in errors))
        return parsed

    def _tp_store_phase_values(self, phase, schema_list, parsed_values, step=None, actor=None):
        """Persist validated step/executor inputs per ``author_user_id`` without clobbering other co-approvers."""
        self.ensure_one()
        actor = actor or self.env.user
        if not schema_list:
            return []
        views = self._tp_format_custom_fields_view(schema_list, parsed_values, company=self.company_id)
        view_by_code = {v['code']: v['display'] for v in views}
        now = fields.Datetime.now()
        cycle = self.submission_cycle or 1
        ValModel = self.env['tp.request.step.field.value']
        existing = internal(ValModel).search([
            ('request_id', '=', self.id),
            ('phase', '=', phase),
            ('step_id', '=', step.id if step else False),
            ('submission_cycle', '=', cycle),
            ('author_user_id', '=', actor.id),
        ])
        existing_map = {r.field_code: r for r in existing}
        changes = []
        for fdef in schema_list:
            code = fdef.get('code')
            if not code or code not in parsed_values:
                continue
            val = parsed_values.get(code)
            has_meaningful = val not in (None, '', [], False) or fdef.get('field_type') == 'boolean'
            row = existing_map.get(code)
            if not has_meaningful and not row:
                continue
            disp = view_by_code.get(code, '—')
            raw_json = json.dumps(val, ensure_ascii=False)
            if row:
                old_disp = row.value_display or '—'
                if row.value_json != raw_json:
                    internal(row).write({
                        'value_json': raw_json,
                        'value_display': disp,
                        'field_label': fdef.get('label') or code,
                        'field_type': fdef.get('field_type') or 'char',
                        'relation_model': fdef.get('relation_model') or False,
                        'updated_at': now,
                    })
                    changes.append({
                        'field_name': f'step_cf_{code}',
                        'field_label': f'{fdef.get("label") or code} ({step.name if step else "Thực hiện"})',
                        'field_type': fdef.get('field_type') or 'char',
                        'old_display': old_disp,
                        'new_display': disp,
                    })
            elif val not in (None, '', []):
                internal(ValModel).create({
                    'request_id': self.id,
                    'step_id': step.id if step else False,
                    'step_name_snap': step.name if step else 'Thực hiện sau duyệt',
                    'submission_cycle': cycle,
                    'phase': phase,
                    'author_user_id': actor.id,
                    'author_name_snap': actor.sudo().name or '',
                    'field_code': code,
                    'field_label': fdef.get('label') or code,
                    'field_type': fdef.get('field_type') or 'char',
                    'relation_model': fdef.get('relation_model') or False,
                    'value_json': raw_json,
                    'value_display': disp,
                    'updated_at': now,
                })
                changes.append({
                    'field_name': f'step_cf_{code}',
                    'field_label': f'{fdef.get("label") or code} ({step.name if step else "Thực hiện"})',
                    'field_type': fdef.get('field_type') or 'char',
                    'old_display': '—',
                    'new_display': disp,
                })
        return changes

    def _tp_attach_latest_history_changes(self, changes):
        if not changes or not self.history_ids:
            return
        latest = self.history_ids[:1]
        cmds = [(0, 0, ch) for ch in changes]
        parts = [ch['field_label'] for ch in changes[:3] if ch.get('field_label')]
        more = f' (+{len(changes) - 3})' if len(changes) > 3 else ''
        summary = f"Bổ sung {len(changes)} thông tin: {', '.join(parts)}{more}"
        if latest.changes_summary:
            summary = f'{latest.changes_summary}; {summary}'
        internal(latest).write({
            'changes_summary': summary,
            'change_ids': cmds,
        })

    # ------------------------------------------------------------------ Workflow Overrides (Submit, Approve Step, Complete Exec)
    def action_submit(self, *args, **kwargs):
        was_pre_cycle = {rec.id: rec.approval_state in ('draft', 'returned') for rec in self}
        res = super().action_submit(*args, **kwargs)
        for rec in self:
            if was_pre_cycle.get(rec.id) and rec.approval_state == 'pending':
                # Clear prior cycle's approved_amount marker so returned/recalled resubmissions are adjudicated fresh
                if rec.approved_amount_set:
                    internal(rec).write({
                        'approved_amount': 0.0,
                        'approved_amount_set': False,
                        'approved_amount_by_id': False,
                        'approved_amount_at': False,
                        'approved_amount_note': False,
                    })
        return res

    def _tp_validate_approved_amount_arg(self, approved_amount):
        if approved_amount in (None, False, ''):
            return False, None
        if not self.type_id.allow_approved_amount:
            raise UserError(_('Loại đề nghị "%s" không bật chức năng chốt số tiền được duyệt.', self.type_id.name))
        if self.requester_user_id == self.env.user:
            raise AccessError(_('Người gửi không thể tự chốt số tiền được duyệt cho chính mình.'))
        try:
            amt = float(approved_amount)
        except (TypeError, ValueError) as exc:
            raise ValidationError(_('Số tiền được duyệt phải là một số hợp lệ.')) from exc
        if math.isnan(amt) or math.isinf(amt) or amt < 0:
            raise ValidationError(_('Số tiền được duyệt không hợp lệ hoặc nhỏ hơn 0.'))
        currency = self.currency_id or self.env.company.currency_id
        return True, currency.round(amt)

    def action_approve_step(self, note='', expected_version=None, admin_user_ids=None,
                            system_admin=False, intervene=False,
                            step_values=None, approved_amount=None, approved_amount_note=''):
        self.ensure_one()
        self.check_access('read')
        if expected_version is not None and self.version != int(expected_version):
            decided_msg = self._tp_already_decided_message() if hasattr(self, '_tp_already_decided_message') else ''
            raise UserError(decided_msg or _('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại để xem trạng thái mới nhất.'))

        # Verify authorization cleanly BEFORE validating/mutating anything
        cur_step, _is_interv = self._tp_check_current_approver(allow_intervention=intervene)
        has_amt, clean_amt = self._tp_validate_approved_amount_arg(approved_amount)
        step_schema = self._tp_step_fields_for_step(cur_step)
        parsed_step_vals = self._tp_validate_phase_inputs(step_schema, step_values, is_submit=not intervene)

        old_amt_display = (
            f"{self.approved_amount:,.0f} {self.currency_id.symbol or '₫'}"
            if self.approved_amount_set else 'Chưa chốt'
        )

        res = super().action_approve_step(
            note=note,
            expected_version=expected_version,
            admin_user_ids=admin_user_ids,
            system_admin=system_admin,
            intervene=intervene,
        )

        changes = self._tp_store_phase_values(
            'approver_step', step_schema, parsed_step_vals, step=cur_step, actor=self.env.user,
        )
        if has_amt:
            now_dt = fields.Datetime.now()
            internal(self).write({
                'approved_amount': clean_amt,
                'approved_amount_set': True,
                'approved_amount_by_id': self.env.user.id,
                'approved_amount_at': now_dt,
                'approved_amount_note': (approved_amount_note or '').strip() or False,
            })
            new_amt_display = f"{clean_amt:,.0f} {self.currency_id.symbol or '₫'}"
            changes.append({
                'field_name': 'approved_amount',
                'field_label': 'Số tiền được duyệt',
                'field_type': 'float',
                'old_display': old_amt_display,
                'new_display': new_amt_display,
            })
        self._tp_attach_latest_history_changes(changes)
        return res

    def action_complete_execution(self, result_note, expected_version=None, extra_payload=None, step_values=None):
        self.ensure_one()
        self.check_access('read')
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        user = self._tp_check_executor()
        exec_schema = self._tp_exec_fields_schema()
        parsed_exec_vals = self._tp_validate_phase_inputs(exec_schema, step_values, is_submit=True)

        res = super().action_complete_execution(
            result_note, expected_version=expected_version, extra_payload=extra_payload,
        )
        changes = self._tp_store_phase_values(
            'executor', exec_schema, parsed_exec_vals, step=None, actor=user,
        )
        self._tp_attach_latest_history_changes(changes)
        return res

    # ------------------------------------------------------------------ Assign Executor (Admin / Pool Member)
    def action_assign_executor(self, executor_user_id, note='', expected_version=None):
        """Assign or hand over an approved post-execution request to an eligible internal executor."""
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi. Vui lòng tải lại.'))
        if self.approval_state != 'approved' or not self.type_id.requires_execution:
            raise UserError(_('Chỉ phân công người thực hiện cho hồ sơ đã duyệt cần thực hiện sau duyệt.'))
        if self.execution_state not in ('pending', 'in_progress'):
            raise UserError(_('Hồ sơ đã hoàn thành hoặc hủy thực hiện nên không thể đổi người thực hiện.'))

        actor = self.env.user
        is_admin = is_live_admin_user(actor, company=self.company_id, lock=True)
        in_pool = actor in self.executor_user_ids
        if not is_admin and not in_pool:
            raise AccessError(_('Bạn không có quyền phân công người thực hiện cho hồ sơ này.'))

        target = self.env['res.users'].sudo().browse(int(executor_user_id or 0)).exists()
        if (
            not target or not target.active or target.share
            or not target.has_group('base.group_user')
            or self.company_id.id not in target.company_ids.ids
        ):
            raise UserError(_('Người được phân công không còn hoạt động hoặc không thuộc công ty này.'))
        if not is_admin and target not in self.executor_user_ids:
            raise AccessError(_('Thành viên nhóm thực hiện chỉ được giao lại cho người trong danh sách thực hiện.'))

        old_assigned = self.assigned_executor_id
        old_name = old_assigned.sudo().name if old_assigned else 'Chưa phân công'
        clean_note = (note or '').strip()

        vals = {
            'assigned_executor_id': target.id,
            'version': self.version + 1,
        }
        if target not in self.executor_user_ids:
            vals['executor_user_ids'] = [Command.link(target.id)]
        internal(self).write(vals)

        note_txt = clean_note or _('Phân công %s phụ trách thực hiện.', target.name)
        self._tp_record_history(
            'assign_executor',
            state_before=self.execution_state,
            state_after=self.execution_state,
            step_name=_('Phân công thực hiện'),
            note=note_txt,
            changes=[{
                'field_name': 'assigned_executor_id',
                'field_label': 'Người phụ trách thực hiện',
                'field_type': 'relation',
                'old_display': old_name,
                'new_display': target.name,
            }],
        )
        if target != actor:
            self._tp_notify_internal(
                target,
                _('Bạn được phân công thực hiện đề nghị'),
                _('%(actor)s đã phân công bạn thực hiện đề nghị "%(title)s"%(msg)s.',
                  actor=actor.name, title=self.title, msg=f': {clean_note}' if clean_note else ''),
                event_type='executor_assigned',
            )
        return {
            'status': 'assigned',
            'assigned_executor_id': target.id,
            'assigned_executor_name': target.name,
        }

    # ------------------------------------------------------------------ Detail Payload Extensions
    @api.model
    def tp_detail_data(self, request_id):
        res = super().tp_detail_data(request_id)
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            return res

        user = self.env.user
        full_schema = rec._tp_effective_request_schema()
        req_schema = [f for f in full_schema if (f.get('filled_by') or 'requester') == 'requester']
        custom_values = rec._tp_load_json_dict(rec.custom_values_json)
        res['custom_fields_schema'] = req_schema
        res['custom_fields_view'] = rec._tp_format_custom_fields_view(req_schema, custom_values, company=rec.company_id)

        perms = dict(res.get('permissions') or {})
        can_approve = bool(perms.get('can_approve'))
        can_execute = bool(perms.get('can_execute'))

        active_step_schema = rec._tp_step_fields_for_step(rec.current_step_id) if (can_approve and rec.current_step_id) else []
        exec_schema = rec._tp_exec_fields_schema() if can_execute else []

        # Populate relation_options for approver step & executor inputs even when requester `can_edit` is False
        rel_opts = dict(res.get('relation_options') or {})
        extra_schema = (active_step_schema if can_approve else []) + (exec_schema if can_execute else [])
        if extra_schema:
            needed_models = {f.get('relation_model') for f in extra_schema if f.get('field_type') == 'relation'}
            missing_schema = [f for f in extra_schema if f.get('relation_model') in (needed_models - set(rel_opts))]
            if missing_schema:
                rel_opts.update(rec._tp_load_relation_options_for_schema(missing_schema, company=rec.company_id))
        res['relation_options'] = rel_opts
        res['active_step_fields_schema'] = active_step_schema
        res['exec_fields_schema'] = exec_schema

        # Existing values of the current actor in active step (pre-fill draft/edit or empty default)
        phase_rows = rec.step_field_value_ids.sudo().sorted(lambda r: (r.submission_cycle, r.phase, r.id))
        step_field_values = []
        for row in phase_rows:
            disp = row.value_display or '—'
            if row.relation_model == 'project.project' and row.value_json:
                try:
                    pid = json.loads(row.value_json)
                    if isinstance(pid, int):
                        proj = self.env['project.project'].sudo().browse(pid).exists()
                        if proj:
                            try:
                                proj.sudo(False).check_access('read')
                                disp = f'{proj.tp_code} · {proj.name}' if proj.tp_code else proj.name
                            except AccessError:
                                disp = 'Dự án nội bộ (giới hạn quyền xem)'
                except (ValueError, json.JSONDecodeError):
                    pass
            step_field_values.append({
                'id': row.id,
                'step_id': row.step_id.id or False,
                'step_name': row.step_name_snap or (row.step_id.name if row.step_id else 'Thực hiện sau duyệt'),
                'submission_cycle': row.submission_cycle or 1,
                'phase': row.phase,
                'phase_label': 'Bước phê duyệt' if row.phase == 'approver_step' else 'Bước thực hiện',
                'author_id': row.author_user_id.id,
                'author_name': row.author_name_snap or row.author_user_id.sudo().name,
                'field_code': row.field_code,
                'field_label': row.field_label,
                'value_display': disp,
                'updated_at': format_dt_local(row.updated_at),
            })
        res['step_field_values'] = step_field_values

        # Approved amount & 3-layer finance summary (redacted for followers without _tp_can_view_money())
        sym = rec.currency_id.symbol or '₫'
        can_money = rec._tp_can_view_money()
        exp = dict(res.get('expense') or {})
        exp.update({
            'allow_approved_amount': bool(rec.type_id.allow_approved_amount),
            'approved_amount': float(rec.approved_amount or 0.0) if can_money else 0.0,
            'approved_amount_set': bool(rec.approved_amount_set) if can_money else False,
            'approved_amount_display': (
                f"{float(rec.approved_amount or 0.0):,.0f} {sym}" if rec.approved_amount_set else '—'
            ) if can_money else 'Đã ẩn theo phân quyền tài chính',
            'approved_amount_by': (rec.approved_amount_by_id.sudo().name if rec.approved_amount_by_id else '') if can_money else '',
            'approved_amount_at': format_dt_local(rec.approved_amount_at) if can_money else '',
            'approved_amount_note': (rec.approved_amount_note or '') if can_money else '',
        })
        res['expense'] = exp
        res['allow_approved_amount'] = bool(rec.type_id.allow_approved_amount)
        res['approved_amount_set'] = bool(rec.approved_amount_set) if can_money else False
        res['approved_amount'] = float(rec.approved_amount or 0.0) if can_money else 0.0

        # Executor assignment capabilities & candidates
        is_admin = is_live_admin_user(user, company=rec.company_id)
        can_assign = bool(
            rec.approval_state == 'approved'
            and rec.type_id.requires_execution
            and rec.execution_state in ('pending', 'in_progress')
            and (is_admin or user in rec.executor_user_ids),
        )
        assignable_executors = []
        if can_assign:
            if is_admin:
                emps = self.env['hr.employee'].sudo().search([
                    ('company_id', '=', rec.company_id.id),
                    ('active', '=', True),
                    ('user_id', '!=', False),
                    ('user_id.active', '=', True),
                    ('user_id.share', '=', False),
                ], order='name')
                seen_u = set()
                for ce in emps:
                    u = ce.user_id
                    if u.id not in seen_u and u.has_group('base.group_user'):
                        seen_u.add(u.id)
                        assignable_executors.append({
                            'id': u.id,
                            'name': ce.name or u.name,
                            'department': ce.department_id.name if ce.department_id else '',
                        })
            else:
                for u in rec.executor_user_ids.sudo().filtered(lambda u: u.active and not u.share):
                    assignable_executors.append({'id': u.id, 'name': u.name, 'department': ''})

        res['assigned_executor_id'] = rec.assigned_executor_id.id or False
        res['assignable_executors'] = assignable_executors
        perms['can_assign_executor'] = can_assign
        res['permissions'] = perms
        return res

    # ------------------------------------------------------------------ Admin Console Extensions (History & Role Flags)
    @api.model
    def tp_admin_data(self):
        res = super().tp_admin_data()
        from .request_common import is_original_admin_user
        type_ids = [t['id'] for t in (res.get('types') or [])]
        hist_counts = {}
        if type_ids:
            grouped = self.env['tp.request.type.history'].sudo()._read_group(
                [('type_id', 'in', type_ids)],
                ['type_id'],
                ['__count'],
            )
            hist_counts = {rtype.id: cnt for rtype, cnt in grouped if rtype}
        for t in (res.get('types') or []):
            t['history_count'] = hist_counts.get(t['id'], 0)
        res['is_original_admin'] = is_original_admin_user(self.env.user, company=self.env.company)
        return res

    @api.model
    def tp_admin_type_history(self, type_id):
        require_request_manager(self.env)
        rtype = self.env['tp.request.type'].with_context(active_test=False).browse(int(type_id or 0)).exists()
        if not rtype:
            raise UserError(_('Không tìm thấy mẫu đề nghị.'))
        rows = self.env['tp.request.type.history'].sudo().search(
            [('type_id', '=', rtype.id)], order='created_at desc, id desc', limit=100,
        )
        act_labels = dict(TYPE_HISTORY_ACTIONS)
        out = []
        for h in rows:
            try:
                changes = json.loads(h.changes_json or '[]')
            except json.JSONDecodeError:
                changes = []
            out.append({
                'id': h.id,
                'config_version': h.config_version,
                'published_version': h.published_version,
                'action': h.action,
                'action_label': act_labels.get(h.action, h.action),
                'created_at_display': format_dt_local(h.created_at),
                'actor_name': h.actor_name or (h.actor_id.sudo().name if h.actor_id else 'Hệ thống'),
                'note': h.note or '',
                'changes_summary': h.changes_summary or '',
                'changes': changes if isinstance(changes, list) else [],
            })
        return {
            'type_id': rtype.id,
            'type_name': rtype.name,
            'type_code': rtype.code,
            'entries': out,
        }

    @api.model
    def tp_admin_compare_type_history(self, type_id, left_id, right_id='current'):
        require_request_manager(self.env)
        rtype = self.env['tp.request.type'].with_context(active_test=False).browse(int(type_id or 0)).exists()
        if not rtype:
            raise UserError(_('Không tìm thấy mẫu đề nghị.'))
        Hist = self.env['tp.request.type.history'].sudo()
        left_rec = Hist.search([('id', '=', int(left_id or 0)), ('type_id', '=', rtype.id)], limit=1)
        if not left_rec:
            raise UserError(_('Không tìm thấy mốc lịch sử bên trái.'))
        left_snap = json.loads(left_rec.snapshot_json or '{}')
        left_label = f"v{left_rec.config_version} · {format_dt_local(left_rec.created_at)}"

        if str(right_id) == 'current':
            right_snap = rtype._tp_config_audit_snapshot()
            right_label = f"Hiện tại (v{rtype.config_version})"
        else:
            right_rec = Hist.search([('id', '=', int(right_id or 0)), ('type_id', '=', rtype.id)], limit=1)
            if not right_rec:
                raise UserError(_('Không tìm thấy mốc lịch sử bên phải.'))
            right_snap = json.loads(right_rec.snapshot_json or '{}')
            right_label = f"v{right_rec.config_version} · {format_dt_local(right_rec.created_at)}"

        diffs = []
        rule_map = dict(APPROVER_RULES)
        policy_map = dict(APPROVAL_POLICIES)
        scope_map = dict(SUBMITTER_SCOPES)
        exec_map = dict(EXECUTOR_MODES)

        scalar_specs = [
            ('name', 'Tên mẫu', lambda v: v or '—'),
            ('category', 'Nhóm mẫu', lambda v: CATEGORY_LABELS.get(v, v or '—')),
            ('active', 'Đang kích hoạt', lambda v: 'Có' if v else 'Ngừng'),
            ('submitter_scope', 'Phạm vi gửi', lambda v: scope_map.get(v, v or '—')),
            ('sla_hours', 'SLA chung (giờ)', lambda v: str(v or 0)),
            ('requires_execution', 'Bước thực hiện sau duyệt', lambda v: 'Có' if v else 'Không'),
            ('executor_mode', 'Người thực hiện', lambda v: exec_map.get(v, v or '—')),
            ('allow_approved_amount', 'Chốt số tiền duyệt', lambda v: 'Có' if v else 'Không'),
            ('allow_recall_to_draft', 'Cho rút về sửa', lambda v: 'Có' if v else 'Không'),
            ('allow_duplicate', 'Cho nhân bản', lambda v: 'Có' if v else 'Không'),
            ('allow_forward', 'Cho chuyển tiếp', lambda v: 'Có' if v else 'Không'),
            ('allow_reject', 'Cho từ chối', lambda v: 'Có' if v else 'Không'),
            ('allow_withdraw', 'Cho rút/hủy', lambda v: 'Có' if v else 'Không'),
            ('require_attachment', 'Bắt buộc đính kèm', lambda v: 'Có' if v else 'Không'),
        ]
        for key, lbl, fmt in scalar_specs:
            b_val = fmt(left_snap.get(key))
            a_val = fmt(right_snap.get(key))
            if b_val != a_val:
                diffs.append({'section': 'Thiết lập chung', 'label': lbl, 'before': b_val, 'after': a_val})

        def _fmt_steps(steps):
            return [
                f"B{int(s.get('sequence') or 0)}: {s.get('name')} ({rule_map.get(s.get('approver_rule'), s.get('approver_rule'))}, "
                f"{policy_map.get(s.get('approval_policy'), s.get('approval_policy'))}, SLA {s.get('sla_hours')}h)"
                for s in (steps or [])
            ]

        ls_txt = '\n'.join(_fmt_steps(left_snap.get('steps'))) or '—'
        rs_txt = '\n'.join(_fmt_steps(right_snap.get('steps'))) or '—'
        if ls_txt != rs_txt:
            diffs.append({'section': 'Tuyến duyệt', 'label': 'Các bước phê duyệt', 'before': ls_txt, 'after': rs_txt})

        lf_map = {f.get('code'): f for f in (left_snap.get('fields') or []) if f.get('code')}
        rf_map = {f.get('code'): f for f in (right_snap.get('fields') or []) if f.get('code')}
        fb_map = dict(FILLED_BY_CHOICES)
        for code in sorted(set(lf_map) | set(rf_map)):
            lf = lf_map.get(code)
            rf = rf_map.get(code)
            def _fmt_f(f):
                if not f:
                    return '— (Không có)'
                return (
                    f"{f.get('label')} [{f.get('field_type')}] · "
                    f"{fb_map.get(f.get('filled_by') or 'requester', 'Người gửi')}"
                    f"{' · Bắt buộc' if f.get('required') else ''}"
                    f"{' · Ẩn' if not f.get('active', True) else ''}"
                )
            b_f, a_f = _fmt_f(lf), _fmt_f(rf)
            if b_f != a_f:
                diffs.append({
                    'section': 'Trường dữ liệu',
                    'label': f"{(rf or lf or {}).get('label') or code} ({code})",
                    'before': b_f,
                    'after': a_f,
                })

        return {
            'left_label': left_label,
            'right_label': right_label,
            'diffs': diffs,
            'identical': len(diffs) == 0,
        }
