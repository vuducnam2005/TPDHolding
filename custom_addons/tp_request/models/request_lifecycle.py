# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Extended lifecycle actions (duplicate, recall to draft, invalidate, archive/unarchive),
delegation runtime resolution/authorization, and enriched list/detail scopes."""

from odoo import Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .request_common import (
    ADMIN_LEVEL_RULES,
    ALL_ATTENDANCE_HANDLER_KINDS,
    ATTENDANCE_BRIDGE_HANDLER_KINDS,
    INTERNAL,
    add_company_working_hours,
    format_dt_local,
    internal,
    is_live_admin_user,
    is_original_admin_user,
    lock_rows,
)


class TpRequestTypeLifecycle(models.Model):
    _inherit = 'tp.request.type'

    allow_recall_to_draft = fields.Boolean(string='Cho phép rút về sửa khi chưa duyệt', default=True)
    allow_duplicate = fields.Boolean(string='Cho phép nhân bản đề nghị', default=True)


class TpRequestStepDecisionDelegation(models.Model):
    _inherit = 'tp.request.step.decision'

    acted_by_id = fields.Many2one('res.users', string='Người thao tác thực tế', ondelete='restrict', readonly=True)
    delegation_id = fields.Many2one('tp.request.delegation', string='Ủy quyền áp dụng', ondelete='set null', readonly=True)


class TpRequestLifecycle(models.Model):
    _inherit = 'tp.request'

    is_archived = fields.Boolean(string='Đã lưu trữ', default=False, readonly=True, index=True, copy=False)
    archived_at = fields.Datetime(string='Thời điểm lưu trữ', readonly=True, copy=False)
    archived_by_id = fields.Many2one('res.users', string='Người lưu trữ', ondelete='restrict', readonly=True, copy=False)
    invalidated_at = fields.Datetime(string='Thời điểm vô hiệu lực', readonly=True, copy=False)
    invalidated_by_id = fields.Many2one('res.users', string='Admin vô hiệu lực', ondelete='restrict', readonly=True, copy=False)
    invalidated_reason = fields.Text(string='Lý do vô hiệu lực', readonly=True, copy=False)
    tp_delegate_can_read = fields.Boolean(
        compute='_compute_tp_delegate_can_read',
        search='_search_tp_delegate_can_read',
        store=False,
    )

    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_tp_delegate_can_read(self):
        uid = self.env.uid
        for rec in self:
            rec.tp_delegate_can_read = bool(rec._tp_find_delegated_requests_for_user(uid, candidates=rec))

    def _search_tp_delegate_can_read(self, operator, value):
        req_ids = self._tp_find_delegated_requests_for_user(self.env.uid)
        vals = set(value) if isinstance(value, (list, tuple, set)) else {bool(value)}
        if (operator == 'in' and vals == {True}) or (operator == '=' and vals == {True}):
            return [('id', 'in', req_ids)]
        if (operator == 'in' and vals == {False}) or (operator == '=' and vals == {False}) or (operator == '!=' and vals == {True}):
            return [('id', 'not in', req_ids)]
        return NotImplemented

    # ------------------------------------------------------------------ Live Delegation Resolution
    @api.model
    def _tp_find_delegated_requests_for_user(self, uid, candidates=None, lock=False):
        """Return list of pending tp.request IDs that user ``uid`` may act on RIGHT NOW via live delegation."""
        if not uid:
            return []
        user = self.env['res.users'].sudo().with_context(active_test=False).browse(uid).exists()
        if not user or not user.active or user.share or not user.has_group('base.group_user'):
            return []
        now = fields.Datetime.now()
        dels = self.env['tp.request.delegation'].sudo().search([
            ('delegate_id', '=', uid),
            ('state', '=', 'active'),
            ('date_from', '<=', now),
            ('date_to', '>=', now),
            ('company_id', 'in', user.company_ids.ids),
        ], order='id')
        if not dels:
            return []
        delegator_ids = sorted(set(dels.mapped('delegator_id').ids))
        if candidates is not None:
            pending_reqs = candidates.sudo().filtered(
                lambda r: r.approval_state == 'pending' and r.requester_user_id.id != uid
                and any(u.id in delegator_ids for u in r.current_approver_ids),
            )
        else:
            pending_reqs = self.sudo().search([
                ('approval_state', '=', 'pending'),
                ('requester_user_id', '!=', uid),
                ('current_approver_ids', 'in', delegator_ids),
            ])
        matched = []
        for req in pending_reqs:
            step = req.current_step_id
            if not step or step.state != 'pending':
                continue
            if req._tp_find_matching_delegation(step, user, lock=lock):
                matched.append(req.id)
        return matched

    def _tp_find_matching_delegation(self, step, actor_user, lock=False):
        """Return the valid active tp.request.delegation record allowing ``actor_user`` to vote on ``step``."""
        self.ensure_one()
        if not step or step.state != 'pending' or self.approval_state != 'pending':
            return False
        actor = actor_user.sudo().with_context(active_test=False)
        if not actor.active or actor.share or not actor.has_group('base.group_user'):
            return False
        if self.company_id not in actor.company_ids:
            return False
        if self.requester_user_id == actor_user:
            return False
        # Direct assignees cannot impersonate another member's seat via delegation on the same step
        if actor_user in step.eligible_user_ids:
            return False
        # Global original-admin system_admin supervision/intervention is NEVER delegable
        if step.approver_rule == 'system_admin':
            return False
        # Admin-tier steps (selected_admin / admin_group / attendance correction or supplement) require live admin delegate!
        if step.approver_rule in ADMIN_LEVEL_RULES or self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            if not is_live_admin_user(actor_user, company=self.company_id, lock=lock):
                return False

        now = fields.Datetime.now()
        dels = self.env['tp.request.delegation'].sudo().search([
            ('delegate_id', '=', actor.id),
            ('delegator_id', 'in', step.eligible_user_ids.ids),
            ('company_id', '=', self.company_id.id),
            ('state', '=', 'active'),
            ('date_from', '<=', now),
            ('date_to', '>=', now),
        ], order='id')
        for del_rec in dels:
            if lock:
                lock_rows(del_rec)
                del_rec.invalidate_recordset()
                now = fields.Datetime.now()
                if del_rec.state != 'active' or not (del_rec.date_from <= now <= del_rec.date_to):
                    continue
            if not del_rec._tp_matches_request(self):
                continue
            delegator = del_rec.delegator_id
            if delegator == self.requester_user_id:
                continue
            if (
                step.approver_rule == 'direct_manager_and_system_admins'
                and is_original_admin_user(delegator, company=self.company_id)
                and delegator != self.direct_manager_user_id
            ):
                continue
            if not self._tp_user_valid_for_step(step, delegator, lock=lock):
                continue
            # Single-seat guarantee on all_required: delegator seat must still be pending!
            if step.approval_policy == 'all_required' and step.decision_ids:
                seat_row = step.decision_ids.filtered(lambda d: d.user_id == delegator)[:1]
                if seat_row and seat_row.decision != 'pending':
                    continue
            return del_rec
        return False

    def _tp_check_current_approver(self, allow_intervention=False):
        try:
            return super()._tp_check_current_approver(allow_intervention=allow_intervention)
        except AccessError:
            step = self.current_step_id
            if step and step.state == 'pending' and self.approval_state == 'pending':
                # Note: attendance_correction still requires live admin inside _tp_find_matching_delegation
                del_rec = self._tp_find_matching_delegation(step, self.env.user, lock=True)
                if del_rec:
                    return step, False
            raise

    def _tp_resolve_effective_seat(self, step, actor, intervention=False):
        """Return ``(seat_user, delegation_record, decision_mode)`` for approval step decision logging."""
        self.ensure_one()
        if intervention:
            return actor, self.env['tp.request.delegation'], 'intervention'
        if actor in step.eligible_user_ids:
            return actor, self.env['tp.request.delegation'], 'assignee'
        del_rec = self._tp_find_matching_delegation(step, actor, lock=True)
        if del_rec:
            return del_rec.delegator_id, del_rec, 'delegated'
        return actor, self.env['tp.request.delegation'], 'assignee'

    # ------------------------------------------------------------------ Delegation-aware Workflow Overrides
    def _tp_record_actor_decision(self, step, actor, decision, note, decision_mode, now):
        raw_del = self.env.context.get('_tp_active_delegation_id')
        delegation_id = raw_del[1] if (isinstance(raw_del, tuple) and len(raw_del) == 2 and raw_del[0] is INTERNAL) else 0
        raw_acted = self.env.context.get('_tp_acted_by_user')
        acted_by = raw_acted[1] if (isinstance(raw_acted, tuple) and len(raw_acted) == 2 and raw_acted[0] is INTERNAL) else actor
        row = super()._tp_record_actor_decision(step, actor, decision, note, decision_mode, now)
        if delegation_id and row:
            internal(row).write({
                'acting_for_user_id': actor.id if actor != acted_by else False,
                'acted_by_id': acted_by.id,
                'delegation_id': delegation_id,
            })
        elif row and not row.acted_by_id:
            internal(row).write({'acted_by_id': acted_by.id})
        return row

    def _tp_with_delegation_ctx(self, step, actor, intervention=False):
        seat_user, del_rec, dmode = self._tp_resolve_effective_seat(step, actor, intervention=intervention)
        if not del_rec:
            return self, seat_user, dmode, self.env['tp.request.delegation']
        ctx_self = self.with_context(
            _tp_active_delegation_id=(INTERNAL, del_rec.id),
            _tp_acted_by_user=(INTERNAL, actor),
            tp_delegation_label=(INTERNAL, f'Ủy quyền thay mặt cho {seat_user.sudo().name}'),
        )
        return ctx_self, seat_user, dmode, del_rec

    def _tp_sync_delegated_participant(self, actor, del_rec):
        if del_rec and actor.id not in self.all_approver_ids.ids:
            internal(self).write({'all_approver_ids': [Command.link(actor.id)]})
        if del_rec and self.history_ids:
            latest = self.history_ids[:1]
            if not latest.represented_user_id:
                internal(latest).write({
                    'represented_user_id': del_rec.delegator_id.id,
                    'delegation_ref_id': del_rec.id,
                    'actor_role_context': f'Ủy quyền thay mặt cho {del_rec.delegator_id.sudo().name}',
                })

    def action_approve_step(self, note='', expected_version=None, admin_user_ids=None, system_admin=False, intervene=False):
        self.ensure_one()
        if self.approval_state == 'pending' and self.current_step_id and not intervene:
            step = self.current_step_id
            if self.env.user not in step.eligible_user_ids:
                del_rec = self._tp_find_matching_delegation(step, self.env.user, lock=False)
                if del_rec:
                    self._tp_lock_with_corrections()
                    if expected_version is not None and self.version != int(expected_version):
                        raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại để xem trạng thái mới nhất.'))
                    del_rec = self._tp_find_matching_delegation(step, self.env.user, lock=True)
                    if not del_rec:
                        raise AccessError(_('Ủy quyền duyệt không còn hiệu lực tại thời điểm xác nhận.'))
                    if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
                        self.attendance_correction_id.action_approve(note=note)
                        self.invalidate_recordset()
                        return {'status': 'approved', 'next_label': _('Đã duyệt và cập nhật bảng công')}
                    # Delegate handles the delegator's seat deterministically even inside all_required
                    ctx_self, seat_user, _dmode, del_rec = self._tp_with_delegation_ctx(step, self.env.user)
                    res = ctx_self._tp_approve_step_as_seat(
                        step, seat_user, self.env.user, del_rec, note, admin_user_ids, system_admin,
                    )
                    ctx_self._tp_sync_delegated_participant(self.env.user, del_rec)
                    return res
        return super().action_approve_step(
            note=note, expected_version=expected_version,
            admin_user_ids=admin_user_ids, system_admin=system_admin, intervene=intervene,
        )

    def _tp_approve_step_as_seat(self, step, seat_user, delegate_user, del_rec, note, admin_user_ids, system_admin):
        """Execute approve logic identically to action_approve_step while consuming ``seat_user``'s seat once."""
        clean_note = (note or '').strip()
        if self.type_id.require_note_on_approve and not clean_note:
            raise UserError(_('Loại đề nghị này bắt buộc nhập ý kiến phê duyệt khi chấp thuận.'))
        now = fields.Datetime.now()
        new_version = self.version + 1
        dmode = 'delegated'

        if step.approval_policy == 'all_required':
            if not step.decision_ids:
                self._tp_init_step_decisions(step, step.eligible_user_ids)
            other_pending = step.decision_ids.filtered(lambda d: d.user_id != seat_user and d.decision == 'pending')
            if other_pending:
                if admin_user_ids or system_admin:
                    raise UserError(_('Các thành viên khác trong bước này chưa duyệt xong nên chưa chọn bước kế tiếp.'))
                self._tp_record_actor_decision(step, seat_user, 'approved', clean_note, dmode, now)
                rem_users = other_pending.mapped('user_id')
                internal(self).write({
                    'version': new_version,
                    'current_approver_ids': [Command.set(rem_users.ids)],
                    'all_approver_ids': [Command.link(delegate_user.id)],
                })
                self._tp_close_stale_notifications(delegate_user | seat_user)
                rem_names = ', '.join(rem_users.sudo().mapped('name'))
                note_txt = (clean_note + ' · ' if clean_note else '') + _(
                    '%(actor)s thay mặt %(orig)s chấp thuận (còn %(n)s người: %(names)s).',
                    actor=delegate_user.name, orig=seat_user.sudo().name, n=len(rem_users), names=rem_names,
                )
                self._tp_record_history(
                    'approve_step', state_before='pending', state_after='pending',
                    step_name=step.name, note=note_txt,
                    represented_user=seat_user, delegation_ref_id=del_rec.id,
                    actor_role_context=f'Ủy quyền thay mặt cho {seat_user.sudo().name}',
                )
                self._tp_push_request_bus(
                    rem_users | step.eligible_user_ids | self.requester_user_id | delegate_user | seat_user,
                    'partial_approved',
                )
                return {
                    'status': 'partial_approved',
                    'remaining_count': len(rem_users),
                    'next_label': _('Đã ghi nhận chấp thuận thay mặt %s.', seat_user.sudo().name),
                }

        next_step = self.step_ids.filtered(
            lambda s: s.request_version == step.request_version and s.state == 'waiting',
        ).sorted(lambda s: (s.sequence, s.id))[:1]
        next_receivers = next_step.eligible_user_ids if next_step else self.env['res.users']
        next_rule = next_step.approver_rule if next_step else ''
        if next_step and next_rule in ADMIN_LEVEL_RULES and not next_step.eligible_user_ids:
            next_receivers, next_rule = self._tp_admin_choice_receivers(admin_user_ids, system_admin, actor=delegate_user)
        elif admin_user_ids or system_admin:
            raise UserError(_('Bước tiếp theo không cần chọn Admin nhận xử lý; vui lòng tải lại hồ sơ.'))

        self._tp_record_actor_decision(step, seat_user, 'approved', clean_note, dmode, now)
        self._tp_skip_pending_decisions(step, exclude_user=seat_user)
        internal(step).write({
            'state': 'approved',
            'decided_by_id': delegate_user.id,
            'decided_at': now,
            'decision_note': clean_note or False,
            'decision_mode': dmode,
        })
        self._tp_finish_step_for_others(step, delegate_user)

        if next_step:
            next_due = add_company_working_hours(
                self.env, now, next_step.sla_hours or self.type_id.sla_hours or 24.0,
                company=self.company_id, department=self.department_id,
            )
            step_vals = {'state': 'pending', 'activated_at': now, 'due_at': next_due}
            if next_rule != next_step.approver_rule or next_receivers != next_step.eligible_user_ids:
                step_vals.update({'approver_rule': next_rule, 'eligible_user_ids': [Command.set(next_receivers.ids)]})
            internal(next_step).write(step_vals)
            self._tp_init_step_decisions(next_step, next_receivers)
            req_vals = {
                'version': new_version,
                'current_step_id': next_step.id,
                'current_approver_ids': [Command.set(next_receivers.ids)],
                'all_approver_ids': [Command.set(sorted(set(self.all_approver_ids.ids) | set(next_receivers.ids) | {delegate_user.id}))],
                'due_at': next_due,
                'overdue_notified_at': False,
                'routing_alert_at': False,
            }
            if next_rule == 'selected_admin':
                req_vals['selected_admin_ids'] = [Command.set(next_receivers.ids)]
            internal(self).write(req_vals)
            names = ', '.join(next_receivers.sudo().mapped('name'))
            self._tp_record_history(
                'approve_step', state_before='pending', state_after='pending', step_name=step.name,
                note=(clean_note + ' ' if clean_note else '') + _('Thay mặt %(orig)s chuyển bước: %(nxt)s — %(names)s.',
                                                                  orig=seat_user.sudo().name, nxt=next_step.name, names=names or '—'),
                represented_user=seat_user, delegation_ref_id=del_rec.id,
                actor_role_context=f'Ủy quyền thay mặt cho {seat_user.sudo().name}',
            )
            self._tp_push_request_bus(
                step.eligible_user_ids | next_receivers | self.requester_user_id | delegate_user | seat_user | self._tp_system_monitors(),
                'next_step',
            )
            return {'status': 'next_step', 'next_label': _('Đã chấp thuận thay mặt %s; chuyển bước: %s.', seat_user.sudo().name, next_step.name)}

        exec_required = self.type_id.requires_execution
        executors = self.executor_user_ids or self.type_id._tp_resolve_executors(company=self.company_id)
        exec_due = (
            add_company_working_hours(self.env, now, self.type_id.sla_hours or 24.0, company=self.company_id, department=self.department_id)
            if exec_required else False
        )
        fin_state = 'pending_disbursement' if self.handler_kind in ('expense_advance', 'equipment_purchase') else 'not_applicable'
        internal(self).write({
            'approval_state': 'approved',
            'execution_state': 'pending' if exec_required else 'not_applicable',
            'financial_settlement_state': fin_state,
            'version': new_version,
            'approved_at': now,
            'completed_at': now if not exec_required else False,
            'due_at': False,
            'execution_due_at': exec_due,
            'overdue_notified_at': False,
            'current_step_id': False,
            'current_approver_ids': [Command.clear()],
            'all_approver_ids': [Command.link(delegate_user.id)],
            'executor_user_ids': [Command.set(executors.ids)] if exec_required else [Command.clear()],
            'route_needs_review': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            'approve_final', state_before='pending', state_after='approved', step_name=step.name,
            note=(clean_note + ' ' if clean_note else '') + _('Hoàn tất phê duyệt thay mặt %s.', seat_user.sudo().name),
            represented_user=seat_user, delegation_ref_id=del_rec.id,
            actor_role_context=f'Ủy quyền thay mặt cho {seat_user.sudo().name}',
        )
        self._tp_push_request_bus(
            step.eligible_user_ids | self.requester_user_id | executors | delegate_user | seat_user | self._tp_system_monitors(),
            'approved',
        )
        return {
            'status': 'approved',
            'next_label': _('Đã phê duyệt hoàn tất thay mặt %s.', seat_user.sudo().name),
        }

    def action_return(self, reason, expected_version=None, intervene=False):
        self.ensure_one()
        step = self.current_step_id
        del_rec = (
            self._tp_find_matching_delegation(step, self.env.user, lock=False)
            if (self.approval_state == 'pending' and step and not intervene and self.env.user not in step.eligible_user_ids)
            else None
        )
        if not del_rec:
            return super().action_return(reason=reason, expected_version=expected_version, intervene=intervene)
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do trả lại để người gửi bổ sung thông tin.'))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            self.attendance_correction_id.action_return(note=clean_reason)
            self.invalidate_recordset()
            return True
        del_rec = self._tp_find_matching_delegation(step, self.env.user, lock=True)
        if not del_rec:
            raise AccessError(_('Ủy quyền duyệt không còn hiệu lực.'))
        if not step.can_return:
            raise UserError(_('Bước duyệt này không hỗ trợ thao tác trả lại bổ sung.'))
        now = fields.Datetime.now()
        seat_user = del_rec.delegator_id
        ctx_self = self.with_context(_tp_active_delegation_id=(INTERNAL, del_rec.id), _tp_acted_by_user=(INTERNAL, self.env.user))
        ctx_self._tp_record_actor_decision(step, seat_user, 'returned', clean_reason, 'delegated', now)
        self._tp_skip_pending_decisions(step, exclude_user=seat_user)
        internal(step).write({'state': 'returned', 'decided_by_id': self.env.uid, 'decided_at': now, 'decision_note': clean_reason, 'decision_mode': 'delegated'})
        self._tp_finish_step_for_others(step, self.env.user)
        waiting = self.step_ids.filtered(lambda s: s.state == 'waiting')
        if waiting:
            internal(waiting).write({'state': 'skipped'})
        internal(self).write({
            'approval_state': 'returned', 'version': self.version + 1, 'due_at': False,
            'overdue_notified_at': False, 'current_step_id': False,
            'current_approver_ids': [Command.clear()], 'return_reason': clean_reason,
            'all_approver_ids': [Command.link(self.env.uid)],
            'route_needs_review': False, 'routing_alert_at': False,
        })
        self._tp_record_history(
            'return', state_before='pending', state_after='returned', step_name=step.name,
            note=f'[Thay mặt {seat_user.sudo().name}] {clean_reason}',
            represented_user=seat_user, delegation_ref_id=del_rec.id,
            actor_role_context=f'Ủy quyền thay mặt cho {seat_user.sudo().name}',
        )
        self._tp_push_request_bus(
            step.eligible_user_ids | self.requester_user_id | self.env.user | seat_user | self._tp_system_monitors(),
            'returned',
        )
        return True

    def action_reject(self, reason, expected_version=None, intervene=False):
        self.ensure_one()
        step = self.current_step_id
        del_rec = (
            self._tp_find_matching_delegation(step, self.env.user, lock=False)
            if (self.approval_state == 'pending' and step and not intervene and self.env.user not in step.eligible_user_ids)
            else None
        )
        if not del_rec:
            return super().action_reject(reason=reason, expected_version=expected_version, intervene=intervene)
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do từ chối đề nghị.'))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            raise UserError(_('Đề nghị điều chỉnh / bổ sung công sử dụng thao tác "Trả lại bổ sung" hoặc thao tác từ chối trực tiếp tương ứng.'))
        del_rec = self._tp_find_matching_delegation(step, self.env.user, lock=True)
        if not del_rec:
            raise AccessError(_('Ủy quyền duyệt không còn hiệu lực.'))
        if not step.can_reject or not self.type_id.allow_reject:
            raise UserError(_('Loại đề nghị này không hỗ trợ thao tác từ chối ở bước hiện tại.'))
        now = fields.Datetime.now()
        seat_user = del_rec.delegator_id
        ctx_self = self.with_context(_tp_active_delegation_id=(INTERNAL, del_rec.id), _tp_acted_by_user=(INTERNAL, self.env.user))
        ctx_self._tp_record_actor_decision(step, seat_user, 'rejected', clean_reason, 'delegated', now)
        self._tp_skip_pending_decisions(step, exclude_user=seat_user)
        internal(step).write({'state': 'rejected', 'decided_by_id': self.env.uid, 'decided_at': now, 'decision_note': clean_reason, 'decision_mode': 'delegated'})
        self._tp_finish_step_for_others(step, self.env.user)
        waiting = self.step_ids.filtered(lambda s: s.state == 'waiting')
        if waiting:
            internal(waiting).write({'state': 'skipped'})
        internal(self).write({
            'approval_state': 'rejected', 'execution_state': 'not_applicable', 'version': self.version + 1,
            'due_at': False, 'overdue_notified_at': False, 'current_step_id': False,
            'current_approver_ids': [Command.clear()], 'reject_reason': clean_reason,
            'all_approver_ids': [Command.link(self.env.uid)],
            'route_needs_review': False, 'routing_alert_at': False,
        })
        self._tp_record_history(
            'reject', state_before='pending', state_after='rejected', step_name=step.name,
            note=f'[Thay mặt {seat_user.sudo().name}] {clean_reason}',
            represented_user=seat_user, delegation_ref_id=del_rec.id,
            actor_role_context=f'Ủy quyền thay mặt cho {seat_user.sudo().name}',
        )
        self._tp_push_request_bus(
            step.eligible_user_ids | self.requester_user_id | self.env.user | seat_user | self._tp_system_monitors(),
            'rejected',
        )
        return True

    # ------------------------------------------------------------------ Missing Lifecycle Actions (§5)
    def action_duplicate_request(self, copy_attachments=False):
        """Duplicate a request into a clean fresh draft belonging to the caller (respects type & project ACLs)."""
        self.ensure_one()
        self.check_access('read')
        user = self.env.user
        emp = self._tp_own_employee(user, self.company_id)
        if not self.type_id.active:
            raise UserError(_('Loại đề nghị "%s" đã ngừng sử dụng, không thể nhân bản.', self.type_id.name))
        if not self.type_id.allow_duplicate:
            raise UserError(_('Loại đề nghị "%s" không bật chức năng nhân bản.', self.type_id.name))
        if not self.type_id._tp_user_can_submit(user, employee=emp):
            raise AccessError(_('Bạn không nằm trong phạm vi người được phép tạo mới loại đề nghị này.'))
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            raise UserError(_('Đề nghị điều chỉnh / bổ sung công theo ngày công cụ thể; vui lòng tạo phiếu mới thay vì nhân bản.'))

        proj_id = False
        if self.project_id:
            try:
                self.project_id.check_access('read')
                proj_id = self.project_id.id
            except AccessError:
                proj_id = False

        vals = {
            'title': self.title,
            'type_id': self.type_id.id,
            'description': self.description,
            'priority': self.priority,
            'needed_date': self.needed_date,
            'project_id': proj_id,
            'equipment_id': self.equipment_id.id if (self.requester_user_id == user and self.equipment_id) else False,
            'equipment_category_id': self.equipment_category_id.id or False,
            'equipment_quantity': self.equipment_quantity,
            'equipment_desired_spec': self.equipment_desired_spec,
            'equipment_issue_detail': self.equipment_issue_detail,
            'it_category': self.it_category,
            'it_device_id': self.it_device_id.id if (self.requester_user_id == user and self.it_device_id) else False,
            'it_urgency_impact': self.it_urgency_impact,
            'leave_kind': self.leave_kind,
            'leave_date_from': self.leave_date_from,
            'leave_date_to': self.leave_date_to,
            'leave_days_count': self.leave_days_count,
            'leave_handover_note': self.leave_handover_note,
            'trip_destination': self.trip_destination,
            'trip_transport': self.trip_transport,
            'expense_kind': self.expense_kind,
            'requested_amount': self.requested_amount,
            'beneficiary_note': self.beneficiary_note,
            'custom_values_json': self.custom_values_json,
        }
        new_req = self.with_context(_tp_skip_write_audit=INTERNAL).create(vals)
        internal(new_req).write({'source_request_id': self.id, 'content_version': 1, 'submission_cycle': 0})

        if copy_attachments:
            # Copy only requester-created non-empty private source attachments cleanly (never approver/settlement docs)
            src_atts = self.attachment_ids.sudo().filtered(
                lambda a: a.res_model == 'tp.request' and a.res_id == self.id and a.create_uid == self.requester_user_id,
            )
            linked = []
            for att in src_atts[:self.type_id.max_attachments or 10]:
                cloned = att.copy({
                    'res_model': 'tp.request',
                    'res_id': new_req.id,
                    'public': False,
                    'access_token': False,
                })
                linked.append(Command.link(cloned.id))
            if linked:
                internal(new_req).write({'attachment_ids': linked})

        new_req._tp_record_history(
            'duplicate', state_before='', state_after='draft',
            note=_('Nhân bản bản nháp mới từ hồ sơ %s (không sao chép quyết định/lịch sử cũ).', self.code),
        )
        return new_req.id

    def action_clone_from_rejected(self):
        self.ensure_one()
        if self.requester_user_id != self.env.user:
            raise AccessError(_('Chỉ người gửi mới có thể tạo bản đề nghị mới từ hồ sơ này.'))
        if self.approval_state not in ('rejected', 'withdrawn', 'invalidated'):
            raise UserError(_('Chỉ tạo bản mới qua nút cũ từ hồ sơ đã từ chối, đã rút hoặc vô hiệu lực.'))
        return self.action_duplicate_request(copy_attachments=False)

    def _tp_can_recall_to_draft(self, user=None):
        self.ensure_one()
        user = user or self.env.user
        if self.requester_user_id != user or self.approval_state != 'pending':
            return False, _('Chỉ người gửi mới có quyền rút về sửa khi hồ sơ đang chờ duyệt.')
        if not self.type_id.allow_recall_to_draft:
            return False, _('Loại đề nghị này không bật chức năng rút về sửa.')
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            return False, _('Phiếu điều chỉnh / bổ sung công dùng chức năng Rút đề nghị (DEC-061).')
        if (self.forward_depth or 0) > 0 or self.escalated_by_id:
            return False, _('Hồ sơ đã có chuyển tiếp hoặc chuyển lên admin nên không thể rút về sửa.')
        cur_cycle = self._tp_active_cycle_version()
        cycle_steps = self.step_ids.filtered(lambda s: s.request_version == cur_cycle)
        decided_steps = cycle_steps.filtered(lambda s: s.state in ('approved', 'returned', 'rejected', 'forwarded', 'forwarded_next'))
        if decided_steps:
            return False, _('Không thể rút về sửa vì đã có người duyệt quyết định trong chu kỳ hiện tại.')
        decided_votes = cycle_steps.mapped('decision_ids').filtered(lambda d: d.decision in ('approved', 'returned', 'rejected'))
        if decided_votes:
            return False, _('Không thể rút về sửa vì đã có người duyệt xác nhận ý kiến ở bước đồng thời.')
        return True, ''

    def action_recall_to_draft(self, reason='', expected_version=None):
        """Recall a pending request back to editable draft ONLY BEFORE any approval decision took effect."""
        self.ensure_one()
        self.check_access('read')
        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        ok, err_msg = self._tp_can_recall_to_draft(self.env.user)
        if not ok:
            raise UserError(err_msg)
        clean_reason = (reason or '').strip()
        if hasattr(self, '_tp_create_version_snapshot'):
            self._tp_create_version_snapshot(version_kind='recall', reason=clean_reason or _('Người gửi rút về sửa'))

        prev_approvers = self.current_approver_ids
        open_steps = self.step_ids.filtered(lambda s: s.state in ('waiting', 'pending'))
        if open_steps:
            internal(open_steps).write({'state': 'skipped'})
            for os_rec in open_steps:
                self._tp_skip_pending_decisions(os_rec)
        internal(self).write({
            'approval_state': 'draft',
            'execution_state': 'not_applicable',
            'version': self.version + 1,
            'due_at': False,
            'overdue_notified_at': False,
            'current_step_id': False,
            'current_approver_ids': [Command.clear()],
            'route_needs_review': False,
            'routing_alert_at': False,
        })
        self._tp_record_history(
            'recall_to_draft', state_before='pending', state_after='draft',
            note=clean_reason or _('Người gửi rút hồ sơ về trạng thái Nháp để chỉnh sửa trước khi duyệt.'),
        )
        if prev_approvers:
            self._tp_close_stale_notifications(prev_approvers)
            self._tp_notify_internal(
                prev_approvers,
                _('Đề nghị đã rút về chỉnh sửa'),
                _('%(req)s đã rút hồ sơ "%(title)s" về chỉnh sửa trước khi có quyết định duyệt.',
                  req=self.requester_name_snap or self.requester_user_id.sudo().name, title=self.title),
                event_type='withdrawn',
            )
        self._tp_push_request_bus(
            prev_approvers | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'withdrawn',
        )
        return True

    def _tp_invalidation_block_reason(self):
        self.ensure_one()
        if self.approval_state != 'approved':
            return _('Chỉ có thể vô hiệu lực hồ sơ đang ở trạng thái Đã duyệt.')
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS:
            if not self.attendance_correction_id:
                return _('Không tìm thấy phiếu điều chỉnh / bổ sung công gốc để vô hiệu lực.')
            if self.attendance_correction_id.sudo().operation_kind == 'clear_day':
                return _('Thao tác xóa công trực tiếp của Admin hệ thống không thuộc phạm vi vô hiệu lực từ đề nghị.')
            return ''
        if self.execution_state == 'done':
            return _('Hồ sơ đã hoàn thành thực hiện nên không thể vô hiệu lực.')
        if self.equipment_move_ids or self.equipment_repair_id:
            return _('Không thể vô hiệu lực vì đã phát sinh phiếu bàn giao/thu hồi/sửa chữa trong Kho thiết bị.')
        if self.equipment_proposal_id and self.equipment_proposal_id.sudo().review_state != 'draft':
            return _('Không thể vô hiệu lực vì đề xuất mua sắm liên kết đã được xử lý.')
        if self.financial_settlement_state == 'settled_confirmed':
            return _('Không thể vô hiệu lực vì đã đối chiếu chứng từ thực chi.')
        if self.linked_task_id and self.linked_task_id.sudo().state == '1_done':
            return _('Không thể vô hiệu lực vì công việc triển khai liên kết đã hoàn thành.')
        return ''

    def action_invalidate(self, reason, expected_version=None):
        """Original Admin invalidates an approved request when downstream execution has not committed irreversible facts."""
        self.ensure_one()
        self.check_access('read')
        if not is_original_admin_user(self.env.user, company=self.company_id, lock=True):
            raise AccessError(_('Chỉ Admin hệ thống (Admin gốc) mới có quyền vô hiệu lực hồ sơ đã phê duyệt.'))
        if self.requester_user_id == self.env.user:
            raise AccessError(_('Không tự vô hiệu lực hồ sơ do chính mình gửi.'))
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))
        clean_reason = (reason or '').strip()
        if not clean_reason:
            raise UserError(_('Bắt buộc nhập lý do vô hiệu lực hồ sơ.'))
        block = self._tp_invalidation_block_reason()
        if block:
            raise UserError(block)
        if self.handler_kind in ATTENDANCE_BRIDGE_HANDLER_KINDS and self.attendance_correction_id:
            with self.env.cr.savepoint():
                self.attendance_correction_id.action_invalidate(reason=clean_reason)
                self.invalidate_recordset()
            return True

        now = fields.Datetime.now()
        old_exec = self.execution_state
        new_exec = 'cancelled' if old_exec in ('pending', 'in_progress') else old_exec
        internal(self).write({
            'approval_state': 'invalidated',
            'execution_state': new_exec,
            'execution_cancel_reason': clean_reason if new_exec == 'cancelled' else self.execution_cancel_reason,
            'invalidated_at': now,
            'invalidated_by_id': self.env.uid,
            'invalidated_reason': clean_reason,
            'due_at': False,
            'execution_due_at': False,
            'overdue_notified_at': False,
            'version': self.version + 1,
        })
        self._tp_record_history(
            'invalidate', state_before='approved', state_after='invalidated',
            step_name=_('Vô hiệu lực sau duyệt'), note=clean_reason,
        )
        recipients = (self.requester_user_id | self.executor_user_ids | self.assigned_executor_id | self.follower_user_ids) - self.env.user
        if recipients:
            self._tp_close_stale_notifications(recipients)
            if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
                summary_txt = self._tp_concise_notification_summary('Đã vô hiệu lực', actor_name=self.env.user.name)
                summary_txt = f'{summary_txt} Lý do: {clean_reason}'
            else:
                summary_txt = _('Admin hệ thống %(adm)s đã vô hiệu lực đề nghị "%(title)s". Lý do: %(reason)s',
                                adm=self.env.user.name, title=self.title, reason=clean_reason)
            self._tp_notify_internal(
                recipients,
                _('Đề nghị đã bị vô hiệu lực'),
                summary_txt,
                event_type='rejected',
            )
        if self.handler_kind in ALL_ATTENDANCE_HANDLER_KINDS:
            self._tp_notify_attendance_bus()
        self._tp_push_request_bus(
            recipients | self.requester_user_id | self.env.user | self._tp_system_monitors(),
            'invalidated',
        )
        return True

    def _tp_is_archivable(self):
        self.ensure_one()
        if self.approval_state in ('rejected', 'withdrawn', 'invalidated'):
            return True
        if self.approval_state == 'approved':
            exec_ok = self.execution_state in ('not_applicable', 'done', 'cancelled')
            fin_ok = self.financial_settlement_state in ('not_applicable', 'settled_confirmed')
            return exec_ok and fin_ok
        return False

    def action_archive_request(self, reason=''):
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        is_orig = is_original_admin_user(self.env.user, company=self.company_id, lock=True)
        if self.requester_user_id != self.env.user and not is_orig:
            raise AccessError(_('Chỉ người gửi hoặc Admin hệ thống mới được lưu trữ hồ sơ này.'))
        if not self._tp_is_archivable():
            raise UserError(_('Chỉ lưu trữ được hồ sơ đã kết thúc quy trình duyệt, thực hiện và đối chiếu chứng từ.'))
        if self.is_archived:
            return True
        clean = (reason or '').strip()
        internal(self).write({
            'is_archived': True,
            'archived_at': fields.Datetime.now(),
            'archived_by_id': self.env.uid,
        })
        self._tp_record_history(
            'archive', state_before=self.approval_state, state_after=self.approval_state,
            step_name=_('Lưu trữ'), note=clean or _('Chuyển hồ sơ vào kho lưu trữ'),
        )
        return True

    def action_unarchive_request(self, reason=''):
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        is_orig = is_original_admin_user(self.env.user, company=self.company_id, lock=True)
        if self.requester_user_id != self.env.user and not is_orig:
            raise AccessError(_('Chỉ người gửi hoặc Admin hệ thống mới được khôi phục lưu trữ hồ sơ này.'))
        if not self.is_archived:
            return True
        clean = (reason or '').strip()
        internal(self).write({
            'is_archived': False,
            'archived_at': False,
            'archived_by_id': False,
        })
        self._tp_record_history(
            'unarchive', state_before=self.approval_state, state_after=self.approval_state,
            step_name=_('Lưu trữ'), note=clean or _('Khôi phục hồ sơ khỏi kho lưu trữ'),
        )
        return True

    # ------------------------------------------------------------------ Scope & List Extensions
    def _tp_mode_domain(self, mode):
        uid = self.env.uid
        if mode == 'handled':
            dec_req_ids = self.env['tp.request.step.decision'].search([
                ('decision', 'in', ('approved', 'returned', 'rejected')),
                '|', ('user_id', '=', uid), ('acted_by_id', '=', uid),
            ]).mapped('request_id').ids
            return [
                ('approval_state', '!=', 'draft'),
                '|', ('step_ids.decided_by_id', '=', uid), ('id', 'in', dec_req_ids),
            ]
        elif mode == 'my_work':
            del_ids = self._tp_find_delegated_requests_for_user(uid)
            base_work = super()._tp_mode_domain('my_work')
            if del_ids:
                return ['|', ('id', 'in', del_ids)] + list(base_work)
            return base_work
        return super()._tp_mode_domain(mode)

    @api.model
    def _tp_build_filter_domain(self, mode, params=None):
        params = params or {}
        tab = (params.get('tab') or '').strip()
        uid = self.env.uid

        # Special tabs that widen/narrow mode domain cleanly
        if mode == 'to_execute' and tab in ('exec_done', 'exec_cancelled'):
            target_exec = 'done' if tab == 'exec_done' else 'cancelled'
            dom = [
                ('approval_state', '=', 'approved'),
                ('execution_state', '=', target_exec),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ]
            new_params = dict(params, tab='all')
            # Filter non-archived by default unless requested
            if not params.get('include_archived'):
                dom.append(('is_archived', '=', False))
            base_rest = super()._tp_build_filter_domain('overview', new_params)
            return dom + base_rest

        if mode == 'watching' and tab == 'watching_only':
            dom = super()._tp_build_filter_domain(mode, dict(params, tab='all'))
            dom.extend([('follower_user_ids', 'in', [uid]), ('is_archived', '=', False)])
            return dom

        if mode == 'watching' and tab == 'participated':
            dom = super()._tp_build_filter_domain(mode, dict(params, tab='all'))
            dom.extend([
                ('is_archived', '=', False),
                '|', ('all_approver_ids', 'in', [uid]),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ])
            return dom

        if mode == 'to_approve' and tab == 'delegated':
            del_ids = self._tp_find_delegated_requests_for_user(uid)
            dom = super()._tp_build_filter_domain(mode, dict(params, tab='all'))
            dom.append(('id', 'in', del_ids))
            return dom

        dom = super()._tp_build_filter_domain(mode, params)
        if tab == 'archived':
            dom.append(('is_archived', '=', True))
        elif tab != 'all' and mode not in ('mine', 'admin_all'):
            if not params.get('include_archived'):
                dom.append(('is_archived', '=', False))
        elif not params.get('include_archived') and mode not in ('submitted_scope',):
            dom.append(('is_archived', '=', False))
        return dom

    @api.model
    def tp_list_data(self, mode='mine', params=None):
        res = super().tp_list_data(mode=mode, params=params)
        uid = self.env.uid
        tc = dict(res.get('tab_counts') or {})
        base_dom = self._tp_mode_domain(mode)
        if mode == 'mine':
            tc['all'] = self.search_count(base_dom + [('is_archived', '=', False)])
            tc['exec_done'] = self.search_count(base_dom + [('approval_state', '=', 'approved'), ('execution_state', '=', 'done'), ('is_archived', '=', False)])
            tc['archived'] = self.search_count(base_dom + [('is_archived', '=', True)])
        elif mode == 'to_approve':
            del_ids = self._tp_find_delegated_requests_for_user(uid)
            tc['delegated'] = self.search_count(base_dom + [('id', 'in', del_ids)]) if del_ids else 0
            # Flag delegated rows in current table payload so UI badges clearly show representation
            del_set = set(del_ids)
            for row in res.get('rows') or []:
                row['is_delegated_to_me'] = row['id'] in del_set
        elif mode == 'to_execute':
            exec_base = [
                ('approval_state', '=', 'approved'), ('is_archived', '=', False),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ]
            tc['exec_done'] = self.search_count(exec_base + [('execution_state', '=', 'done')])
            tc['exec_cancelled'] = self.search_count(exec_base + [('execution_state', '=', 'cancelled')])
        elif mode == 'watching':
            tc['all'] = self.search_count(base_dom + [('is_archived', '=', False)])
            tc['watching_only'] = self.search_count(base_dom + [('follower_user_ids', 'in', [uid]), ('is_archived', '=', False)])
            tc['participated'] = self.search_count(base_dom + [
                ('is_archived', '=', False),
                '|', ('all_approver_ids', 'in', [uid]),
                '|', ('executor_user_ids', 'in', [uid]), ('assigned_executor_id', '=', uid),
            ])
        elif mode == 'admin_all':
            tc['all'] = self.search_count(base_dom + [('is_archived', '=', False)])
            tc['invalidated'] = self.search_count(base_dom + [('approval_state', '=', 'invalidated'), ('is_archived', '=', False)])
            tc['archived'] = self.search_count(base_dom + [('is_archived', '=', True)])
        res['tab_counts'] = tc
        return res

    @api.model
    def tp_sidebar_counts(self):
        counts = super().tp_sidebar_counts()
        uid = self.env.uid
        del_ids = self._tp_find_delegated_requests_for_user(uid)
        counts['delegated_to_approve'] = len(del_ids)
        return counts

    # ------------------------------------------------------------------ Detail Payload Extensions
    def _tp_prefetch_user_info(self):
        info = super()._tp_prefetch_user_info()
        decs = self.mapped('step_ids').mapped('decision_ids')
        extra_ids = set(decs.mapped('acted_by_id').ids)
        extra_ids.discard(False)
        missing = sorted(extra_ids - set(info))
        if missing:
            for r in self.env['res.users'].sudo().with_context(active_test=False).browse(missing).read(['name', 'active', 'share']):
                info[r['id']] = {'name': r['name'] or '', 'active': bool(r['active']), 'share': bool(r['share'])}
        return info

    @api.model
    def tp_detail_data(self, request_id):
        res = super().tp_detail_data(request_id)
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            return res
        user = self.env.user
        emp = self._tp_own_employee(user, rec.company_id)
        is_orig = is_original_admin_user(user, company=rec.company_id)
        is_owner = rec.requester_user_id == user

        # Enrich step decision rows with acted_by_id when executed via delegation
        dec_by_step = {}
        for s in rec.step_ids:
            dec_by_step[s.id] = {
                d.user_id.id: {
                    'acted_by': d.acted_by_id.sudo().name if d.acted_by_id else '',
                    'orig_name': d.user_id.sudo().name,
                    'delegation_id': d.delegation_id.id if d.delegation_id else 0,
                }
                for d in s.decision_ids
            }
        for st in res.get('steps') or []:
            smap = dec_by_step.get(st['id']) or {}
            for dec_item in st.get('decisions') or []:
                info = smap.get(dec_item['user_id'])
                if info and info['delegation_id'] and info['acted_by']:
                    dec_item['user_name'] = info['acted_by']
                    dec_item['acting_for'] = info['orig_name']
                    dec_item['delegation_id'] = info['delegation_id']

        active_del = None
        if rec.approval_state == 'pending' and rec.current_step_id and user not in rec.current_step_id.eligible_user_ids:
            del_rec = rec._tp_find_matching_delegation(rec.current_step_id, user, lock=False)
            if del_rec:
                active_del = {
                    'id': del_rec.id,
                    'delegator_id': del_rec.delegator_id.id,
                    'delegator_name': del_rec.delegator_id.sudo().name,
                    'date_to_display': format_dt_local(del_rec.date_to),
                }

        can_recall, recall_reason_deny = rec._tp_can_recall_to_draft(user)
        can_duplicate = bool(
            rec.type_id.active and rec.type_id.allow_duplicate
            and rec.handler_kind not in ATTENDANCE_BRIDGE_HANDLER_KINDS
            and rec.type_id._tp_user_can_submit(user, employee=emp),
        )
        inv_block = rec._tp_invalidation_block_reason() if is_orig else ''
        can_invalidate = bool(is_orig and not is_owner and rec.approval_state == 'approved' and not inv_block)
        can_archive = bool((is_owner or is_orig) and rec._tp_is_archivable() and not rec.is_archived)
        can_unarchive = bool((is_owner or is_orig) and rec.is_archived)

        res['is_archived'] = bool(rec.is_archived)
        res['archived_at'] = format_dt_local(rec.archived_at)
        res['archived_by'] = rec.archived_by_id.sudo().name if rec.archived_by_id else ''
        res['invalidated_at'] = format_dt_local(rec.invalidated_at)
        res['invalidated_by'] = rec.invalidated_by_id.sudo().name if rec.invalidated_by_id else ''
        res['invalidated_reason'] = rec.invalidated_reason or ''
        res['active_delegation'] = active_del
        perms = dict(res.get('permissions') or {})
        perms.update({
            'can_recall_to_draft': can_recall,
            'recall_denied_reason': recall_reason_deny if (is_owner and rec.approval_state == 'pending' and not can_recall) else '',
            'can_duplicate': can_duplicate,
            'can_invalidate': can_invalidate,
            'invalidate_block_reason': inv_block if (is_orig and rec.approval_state == 'approved') else '',
            'can_archive': can_archive,
            'can_unarchive': can_unarchive,
        })
        res['permissions'] = perms
        return res
