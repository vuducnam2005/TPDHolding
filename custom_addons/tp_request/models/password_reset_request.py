# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""AUTH-RESET-REQUEST-001: Public forgot-password request creation, strict privacy, and atomic Admin password reset.

Security invariants:
- Public submissions NEVER disclose whether an account exists, is locked, or is Supreme Admin.
- Supreme System Admin (`base.user_admin` / `group_supreme_admin`) never receives a public reset request
  and can never have their password reset by a delegated System Admin (DEC-062 / DEC-076).
- Plaintext passwords are NEVER stored on `tp.request`, `tp.request.history`, `mail.message`,
  `tp.hr.employee.audit`, or any transient model field.
- Zero external SMTP emails (`mail.mail`) are generated anywhere in this flow.
"""
import logging
import re
import time

from odoo import SUPERUSER_ID, Command, _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.http import request

from odoo.addons.base.models.res_users import check_identity
from odoo.addons.tp_admin_delegation.models.guards import (
    _SKIP_PROFILE_AUDIT,
    _is_protected_original_target,
    account_actor_uid,
    can_manage_account_target,
)
from odoo.addons.tp_organization.models.subsidiary import mother_company_short_name

from .request_common import (
    add_company_working_hours,
    format_dt_local,
    internal,
    is_original_admin_user,
    original_admin_users,
)

_logger = logging.getLogger(__name__)

_PWD_RESET_LOCK_NS = 761209
_SKIP_SECURITY_EMAIL = object()
_CTRL_CHARS_RE = re.compile(r'[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]+')
_ALL_CTRL_RE = re.compile(r'[\x00-\x1f\x7f]+')
_SYSTEM_USER_XMLIDS = (
    'base.user_root',
    'base.public_user',
    'base.template_portal_user',
    'base.default_user',
)


def _sanitize_text(value, max_len, allow_newlines=False):
    if not isinstance(value, str):
        return ''
    if allow_newlines:
        cleaned = value.replace('\r\n', '\n').replace('\r', '\n')
        cleaned = _CTRL_CHARS_RE.sub(' ', cleaned)
        cleaned = '\n'.join(' '.join(line.split()) for line in cleaned.split('\n')).strip()
    else:
        cleaned = _ALL_CTRL_RE.sub(' ', value)
        cleaned = ' '.join(cleaned.split()).strip()
    return cleaned[:max_len]


class TpRequestPasswordReset(models.Model):
    _inherit = 'tp.request'

    pwd_reset_contact_info = fields.Char(
        string='Thông tin liên hệ xác nhận',
        readonly=True,
        copy=False,
    )
    pwd_reset_note = fields.Text(
        string='Lý do / ghi chú từ trang Quên mật khẩu',
        readonly=True,
        copy=False,
    )
    pwd_reset_target_login = fields.Char(
        string='Tên đăng nhập cần cấp lại',
        readonly=True,
        copy=False,
    )
    pwd_reset_reminder_count = fields.Integer(
        string='Số lần gửi nhắc lại',
        default=0,
        readonly=True,
        copy=False,
    )
    pwd_reset_last_requested_at = fields.Datetime(
        string='Thời điểm yêu cầu gần nhất',
        readonly=True,
        copy=False,
    )
    pwd_reset_completed_by_id = fields.Many2one(
        'res.users',
        string='Admin đặt lại mật khẩu',
        readonly=True,
        copy=False,
        ondelete='set null',
    )
    pwd_reset_completed_at = fields.Datetime(
        string='Thời điểm đặt lại mật khẩu',
        readonly=True,
        copy=False,
    )
    pwd_reset_desired_hash = fields.Char(
        string='Hash mật khẩu mới đề xuất (một chiều)',
        readonly=True,
        copy=False,
        groups='tp_admin_delegation.group_original_admin',
    )

    # ------------------------------------------------------------------
    # Request Type Bootstrap / Idempotent Migration Helper
    # ------------------------------------------------------------------
    @api.model
    def _tp_ensure_password_reset_request_type(self):
        """Ensure the dedicated AUTH_PASSWORD_RESET type + single system_admin step exist and are properly locked down."""
        Type = self.env['tp.request.type'].sudo().with_context(active_test=False)
        Step = self.env['tp.request.type.step'].sudo()
        rtype = self.env.ref('tp_request.type_auth_password_reset', raise_if_not_found=False)
        if not rtype or not rtype.exists():
            rtype = Type.search([('code', '=', 'AUTH_PASSWORD_RESET')], limit=1)
        vals = {
            'code': 'AUTH_PASSWORD_RESET',
            'name': 'Yêu cầu cấp lại mật khẩu',
            'category': 'equipment_it',
            'handler_kind': 'password_reset',
            'description': (
                'Phiếu tự động sinh từ trang Quên mật khẩu (/quen-mat-khau) để Admin hệ thống '
                'xác minh và đặt lại mật khẩu đăng nhập.'
            ),
            'guidance': (
                'Admin hệ thống xác minh danh tính nhân sự qua thông tin liên hệ trước khi bấm '
                '"Đặt lại mật khẩu & Hoàn tất".'
            ),
            'icon': 'lock_reset',
            'color': '#DC2626',
            'sequence': 95,
            'active': True,
            'submitter_scope': 'users',
            'allowed_user_ids': [Command.clear()],
            'require_reason': False,
            'require_attachment': False,
            'allow_attachment': False,
            'require_needed_date': False,
            'show_project_field': False,
            'allow_reject': True,
            'allow_return': False,
            'allow_withdraw': False,
            'allow_forward': False,
            'allow_recall_to_draft': False,
            'allow_duplicate': False,
            'sla_hours': 4.0,
            'default_priority': 'high',
            'requires_execution': False,
            'executor_mode': 'none',
        }
        if not rtype:
            rtype = Type.create(vals)
        else:
            rtype.write(vals)
        if not rtype.step_ids:
            Step.create({
                'type_id': rtype.id,
                'sequence': 10,
                'name': 'Admin hệ thống xác minh & cấp lại mật khẩu',
                'approver_rule': 'admin_group',
                'approval_policy': 'any_one',
                'sla_hours': 4.0,
                'can_return': False,
                'can_reject': True,
            })
        return rtype

    # ------------------------------------------------------------------
    # Target Resolution & Authorization Guards (DEC-062 / DEC-076)
    # ------------------------------------------------------------------
    @api.model
    def _tp_protected_system_user_ids(self):
        ids = {SUPERUSER_ID}
        for xmlid in _SYSTEM_USER_XMLIDS:
            rec = self.env.ref(xmlid, raise_if_not_found=False)
            if rec:
                ids.add(rec.id)
        return ids

    @api.model
    def _tp_resolve_public_reset_target_user(self, raw_login):
        """Resolve an active internal non-supreme user by exact login or unique email.

        Returns empty recordset on any ambiguity, inactive/locked/portal user, or Supreme Admin target.
        """
        Users = self.env['res.users'].sudo().with_context(active_test=False)
        cleaned = _sanitize_text(raw_login, 254)
        if not cleaned:
            return Users.browse()

        base_dom = [('active', '=', True), ('share', '=', False)]
        if 'tp_hr_locked' in Users._fields:
            base_dom.append(('tp_hr_locked', '=', False))

        # 1. Exact login match (case-sensitive)
        candidates = Users.search(base_dom + [('login', '=', cleaned)], limit=2)
        if len(candidates) != 1:
            # 2. Unique case-insensitive login match
            candidates = Users.search(base_dom + [('login', '=ilike', cleaned)], limit=2)
        if len(candidates) != 1 and '@' in cleaned:
            # 3. Unique email match (partner email or active employee work/private email)
            email_users = Users.search(base_dom + [('email', '=ilike', cleaned)], limit=3)
            emp_matches = self.env['hr.employee'].sudo().search([
                ('active', '=', True),
                ('user_id', '!=', False),
                ('user_id.active', '=', True),
                ('user_id.share', '=', False),
                '|',
                ('work_email', '=ilike', cleaned),
                ('private_email', '=ilike', cleaned),
            ], limit=3)
            matched_users = (email_users | emp_matches.mapped('user_id')).filtered(
                lambda u: u.active and not u.share and not getattr(u, 'tp_hr_locked', False),
            )
            candidates = matched_users if len(matched_users) == 1 else Users.browse()

        if len(candidates) != 1:
            return Users.browse()

        target = candidates[0]
        if target.id in self._tp_protected_system_user_ids():
            return Users.browse()
        if not target.has_group('base.group_user'):
            return Users.browse()
        # DEC-062 / DEC-076: Never allow public forgot-password to open a reset request for Supreme Admin
        if _is_protected_original_target(target) or (
            hasattr(target, '_tp_is_supreme_admin') and target._tp_is_supreme_admin()
        ):
            return Users.browse()
        return target

    def _tp_can_actor_reset_target_password(self, actor=None, lock=False):
        """Strict backend authorization check: only eligible System Admin may handle this password reset request."""
        self.ensure_one()
        if self.handler_kind != 'password_reset':
            return False
        if actor is None:
            actor_uid = account_actor_uid(self.env)
            actor = self.env['res.users'].sudo().with_context(active_test=False).browse(actor_uid)
        else:
            actor = actor.sudo().with_context(active_test=False)
        if not actor or not actor.exists() or not actor.active or actor.share or actor.id == SUPERUSER_ID:
            return False
        if not is_original_admin_user(actor, company=self.company_id, lock=lock):
            return False

        target = self.requester_user_id.sudo().with_context(active_test=False)
        if not target or not target.exists():
            return False
        if target.id == actor.id:
            return False
        if target.id in self._tp_protected_system_user_ids() or target.share:
            return False
        if not target.active or getattr(target, 'tp_hr_locked', False):
            return False
        if set(target.company_ids.ids) - set(actor.company_ids.ids):
            return False

        actor_is_supreme = bool(hasattr(actor, '_tp_is_supreme_admin') and actor._tp_is_supreme_admin())
        if _is_protected_original_target(target) and not actor_is_supreme:
            return False
        actor_env = self.env(user=actor.id, su=False)
        return bool(can_manage_account_target(actor_env, target, allow_self=False))

    # ------------------------------------------------------------------
    # Public Submission (called from /quen-mat-khau after rate-limit check)
    # ------------------------------------------------------------------
    @api.model
    def _tp_submit_public_password_reset_request(self, login, contact_info, note='', desired_password=''):
        """Create (or deduplicate) an internal password-reset tp.request for System Admins (0 SMTP mail).

        When ``desired_password`` is supplied, it is validated and hashed immediately in memory
        with Odoo's PBKDF2-SHA512 CryptContext; plaintext is NEVER persisted anywhere.
        """
        clean_login = _sanitize_text(login, 254)
        clean_contact = _sanitize_text(contact_info, 160)
        clean_note = _sanitize_text(note, 300, allow_newlines=True)
        if not clean_login or not clean_contact:
            return {'accepted': True, 'created': False}

        target_user = self._tp_resolve_public_reset_target_user(clean_login)
        if not target_user:
            return {'accepted': True, 'created': False}

        desired_hash = False
        if isinstance(desired_password, str) and desired_password:
            if desired_password != desired_password.strip():
                return {'accepted': True, 'created': False}
            min_length = max(
                8,
                self.env['ir.config_parameter'].sudo().get_int('auth_password_policy.minlength') or 8,
            )
            if len(desired_password) < min_length:
                return {'accepted': True, 'created': False}
            try:
                target_user._tp_validate_password_strength(desired_password, login=target_user.login)
            except (UserError, ValidationError):
                return {'accepted': True, 'created': False}
            crypt_ctx = target_user._crypt_context()
            hashed = crypt_ctx.hash(desired_password)
            if not hashed or crypt_ctx.identify(hashed) in (None, 'plaintext'):
                return {'accepted': True, 'created': False}
            desired_hash = hashed

        # Resolve target employee & company
        emp = self.env['hr.employee'].sudo().search([
            ('user_id', '=', target_user.id),
            ('active', '=', True),
        ], order='id asc', limit=1)
        company = emp.company_id if (emp and emp.company_id) else target_user.company_id
        if not company:
            return {'accepted': True, 'created': False}

        sys_admins = original_admin_users(self.env, company=company) - target_user
        if not sys_admins:
            return {'accepted': True, 'created': False}

        # Serialize concurrent submissions per target user to guarantee zero duplicate pending requests
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [_PWD_RESET_LOCK_NS, int(target_user.id)])
        now = fields.Datetime.now()
        local_stamp = format_dt_local(now)

        existing = self.sudo().search([
            ('company_id', '=', company.id),
            ('handler_kind', '=', 'password_reset'),
            ('requester_user_id', '=', target_user.id),
            ('approval_state', '=', 'pending'),
        ], order='id desc', limit=1)

        if existing:
            self.env.cr.execute('SELECT id FROM tp_yeu_cau WHERE id = %s FOR UPDATE', [existing.id])
            existing.invalidate_recordset()
            if existing.approval_state == 'pending':
                new_cnt = int(existing.pwd_reset_reminder_count or 0) + 1
                update_vals = {
                    'pwd_reset_reminder_count': new_cnt,
                    'pwd_reset_last_requested_at': now,
                }
                # Never overwrite an already-stored desired password hash on an unauthenticated reminder
                # (prevents an anonymous third party from swapping a real user's pending desired password).
                if not existing.sudo().pwd_reset_desired_hash and desired_hash:
                    update_vals['pwd_reset_desired_hash'] = desired_hash
                internal(existing).write(update_vals)
                rem_note = (
                    f'Người dùng gửi nhắc lại lần #{new_cnt} từ trang Quên mật khẩu lúc {local_stamp}. '
                    f'Liên hệ khai báo: {clean_contact}.'
                )
                if clean_note:
                    rem_note = f'{rem_note} Ghi chú: {clean_note}'
                existing._tp_record_history(
                    'password_reset_reminder',
                    state_before='pending',
                    state_after='pending',
                    step_name=existing.current_step_name or 'Admin hệ thống xác minh & cấp lại mật khẩu',
                    note=rem_note,
                    actor=target_user,
                )
                existing._tp_push_request_bus(sys_admins, 'updated')
                return {
                    'accepted': True,
                    'created': False,
                    'deduplicated': True,
                    'request_id': existing.id,
                }

        rtype = self._tp_ensure_password_reset_request_type()
        emp_name = (emp.name if emp else target_user.name) or target_user.login
        emp_code = (emp.tp_employee_code or '') if emp else ''
        dept = emp.department_id if emp else self.env['hr.department']
        dept_label = ''
        if dept:
            dept_label = dept.tp_qualified_name() if hasattr(dept, 'tp_qualified_name') else (dept.name or '')
        unit_label = ''
        if emp and getattr(emp, 'tp_subsidiary_id', False):
            unit_label = emp.tp_subsidiary_id.name or ''
        else:
            unit_label = mother_company_short_name(company)
        job_label = ''
        if emp:
            job_label = (emp.job_title or '').strip() or (emp.job_id.name if emp.job_id else '') or ''

        desc_lines = [
            f'Tài khoản yêu cầu cấp lại mật khẩu: {target_user.login}',
            f'Nhân sự: {emp_name}' + (f' ({emp_code})' if emp_code else ''),
            f'Đơn vị / Phòng ban: {unit_label}' + (f' · {dept_label}' if dept_label else ''),
        ]
        if job_label:
            desc_lines.append(f'Chức vụ: {job_label}')
        desc_lines.append(f'Thông tin liên hệ xác nhận: {clean_contact}')
        if desired_hash:
            desc_lines.append('Mật khẩu mới mong muốn: Đã kèm theo (mã hóa an toàn một chiều — chờ Admin tối cao / Admin hệ thống xác minh và duyệt).')
        if clean_note:
            desc_lines.append(f'Lý do / Ghi chú: {clean_note}')
        desc_lines.append(f'Thời điểm yêu cầu: {local_stamp}')
        description = '\n'.join(desc_lines)

        sla_hours = float(rtype.sla_hours or 4.0)
        due_at = add_company_working_hours(
            self.env, now, sla_hours, company=company, department=dept or None,
        )

        req_vals = {
            'title': f'Yêu cầu cấp lại mật khẩu — {emp_name} ({target_user.login})',
            'type_id': rtype.id,
            'type_config_version': rtype.published_version or rtype.config_version or 1,
            'company_id': company.id,
            'requester_user_id': target_user.id,
            'requester_employee_id': emp.id if emp else False,
            'department_id': dept.id if dept else False,
            'requester_name_snap': emp_name,
            'requester_code_snap': emp_code,
            'department_name_snap': dept_label or unit_label,
            'description': description,
            'priority': 'high',
            'approval_state': 'pending',
            'execution_state': 'not_applicable',
            'submitted_at': now,
            'due_at': due_at,
            'current_approver_ids': [Command.set(sys_admins.ids)],
            'all_approver_ids': [Command.set(sys_admins.ids)],
            'pwd_reset_contact_info': clean_contact,
            'pwd_reset_note': clean_note or False,
            'pwd_reset_target_login': target_user.login,
            'pwd_reset_reminder_count': 0,
            'pwd_reset_last_requested_at': now,
            'pwd_reset_desired_hash': desired_hash,
        }
        req = internal(self.with_company(company)).create(req_vals)

        step = internal(self.env['tp.request.step']).create({
            'request_id': req.id,
            'sequence': 10,
            'name': 'Admin hệ thống xác minh & cấp lại mật khẩu',
            'approver_rule': 'system_admin',
            'approval_policy': 'any_one',
            'state': 'pending',
            'sla_hours': sla_hours,
            'can_return': False,
            'can_reject': True,
            'activated_at': now,
            'due_at': due_at,
            'request_version': 1,
            'eligible_user_ids': [Command.set(sys_admins.ids)],
        })
        internal(req).write({'current_step_id': step.id})
        req._tp_init_step_decisions(step, sys_admins)

        req._tp_record_history(
            'submit',
            state_before='draft',
            state_after='pending',
            step_name=step.name,
            note=f'Gửi tự động từ trang Quên mật khẩu (/quen-mat-khau). Liên hệ xác nhận: {clean_contact}',
            actor=target_user,
        )

        # Immediate internal Inbox + Navbar Bell + Realtime Bus notification to all active System Admins (0 SMTP email)
        notif_body = (
            f'{emp_name}'
            + (f' ({emp_code})' if emp_code else '')
            + f' — tài khoản "{target_user.login}" vừa gửi yêu cầu cấp lại mật khẩu. '
            + f'Liên hệ xác nhận: {clean_contact}.'
        )
        req.with_user(SUPERUSER_ID)._tp_notify_internal(
            sys_admins,
            'Yêu cầu cấp lại mật khẩu mới',
            notif_body,
            event_type='submitted',
        )
        return {
            'accepted': True,
            'created': True,
            'deduplicated': False,
            'request_id': req.id,
            'code': req.code,
        }

    # ------------------------------------------------------------------
    # Admin Action: Prepare (check_identity) & Atomic Password Reset
    # ------------------------------------------------------------------
    def _tp_assert_password_reset_actor(self, lock=True):
        self.ensure_one()
        if self.handler_kind != 'password_reset':
            raise UserError(_('Thao tác này chỉ áp dụng cho phiếu Yêu cầu cấp lại mật khẩu.'))
        actor_uid = account_actor_uid(self.env)
        actor = self.env['res.users'].sudo().with_context(active_test=False).browse(actor_uid)
        target = self.requester_user_id.sudo().with_context(active_test=False)
        if not actor.exists() or not is_original_admin_user(actor, company=self.company_id, lock=lock):
            raise AccessError(_(
                'Chỉ Admin hệ thống mới có quyền đặt lại mật khẩu và hoàn tất phiếu yêu cầu này.',
            ))
        if target.id == actor.id:
            raise AccessError(_(
                'Không được tự đặt lại mật khẩu cho chính tài khoản của mình qua phiếu đề nghị.',
            ))
        actor_is_supreme = bool(hasattr(actor, '_tp_is_supreme_admin') and actor._tp_is_supreme_admin())
        if _is_protected_original_target(target) and not actor_is_supreme:
            raise AccessError(_(
                'Tài khoản Admin hệ thống tối cao được bảo vệ; bạn không có quyền đặt lại mật khẩu tài khoản này.',
            ))
        if not self._tp_can_actor_reset_target_password(actor=actor, lock=lock):
            raise AccessError(_(
                'Bạn không có thẩm quyền đặt lại mật khẩu cho tài khoản này hoặc tài khoản không còn hoạt động.',
            ))
        return actor, target

    def action_prepare_password_reset(self):
        """Entry point for Admin clicking 'Đặt lại mật khẩu & Hoàn tất': enforces @check_identity (TTL 600s)."""
        self.ensure_one()
        self.check_access('read')
        self._tp_assert_password_reset_actor(lock=True)
        if self.approval_state != 'pending':
            raise UserError(_('Phiếu yêu cầu này đã được xử lý trước đó. Vui lòng tải lại trang.'))
        if not request:
            raise UserError(_('Vui lòng thao tác trong phiên đăng nhập trên trình duyệt.'))
        action = self._prepare_password_reset_checked()
        if isinstance(action, dict) and action.get('res_model') == 'res.users.identitycheck':
            action['name'] = _('Xác nhận danh tính quản trị viên')
        return action

    def action_approve_desired_password_reset(self, expected_version=None):
        """1-click approval by Supreme/System Admin: apply user's pre-hashed desired password atomically."""
        self.ensure_one()
        self.check_access('read')
        self._tp_assert_password_reset_actor(lock=True)
        if self.approval_state != 'pending':
            raise UserError(_('Phiếu yêu cầu này đã được xử lý trước đó. Vui lòng tải lại trang.'))
        if not self.sudo().pwd_reset_desired_hash:
            raise UserError(_(
                'Phiếu này chưa có mật khẩu đề xuất từ người dùng. Vui lòng dùng nút "Đặt lại mật khẩu & Hoàn tất".',
            ))
        if request:
            action = self._approve_desired_password_reset_checked(expected_version=expected_version)
            if isinstance(action, dict) and action.get('res_model') == 'res.users.identitycheck':
                action['name'] = _('Xác nhận danh tính quản trị viên')
            return action
        return self._execute_desired_password_reset(expected_version=expected_version)

    @check_identity
    def _approve_desired_password_reset_checked(self, expected_version=None):
        res = self._execute_desired_password_reset(expected_version=expected_version)
        return {
            'type': 'ir.actions.client',
            'tag': 'tp_request.password_reset_approved',
            'params': {
                'requestId': self.id,
                'requestCode': res['code'],
                'targetLogin': res['target_login'],
            },
        }

    def _execute_desired_password_reset(self, expected_version=None):
        """Atomically apply the user's one-way hashed desired password, revoke old sessions, audit, and complete."""
        self.ensure_one()
        self.check_access('read')
        if self.handler_kind != 'password_reset':
            raise UserError(_('Thao tác này chỉ áp dụng cho phiếu Yêu cầu cấp lại mật khẩu.'))

        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))

        if self.approval_state != 'pending' or not self.current_step_id or self.current_step_id.state != 'pending':
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Phiếu yêu cầu cấp lại mật khẩu đã được xử lý trước đó.'))

        actor, target_user = self._tp_assert_password_reset_actor(lock=True)

        if request and request.session.get('identity-check-last', 0) <= time.time() - 600:
            raise UserError(_(
                'Phiên xác thực quản trị viên đã hết hạn (quá 10 phút). '
                'Vui lòng bấm lại "Duyệt & Đổi mật khẩu" để xác minh danh tính.',
            ))

        desired_hash = (self.sudo().pwd_reset_desired_hash or '').strip()
        crypt_ctx = target_user._crypt_context()
        if not desired_hash or crypt_ctx.identify(desired_hash) in (None, 'plaintext'):
            raise UserError(_(
                'Mật khẩu đề xuất trên phiếu không hợp lệ hoặc đã được xử lý. '
                'Vui lòng dùng nút "Đặt mật khẩu khác" để nhập mật khẩu mới.',
            ))

        now = fields.Datetime.now()
        step = self.current_step_id
        target_emp = self.requester_employee_id.sudo() or self._tp_own_employee(target_user, self.company_id)

        with self.env.cr.savepoint():
            # 1. Lock target user row & apply verified PBKDF2-SHA512 hash directly (0 SMTP mail)
            self.env.cr.execute('SELECT id FROM res_users WHERE id = %s FOR UPDATE', [target_user.id])
            target_user.invalidate_recordset(['active', 'login', 'tp_hr_locked', 'tp_lock_revision'])
            if not target_user.active or getattr(target_user, 'tp_hr_locked', False):
                raise UserError(_('Tài khoản mục tiêu đã bị khóa hoặc ngừng hoạt động; không thể đặt lại mật khẩu.'))

            target_user.with_user(actor.id)._log_change_password('Password (approved reset request)')
            target_user.sudo()._set_encrypted_password(target_user.id, desired_hash)

            # 2. Invalidate all existing sessions immediately
            if hasattr(target_user, '_tp_invalidate_user_sessions'):
                target_user._tp_invalidate_user_sessions()

            # 3. Record immutable HR audit row (strictly NO password/hash value!)
            audit_reason = _('Duyệt đổi mật khẩu theo đề xuất trên phiếu %(code)s', code=self.code)
            self.env['tp.hr.employee.audit']._tp_record([{
                'action': 'password_reset',
                'employee_ref': target_emp.id if target_emp else 0,
                'employee_name': (target_emp.name if target_emp else target_user.name) or '',
                'employee_code': (target_emp.tp_employee_code or '') if target_emp else '',
                'company_id': (target_emp.company_id or self.company_id).id,
                'actor_id': actor.id,
                'actor_name': actor.name,
                'request_id': f'PWD-RESET-{self.code}',
                'account_action': 'kept',
                'account_ref': target_user.id,
                'account_login': target_user.login,
                'reason': audit_reason,
                'snapshot': {
                    'request_id': self.id,
                    'request_code': self.code,
                    'user_id': target_user.id,
                    'login': target_user.login,
                    'actor_id': actor.id,
                    'actor_name': actor.name,
                    'mode': 'user_desired_approved',
                    'reset_at': fields.Datetime.to_string(now),
                },
            }])
            if target_emp:
                target_emp.sudo().with_context(
                    mail_notify_noemail=True,
                    mail_post_autofollow=False,
                ).message_post(
                    body=_(
                        'Quản trị viên %(actor)s đã duyệt đổi mật khẩu tài khoản %(login)s theo đề xuất tại phiếu %(code)s.',
                        actor=actor.name,
                        login=target_user.login,
                        code=self.code,
                    ),
                )

            # 4. Complete approval step & wipe stored hash from request record atomically
            completion_note = _(
                'Quản trị viên %(actor)s đã duyệt đổi mật khẩu cho tài khoản %(login)s theo mật khẩu người dùng đề xuất.',
                actor=actor.name,
                login=target_user.login,
            )
            self._tp_record_actor_decision(step, actor, 'approved', completion_note, 'assignee', now)
            self._tp_skip_pending_decisions(step, exclude_user=actor)
            internal(step).write({
                'state': 'approved',
                'decided_by_id': actor.id,
                'decided_at': now,
                'decision_note': completion_note,
                'decision_mode': 'assignee',
            })
            self._tp_finish_step_for_others(step, actor)

            internal(self).write({
                'approval_state': 'approved',
                'execution_state': 'not_applicable',
                'approved_at': now,
                'completed_at': now,
                'version': self.version + 1,
                'due_at': False,
                'overdue_notified_at': False,
                'current_step_id': False,
                'current_approver_ids': [Command.clear()],
                'route_needs_review': False,
                'routing_alert_at': False,
                'pwd_reset_completed_by_id': actor.id,
                'pwd_reset_completed_at': now,
                'pwd_reset_desired_hash': False,
            })

            self._tp_record_history(
                'password_reset_done',
                state_before='pending',
                state_after='approved',
                step_name=step.name,
                note=completion_note,
                actor=actor,
            )

            # 5. Internal notifications & realtime bus push (0 SMTP mail)
            self._tp_notify_internal(
                target_user,
                _('Yêu cầu đổi mật khẩu đã được duyệt'),
                completion_note,
                event_type='approved',
            )
            peer_admins = (step.eligible_user_ids | self._tp_system_monitors()) - actor - target_user
            if peer_admins:
                self._tp_notify_internal(
                    peer_admins,
                    _('Đã duyệt yêu cầu đổi mật khẩu'),
                    completion_note,
                    event_type='monitor_result',
                )
            self._tp_push_request_bus(
                step.eligible_user_ids | self._tp_system_monitors() | target_user | actor,
                'approved',
            )

        return {
            'ok': True,
            'id': self.id,
            'code': self.code,
            'target_login': target_user.login,
            'approval_state': 'approved',
            'mode': 'user_desired_approved',
        }

    @check_identity
    def _prepare_password_reset_checked(self):
        self.ensure_one()
        self.check_access('read')
        self._tp_assert_password_reset_actor(lock=True)
        if self.approval_state != 'pending':
            raise UserError(_('Phiếu yêu cầu này đã được xử lý trước đó. Vui lòng tải lại trang.'))
        detail = self._tp_password_reset_detail_payload()
        return {
            'type': 'ir.actions.client',
            'tag': 'tp_request.password_reset_dialog',
            'params': {
                'requestId': self.id,
                'requestCode': self.code,
                'version': self.version,
                'targetLogin': detail['target_login'],
                'employeeName': detail['employee_name'],
                'employeeCode': detail['employee_code'],
                'unitDept': detail['unit_dept_label'],
                'jobTitle': detail['job_title'],
                'contactInfo': detail['contact_info'],
                'minLength': detail['min_length'],
            },
        }

    def action_complete_password_reset(self, new_password, confirm_password, expected_version=None):
        """Atomically reset target user's password, revoke old sessions, write audit, and complete tp.request."""
        self.ensure_one()
        self.check_access('read')
        if self.handler_kind != 'password_reset':
            raise UserError(_('Thao tác này chỉ áp dụng cho phiếu Yêu cầu cấp lại mật khẩu.'))

        self._tp_lock_with_corrections()
        if expected_version is not None and self.version != int(expected_version):
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Hồ sơ đã thay đổi trước thao tác này. Vui lòng tải lại.'))

        if self.approval_state != 'pending' or not self.current_step_id or self.current_step_id.state != 'pending':
            decided_msg = self._tp_already_decided_message()
            raise UserError(decided_msg or _('Phiếu yêu cầu cấp lại mật khẩu đã được xử lý trước đó.'))

        actor, target_user = self._tp_assert_password_reset_actor(lock=True)

        # Enforce recent identity verification (600s TTL) on HTTP sessions
        if request and request.session.get('identity-check-last', 0) <= time.time() - 600:
            raise UserError(_(
                'Phiên xác thực quản trị viên đã hết hạn (quá 10 phút). '
                'Vui lòng đóng hộp thoại và bấm lại "Đặt lại mật khẩu & Hoàn tất" để xác minh danh tính.',
            ))

        # Strict password input validation (never log or persist plaintext password!)
        if not isinstance(new_password, str) or not new_password or not new_password.strip():
            raise ValidationError(_('Vui lòng nhập mật khẩu mới.'))
        if new_password != new_password.strip():
            raise ValidationError(_('Mật khẩu mới không được bắt đầu hoặc kết thúc bằng khoảng trắng.'))
        if not isinstance(confirm_password, str) or new_password != confirm_password:
            raise ValidationError(_('Hai lần nhập mật khẩu mới chưa khớp nhau. Vui lòng kiểm tra lại.'))
        min_length = max(
            8,
            self.env['ir.config_parameter'].sudo().get_int('auth_password_policy.minlength') or 8,
        )
        if len(new_password) < min_length:
            raise ValidationError(_('Mật khẩu mới phải có tối thiểu %s ký tự.', min_length))
        target_user._tp_validate_password_strength(new_password, login=target_user.login)

        now = fields.Datetime.now()
        step = self.current_step_id
        target_emp = self.requester_employee_id.sudo() or self._tp_own_employee(target_user, self.company_id)

        with self.env.cr.savepoint():
            # 1. Lock target user row & update password through protected _change_password
            self.env.cr.execute('SELECT id FROM res_users WHERE id = %s FOR UPDATE', [target_user.id])
            target_user.invalidate_recordset(['active', 'login', 'tp_hr_locked', 'tp_lock_revision'])
            if not target_user.active or getattr(target_user, 'tp_hr_locked', False):
                raise UserError(_('Tài khoản mục tiêu đã bị khóa hoặc ngừng hoạt động; không thể đặt lại mật khẩu.'))

            target_user.with_user(actor.id).with_context(
                _tp_skip_profile_audit=_SKIP_PROFILE_AUDIT,
                _tp_skip_security_email=_SKIP_SECURITY_EMAIL,
            )._change_password(new_password)

            # 2. Invalidate all existing sessions & bump lock revision so old cookies stop immediately
            if hasattr(target_user, '_tp_invalidate_user_sessions'):
                target_user._tp_invalidate_user_sessions()

            # 3. Record immutable HR audit row (strictly NO password value!)
            audit_reason = _('Đặt lại mật khẩu theo phiếu yêu cầu %(code)s', code=self.code)
            self.env['tp.hr.employee.audit']._tp_record([{
                'action': 'password_reset',
                'employee_ref': target_emp.id if target_emp else 0,
                'employee_name': (target_emp.name if target_emp else target_user.name) or '',
                'employee_code': (target_emp.tp_employee_code or '') if target_emp else '',
                'company_id': (target_emp.company_id or self.company_id).id,
                'actor_id': actor.id,
                'actor_name': actor.name,
                'request_id': f'PWD-RESET-{self.code}',
                'account_action': 'kept',
                'account_ref': target_user.id,
                'account_login': target_user.login,
                'reason': audit_reason,
                'snapshot': {
                    'request_id': self.id,
                    'request_code': self.code,
                    'user_id': target_user.id,
                    'login': target_user.login,
                    'actor_id': actor.id,
                    'actor_name': actor.name,
                    'reset_at': fields.Datetime.to_string(now),
                },
            }])
            if target_emp:
                target_emp.sudo().with_context(
                    mail_notify_noemail=True,
                    mail_post_autofollow=False,
                ).message_post(
                    body=_(
                        'Quản trị viên %(actor)s đã đặt lại mật khẩu tài khoản %(login)s theo phiếu %(code)s.',
                        actor=actor.name,
                        login=target_user.login,
                        code=self.code,
                    ),
                )

            # 4. Complete approval step & request record atomically
            completion_note = _(
                'Quản trị viên %(actor)s đã đặt lại mật khẩu cho tài khoản %(login)s.',
                actor=actor.name,
                login=target_user.login,
            )
            self._tp_record_actor_decision(step, actor, 'approved', completion_note, 'assignee', now)
            self._tp_skip_pending_decisions(step, exclude_user=actor)
            internal(step).write({
                'state': 'approved',
                'decided_by_id': actor.id,
                'decided_at': now,
                'decision_note': completion_note,
                'decision_mode': 'assignee',
            })
            self._tp_finish_step_for_others(step, actor)

            internal(self).write({
                'approval_state': 'approved',
                'execution_state': 'not_applicable',
                'approved_at': now,
                'completed_at': now,
                'version': self.version + 1,
                'due_at': False,
                'overdue_notified_at': False,
                'current_step_id': False,
                'current_approver_ids': [Command.clear()],
                'route_needs_review': False,
                'routing_alert_at': False,
                'pwd_reset_completed_by_id': actor.id,
                'pwd_reset_completed_at': now,
                'pwd_reset_desired_hash': False,
            })

            self._tp_record_history(
                'password_reset_done',
                state_before='pending',
                state_after='approved',
                step_name=step.name,
                note=completion_note,
                actor=actor,
            )

            # 5. Internal notifications & realtime bus push (0 SMTP mail)
            self._tp_notify_internal(
                target_user,
                _('Mật khẩu đăng nhập đã được cấp lại'),
                completion_note,
                event_type='approved',
            )
            peer_admins = (step.eligible_user_ids | self._tp_system_monitors()) - actor - target_user
            if peer_admins:
                self._tp_notify_internal(
                    peer_admins,
                    _('Đã hoàn tất yêu cầu cấp lại mật khẩu'),
                    completion_note,
                    event_type='monitor_result',
                )
            self._tp_push_request_bus(
                step.eligible_user_ids | self._tp_system_monitors() | target_user | actor,
                'approved',
            )

        return {
            'ok': True,
            'id': self.id,
            'code': self.code,
            'target_login': target_user.login,
            'approval_state': 'approved',
        }

    # ------------------------------------------------------------------
    # Lock down inapplicable generic workflow actions for password_reset
    # ------------------------------------------------------------------
    def _tp_invalidation_block_reason(self):
        if self.handler_kind == 'password_reset':
            return _('Phiếu yêu cầu cấp lại mật khẩu đã thực thi không hỗ trợ vô hiệu lực.')
        return super()._tp_invalidation_block_reason()

    def action_return(self, reason, expected_version=None, intervene=False):
        if self.handler_kind == 'password_reset':
            raise UserError(_('Phiếu Yêu cầu cấp lại mật khẩu không hỗ trợ trả lại bổ sung.'))
        return super().action_return(reason, expected_version=expected_version, intervene=intervene)

    def action_forward(self, user_ids, note='', approve=False, expected_version=None, intervene=False):
        if self.handler_kind == 'password_reset':
            raise UserError(_('Phiếu Yêu cầu cấp lại mật khẩu chỉ do Admin hệ thống xử lý, không chuyển tiếp.'))
        return super().action_forward(user_ids, note=note, approve=approve, expected_version=expected_version, intervene=intervene)

    def action_escalate_to_admin(self, admin_user_ids=None, system_admin=False, note='', expected_version=None):
        if self.handler_kind == 'password_reset':
            raise UserError(_('Phiếu Yêu cầu cấp lại mật khẩu đã ở tuyến Admin hệ thống.'))
        return super().action_escalate_to_admin(
            admin_user_ids=admin_user_ids, system_admin=system_admin, note=note, expected_version=expected_version,
        )

    def action_update_followers(self, follower_user_ids):
        if self.handler_kind == 'password_reset':
            raise AccessError(_('Không được thêm người theo dõi vào phiếu Yêu cầu cấp lại mật khẩu.'))
        return super().action_update_followers(follower_user_ids)

    def action_transfer_approver(self, new_user_ids, reason, expected_version=None):
        if self.handler_kind == 'password_reset':
            raise UserError(_('Phiếu Yêu cầu cấp lại mật khẩu luôn do Admin hệ thống trực tiếp xử lý.'))
        return super().action_transfer_approver(new_user_ids, reason, expected_version=expected_version)

    def action_withdraw(self, reason='', expected_version=None):
        if self.handler_kind == 'password_reset':
            raise UserError(_('Phiếu Yêu cầu cấp lại mật khẩu không hỗ trợ rút / hủy bởi người gửi.'))
        return super().action_withdraw(reason=reason, expected_version=expected_version)

    def action_reject(self, reason, expected_version=None, intervene=False):
        res = super().action_reject(reason, expected_version=expected_version, intervene=intervene)
        if self.handler_kind == 'password_reset' and self.sudo().pwd_reset_desired_hash:
            internal(self).write({'pwd_reset_desired_hash': False})
        return res

    # ------------------------------------------------------------------
    # Detail Payload Enrichment
    # ------------------------------------------------------------------
    def _tp_password_reset_detail_payload(self):
        self.ensure_one()
        if self.handler_kind != 'password_reset':
            return None
        target = self.requester_user_id.sudo().with_context(active_test=False)
        emp = self.requester_employee_id.sudo() or self._tp_own_employee(target, self.company_id)
        dept = (emp.department_id if emp else False) or self.department_id.sudo()
        if emp and getattr(emp, 'tp_subsidiary_id', False):
            unit_name = emp.tp_subsidiary_id.name or ''
        else:
            unit_name = mother_company_short_name(self.company_id)
        dept_name = ''
        if dept:
            dept_name = dept.tp_qualified_name() if hasattr(dept, 'tp_qualified_name') else (dept.name or '')
        unit_dept_label = (
            dept_name
            if (dept_name and unit_name and dept_name.startswith(unit_name))
            else ' · '.join(x for x in (unit_name, dept_name) if x)
        )
        job_title = ''
        if emp:
            job_title = (emp.job_title or '').strip() or (emp.job_id.name if emp.job_id else '') or ''
        min_length = max(
            8,
            self.env['ir.config_parameter'].sudo().get_int('auth_password_policy.minlength') or 8,
        )
        return {
            'target_user_id': target.id,
            'target_login': self.pwd_reset_target_login or target.login or '',
            'target_active': bool(target.active and not getattr(target, 'tp_hr_locked', False)),
            'employee_name': (emp.name if emp else '') or self.requester_name_snap or target.name or '',
            'employee_code': (emp.tp_employee_code if emp else '') or self.requester_code_snap or '',
            'unit_name': unit_name,
            'department_name': dept_name or self.department_name_snap or '',
            'unit_dept_label': unit_dept_label or self.department_name_snap or unit_name,
            'job_title': job_title,
            'contact_info': self.pwd_reset_contact_info or '',
            'note': self.pwd_reset_note or '',
            'requested_at': format_dt_local(self.submitted_at or self.create_date),
            'last_requested_at': format_dt_local(self.pwd_reset_last_requested_at or self.submitted_at),
            'reminder_count': int(self.pwd_reset_reminder_count or 0),
            'completed_by': self.pwd_reset_completed_by_id.sudo().name if self.pwd_reset_completed_by_id else '',
            'completed_at': format_dt_local(self.pwd_reset_completed_at),
            'has_desired_password': bool(self.sudo().pwd_reset_desired_hash),
            'min_length': min_length,
        }

    @api.model
    def tp_detail_data(self, request_id):
        res = super().tp_detail_data(request_id)
        rec = self.browse(int(request_id or 0)).exists()
        if not rec or rec.handler_kind != 'password_reset':
            res['password_reset'] = None
            res.setdefault('permissions', {})['can_reset_password'] = False
            res.setdefault('permissions', {})['can_approve_desired_password'] = False
            return res

        user = self.env.user
        is_owner = rec.requester_user_id.id == user.id
        can_reset = bool(
            rec.approval_state == 'pending'
            and not is_owner
            and rec._tp_can_actor_reset_target_password(actor=user, lock=False),
        )
        has_desired = bool(rec.sudo().pwd_reset_desired_hash)
        res['password_reset'] = rec._tp_password_reset_detail_payload()
        perms = dict(res.get('permissions') or {})
        perms.update({
            'can_reset_password': can_reset,
            'can_approve_desired_password': bool(can_reset and has_desired),
            'can_approve': False,
            'can_return': False,
            'can_reject': can_reset,
            'can_forward': False,
            'can_escalate': False,
            'can_intervene': False,
            'can_intervene_return': False,
            'can_intervene_reject': False,
            'can_transfer': False,
            'can_edit_followers': False,
            'can_edit': False,
            'can_submit': False,
            'can_withdraw': False,
            'can_clone': False,
            'can_recall_to_draft': False,
            'can_duplicate': False,
            'can_invalidate': False,
            'can_create_task': False,
            'can_upload_attachment': False,
            'can_nudge': False,
        })
        res['permissions'] = perms
        return res


class ResUsersPasswordResetNoMail(models.Model):
    _inherit = 'res.users'

    def _notify_security_setting_update(self, subject, content, mail_values=None, **kwargs):
        if self.env.context.get('_tp_skip_security_email') is _SKIP_SECURITY_EMAIL:
            return self.env['mail.mail']
        return super()._notify_security_setting_update(
            subject, content, mail_values=mail_values, **kwargs,
        )
