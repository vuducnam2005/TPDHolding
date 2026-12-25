# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Immutable field-level edit audit trail, multi-version document snapshots, and 2-version comparison."""

import json

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .request_common import (
    APPROVAL_STATES,
    EXPENSE_KINDS,
    INTERNAL,
    IT_CATEGORIES,
    LEAVE_KINDS,
    PRIORITIES,
    format_date_vn,
    format_dt_local,
    has_sensitive_password_pattern,
    internal,
    is_bridge,
    is_internal,
    is_live_admin_user,
    is_original_admin_user,
)
from .request_history import VERSION_KINDS

PRIORITY_MAP = dict(PRIORITIES)
LEAVE_MAP = dict(LEAVE_KINDS)
EXPENSE_MAP = dict(EXPENSE_KINDS)
IT_CAT_MAP = dict(IT_CATEGORIES)
STATE_MAP = dict(APPROVAL_STATES)
VERSION_KIND_MAP = dict(VERSION_KINDS)

IT_IMPACT_MAP = {
    'self': 'Ảnh hưởng cá nhân',
    'team': 'Ảnh hưởng nhóm / phòng ban',
    'company': 'Ảnh hưởng toàn công ty',
}

AUDIT_TRACKED_LABELS = {
    'title': ('Tiêu đề đề nghị', 'char'),
    'description': ('Nội dung / lý do', 'text'),
    'priority': ('Độ ưu tiên', 'selection'),
    'needed_date': ('Ngày cần đáp ứng', 'date'),
    'project_id': ('Dự án liên quan', 'm2o'),
    'follower_user_ids': ('Người theo dõi', 'm2m'),
    'equipment_id': ('Thiết bị liên quan', 'm2o'),
    'equipment_category_id': ('Nhóm thiết bị', 'm2o'),
    'equipment_quantity': ('Số lượng thiết bị', 'integer'),
    'equipment_desired_spec': ('Cấu hình / yêu cầu thiết bị', 'text'),
    'equipment_issue_detail': ('Hiện tượng / lỗi thiết bị', 'text'),
    'it_category': ('Phân loại IT', 'selection'),
    'it_device_id': ('Thiết bị IT liên quan', 'm2o'),
    'it_urgency_impact': ('Mức độ ảnh hưởng', 'selection'),
    'att_work_date': ('Ngày công điều chỉnh', 'date'),
    'att_requested_in': ('Giờ vào đề xuất', 'clock'),
    'att_requested_out': ('Giờ ra đề xuất', 'clock'),
    'leave_kind': ('Loại nghỉ phép', 'selection'),
    'leave_unit': ('Hình thức nghỉ', 'selection'),
    'leave_date_from': ('Nghỉ từ ngày', 'date'),
    'leave_date_to': ('Nghỉ đến ngày', 'date'),
    'leave_days_count': ('Số ngày nghỉ', 'float'),
    'leave_handover_employee_id': ('Người nhận bàn giao', 'm2o'),
    'leave_handover_note': ('Bàn giao công việc', 'text'),
    'late_date': ('Ngày xin đi muộn', 'date'),
    'late_schedule_start': ('Giờ bắt đầu ca theo lịch', 'char'),
    'late_expected_time': ('Giờ dự kiến có mặt', 'char'),
    'late_minutes': ('Số phút xin đi muộn', 'integer'),
    'trip_destination': ('Địa điểm công tác', 'char'),
    'trip_transport': ('Phương tiện di chuyển', 'char'),
    'expense_kind': ('Loại chi phí', 'selection'),
    'requested_amount': ('Số tiền đề nghị', 'currency'),
    'beneficiary_note': ('Thông tin nhận tiền', 'text'),
    'custom_values_json': ('Trường mở rộng', 'custom'),
}

SNAPSHOT_FIELDS_ORDER = [
    'title', 'priority', 'needed_date', 'project_id', 'description',
    'att_work_date', 'att_requested_in', 'att_requested_out',
    'equipment_id', 'equipment_category_id', 'equipment_quantity',
    'equipment_desired_spec', 'equipment_issue_detail',
    'it_category', 'it_device_id', 'it_urgency_impact',
    'leave_kind', 'leave_unit', 'leave_date_from', 'leave_date_to', 'leave_days_count',
    'leave_handover_employee_id', 'leave_handover_note',
    'late_date', 'late_schedule_start', 'late_expected_time', 'late_minutes',
    'trip_destination', 'trip_transport',
    'expense_kind', 'requested_amount', 'beneficiary_note',
    'follower_user_ids',
]


def _clock_fmt(val):
    if val is None or val is False or val == '':
        return ''
    try:
        total_min = round(float(val) * 60)
        h, m = divmod(total_min, 60)
        return f'{h:02d}:{m:02d}' if 0 <= h < 24 else ''
    except (TypeError, ValueError):
        return ''


def _money_fmt(val, symbol='₫'):
    if val in (None, False, ''):
        return ''
    try:
        num = float(val)
    except (TypeError, ValueError):
        return str(val)
    if num == 0:
        return f'0 {symbol}'.strip()
    return f'{num:,.0f} {symbol}'.replace(',', '.').strip() if abs(num - round(num)) < 0.005 else f'{num:,.2f} {symbol}'.strip()


