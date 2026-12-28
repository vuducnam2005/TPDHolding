# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
from collections import defaultdict
from datetime import datetime, time, timedelta
import math
from zoneinfo import ZoneInfo

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .request_common import (
    APPROVAL_STATES,
    DEFAULT_CATEGORY_BY_HANDLER,
    DEFAULT_TZ,
    EXECUTION_STATES,
    HISTORY_ACTIONS,
    UTC,
    active_internal_users,
    format_dt_local,
    internal,
    is_live_admin_user,
    lock_rows,
)
from .request_history import AUDIT_SOURCES
from .request_type import CATEGORY_LABELS, REQUEST_CATEGORIES

NUDGE_COOLDOWN_MINUTES = 60


class TpRequestAnalyticsAndNudge(models.Model):
    _inherit = 'tp.request'

    last_nudged_at = fields.Datetime(string='Lần nhắc duyệt gần nhất', copy=False)

    # ------------------------------------------------------------------ Nudge Approvers (Rate-Limited)
    def action_nudge_approver(self, note='', expected_version=None):
        """Send an explicit reminder notification to active current approvers with DB cooldown."""
        self.ensure_one()
        self.check_access('read')
        lock_rows(self)
        if expected_version is not None and self.version != int(expected_version):
            raise UserError(_('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại để xem trạng thái mới nhất.'))

        actor = self.env.user
        is_owner = self.requester_user_id == actor
        is_admin = is_live_admin_user(actor, company=self.company_id, lock=True)
        if not is_owner and not is_admin:
            raise AccessError(_('Chỉ người gửi hoặc Quản trị viên mới có thể nhắc người duyệt xử lý.'))

        if self.approval_state != 'pending':
            raise UserError(_('Chỉ nhắc duyệt khi hồ sơ đang ở trạng thái Chờ duyệt.'))

        targets = active_internal_users(self.current_approver_ids, company=self.company_id) - actor
        if not targets:
            raise UserError(_('Bước hiện tại chưa có người duyệt đang hoạt động để nhận thông báo nhắc.'))

        now = fields.Datetime.now()
        if self.last_nudged_at:
            elapsed_min = (now - self.last_nudged_at).total_seconds() / 60.0
            if elapsed_min < NUDGE_COOLDOWN_MINUTES:
                remain = int(math.ceil(NUDGE_COOLDOWN_MINUTES - elapsed_min))
                raise UserError(_('Hồ sơ vừa được nhắc gần đây. Vui lòng đợi thêm %s phút trước khi gửi lại.', max(1, remain)))

        clean_note = (note or '').strip()
        internal(self).write({'last_nudged_at': now})
        target_names = ', '.join(targets.sudo().mapped('name'))
        hist_note = clean_note or _('Gửi nhắc xử lý bước "%(step)s" tới: %(names)s.', step=self.current_step_name or 'Duyệt', names=target_names)
        self._tp_record_history(
            'nudge',
            state_before='pending',
            state_after='pending',
            step_name=self.current_step_name or _('Chờ duyệt'),
            note=hist_note,
        )
        msg_body = _('%(actor)s nhắc xử lý đề nghị "%(title)s" tại bước %(step)s.', actor=actor.name, title=self.title, step=self.current_step_name or 'hiện tại')
        if clean_note:
            msg_body = f'{msg_body} ({clean_note})'
        self._tp_notify_internal(
            targets,
            _('Nhắc phê duyệt đề nghị: %s', self.code),
            msg_body,
            event_type='nudge',
        )
        return {
            'ok': True,
            'last_nudged_at': format_dt_local(now),
            'next_allowed_at': format_dt_local(now + timedelta(minutes=NUDGE_COOLDOWN_MINUTES)),
        }

    @api.model
    def tp_detail_data(self, request_id):
        res = super().tp_detail_data(request_id)
        rec = self.browse(int(request_id or 0)).exists()
        if not rec:
            return res
        user = self.env.user
        is_owner = rec.requester_user_id == user
        is_admin = is_live_admin_user(user, company=rec.company_id)
        can_nudge = bool(
            rec.approval_state == 'pending'
            and active_internal_users(rec.current_approver_ids, company=rec.company_id) - user
            and (is_owner or is_admin),
        )
        remain_min = 0
        if rec.last_nudged_at:
            elapsed = (fields.Datetime.now() - rec.last_nudged_at).total_seconds() / 60.0
            if elapsed < NUDGE_COOLDOWN_MINUTES:
                remain_min = int(math.ceil(NUDGE_COOLDOWN_MINUTES - elapsed))
        perms = dict(res.get('permissions') or {})
        perms['can_nudge'] = can_nudge
        res['permissions'] = perms
        res['last_nudged_at'] = format_dt_local(rec.last_nudged_at)
        res['nudge_cooldown_remaining_min'] = remain_min
        return res

    # ------------------------------------------------------------------ Helpers (Date Bounds & Period Resolution)
    def _tp_tz_safe(self):
        try:
            tz_name = self._tp_tz_name()
            ZoneInfo(tz_name)
            return tz_name
        except Exception:
            return DEFAULT_TZ

    @staticmethod
    def _tp_date_bounds_utc(date_from_str, date_to_str, tz_name=DEFAULT_TZ):
        tz = ZoneInfo(tz_name or DEFAULT_TZ)
        u_from = False
        u_to = False
        if date_from_str:
            try:
                d_from = fields.Date.from_string(str(date_from_str).strip()[:10])
                u_from = datetime.combine(d_from, time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
            except ValueError:
                pass
        if date_to_str:
            try:
                d_to = fields.Date.from_string(str(date_to_str).strip()[:10])
                u_to = datetime.combine(d_to + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
            except ValueError:
                pass
        return u_from, u_to

    def _tp_resolve_analytics_period(self, params, tz_name):
        tz = ZoneInfo(tz_name or DEFAULT_TZ)
        today = datetime.now(UTC).astimezone(tz).date()
        preset = (params.get('preset') or params.get('period') or '30d').strip()
        if preset == '7d':
            d_from, d_to = today - timedelta(days=6), today
        elif preset == 'month':
            d_from, d_to = today.replace(day=1), today
        elif preset == 'quarter':
            q_month = ((today.month - 1) // 3) * 3 + 1
            d_from, d_to = today.replace(month=q_month, day=1), today
        elif preset == 'year':
            d_from, d_to = today.replace(month=1, day=1), today
        elif preset == 'custom':
            d_from_raw = params.get('date_from')
            d_to_raw = params.get('date_to')
            try:
                d_from = fields.Date.from_string(str(d_from_raw)[:10]) if d_from_raw else (today - timedelta(days=29))
            except ValueError:
                d_from = today - timedelta(days=29)
            try:
                d_to = fields.Date.from_string(str(d_to_raw)[:10]) if d_to_raw else today
            except ValueError:
                d_to = today
            if d_from > d_to:
                d_from, d_to = d_to, d_from
        else:
            preset = '30d'
            d_from, d_to = today - timedelta(days=29), today

        dt_from_utc = datetime.combine(d_from, time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        dt_to_utc = datetime.combine(d_to + timedelta(days=1), time(0, 0), tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        return {
            'preset': preset,
            'date_from': d_from.isoformat(),
            'date_to': d_to.isoformat(),
            'd_from': d_from,
            'd_to': d_to,
            'dt_from_utc': dt_from_utc,
            'dt_to_utc': dt_to_utc,
        }

    # ------------------------------------------------------------------ Global History Screen (/app/de-nghi/lich-su)
    @api.model
    def tp_global_history_data(self, params=None):
        """Return strictly ACL-scoped audit log & activity entries across accessible requests."""
        params = params or {}
        tz_name = self._tp_tz_safe()
        page = max(1, int(params.get('page') or 1))
        page_size = min(5000, max(10, int(params.get('page_size') or 30)))

        # Step 1: Resolve accessible requests AS CURRENT USER (never .sudo())
        req_dom = []
        if not params.get('include_archived'):
            req_dom.append(('is_archived', '=', False))
        cat = (params.get('category') or '').strip()
        if cat:
            req_dom.append(('category', '=', cat))
        type_id = int(params.get('type_id') or 0)
        if type_id:
            req_dom.append(('type_id', '=', type_id))

        accessible_reqs = self.env['tp.request'].search(req_dom, order='id desc')
        accessible_ids = accessible_reqs.ids

        Hist = self.env['tp.request.history']
        if not accessible_ids:
            total = 0
            entries = Hist
        else:
            h_dom = [('request_id', 'in', accessible_ids)]
            action_f = (params.get('action') or '').strip()
            if action_f:
                h_dom.append(('action', '=', action_f))
            source_f = (params.get('source') or '').strip()
            if source_f:
                h_dom.append(('source', '=', source_f))
            actor_id = int(params.get('actor_id') or 0)
            if actor_id:
                h_dom.append(('actor_id', '=', actor_id))
            if params.get('has_field_changes'):
                h_dom.append(('changes_summary', '!=', False))
            u_from, u_to = self._tp_date_bounds_utc(params.get('date_from'), params.get('date_to'), tz_name)
            if u_from:
                h_dom.append(('created_at', '>=', fields.Datetime.to_string(u_from)))
            if u_to:
                h_dom.append(('created_at', '<', fields.Datetime.to_string(u_to)))
            q = (params.get('search') or '').strip()
            if q:
                h_dom += [
                    '|', '|', '|', '|',
                    ('request_id.code', 'ilike', q),
                    ('request_id.title', 'ilike', q),
                    ('actor_name', 'ilike', q),
                    ('note', 'ilike', q),
                    ('changes_summary', 'ilike', q),
                ]
            total = Hist.search_count(h_dom)
            entries = Hist.search(h_dom, order='created_at desc, id desc', offset=(page - 1) * page_size, limit=page_size)

        action_labels = dict(HISTORY_ACTIONS)
        source_labels = dict(AUDIT_SOURCES)
        state_labels = dict(APPROVAL_STATES)
        EXEC_LABELS = dict(EXECUTION_STATES)

        # Cache project read rights per referenced project id so private project titles never leak
        proj_access_cache = {}
        def _can_read_project(proj):
            if not proj:
                return True
            if proj.id not in proj_access_cache:
                try:
                    proj.sudo(False).check_access('read')
                    proj_access_cache[proj.id] = True
                except AccessError:
                    proj_access_cache[proj.id] = False
            return proj_access_cache[proj.id]

        rows = []
        for h in entries:
            rec = h.request_id
            req_cat = rec.category or DEFAULT_CATEGORY_BY_HANDLER.get(rec.type_id.handler_kind, 'admin')
            ch_items = []
            can_proj = _can_read_project(rec.project_id)
            for c in h.change_ids:
                old_d = c.old_display or '—'
                new_d = c.new_display or '—'
                if c.field_name == 'project_id' and not can_proj:
                    if old_d != '—':
                        old_d = 'Dự án nội bộ (giới hạn quyền xem)'
                    if new_d != '—':
                        new_d = 'Dự án nội bộ (giới hạn quyền xem)'
                ch_items.append({
                    'field_name': c.field_name,
                    'field_label': c.field_label,
                    'field_type': c.field_type or 'char',
                    'old_display': old_d,
                    'new_display': new_d,
                    'added_display': c.added_display or '',
                    'removed_display': c.removed_display or '',
                })
            rows.append({
                'id': h.id,
                'request_id': rec.id,
                'request_code': rec.code,
                'request_title': rec.title,
                'type_id': rec.type_id.id,
                'type_name': rec.type_id.name,
                'category': req_cat,
                'category_label': CATEGORY_LABELS.get(req_cat, req_cat),
                'approval_state': rec.approval_state,
                'approval_state_label': state_labels.get(rec.approval_state, rec.approval_state),
                'created_at': fields.Datetime.to_string(h.created_at) if h.created_at else '',
                'created_at_display': format_dt_local(h.created_at, tz_name),
                'actor_id': h.actor_id.id,
                'actor_name': h.actor_name or (h.actor_id.sudo().name if h.actor_id else 'Hệ thống'),
                'actor_role_context': h.actor_role_context or '',
                'represented_user_name': h.represented_user_id.sudo().name if h.represented_user_id else '',
                'action': h.action,
                'action_label': action_labels.get(h.action, h.action),
                'state_before': (
                    EXEC_LABELS.get(h.state_before, state_labels.get(h.state_before, h.state_before or ''))
                    if h.action in ('start_execution', 'update_execution', 'complete_execution', 'cancel_execution', 'assign_executor', 'link_result')
                    else state_labels.get(h.state_before, EXEC_LABELS.get(h.state_before, h.state_before or ''))
                ),
                'state_after': (
                    EXEC_LABELS.get(h.state_after, state_labels.get(h.state_after, h.state_after or ''))
                    if h.action in ('start_execution', 'update_execution', 'complete_execution', 'cancel_execution', 'assign_executor', 'link_result')
                    else state_labels.get(h.state_after, EXEC_LABELS.get(h.state_after, h.state_after or ''))
                ),
                'step_name': h.step_name or '',
                'note': h.note or '',
                'request_version': h.request_version or 1,
                'content_version': h.content_version or 1,
                'submission_cycle': h.submission_cycle or 0,
                'source': h.source or 'ui',
                'source_label': source_labels.get(h.source, h.source or 'ui'),
                'changes_summary': h.changes_summary or '',
                'changes': ch_items,
            })

        # Filter option lists strictly derived from accessible records / company catalog
        used_types = accessible_reqs.mapped('type_id')
        type_opts = [{'id': t.id, 'name': t.name, 'code': t.code} for t in used_types.sorted(lambda t: (t.sequence, t.id))]
        actor_opts = []
        if accessible_ids:
            grouped_actors = Hist._read_group([('request_id', 'in', accessible_ids)], ['actor_id'], ['__count'])
            actor_ids = [r[0].id for r in grouped_actors if r and r[0]]
            if actor_ids:
                for u in self.env['res.users'].sudo().browse(sorted(set(actor_ids))).sorted(lambda u: u.name or ''):
                    actor_opts.append({'id': u.id, 'name': u.name})

        return {
            'total': total,
            'page': page,
            'page_size': page_size,
            'rows': rows,
            'filter_options': {
                'categories': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
                'types': type_opts,
                'actions': [{'key': k, 'label': v} for k, v in HISTORY_ACTIONS],
                'sources': [{'key': k, 'label': v} for k, v in AUDIT_SOURCES],
                'actors': actor_opts,
            },
        }

    # ------------------------------------------------------------------ Deep Reports & Analytics (/app/de-nghi/bao-cao)
    @api.model
    def tp_reports_data(self, params=None):
        """Return strictly ACL-scoped, currency-separated, period-explicit analytics for Reports."""
        params = params or {}
        tz_name = self._tp_tz_safe()
        tz = ZoneInfo(tz_name)
        period = self._tp_resolve_analytics_period(params, tz_name)
        basis = 'completed' if params.get('period_basis') == 'completed' else 'submitted'
        date_field = 'completed_at' if basis == 'completed' else 'submitted_at'

        dom = [
            ('is_archived', '=', False),
            (date_field, '>=', fields.Datetime.to_string(period['dt_from_utc'])),
            (date_field, '<', fields.Datetime.to_string(period['dt_to_utc'])),
        ]
        if basis == 'completed':
            dom.append(('completed_at', '!=', False))
        else:
            dom.append(('approval_state', '!=', 'draft'))

        cat_f = (params.get('category') or '').strip()
        if cat_f:
            dom.append(('category', '=', cat_f))
        type_f = int(params.get('type_id') or 0)
        if type_f:
            dom.append(('type_id', '=', type_f))
        dept_f = int(params.get('department_id') or 0)
        if dept_f:
            dom.append(('department_id', '=', dept_f))

        # Strictly caller-scoped search (no .sudo() bypass)
        recs = self.env['tp.request'].search(dom, order=f'{date_field} desc, id desc')
        now = fields.Datetime.now()

        status_counts = defaultdict(int)
        cat_counts = defaultdict(int)
        type_stats = {}
        dept_stats = {}
        fin_by_currency = {}
        approval_durations = []
        exec_durations = []
        sla_on_time = 0
        sla_late = 0
        sla_no_deadline = 0
        sla_overdue_open = 0
        exec_done = 0
        exec_pending = 0
        exec_cancelled = 0
        overdue_list = []

        span_days = (period['d_to'] - period['d_from']).days + 1
        bucket_mode = 'month' if span_days > 120 else ('week' if span_days > 45 else 'day')
        trend_map = defaultdict(lambda: {'submitted': 0, 'approved': 0, 'rejected': 0})

        def _bucket_key_label(dt_utc):
            if not dt_utc:
                return '', ''
            local_d = dt_utc.replace(tzinfo=UTC).astimezone(tz).date()
            if bucket_mode == 'month':
                return local_d.strftime('%Y-%m'), local_d.strftime('%m/%Y')
            if bucket_mode == 'week':
                monday = local_d - timedelta(days=local_d.weekday())
                return monday.isoformat(), f'T{monday.strftime("%d/%m")}'
            return local_d.isoformat(), local_d.strftime('%d/%m')

        state_labels = dict(APPROVAL_STATES)
        for rec in recs:
            st = rec.approval_state
            status_counts[st] += 1
            rcat = rec.category or DEFAULT_CATEGORY_BY_HANDLER.get(rec.type_id.handler_kind, 'admin')
            cat_counts[rcat] += 1

            # Trend series anchored cleanly to submitted_at / completed_at
            b_dt = rec.completed_at if basis == 'completed' else (rec.submitted_at or rec.create_date)
            bk, blbl = _bucket_key_label(b_dt)
            if bk:
                trend_map[bk]['label'] = blbl
                trend_map[bk]['submitted'] += 1
                if st == 'approved':
                    trend_map[bk]['approved'] += 1
                elif st == 'rejected':
                    trend_map[bk]['rejected'] += 1

            # Duration KPIs
            decided_dt = rec.approved_at if st == 'approved' else (rec.completed_at if st == 'rejected' else False)
            if rec.submitted_at and decided_dt and decided_dt >= rec.submitted_at:
                approval_durations.append((decided_dt - rec.submitted_at).total_seconds() / 3600.0)
            if rec.type_id.requires_execution and st == 'approved':
                if rec.execution_state == 'done':
                    exec_done += 1
                    start_e = rec.approved_at or rec.execution_started_at
                    if start_e and rec.execution_done_at and rec.execution_done_at >= start_e:
                        exec_durations.append((rec.execution_done_at - start_e).total_seconds() / 3600.0)
                elif rec.execution_state == 'cancelled':
                    exec_cancelled += 1
                elif rec.execution_state in ('pending', 'in_progress'):
                    exec_pending += 1

            # SLA measurement using preserved step_ids due_at/decided_at & active due_at
            is_overdue_now = bool(rec.is_overdue)
            late_flag = False
            has_sla = False
            if st == 'pending':
                if rec.due_at:
                    has_sla = True
                    if rec.due_at < now:
                        is_overdue_now = True
                        late_flag = True
            elif st in ('approved', 'rejected'):
                latest_steps = rec.step_ids.sudo()
                if latest_steps:
                    max_ver = max(latest_steps.mapped('request_version') or [1])
                    cycle_steps = latest_steps.filtered(lambda s: (s.request_version or 1) == max_ver and s.due_at)
                    if cycle_steps:
                        has_sla = True
                        if any(s.decided_at and s.decided_at > s.due_at for s in cycle_steps):
                            late_flag = True
                if rec.type_id.requires_execution and rec.execution_due_at:
                    has_sla = True
                    if rec.execution_done_at and rec.execution_done_at > rec.execution_due_at:
                        late_flag = True
                    elif not rec.execution_done_at and rec.execution_due_at < now and rec.execution_state in ('pending', 'in_progress'):
                        is_overdue_now = True
                        late_flag = True

            if is_overdue_now:
                sla_overdue_open += 1
                if len(overdue_list) < 12:
                    overdue_list.append({
                        'id': rec.id,
                        'code': rec.code,
                        'title': rec.title,
                        'type_name': rec.type_id.name,
                        'current_step_name': rec.current_step_name or ('Thực hiện sau duyệt' if st == 'approved' else ''),
                        'current_approvers': ', '.join(rec.current_approver_ids.sudo().mapped('name')) or (rec.assigned_executor_id.sudo().name if rec.assigned_executor_id else '—'),
                        'due_at_display': format_dt_local(rec.execution_due_at if st == 'approved' else rec.due_at, tz_name),
                    })
            elif not has_sla:
                sla_no_deadline += 1
            elif late_flag:
                sla_late += 1
            else:
                sla_on_time += 1

            # By Type accumulation
            tid = rec.type_id.id
            ts = type_stats.setdefault(tid, {
                'type_id': tid,
                'type_code': rec.type_id.code,
                'type_name': rec.type_id.name,
                'total': 0, 'approved': 0, 'rejected': 0, 'pending': 0, 'overdue': 0,
                '_dur': [],
            })
            ts['total'] += 1
            if st == 'approved':
                ts['approved'] += 1
            elif st == 'rejected':
                ts['rejected'] += 1
            elif st == 'pending':
                ts['pending'] += 1
            if is_overdue_now or late_flag:
                ts['overdue'] += 1
            if rec.submitted_at and decided_dt and decided_dt >= rec.submitted_at:
                ts['_dur'].append((decided_dt - rec.submitted_at).total_seconds() / 3600.0)

            # By Department accumulation
            did = rec.department_id.id if rec.department_id else 0
            dname = rec.department_id.sudo().name if rec.department_id else 'Chưa gắn phòng ban'
            ds = dept_stats.setdefault(did, {
                'department_id': did,
                'department_name': dname,
                'total': 0, 'approved': 0, 'rejected': 0, 'pending': 0, 'overdue': 0,
            })
            ds['total'] += 1
            if st == 'approved':
                ds['approved'] += 1
            elif st == 'rejected':
                ds['rejected'] += 1
            elif st == 'pending':
                ds['pending'] += 1
            if is_overdue_now or late_flag:
                ds['overdue'] += 1

            # Financial metrics grouped STRICTLY by currency_id
            req_amt = float(rec.requested_amount or 0.0)
            has_fin = bool(req_amt > 0 or rec.approved_amount_set or rec.financial_settlement_state != 'not_applicable')
            if has_fin:
                cur = rec.currency_id or rec.company_id.currency_id or self.env.company.currency_id
                cid = cur.id
                fc = fin_by_currency.setdefault(cid, {
                    'currency_id': cid,
                    'currency_name': cur.name or 'VND',
                    'currency_symbol': cur.symbol or '₫',
                    'request_count': 0,
                    'requested_total': 0.0,
                    'approved_total': 0.0,
                    'explicit_approved_total': 0.0,
                    'explicit_approved_count': 0,
                    'settled_total': 0.0,
                    'settled_count': 0,
                    'pending_disbursement_count': 0,
                })
                fc['request_count'] += 1
                fc['requested_total'] += req_amt
                effective_approved = float(rec.approved_amount) if rec.approved_amount_set else req_amt
                if st == 'approved':
                    fc['approved_total'] += effective_approved
                    if rec.approved_amount_set:
                        fc['explicit_approved_total'] += float(rec.approved_amount or 0.0)
                        fc['explicit_approved_count'] += 1
                    if rec.financial_settlement_state == 'settled_confirmed':
                        fc['settled_total'] += effective_approved
                        fc['settled_count'] += 1
                    elif rec.financial_settlement_state == 'pending_disbursement':
                        fc['pending_disbursement_count'] += 1

        total = len(recs)
        decided = status_counts['approved'] + status_counts['rejected']
        sla_measured = sla_on_time + sla_late + sla_overdue_open
        approval_rate_pct = round((status_counts['approved'] * 100.0) / decided, 1) if decided else 0.0
        sla_on_time_pct = round((sla_on_time * 100.0) / sla_measured, 1) if sla_measured else 0.0

        status_palette = {
            'pending': '#2563EB',
            'returned': '#D97706',
            'approved': '#059669',
            'rejected': '#DC2626',
            'withdrawn': '#64748B',
            'invalidated': '#7C3AED',
        }
        by_status = [
            {
                'key': k,
                'label': state_labels.get(k, k),
                'color': status_palette.get(k, '#475569'),
                'count': status_counts[k],
            }
            for k in ('pending', 'returned', 'approved', 'rejected', 'withdrawn', 'invalidated')
            if status_counts[k] > 0
        ]
        by_category = [
            {
                'key': k,
                'label': CATEGORY_LABELS.get(k, k),
                'count': cnt,
                'pct': round((cnt * 100.0) / total, 1) if total else 0.0,
            }
            for k, cnt in sorted(cat_counts.items(), key=lambda item: (-item[1], item[0]))
            if cnt > 0
        ]
        by_type = []
        for ts in sorted(type_stats.values(), key=lambda x: (-x['total'], x['type_name'])):
            durs = ts.pop('_dur', [])
            ts['avg_hours'] = round(sum(durs) / len(durs), 1) if durs else 0.0
            ts['pct'] = round((ts['total'] * 100.0) / total, 1) if total else 0.0
            by_type.append(ts)

        by_department = [
            {**ds, 'pct': round((ds['total'] * 100.0) / total, 1) if total else 0.0}
            for ds in sorted(dept_stats.values(), key=lambda x: (-x['total'], x['department_name']))
        ]
        trend_series = [
            {'key': k, **trend_map[k]}
            for k in sorted(trend_map)
        ]

        # Accessible filter options derived strictly from company scope
        all_types = self.env['tp.request.type'].search([], order='sequence, id')
        depts = self.env['hr.department'].sudo().search([('company_id', '=', self.env.company.id), ('active', '=', True)], order='name')

        return {
            'period': {
                'preset': period['preset'],
                'date_from': period['date_from'],
                'date_to': period['date_to'],
                'basis': basis,
                'basis_label': 'Ngày hoàn tất' if basis == 'completed' else 'Ngày gửi đề nghị',
                'bucket_mode': bucket_mode,
            },
            'kpis': {
                'total': total,
                'pending': status_counts['pending'],
                'returned': status_counts['returned'],
                'approved': status_counts['approved'],
                'rejected': status_counts['rejected'],
                'withdrawn': status_counts['withdrawn'],
                'invalidated': status_counts['invalidated'],
                'approval_rate_pct': approval_rate_pct,
                'sla_on_time_count': sla_on_time,
                'sla_late_count': sla_late,
                'sla_overdue_open_count': sla_overdue_open,
                'sla_no_deadline_count': sla_no_deadline,
                'sla_on_time_rate_pct': sla_on_time_pct,
                'avg_approval_hours': round(sum(approval_durations) / len(approval_durations), 1) if approval_durations else 0.0,
                'avg_exec_hours': round(sum(exec_durations) / len(exec_durations), 1) if exec_durations else 0.0,
                'exec_done_count': exec_done,
                'exec_pending_count': exec_pending,
                'exec_cancelled_count': exec_cancelled,
            },
            'by_status': by_status,
            'by_category': by_category,
            'by_type': by_type,
            'by_department': by_department,
            'trend_series': trend_series,
            'financial_by_currency': sorted(fin_by_currency.values(), key=lambda x: (-x['requested_total'], x['currency_name'])),
            'top_overdue': overdue_list,
            'filter_options': {
                'categories': [{'key': k, 'label': v} for k, v in REQUEST_CATEGORIES],
                'types': [{'id': t.id, 'name': t.name, 'code': t.code} for t in all_types],
                'departments': [{'id': d.id, 'name': d.name} for d in depts],
            },
        }