def _safe_audit_text(text, max_len=1000):
    raw = str(text or '').strip()
    if not raw:
        return ''
    if has_sensitive_password_pattern(raw):
        return '[Nội dung nhạy cảm đã được ẩn khỏi nhật ký kiểm toán]'
    return raw[:max_len] + ('…' if len(raw) > max_len else '')


class TpRequestVersionAudit(models.Model):
    _inherit = 'tp.request'

    content_version = fields.Integer(string='Phiên bản nội dung', default=1, readonly=True, copy=False)
    submission_cycle = fields.Integer(string='Chu kỳ phê duyệt', default=0, readonly=True, copy=False)
    version_ids = fields.One2many('tp.request.version', 'request_id', string='Danh sách phiên bản', copy=False)

    # ------------------------------------------------------------------ Field Snapshot & Formatting
    def _tp_field_snapshot_entry(self, fname):
        """Return normalized (raw_json_val, display_str, extra_meta) for one tracked field."""
        self.ensure_one()
        label, ftype = AUDIT_TRACKED_LABELS.get(fname, (fname, 'char'))
        val = self[fname]
        extra = {'is_sensitive_money': False, 'is_project_field': False, 'project_id': 0}

        if fname == 'project_id':
            extra['is_project_field'] = True
            if val:
                extra['project_id'] = val.id
                ps = val.sudo()
                disp = f'{ps.tp_code} · {ps.name}' if ps.tp_code else ps.name
                return val.id, disp, extra
            return False, '—', extra

        if fname == 'requested_amount':
            extra['is_sensitive_money'] = True
            raw_num = round(float(val or 0.0), 2)
            sym = self.currency_id.symbol or '₫'
            return raw_num, _money_fmt(raw_num, sym) if raw_num else '0 ' + sym, extra

        if fname == 'follower_user_ids':
            users = val.sudo().sorted('id')
            ids = users.ids
            names = [u.name for u in users if u.name]
            return ids, ', '.join(names) or '—', extra

        if ftype == 'm2o':
            if val:
                return val.id, val.sudo().display_name or str(val.id), extra
            return False, '—', extra

        if ftype == 'date':
            return val.isoformat() if val else '', format_date_vn(val) or '—', extra

        if ftype == 'clock':
            disp = _clock_fmt(val)
            return round(float(val), 4) if (val is not None and val is not False) else None, disp or '—', extra

        if ftype == 'float':
            num = round(float(val or 0.0), 4)
            return num, str(round(num, 2)).rstrip('0').rstrip('.') if num else '0', extra

        if ftype == 'integer':
            num = int(val or 0)
            return num, str(num), extra

        if ftype == 'selection':
            mapping = {
                'priority': PRIORITY_MAP,
                'leave_kind': LEAVE_MAP,
                'expense_kind': EXPENSE_MAP,
                'it_category': IT_CAT_MAP,
                'it_urgency_impact': IT_IMPACT_MAP,
            }.get(fname, {})
            key = val or ''
            return key, mapping.get(key, key) or '—', extra

        if fname == 'custom_values_json':
            return self._tp_load_json_dict(val), '', extra

        clean = _safe_audit_text(val, max_len=2000)
        return clean, clean or '—', extra

    def _tp_snapshot_tracked_values(self, keys):
        out = {}
        for rec in self:
            snap = {}
            for k in keys:
                if k in AUDIT_TRACKED_LABELS:
                    snap[k] = rec._tp_field_snapshot_entry(k)
            out[rec.id] = snap
        return out

    def _tp_format_custom_val_display(self, fdef, val, company=None):
        if val in (None, False, '', []):
            return '—' if not (isinstance(val, bool) and fdef.get('field_type') == 'boolean') else 'Không'
        ftype = fdef.get('field_type')
        if ftype == 'boolean':
            return 'Có' if val else 'Không'
        if ftype == 'selection':
            opts = {o['key']: o['label'] for o in (fdef.get('options') or []) if isinstance(o, dict)}
            return opts.get(str(val), str(val))
        if ftype == 'date':
            try:
                return format_date_vn(fields.Date.from_string(str(val)))
            except Exception:
                return str(val)
        if ftype == 'datetime':
            try:
                dt = fields.Datetime.from_string(str(val).replace('T', ' ')[:19])
                return format_dt_local(dt)
            except Exception:
                return str(val)
        if ftype == 'relation':
            rel = fdef.get('relation_model')
            try:
                rid = int(val)
            except (TypeError, ValueError):
                return str(val)
            if rel == 'hr.department':
                d = self.env['hr.department'].sudo().browse(rid).exists()
                return d.name if d else f'#{rid}'
            if rel == 'tp_safe_colleagues':
                u = self.env['res.users'].sudo().browse(rid).exists()
                return u.name if u else f'#{rid}'
            if rel == 'project.project':
                p = self.env['project.project'].sudo().browse(rid).exists()
                return (f'{p.tp_code} · {p.name}' if p.tp_code else p.name) if p else f'#{rid}'
            if rel == 'own_equipment':
                eq = self.env['maintenance.equipment'].sudo().browse(rid).exists()
                return eq.display_name if eq else f'#{rid}'
            return f'#{rid}'
        return _safe_audit_text(val, max_len=500) or '—'

    def _tp_diff_tracked_values(self, before_snap, touched_keys):
        self.ensure_one()
        changes = []
        schema = None
        for fname in touched_keys:
            if fname not in AUDIT_TRACKED_LABELS or fname not in before_snap:
                continue
            label, ftype = AUDIT_TRACKED_LABELS[fname]
            old_raw, old_disp, old_extra = before_snap[fname]
            new_raw, new_disp, new_extra = self._tp_field_snapshot_entry(fname)

            if fname == 'custom_values_json':
                if schema is None:
                    schema = self.type_id._tp_effective_schema()
                schema_map = {f['code']: f for f in schema if f.get('code')}
                old_dict = old_raw if isinstance(old_raw, dict) else {}
                new_dict = new_raw if isinstance(new_raw, dict) else {}
                all_codes = sorted(set(old_dict) | set(new_dict))
                for code in all_codes:
                    ov = old_dict.get(code)
                    nv = new_dict.get(code)
                    if (ov in (None, False, '') and nv in (None, False, '')) or ov == nv:
                        continue
                    fdef = schema_map.get(code, {'code': code, 'label': code, 'field_type': 'char'})
                    c_ftype = fdef.get('field_type') or 'char'
                    is_proj = c_ftype == 'relation' and fdef.get('relation_model') == 'project.project'
                    proj_b = int(ov) if is_proj and str(ov or '').isdigit() else 0
                    proj_a = int(nv) if is_proj and str(nv or '').isdigit() else 0
                    changes.append({
                        'field_name': f'custom.{code}',
                        'field_label': fdef.get('label') or code,
                        'field_type': c_ftype,
                        'old_value_json': json.dumps(ov, ensure_ascii=False),
                        'new_value_json': json.dumps(nv, ensure_ascii=False),
                        'old_display': self._tp_format_custom_val_display(fdef, ov, self.company_id),
                        'new_display': self._tp_format_custom_val_display(fdef, nv, self.company_id),
                        'is_project_field': is_proj,
                        'project_before_id': proj_b,
                        'project_after_id': proj_a,
                    })
                continue

            if old_raw == new_raw:
                continue

            added_disp = ''
            removed_disp = ''
            if fname == 'follower_user_ids':
                old_set = set(old_raw or [])
                new_set = set(new_raw or [])
                added_ids = sorted(new_set - old_set)
                removed_ids = sorted(old_set - new_set)
                if added_ids:
                    added_disp = ', '.join(self.env['res.users'].sudo().browse(added_ids).mapped('name'))
                if removed_ids:
                    removed_disp = ', '.join(self.env['res.users'].sudo().browse(removed_ids).mapped('name'))

            changes.append({
                'field_name': fname,
                'field_label': label,
                'field_type': ftype,
                'old_value_json': json.dumps(old_raw, ensure_ascii=False),
                'new_value_json': json.dumps(new_raw, ensure_ascii=False),
                'old_display': old_disp,
                'new_display': new_disp,
                'added_display': added_disp or False,
                'removed_display': removed_disp or False,
                'is_sensitive_money': bool(old_extra.get('is_sensitive_money') or new_extra.get('is_sensitive_money')),
                'is_project_field': bool(old_extra.get('is_project_field') or new_extra.get('is_project_field')),
                'project_before_id': int(old_extra.get('project_id') or 0),
                'project_after_id': int(new_extra.get('project_id') or 0),
            })
        return changes

    def _tp_resolve_actor_role_context(self, actor, action=''):
        self.ensure_one()
        raw_lbl = self.env.context.get('tp_delegation_label')
        if isinstance(raw_lbl, tuple) and len(raw_lbl) == 2 and raw_lbl[0] is INTERNAL:
            return raw_lbl[1]
        if action in ('create', 'update', 'submit', 'resubmit', 'withdraw', 'recall_to_draft', 'reopen_draft') \
                and self.requester_user_id == actor:
            return 'Người gửi đề nghị'
        if is_original_admin_user(actor, company=self.company_id) and actor != self.requester_user_id:
            return 'Admin hệ thống' if action in ('admin_intervene', 'invalidate', 'transfer_approver', 'archive', 'unarchive') else 'Admin / Người xử lý'
        if actor in self.current_approver_ids or actor in self.all_approver_ids:
            return 'Người phê duyệt'
        if actor in self.executor_user_ids or actor == self.assigned_executor_id:
            return 'Người thực hiện'
        if is_live_admin_user(actor, company=self.company_id):
            return 'Admin ủy quyền'
        if actor in self.follower_user_ids:
            return 'Người theo dõi'
        return 'Hệ thống' if self.env.su else 'Nhân sự nội bộ'

    def _tp_record_history(self, action, state_before='', state_after='', step_name='', note='',
                           result_ref='', actor=None, changes=None, actor_role_context='',
                           represented_user=None, delegation_ref_id=0, source=''):
        actor = actor or self.env.user
        raw_src = self.env.context.get('tp_audit_source')
        trusted_src = raw_src[1] if (isinstance(raw_src, tuple) and len(raw_src) == 2 and raw_src[0] is INTERNAL) else ''
        eff_source = source or trusted_src or ('bridge' if is_bridge(self) else 'ui')
        rows = []
        for rec in self:
            role_ctx = actor_role_context or rec._tp_resolve_actor_role_context(actor, action=action)
            change_cmds = []
            summary_parts = []
            for ch in (changes or []):
                change_cmds.append((0, 0, ch))
                if len(summary_parts) < 3 and ch.get('field_label'):
                    summary_parts.append(ch['field_label'])
            summary = ''
            if changes:
                more = f' (+{len(changes) - 3})' if len(changes) > 3 else ''
                summary = f"Thay đổi {len(changes)} mục: {', '.join(summary_parts)}{more}"
            rows.append({
                'request_id': rec.id,
                'actor_id': actor.id,
                'actor_name': actor.sudo().name or '',
                'actor_role_context': role_ctx,
                'represented_user_id': represented_user.id if represented_user else False,
                'delegation_ref_id': int(delegation_ref_id or 0),
                'action': action,
                'state_before': state_before or '',
                'state_after': state_after or '',
                'step_name': step_name or '',
                'note': (note or '').strip() or False,
                'request_version': rec.version,
                'content_version': rec.content_version or 1,
                'submission_cycle': rec.submission_cycle or 0,
                'source': eff_source,
                'changes_summary': summary or False,
                'change_ids': change_cmds,
                'result_ref': result_ref or False,
            })
        if rows:
            internal(self.env['tp.request.history']).create(rows)

    def _tp_record_attachment_audit(self, action, filename, file_size=0, mimetype=''):
        for rec in self:
            size_kb = f'{round((file_size or 0) / 1024.0, 1)} KB' if file_size else ''
            ch = [{
                'field_name': 'attachment_ids',
                'field_label': 'Tệp đính kèm',
                'field_type': 'attachment',
                'old_display': filename if action == 'attachment_remove' else '—',
                'new_display': filename if action == 'attachment_add' else '—',
                'added_display': filename if action == 'attachment_add' else False,
                'removed_display': filename if action == 'attachment_remove' else False,
            }]
            note_txt = f"{'Đính kèm' if action == 'attachment_add' else 'Gỡ tệp'}: {filename}" + (f' ({size_kb})' if size_kb else '')
            rec._tp_record_history(
                action,
                state_before=rec.approval_state,
                state_after=rec.approval_state,
                step_name=_('Tệp đính kèm'),
                note=note_txt,
                changes=ch,
            )

    # ------------------------------------------------------------------ Write / Followers / Submit Audit Hooks
    def write(self, vals):
        if is_internal(self) or is_bridge(self) or (self.env.context.get('_tp_skip_write_audit') is INTERNAL):
            return super().write(vals)
        tracked_keys = sorted(set(vals) & set(AUDIT_TRACKED_LABELS))
        before_by_id = self._tp_snapshot_tracked_values(tracked_keys) if tracked_keys else {}
        res = super().write(vals)
        if tracked_keys:
            for rec in self:
                before = before_by_id.get(rec.id)
                if not before:
                    continue
                changes = rec._tp_diff_tracked_values(before, tracked_keys)
                if not changes:
                    continue
                has_content_change = any(c['field_name'] != 'follower_user_ids' for c in changes)
                if has_content_change:
                    bump = {'content_version': (rec.content_version or 1) + 1}
                    if rec.submission_cycle > 0 or rec.step_ids:
                        bump['version'] = rec.version + 1
                    internal(rec).write(bump)
                action_name = 'follower_update' if (len(changes) == 1 and changes[0]['field_name'] == 'follower_user_ids') else 'update'
                rec._tp_record_history(
                    action_name,
                    state_before=rec.approval_state,
                    state_after=rec.approval_state,
                    step_name=_('Chỉnh sửa nội dung') if action_name == 'update' else _('Người theo dõi'),
                    note='',
                    changes=changes,
                )
        return res

    def unlink(self):
        if not is_internal(self) and not is_bridge(self):
            for rec in self:
                if rec.requester_user_id != self.env.user:
                    raise AccessError(_('Chỉ người lập được xóa bản nháp của mình.'))
                if rec.approval_state != 'draft' or rec.submission_cycle > 0 or bool(rec.step_ids):
                    raise UserError(_('Không được xóa hồ sơ đã gửi để bảo toàn lịch sử; hãy dùng chức năng Rút đề nghị.'))
        return super().unlink()

    def action_update_followers(self, follower_user_ids):
        self.ensure_one()
        before = self._tp_snapshot_tracked_values(['follower_user_ids']).get(self.id, {})
        res = super(TpRequestVersionAudit, self.with_context(_tp_audit_handles_followers=INTERNAL)).action_update_followers(
            follower_user_ids,
        )
        changes = self._tp_diff_tracked_values(before, ['follower_user_ids']) if before else []
        if changes:
            names = ', '.join(self.follower_user_ids.sudo().mapped('name')) or 'Không có'
            self._tp_record_history(
                'follower_update',
                state_before=self.approval_state,
                state_after=self.approval_state,
                step_name=_('Người theo dõi'),
                note=_('Cập nhật danh sách người theo dõi: %s.', names),
                changes=changes,
            )
        return res

    # ------------------------------------------------------------------ Immutable Version Snapshots
    def _tp_build_content_snapshot(self):
        self.ensure_one()
        items = []
        for fname in SNAPSHOT_FIELDS_ORDER:
            label, ftype = AUDIT_TRACKED_LABELS[fname]
            raw, disp, extra = self._tp_field_snapshot_entry(fname)
            # Only include relevant or populated fields so diffs remain focused
            if fname.startswith('att_') and self.handler_kind != 'attendance_correction':
                continue
            if fname.startswith('equipment_') and self.handler_kind not in ('equipment_assign', 'equipment_swap', 'equipment_repair', 'equipment_purchase'):
                continue
            if fname.startswith('it_') and self.handler_kind != 'it_support':
                continue
            if fname.startswith('leave_') and self.handler_kind not in ('leave_request', 'business_trip'):
                continue
            if fname.startswith('late_') and self.handler_kind != 'late_arrival':
                continue
            if fname.startswith('trip_') and self.handler_kind != 'business_trip':
                continue
            if fname in ('expense_kind', 'requested_amount', 'beneficiary_note') and self.handler_kind != 'expense_advance':
                continue
            items.append({
                'key': fname,
                'label': label,
                'type': ftype,
                'raw': raw,
                'display': disp,
                'is_project_field': bool(extra.get('is_project_field')),
                'project_id': int(extra.get('project_id') or 0),
                'is_sensitive_money': bool(extra.get('is_sensitive_money')),
            })

        # Custom dynamic fields from schema snapshot / active type schema
        custom_vals = self._tp_load_json_dict(self.custom_values_json)
        schema = []
        if self.schema_snapshot_json:
            try:
                loaded = json.loads(self.schema_snapshot_json)
                if isinstance(loaded, list):
                    schema = loaded
            except (json.JSONDecodeError, TypeError):
                schema = []
        if not schema:
            schema = self.type_id._tp_effective_schema()
        for fdef in schema:
            code = fdef.get('code')
            if not code:
                continue
            cval = custom_vals.get(code)
            c_ftype = fdef.get('field_type') or 'char'
            is_proj = c_ftype == 'relation' and fdef.get('relation_model') == 'project.project'
            items.append({
                'key': f'custom.{code}',
                'label': fdef.get('label') or code,
                'type': c_ftype,
                'raw': cval,
                'display': self._tp_format_custom_val_display(fdef, cval, self.company_id),
                'is_project_field': is_proj,
                'project_id': int(cval) if is_proj and str(cval or '').isdigit() else 0,
                'is_sensitive_money': False,
            })
        return items

    def _tp_build_attachment_manifest(self):
        self.ensure_one()
        out = []
        for att in self.attachment_ids.sudo():
            if att.res_model == 'tp.request' and att.res_id == self.id:
                out.append({
                    'attachment_id': att.id,
                    'name': att.name or '',
                    'mimetype': att.mimetype or '',
                    'file_size': att.file_size or 0,
                    'checksum': att.checksum or '',
                    'created_at': format_dt_local(att.create_date),
                    'uploader': att.create_uid.name if att.create_uid else '',
                })
        return out

    def _tp_create_version_snapshot(self, version_kind='submit', reason='', actor=None):
        actor = actor or self.env.user
        created = self.env['tp.request.version']
        for rec in self:
            participants = {
                'requester': rec.requester_name_snap or rec.requester_user_id.sudo().name,
                'department': rec.department_name_snap or (rec.department_id.sudo().name if rec.department_id else ''),
                'approvers': [u.name for u in rec.all_approver_ids.sudo()],
                'executors': [u.name for u in rec.executor_user_ids.sudo()],
                'followers': [u.name for u in rec.follower_user_ids.sudo()],
            }
            ver_rec = internal(self.env['tp.request.version']).create({
                'request_id': rec.id,
                'version_number': rec.content_version or 1,
                'submission_cycle': rec.submission_cycle or 0,
                'version_kind': version_kind,
                'created_at': fields.Datetime.now(),
                'created_by_id': actor.id,
                'created_by_name': actor.sudo().name or '',
                'reason': (reason or '').strip() or False,
                'title_snap': rec.title,
                'approval_state_snap': STATE_MAP.get(rec.approval_state, rec.approval_state),
                'content_snapshot_json': json.dumps(rec._tp_build_content_snapshot(), ensure_ascii=False),
                'schema_snapshot_json': rec.schema_snapshot_json or '[]',
                'route_snapshot_json': rec.route_snapshot_json or '{}',
                'participants_snapshot_json': json.dumps(participants, ensure_ascii=False),
                'attachment_manifest_json': json.dumps(rec._tp_build_attachment_manifest(), ensure_ascii=False),
            })
            created |= ver_rec
        return created

    def action_submit(self, expected_version=None, route_choice=None):
        self.ensure_one()
        was_submitted_before = (self.submission_cycle or 0) > 0 or bool(self.step_ids)
        pre_hist_id = self.history_ids[:1].id if self.history_ids else 0
        res = super().action_submit(expected_version=expected_version, route_choice=route_choice)
        if isinstance(res, dict) and res.get('idempotent_hit'):
            return res
        new_cycle = (self.submission_cycle or 0) + 1
        internal(self).write({'submission_cycle': new_cycle})
        latest_hist = self.history_ids[:1]
        if latest_hist and latest_hist.id != pre_hist_id:
            internal(latest_hist).write({
                'content_version': self.content_version or 1,
                'submission_cycle': new_cycle,
            })
        self._tp_create_version_snapshot(
            version_kind='resubmit' if was_submitted_before else 'submit',
            reason=_('Gửi lại chu kỳ %s', new_cycle) if was_submitted_before else _('Gửi phê duyệt chu kỳ 1'),
        )
        return res

    # ------------------------------------------------------------------ Detail Payload & 2-Version Comparison
    def _tp_redact_change_for_viewer(self, ch, can_money):
        """Enforce live permission redaction on audit field rows before returning to client."""
        old_disp = ch.old_display or '—'
        new_disp = ch.new_display or '—'
        added = ch.added_display or ''
        removed = ch.removed_display or ''
        if ch.is_sensitive_money and not can_money:
            old_disp = 'Đã ẩn theo phân quyền tài chính'
            new_disp = 'Đã ẩn theo phân quyền tài chính'
        elif ch.is_project_field:
            if ch.project_before_id:
                try:
                    self.env['project.project'].browse(ch.project_before_id).check_access('read')
                except AccessError:
                    old_disp = 'Dự án nội bộ (giới hạn quyền xem)'
            if ch.project_after_id:
                try:
                    self.env['project.project'].browse(ch.project_after_id).check_access('read')
                except AccessError:
                    new_disp = 'Dự án nội bộ (giới hạn quyền xem)'
        return {
            'id': ch.id,
            'field_name': ch.field_name,
            'field_label': ch.field_label,
            'field_type': ch.field_type,
            'old_display': old_disp,
            'new_display': new_disp,
            'added_display': added,
            'removed_display': removed,
        }

    def _tp_redact_snapshot_items(self, items, can_money):
        out = []
        for item in items:
            row = dict(item)
            if row.get('is_sensitive_money') and not can_money:
                row['display'] = 'Đã ẩn theo phân quyền tài chính'
                row['raw'] = None
            elif row.get('is_project_field') and row.get('project_id'):
                try:
                    self.env['project.project'].browse(int(row['project_id'])).check_access('read')
                except AccessError:
                    row['display'] = 'Dự án nội bộ (giới hạn quyền xem)'
            out.append(row)
        return out

    def _tp_resolve_version_payload(self, ver_key, can_money):
        self.ensure_one()
        if ver_key == 'live':
            content = self._tp_redact_snapshot_items(self._tp_build_content_snapshot(), can_money)
            atts = self._tp_build_attachment_manifest()
            for a in atts:
                a['available'] = True
            return {
                'key': 'live',
                'label': f'Bản hiện tại (v{self.content_version or 1})',
                'version_number': self.content_version or 1,
                'submission_cycle': self.submission_cycle or 0,
                'version_kind': 'live',
                'version_kind_label': 'Trạng thái hiện tại trên hệ thống',
                'created_at': format_dt_local(self.write_date or self.create_date),
                'created_by_name': self.write_uid.sudo().name if self.write_uid else '',
                'reason': '',
                'title': self.title,
                'approval_state_label': STATE_MAP.get(self.approval_state, self.approval_state),
                'items': content,
                'attachments': atts,
                'route_steps': [],
            }
        try:
            vid = int(str(ver_key).replace('v:', '').strip())
        except (TypeError, ValueError):
            raise UserError(_('Phiên bản so sánh không hợp lệ.'))
        ver = self.env['tp.request.version'].search([('id', '=', vid), ('request_id', '=', self.id)], limit=1)
        if not ver:
            raise UserError(_('Không tìm thấy ảnh chụp phiên bản yêu cầu.'))
        try:
            raw_items = json.loads(ver.content_snapshot_json or '[]')
        except (json.JSONDecodeError, TypeError):
            raw_items = []
        items = self._tp_redact_snapshot_items(raw_items, can_money)
        try:
            raw_atts = json.loads(ver.attachment_manifest_json or '[]')
        except (json.JSONDecodeError, TypeError):
            raw_atts = []
        att_ids = [a['attachment_id'] for a in raw_atts if a.get('attachment_id')]
        existing_atts = set(self.env['ir.attachment'].sudo().browse(att_ids).exists().ids) if att_ids else set()
        atts = []
        for a in raw_atts:
            entry = dict(a)
            aid = entry.get('attachment_id')
            entry['available'] = bool(aid and aid in existing_atts)
            atts.append(entry)

        cycle_steps = []
        if ver.submission_cycle:
            for st in self.step_ids.sorted(lambda s: (s.request_version, s.sequence, s.id)):
                if st.request_version == ver.submission_cycle or (
                    ver.submission_cycle == self.submission_cycle and st.request_version == self.version
                ):
                    cycle_steps.append({
                        'name': st.name,
                        'state': st.state,
                        'decided_by': st.decided_by_id.sudo().name if st.decided_by_id else '',
                        'decided_at': format_dt_local(st.decided_at),
                        'note': st.decision_note or '',
                    })

        return {
            'key': f'v:{ver.id}',
            'id': ver.id,
            'label': f'v{ver.version_number} · {VERSION_KIND_MAP.get(ver.version_kind, ver.version_kind)}',
            'version_number': ver.version_number,
            'submission_cycle': ver.submission_cycle,
            'version_kind': ver.version_kind,
            'version_kind_label': VERSION_KIND_MAP.get(ver.version_kind, ver.version_kind),
            'created_at': format_dt_local(ver.created_at),
            'created_by_name': ver.created_by_name,
            'reason': ver.reason or '',
            'title': ver.title_snap or self.title,
            'approval_state_label': ver.approval_state_snap or '',
            'items': items,
            'attachments': atts,
            'route_steps': cycle_steps,
        }

    @api.model
    def tp_compare_versions(self, request_id, left_key, right_key='live'):
        """Compare any two saved versions (or one version vs current live state) cleanly with privacy filtering."""
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            raise UserError(_('Không tìm thấy hồ sơ đề nghị.'))
        rec.check_access('read')
        can_money = rec._tp_can_view_money()
        left = rec._tp_resolve_version_payload(left_key, can_money)
        right = rec._tp_resolve_version_payload(right_key or 'live', can_money)

        left_map = {item['key']: item for item in left['items']}
        right_map = {item['key']: item for item in right['items']}
        ordered_keys = list(dict.fromkeys([i['key'] for i in left['items']] + [i['key'] for i in right['items']]))

        diffs = []
        changed_count = 0
        added_count = 0
        removed_count = 0
        for k in ordered_keys:
            l_item = left_map.get(k)
            r_item = right_map.get(k)
            l_disp = (l_item or {}).get('display', '—')
            r_disp = (r_item or {}).get('display', '—')
            label = (r_item or l_item or {}).get('label', k)
            if l_item is None:
                status = 'added'
                added_count += 1
            elif r_item is None:
                status = 'removed'
                removed_count += 1
            elif (l_item.get('raw') == r_item.get('raw') and l_disp == r_disp) or (l_disp == r_disp == '—'):
                status = 'unchanged'
            else:
                status = 'changed'
                changed_count += 1
            diffs.append({
                'key': k,
                'label': label,
                'status': status,
                'left_display': l_disp,
                'right_display': r_disp,
            })

        left_atts = {(a.get('name'), a.get('checksum') or a.get('attachment_id')) for a in left['attachments']}
        right_atts = {(a.get('name'), a.get('checksum') or a.get('attachment_id')) for a in right['attachments']}
        att_diffs = {
            'added': [a for a in right['attachments'] if (a.get('name'), a.get('checksum') or a.get('attachment_id')) not in left_atts],
            'removed': [a for a in left['attachments'] if (a.get('name'), a.get('checksum') or a.get('attachment_id')) not in right_atts],
        }
        return {
            'left': left,
            'right': right,
            'diffs': diffs,
            'summary': {
                'changed': changed_count,
                'added': added_count,
                'removed': removed_count,
                'unchanged': len(diffs) - changed_count - added_count - removed_count,
            },
            'attachment_diffs': att_diffs,
        }

    @api.model
    def tp_detail_data(self, request_id):
        res = super().tp_detail_data(request_id)
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            return res
        can_money = rec._tp_can_view_money()
        hist_map = {h.id: h for h in rec.history_ids}
        enriched_history = []
        for entry in res.get('history') or []:
            hobj = hist_map.get(entry['id'])
            row = dict(entry)
            if hobj:
                row.update({
                    'actor_role_context': hobj.actor_role_context or '',
                    'represented_user_name': hobj.represented_user_id.sudo().name if hobj.represented_user_id else '',
                    'content_version': hobj.content_version or hobj.request_version or 1,
                    'submission_cycle': hobj.submission_cycle or 0,
                    'source': hobj.source or 'ui',
                    'changes_summary': hobj.changes_summary or '',
                    'changes': [rec._tp_redact_change_for_viewer(c, can_money) for c in hobj.change_ids],
                })
            enriched_history.append(row)
        res['history'] = enriched_history
        res['content_version'] = rec.content_version or 1
        res['submission_cycle'] = rec.submission_cycle or 0

        versions_list = []
        for v in rec.version_ids:
            try:
                att_count = len(json.loads(v.attachment_manifest_json or '[]'))
            except (json.JSONDecodeError, TypeError):
                att_count = 0
            versions_list.append({
                'id': v.id,
                'key': f'v:{v.id}',
                'version_number': v.version_number,
                'submission_cycle': v.submission_cycle,
                'version_kind': v.version_kind,
                'version_kind_label': VERSION_KIND_MAP.get(v.version_kind, v.version_kind),
                'created_at': format_dt_local(v.created_at),
                'created_by_name': v.created_by_name,
                'reason': v.reason or '',
                'title_snap': v.title_snap or rec.title,
                'approval_state_snap': v.approval_state_snap or '',
                'attachment_count': att_count,
                'label': f'v{v.version_number} · {VERSION_KIND_MAP.get(v.version_kind, v.version_kind)}',
            })
        res['versions'] = versions_list
        return res

    # ------------------------------------------------------------------ Admin Config Audit Integration
    @api.model
    def tp_admin_save_type(self, payload):
        tid = (payload or {}).get('id')
        TypeModel = self.env['tp.request.type'].with_context(active_test=False)
        before_snap = None
        if tid:
            existing = TypeModel.browse(int(tid)).exists()
            if existing:
                before_snap = existing._tp_config_audit_snapshot()
        res = super().tp_admin_save_type(payload)
        saved = TypeModel.browse(int(res['id'])).exists()
        if saved:
            act = 'publish' if (payload or {}).get('publish', True) else ('save_draft' if tid else 'create')
            saved._tp_record_type_history(act, before_snapshot=before_snap)
        return res

    @api.model
    def tp_admin_publish_type(self, type_id):
        TypeModel = self.env['tp.request.type'].with_context(active_test=False)
        existing = TypeModel.browse(int(type_id or 0)).exists()
        before_snap = existing._tp_config_audit_snapshot() if existing else None
        res = super().tp_admin_publish_type(type_id)
        if existing:
            existing._tp_record_type_history('publish', before_snapshot=before_snap, note=_('Phát hành cấu hình từ Quản trị'))
        return res

    @api.model
    def tp_admin_toggle_type(self, type_id, active):
        TypeModel = self.env['tp.request.type'].with_context(active_test=False)
        existing = TypeModel.browse(int(type_id or 0)).exists()
        before_snap = existing._tp_config_audit_snapshot() if existing else None
        res = super().tp_admin_toggle_type(type_id, active)
        if existing:
            msg = _('Kích hoạt mẫu đề nghị') if active else _('Tạm ngừng mẫu đề nghị')
            existing._tp_record_type_history('toggle_active', before_snapshot=before_snap, note=msg)
        return res


class TpRequestTypeConfigHistory(models.Model):
    _inherit = 'tp.request.type'

    history_ids = fields.One2many('tp.request.type.history', 'type_id', string='Lịch sử thay đổi cấu hình')

    def _tp_config_audit_snapshot(self):
        self.ensure_one()
        return {
            'code': self.code,
            'name': self.name,
            'category': self.category,
            'active': bool(self.active),
            'submitter_scope': self.submitter_scope,
            'sla_hours': float(self.sla_hours or 0.0),
            'requires_execution': bool(self.requires_execution),
            'executor_mode': self.executor_mode,
            'allow_forward': bool(self.allow_forward),
            'allow_reject': bool(self.allow_reject),
            'allow_withdraw': bool(self.allow_withdraw),
            'require_attachment': bool(self.require_attachment),
            'steps': [
                {
                    'sequence': s.sequence,
                    'name': s.name,
                    'approver_rule': s.approver_rule,
                    'approval_policy': s.approval_policy,
                    'sla_hours': float(s.sla_hours or 0.0),
                }
                for s in self.step_ids.sorted(lambda x: (x.sequence, x.id))
            ],
            'fields': self._tp_serialize_fields(self.field_ids.with_context(active_test=False)),
        }

    def _tp_record_type_history(self, action, before_snapshot=None, note=''):
        for rec in self:
            after_snap = rec._tp_config_audit_snapshot()
            diffs = []
            if before_snapshot:
                key_labels = {
                    'name': 'Tên mẫu', 'category': 'Nhóm', 'active': 'Kích hoạt',
                    'submitter_scope': 'Phạm vi gửi', 'sla_hours': 'SLA (giờ)',
                    'requires_execution': 'Có bước thực hiện', 'executor_mode': 'Người thực hiện',
                    'allow_forward': 'Cho phép chuyển tiếp', 'allow_reject': 'Cho phép từ chối',
                    'allow_withdraw': 'Cho phép rút', 'require_attachment': 'Bắt buộc đính kèm',
                    'allow_approved_amount': 'Chốt số tiền duyệt',
                    'allow_recall_to_draft': 'Cho phép rút về sửa',
                    'allow_duplicate': 'Cho phép nhân bản',
                    'steps': 'Các bước duyệt', 'fields': 'Trường dữ liệu',
                }
                for k, lbl in key_labels.items():
                    if before_snapshot.get(k) != after_snap.get(k):
                        diffs.append({'field': k, 'label': lbl})
            summary = f"Thay đổi {len(diffs)} nhóm cấu hình: {', '.join(d['label'] for d in diffs[:4])}" if diffs else dict(self.env['tp.request.type.history']._fields['action'].selection).get(action, action)
            internal(self.env['tp.request.type.history']).create({
                'type_id': rec.id,
                'config_version': rec.config_version or 1,
                'published_version': rec.published_version or 1,
                'action': action,
                'created_at': fields.Datetime.now(),
                'actor_id': self.env.user.id,
                'actor_name': self.env.user.sudo().name or '',
                'note': (note or '').strip() or False,
                'changes_summary': summary,
                'changes_json': json.dumps(diffs, ensure_ascii=False),
                'snapshot_json': json.dumps(after_snap, ensure_ascii=False),
            })
