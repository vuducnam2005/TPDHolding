"""Backend enforcement of DEC-054 (Original-Admin-only admin provisioning & security boundaries)
and preservation of HR-DELEGATE-FIX-001 field-group privacy for non-HR users.

- Granted Full Administrators operate across all departments and business modules with full native
  admin rights, EXCEPT they cannot grant/revoke admin rights, tamper with Original Administrators
  or other Administrators, alter protected admin/security groups, or bypass DEC-054 via technical
  code/ACL/module/XMLID vectors — even when entering through `.sudo()`, import, copy, or defaults.
- System always preserves at least one active Original Administrator.
"""
import base64
import contextlib
from datetime import timedelta
import hashlib
from typing import Any

from odoo import SUPERUSER_ID, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain
from odoo.http import request

from .delegation import (
    _ADMIN_PROVISION,
    _MIGRATE,
    LOCK_NAMESPACE,
    _system_protected_users,
)
from odoo.addons.tp_hr_workspace.models.audit_cleanup import _HIDE
from odoo.addons.tp_hr_workspace.models.identity import _ENTI_IMAGE_SYNC
from odoo.addons.tp_hr_workspace.models.my_profile import (
    SELF_EDITABLE_MANY2ONE_FIELDS,
    SELF_EDITABLE_SCALAR_FIELDS,
)

# Retained sentinels imported by HR/adapter modules.
_ACCOUNT = object()
_PROFILE = object()
_PROFILE_CREATE = object()
_SETTINGS_EXEC = object()
_MFA_COUNTER = object()
_SKIP_PROFILE_AUDIT = object()

_SELF_FIELDS = set(SELF_EDITABLE_SCALAR_FIELDS) | set(SELF_EDITABLE_MANY2ONE_FIELDS)
_VERSION_EDIT_STAMPS = frozenset({'last_modified_date', 'last_modified_uid'})
_LEDGER_GROUP_XMLIDS = (
    'tp_admin_delegation.group_supreme_admin',
    'tp_admin_delegation.group_original_admin',
    'tp_admin_delegation.group_full_admin',
)
_PROTECTED_ADMIN_GROUP_XMLIDS = (
    'tp_admin_delegation.group_supreme_admin',
    'tp_admin_delegation.group_original_admin',
    'tp_admin_delegation.group_full_admin',
    'base.group_system',
    'base.group_erp_manager',
)
_SENSITIVE_PARAM_EXACT = frozenset({
    'database.secret',
    'web.base.url',
    'web.base.url.freeze',
    'auth_signup.allow_uninvited',
    'auth_signup.invitation_scope',
    'auth_signup.reset_password',
    'base.login_cooldown_after',
    'base.login_cooldown_duration',
})
_SENSITIVE_PARAM_PREFIXES = (
    'tp_admin',
    'tp_ai',
    'tp_release.',
    'tp_hr_attendance.enti_password',
    'tp_hr_attendance.enti_app_key',
    'tp_hr_attendance.enti_token',
    'tp_hr_attendance.enti_secret',
    'tp_hr_attendance.gateway_',
    'tp_hr_attendance.face_secret',
    'tp_hr_attendance.test_gateway_',
)
_SECRET_VALUE_PARAM_EXACT = frozenset({
    'database.secret',
})
_SECRET_VALUE_PARAM_PREFIXES = (
    'tp_ai.api_key',
    'tp_ai.secret',
    'tp_hr_attendance.enti_password',
    'tp_hr_attendance.enti_app_key',
    'tp_hr_attendance.enti_token',
    'tp_hr_attendance.enti_secret',
    'tp_hr_attendance.gateway_secret',
    'tp_hr_attendance.gateway_token',
    'tp_hr_attendance.face_secret',
)
_SENSITIVE_XMLID_MODELS = frozenset({
    'res.users',
    'res.groups',
    'res.groups.privilege',
    'ir.access',
    'ir.actions.server',
    'ir.cron',
    'ir.module.module',
    'ir.ui.view',
    'ir.ui.menu',
    'tp.admin.delegation',
})


def account_actor_uid(env):
    """sudo/context must never replace the authenticated HTTP actor."""
    if request and request.session and request.session.uid:
        return request.session.uid
    return env.uid


def _is_trusted_supreme_or_cli(env):
    actor_uid = account_actor_uid(env)
    if actor_uid == SUPERUSER_ID and not request:
        return True  # Module loader / server-side CLI, not an administrator identity.
    caller = env['res.users'].sudo().with_context(active_test=False).browse(actor_uid)
    return bool(caller.exists() and caller._tp_is_supreme_admin())


def _is_trusted_original_or_cli(env):
    actor_uid = account_actor_uid(env)
    if actor_uid == SUPERUSER_ID and not request:
        return True  # Module loader / server-side CLI, not an administrator identity.
    caller = env['res.users'].sudo().with_context(active_test=False).browse(actor_uid)
    return bool(caller.exists() and caller._tp_is_original_admin())


def account_target_kind(user):
    user.ensure_one()
    user = user.sudo().with_context(active_test=False)
    if _is_protected_original_target(user):
        return 'supreme_admin'
    orig_group = user.env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
    if user._tp_has_live_admin_grant(level='system_admin') or (orig_group and orig_group.sudo() in user.all_group_ids):
        return 'system_admin'
    full_group = user.env.ref('tp_admin_delegation.group_full_admin', raise_if_not_found=False)
    if user._tp_has_live_admin_grant(level='admin') or (full_group and full_group.sudo() in user.all_group_ids):
        return 'granted_admin'
    return 'employee'


def can_manage_account_target(env, user, allow_self=False):
    """Shared account/profile boundary; callers must also check business capability."""
    kind = account_target_kind(user)
    if _is_trusted_supreme_or_cli(env):
        return True
    if kind == 'supreme_admin':
        return False
    if _is_trusted_original_or_cli(env):
        return True
    if user.id == account_actor_uid(env):
        return bool(allow_self and kind in ('granted_admin', 'employee'))
    return kind == 'employee'


def _lock_account_targets(env, users):
    """Serialize identity writes with grants without changing the session revision."""
    if env.cr.readonly or not users:
        return
    users = users.sudo().with_context(active_test=False).sorted('id')
    for user in users:
        env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [LOCK_NAMESPACE, user.id])
    env.cr.execute('SELECT id FROM res_users WHERE id IN %s ORDER BY id FOR UPDATE', [tuple(users.ids)])
    users.invalidate_recordset(['active', 'share', 'company_ids', 'group_ids', 'all_group_ids'])


def assert_can_manage_account_targets(env, users, allow_self=False):
    _lock_account_targets(env, users)
    for user in users.sudo().with_context(active_test=False):
        if not can_manage_account_target(env, user, allow_self=allow_self):
            if account_target_kind(user) == 'supreme_admin':
                raise AccessError(env._(
                    'Tài khoản Admin hệ thống tối cao được bảo vệ; chỉ Admin hệ thống tối cao được thay đổi.',
                ))
            raise AccessError(env._(
                'Không có quyền thay đổi tài khoản hoặc hồ sơ của quản trị viên này.',
            ))


def _require_original_admin(env, message=None):
    if not _is_trusted_original_or_cli(env):
        raise AccessError(
            message
            or env._('Thao tác quản trị bảo mật/cấp quyền quản trị này chỉ dành cho Admin hệ thống.'),
        )


def _require_supreme_admin(env, message=None):
    if not _is_trusted_supreme_or_cli(env):
        raise AccessError(
            message
            or env._('Thao tác này chỉ dành cho Admin hệ thống tối cao.'),
        )


def _ledger_groups(env):
    groups = env['res.groups'].sudo().browse()
    for xmlid in _LEDGER_GROUP_XMLIDS:
        grp = env.ref(xmlid, raise_if_not_found=False)
        if grp and grp._name == 'res.groups':
            groups |= grp.sudo()
    return groups


def _protected_admin_groups(env):
    """Every group that directly is, or transitively implies, any system/admin authority."""
    anchors = env['res.groups'].sudo().browse()
    for xmlid in _PROTECTED_ADMIN_GROUP_XMLIDS:
        grp = env.ref(xmlid, raise_if_not_found=False)
        if grp and grp._name == 'res.groups':
            anchors |= grp.sudo()
    if not anchors:
        return anchors
    all_groups = env['res.groups'].sudo().search([])
    return all_groups.filtered(lambda g: bool(g.all_implied_ids & anchors))


def _is_protected_original_target(user):
    """True only for Supreme System Admin targets (`base.user_root`, `base.user_admin`, `group_supreme_admin`)."""
    user = user.sudo().with_context(active_test=False)
    if not user:
        return False
    for xmlid in ('base.user_root', 'base.user_admin'):
        ref = user.env.ref(xmlid, raise_if_not_found=False)
        if ref and ref.id == user.id:
            return True
    supreme_group = user.env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
    if supreme_group and supreme_group.sudo() in user.all_group_ids and not user._tp_has_live_admin_grant():
        return True
    return user._tp_is_supreme_admin()


def _assert_at_least_one_original_admin(env):
    """Prevent locking, archiving, deleting, or stripping the last active System Admin or Supreme Admin."""
    orig_group = env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
    group_system = env.ref('base.group_system', raise_if_not_found=False)
    supreme_group = env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
    if not orig_group or not group_system:
        return
    env.flush_all()
    candidates = env['res.users'].sudo().search([
        ('active', '=', True),
        ('share', '=', False),
        ('tp_hr_locked', '=', False),
    ])
    live_originals = [u for u in candidates if u._tp_is_original_admin()]
    if not live_originals:
        raise UserError(env._('Hệ thống phải luôn giữ ít nhất một Admin hệ thống đang hoạt động.'))
    if supreme_group and env['res.users'].sudo().with_context(active_test=False).search_count([
        ('all_group_ids', 'in', supreme_group.ids),
    ]):
        live_supremes = [u for u in live_originals if u._tp_is_supreme_admin()]
        if not live_supremes:
            raise UserError(env._('Hệ thống phải luôn giữ ít nhất một Admin hệ thống tối cao đang hoạt động.'))


def delegate_actor(env, lock=False):
    """Compatibility helper: limited-department delegation is retired; returns False."""
    return False


def deny_authority(env):
    """Enforce Original-Admin-only boundary for security/provisioning mutations."""
    _require_original_admin(env)


def lock_scope_users(env, users):
    for user in users.sudo().sorted('id'):
        if not env.cr.readonly:
            user._tp_admin_lock(exclusive=True)


def lock_live_delegates(env):
    if env.cr.readonly:
        return
    env.cr.execute("SELECT DISTINCT user_id FROM tp_uy_quyen_quan_tri WHERE state='active' ORDER BY user_id")
    lock_scope_users(env, env['res.users'].browse([row[0] for row in env.cr.fetchall()]))


class ProtectedUser(models.Model):
    _inherit = 'res.users'

    def _tp_can_manage_account_target(self, allow_self=False):
        self.ensure_one()
        return can_manage_account_target(self.env, self, allow_self=allow_self)

    def _tp_admin_group_state(self, protected_groups):
        u = self.sudo().with_context(active_test=False)
        return (
            frozenset((u.group_ids & protected_groups).ids),
            frozenset((u.all_group_ids & protected_groups).ids),
        )

    @api.model_create_multi
    def create(self, vals_list):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        if not trusted or not supreme_trusted:
            for vals in vals_list:
                _assert_profile_commands(self.env, vals)
                partner_id = vals.get('partner_id', self.env.context.get('default_partner_id'))
                if partner_id:
                    self.env['res.partner'].browse(partner_id)._tp_check_partner_admin_boundary(vals=vals)
        users = super().create(vals_list)
        if not trusted:
            protected_groups = _protected_admin_groups(self.env)
            for user in users.sudo().with_context(active_test=False):
                direct_adm, eff_adm = user._tp_admin_group_state(protected_groups)
                if direct_adm or eff_adm:
                    raise AccessError(self.env._(
                        'Chỉ Admin hệ thống được tạo tài khoản có quyền quản trị hệ thống.',
                    ))
        elif (self.env.context.get('_tp_admin_provision') is not _ADMIN_PROVISION
              and self.env.context.get('_tp_admin_migrate') is not _MIGRATE):
            supreme_group = self.env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
            ledger_groups = _ledger_groups(self.env)
            for user in users.sudo().with_context(active_test=False):
                if supreme_group and supreme_group.sudo() in user.all_group_ids and not (
                    account_actor_uid(self.env) == SUPERUSER_ID and not request
                ):
                    raise AccessError(self.env._('Không được tạo tài khoản có nhóm Admin hệ thống tối cao qua RPC.'))
                if not supreme_trusted:
                    direct_ledger, eff_ledger = user._tp_admin_group_state(ledger_groups)
                    if direct_ledger or eff_ledger:
                        raise AccessError(self.env._(
                            'Vui lòng dùng chức năng "Cấp / Thay đổi quyền quản trị" để cấp Admin hoặc Admin hệ thống.',
                        ))
        return users

    def write(self, vals):
        if not self:
            return super().write(vals)
        # The public MFA route writes the counter only AFTER native OTP verification.
        # An object sentinel cannot be forged through JSON/RPC context.
        if (set(vals) == {'totp_last_counter'} and self.env.context.get('_tp_native_mfa') is _MFA_COUNTER
                and request and not request.session.uid and self.ids == [request.session.get('pre_uid')]):
            return super().write(vals)
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        is_cli = account_actor_uid(self.env) == SUPERUSER_ID and not request
        is_migrate = self.env.context.get('_tp_admin_migrate') is _MIGRATE
        is_provision = self.env.context.get('_tp_admin_provision') is _ADMIN_PROVISION
        protected_groups = _protected_admin_groups(self.env)
        ledger_groups = _ledger_groups(self.env)
        supreme_group = self.env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
        targets = self.sudo().with_context(active_test=False)

        _lock_account_targets(self.env, targets)
        touches_orig = any(_is_protected_original_target(u) or u._tp_is_original_admin() for u in targets)
        if touches_orig and not self.env.cr.readonly:
            self.env.cr.execute(
                'SELECT id FROM res_users WHERE id IN %s ORDER BY id FOR UPDATE',
                [tuple(sorted(targets.ids))],
            )

        if not supreme_trusted:
            for target in targets:
                if _is_protected_original_target(target):
                    raise AccessError(self.env._(
                        'Tài khoản Admin hệ thống tối cao được bảo vệ; chỉ Admin hệ thống tối cao được thay đổi.',
                    ))

        if not trusted:
            for target in targets:
                # Another administrator (peer Admin or System Admin) cannot be locked, edited,
                # or have credentials/groups altered by a regular Admin or employee.
                if target.id == account_actor_uid(self.env) and account_target_kind(target) == 'granted_admin':
                    allowed = {'email', 'phone', 'mobile', 'lang', 'tz', 'signature', 'password', 'new_password',
                               'image_1920', 'image_1024', 'image_512', 'image_256', 'image_128',
                               'totp_secret', 'totp_last_counter', 'totp_trusted_device_ids', 'auth_passkey_key_ids'}
                    if set(vals) - allowed:
                        raise AccessError(self.env._('Tài khoản của mình chỉ được sửa qua chức năng cá nhân được phép.'))
                _dir, eff = target._tp_admin_group_state(protected_groups)
                if target.id != account_actor_uid(self.env) and (
                    eff or account_target_kind(target) in ('granted_admin', 'system_admin', 'supreme_admin')
                ):
                    raise AccessError(self.env._(
                        'Chỉ Admin hệ thống được thay đổi tài khoản hoặc hồ sơ của quản trị viên khác.',
                    ))

        if not supreme_trusted:
            _assert_profile_commands(self.env, vals)
        if not supreme_trusted and vals.get('partner_id'):
            self.env['res.partner'].browse(vals['partner_id'])._tp_check_partner_admin_boundary(vals=vals)
        with _profile_audit_write_scope(self):
            audit_before = _profile_audit_snapshot(self, vals)
            before_states = {u.id: u._tp_admin_group_state(protected_groups) for u in targets}
            before_ledger_states = {u.id: u._tp_admin_group_state(ledger_groups) for u in targets}
            before_supreme = {
                u.id: bool(supreme_group and supreme_group.sudo() in u.all_group_ids)
                for u in targets
            }
            res = super().write(vals)

            if not trusted:
                protected_after = _protected_admin_groups(self.env)
                for target in targets:
                    target.invalidate_recordset(['group_ids', 'all_group_ids', 'role'])
                    after_state = target._tp_admin_group_state(protected_after)
                    if after_state != before_states[target.id]:
                        raise AccessError(self.env._(
                            'Chỉ Admin hệ thống được cấp hoặc thu hồi quyền quản trị hệ thống.',
                        ))
            elif not is_cli and not is_migrate:
                for target in targets:
                    target.invalidate_recordset(['group_ids', 'all_group_ids', 'role'])
                    after_supreme = bool(supreme_group and supreme_group.sudo() in target.all_group_ids)
                    if after_supreme != before_supreme[target.id]:
                        raise AccessError(self.env._(
                            'Nhóm Admin hệ thống tối cao không được cấp hoặc gỡ qua thao tác sửa tài khoản.',
                        ))
                    if not supreme_trusted and not is_provision:
                        if target._tp_admin_group_state(ledger_groups) != before_ledger_states[target.id]:
                            raise AccessError(self.env._(
                                'Vui lòng dùng chức năng "Cấp / Thay đổi quyền quản trị" để thay đổi cấp Admin / Admin hệ thống.',
                            ))

            if touches_orig or ('active' in vals or 'tp_hr_locked' in vals or 'group_ids' in vals or 'role' in vals
                                or any(k.startswith(('in_group_', 'sel_groups_')) for k in vals)):
                _assert_at_least_one_original_admin(self.env)

            _record_profile_audit(self, vals, audit_before)
            return res

    def unlink(self):
        targets = self.sudo().with_context(active_test=False)
        protected_users = _system_protected_users(self.env)
        if any(_is_protected_original_target(u) or u in protected_users for u in targets):
            raise AccessError(self.env._('Không được xóa tài khoản hệ thống hoặc Admin hệ thống tối cao.'))
        if not _is_trusted_supreme_or_cli(self.env) and any(u.id == account_actor_uid(self.env) for u in targets):
            raise AccessError(self.env._('Không được tự xóa tài khoản của chính mình.'))
        if not _is_trusted_original_or_cli(self.env):
            protected_groups = _protected_admin_groups(self.env)
            if any((account_target_kind(u) != 'employee' or bool(u.all_group_ids & protected_groups)) for u in targets):
                raise AccessError(self.env._('Chỉ Admin hệ thống được xóa hoặc gỡ tài khoản quản trị viên.'))
        res = super().unlink()
        _assert_at_least_one_original_admin(self.env)
        return res

    def _change_password(self, new_passwd):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        protected_groups = _protected_admin_groups(self.env)
        for target in self.sudo().with_context(active_test=False):
            if target.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(target):
                raise AccessError(self.env._('Tài khoản Admin hệ thống tối cao được bảo vệ; không được đổi mật khẩu.'))
            if not trusted and (account_target_kind(target) != 'employee' or bool(target.all_group_ids & protected_groups)):
                raise AccessError(self.env._('Không được đổi mật khẩu của Admin hoặc Admin hệ thống khác.'))
        return super()._change_password(new_passwd)

    def action_reset_password(self):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        protected_groups = _protected_admin_groups(self.env)
        for target in self.sudo().with_context(active_test=False):
            if target.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(target):
                raise AccessError(self.env._('Tài khoản Admin hệ thống tối cao được bảo vệ; không được đặt lại mật khẩu.'))
            if not trusted and (account_target_kind(target) != 'employee' or bool(target.all_group_ids & protected_groups)):
                raise AccessError(self.env._('Không được đặt lại mật khẩu của Admin hoặc Admin hệ thống khác.'))
        return super().action_reset_password()

    def get_reset_password_link(self):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        protected_groups = _protected_admin_groups(self.env)
        for target in self.sudo().with_context(active_test=False):
            if target.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(target):
                raise AccessError(self.env._('Tài khoản Admin hệ thống tối cao được bảo vệ; không được lấy liên kết đặt lại mật khẩu.'))
            if not trusted and (account_target_kind(target) != 'employee' or bool(target.all_group_ids & protected_groups)):
                raise AccessError(self.env._('Không được lấy liên kết đặt lại mật khẩu của Admin hoặc Admin hệ thống khác.'))
        return super().get_reset_password_link()


class ProtectedChangePasswordWizard(models.TransientModel):
    _inherit = 'change.password.wizard'

    def change_password_button(self):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        protected_groups = _protected_admin_groups(self.env)
        for line in self.sudo().user_ids:
            target = line.user_id
            if not target or target.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(target):
                raise AccessError(self.env._('Tài khoản Admin hệ thống tối cao được bảo vệ; không được đặt lại mật khẩu.'))
            if not trusted and (account_target_kind(target) != 'employee' or bool(target.all_group_ids & protected_groups)):
                raise AccessError(self.env._('Chỉ Admin hệ thống được đặt lại mật khẩu của tài khoản quản trị.'))
        return super().change_password_button()


class ProtectedChangePasswordUser(models.TransientModel):
    _inherit = 'change.password.user'

    def change_password_button(self):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        protected_groups = _protected_admin_groups(self.env)
        for line in self.sudo():
            target = line.user_id
            if not target or target.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(target):
                raise AccessError(self.env._('Tài khoản Admin hệ thống tối cao được bảo vệ; không được đặt lại mật khẩu.'))
            if not trusted and (account_target_kind(target) != 'employee' or bool(target.all_group_ids & protected_groups)):
                raise AccessError(self.env._('Chỉ Admin hệ thống được đặt lại mật khẩu của tài khoản quản trị.'))
        return super().change_password_button()


class ProtectedApiKeys(models.Model):
    _inherit = 'res.users.apikeys'

    def unlink(self):
        assert_can_manage_account_targets(self.env, self.sudo().user_id, allow_self=True)
        return super().unlink()

    def write(self, vals):
        assert_can_manage_account_targets(self.env, self.sudo().user_id, allow_self=True)
        if vals.get('user_id'):
            assert_can_manage_account_targets(self.env, self.env['res.users'].browse(vals['user_id']), allow_self=True)
        return super().write(vals)

    def _remove(self):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        for key in self.sudo():
            if key.user_id.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(key.user_id):
                raise AccessError(self.env._('Không được gỡ khóa API của Admin hệ thống tối cao.'))
            if not trusted and account_target_kind(key.user_id) != 'employee':
                raise AccessError(self.env._('Không được gỡ khóa API của quản trị viên.'))
        return super()._remove()


class ProtectedTotpDevice(models.Model):
    _inherit = 'auth_totp.device'

    def unlink(self):
        assert_can_manage_account_targets(self.env, self.sudo().user_id, allow_self=True)
        return super().unlink()

    def _remove(self):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        for dev in self.sudo():
            if dev.user_id.id == account_actor_uid(self.env):
                continue
            if not supreme_trusted and _is_protected_original_target(dev.user_id):
                raise AccessError(self.env._('Không được gỡ thiết bị xác thực của Admin hệ thống tối cao.'))
            if not trusted and account_target_kind(dev.user_id) != 'employee':
                raise AccessError(self.env._('Không được gỡ thiết bị xác thực của quản trị viên.'))
        return super()._remove()


class ProtectedGroups(models.Model):
    _inherit = 'res.groups'

    def _tp_group_security_snapshot(self):
        protected = _protected_admin_groups(self.env)
        full_group = self.env.ref('tp_admin_delegation.group_full_admin', raise_if_not_found=False)
        orig_group = self.env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
        supreme_group = self.env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
        return {
            'protected_ids': frozenset(protected.ids),
            'memberships': {g.id: frozenset(g.sudo().with_context(active_test=False).user_ids.ids) for g in protected},
            'full_implied': frozenset(full_group.sudo().implied_ids.ids) if full_group else frozenset(),
            'orig_implied': frozenset(orig_group.sudo().implied_ids.ids) if orig_group else frozenset(),
            'supreme_implied': frozenset(supreme_group.sudo().implied_ids.ids) if supreme_group else frozenset(),
        }

    @api.model_create_multi
    def create(self, vals_list):
        _require_original_admin(
            self.env,
            self.env._('Tạo nhóm quyền bảo mật mới chỉ dành cho Admin hệ thống.'),
        )
        return super().create(vals_list)

    def write(self, vals):
        trusted = _is_trusted_original_or_cli(self.env)
        supreme_trusted = _is_trusted_supreme_or_cli(self.env)
        is_cli = account_actor_uid(self.env) == SUPERUSER_ID and not request
        is_migrate = self.env.context.get('_tp_admin_migrate') is _MIGRATE
        is_provision = self.env.context.get('_tp_admin_provision') is _ADMIN_PROVISION
        supreme_group = self.env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
        ledger = _ledger_groups(self.env)

        if supreme_group and supreme_group.sudo() in self.sudo() and not (is_cli or is_migrate):
            raise AccessError(self.env._('Nhóm Admin hệ thống tối cao được bảo vệ; không được chỉnh sửa trực tiếp.'))

        if not trusted:
            protected = _protected_admin_groups(self.env)
            if self.sudo() & protected:
                raise AccessError(self.env._('Nhóm quyền quản trị hệ thống chỉ do Admin hệ thống thay đổi.'))
            if set(vals) - {'implied_ids'}:
                raise AccessError(self.env._('Sửa cấu trúc hoặc thành viên nhóm quyền chỉ dành cho Admin hệ thống.'))
            before = self._tp_group_security_snapshot()
            res = super().write(vals)
            self.env.flush_all()
            self.env.invalidate_all()
            after = self._tp_group_security_snapshot()
            if after != before:
                raise AccessError(self.env._('Không được thêm quyền quản trị hệ thống qua nhóm kế thừa.'))
            return res

        if not supreme_trusted and not (is_migrate or is_provision):
            if self.sudo() & ledger:
                raise AccessError(self.env._(
                    'Vui lòng dùng chức năng "Cấp / Thay đổi quyền quản trị" để thay đổi nhóm Admin / Admin hệ thống.',
                ))

        before_snap = self._tp_group_security_snapshot() if not is_cli and not is_migrate else None
        res = super().write(vals)
        if before_snap is not None:
            self.env.flush_all()
            self.env.invalidate_all()
            after_snap = self._tp_group_security_snapshot()
            for grp in ledger:
                if after_snap['memberships'].get(grp.id) != before_snap['memberships'].get(grp.id):
                    if not (supreme_trusted and grp != supreme_group.sudo()) and not is_provision:
                        raise AccessError(self.env._(
                            'Không được chỉnh sửa thành viên nhóm Admin hoặc Admin hệ thống tối cao trực tiếp.',
                        ))
        _assert_at_least_one_original_admin(self.env)
        return res

    def unlink(self):
        _require_original_admin(
            self.env,
            self.env._('Xóa nhóm quyền bảo mật chỉ dành cho Admin hệ thống.'),
        )
        for xmlid in _PROTECTED_ADMIN_GROUP_XMLIDS:
            grp = self.env.ref(xmlid, raise_if_not_found=False)
            if grp and grp in self:
                raise AccessError(self.env._('Không được xóa nhóm quyền quản trị cốt lõi của hệ thống.'))
        res = super().unlink()
        _assert_at_least_one_original_admin(self.env)
        return res


class ProtectedGroupsPrivilege(models.Model):
    _inherit = 'res.groups.privilege'

    @api.model_create_multi
    def create(self, vals_list):
        _require_original_admin(self.env)
        return super().create(vals_list)

    def write(self, vals):
        _require_original_admin(self.env)
        return super().write(vals)

    def unlink(self):
        _require_original_admin(self.env)
        return super().unlink()


class ProtectedEmployee(models.Model):
    _inherit = 'hr.employee'

    @api.model
    def _tp_self_service_fields(self):
        """Fields an account may change on its own employee record through a server-side path.

        Default: the "Thông tin cá nhân" allow-list. A module that adds its own self-service
        path (tp_hr_bank: own bank accounts) extends this set; that path still checks ownership.
        """
        # Native user preferences synchronise timezone to the linked employee.
        return _SELF_FIELDS | {'tz'}

    def _tp_assert_not_original_admin_employee(self, vals=None):
        if _is_trusted_supreme_or_cli(self.env):
            return
        assert_can_manage_account_targets(self.env, self.sudo().mapped('user_id'), allow_self=True)
        if vals:
            _assert_profile_links(self.env, vals)
        if _is_trusted_original_or_cli(self.env):
            return
        own = self.sudo().filtered(lambda emp: emp.user_id.id == account_actor_uid(self.env)
                                  and account_target_kind(emp.user_id) == 'granted_admin')
        if own and vals and set(vals) - self._tp_self_service_fields():
            raise AccessError(self.env._('Hồ sơ của mình chỉ được sửa thông tin cá nhân trong danh sách cho phép.'))

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            for vals in vals_list:
                _assert_profile_links(self.env, vals, defaults=True)
        # Preserve HR-DELEGATE-FIX-001: non-HR actors cannot inject restricted fields (e.g. mobile_phone)
        # via create values or default_* context even through sudo().
        if self.env.uid != SUPERUSER_ID and not self.env.user.has_group('hr.group_hr_user'):
            caller = self.sudo(False)
            for key, field in caller._fields.items():
                if f'default_{key}' in self.env.context and not caller._has_field_access(field, 'write'):
                    raise AccessError(self.env._('Không có quyền ghi trường nhân sự bị giới hạn.'))
            for vals in vals_list:
                for key in vals:
                    field = caller._fields.get(key)
                    if field and not caller._has_field_access(field, 'write'):
                        raise AccessError(self.env._('Không có quyền ghi trường nhân sự bị giới hạn.'))
        return super().create(vals_list)

    def write(self, vals):
        self._tp_assert_not_original_admin_employee(vals)
        # Preserve HR-DELEGATE-FIX-001: non-HR actors cannot write restricted fields on other employees,
        # while keeping self-service profile updates (`tp_save_my_profile`) intact.
        if self.env.uid != SUPERUSER_ID and not self.env.user.has_group('hr.group_hr_user'):
            own = self.sudo().filtered(lambda emp: emp.user_id.id == self.env.uid)
            if own and set(vals) - self._tp_self_service_fields():
                raise AccessError(self.env._('Hồ sơ của mình chỉ được sửa thông tin cá nhân trong danh sách cho phép.'))
            other = self.sudo() - own
            if other:
                caller = self.sudo(False)
                for key in vals:
                    field = caller._fields.get(key)
                    if field and not caller._has_field_access(field, 'write'):
                        raise AccessError(self.env._('Không có quyền ghi trường nhân sự bị giới hạn.'))
        with _profile_audit_write_scope(self):
            audit_before = _profile_audit_snapshot(self, vals)
            result = super().write(vals)
            _record_profile_audit(self, vals, audit_before)
            return result

    def unlink(self):
        assert_can_manage_account_targets(self.env, self.sudo().mapped('user_id'), allow_self=False)
        self._tp_assert_not_original_admin_employee()
        return super().unlink()

    def _tp_check_permanent_delete_rights(self):
        res = super()._tp_check_permanent_delete_rights()
        assert_can_manage_account_targets(
            self.env,
            self.sudo().with_context(active_test=False).mapped('user_id'),
            allow_self=True,
        )
        return res


def _users_touched_by_m2m_commands(env, commands, current_users):
    """Collect res.users records added or removed by M2M commands (e.g. hr.job.interviewer_ids)."""
    Users = env['res.users'].sudo().with_context(active_test=False)
    current = current_users.sudo().with_context(active_test=False)
    touched = Users.browse()
    for command in commands or ():
        if not isinstance(command, (list, tuple)) or not command:
            continue
        op = command[0]
        if op == 6:
            new_set = Users.browse(command[2] or [])
            touched |= (current - new_set) | (new_set - current)
        elif op == 5:
            touched |= current
        elif op in (2, 3, 4) and len(command) > 1 and command[1]:
            touched |= Users.browse(command[1])
    return touched


class ProtectedHrJob(models.Model):
    _inherit = 'hr.job'

    def write(self, vals):
        if self and not _is_trusted_supreme_or_cli(self.env):
            if 'employee_ids' in vals:
                _assert_profile_commands(self.env, vals)
            if 'interviewer_ids' in vals and 'interviewer_ids' in self._fields:
                touched = _users_touched_by_m2m_commands(
                    self.env,
                    vals.get('interviewer_ids'),
                    self.sudo().with_context(active_test=False).mapped('interviewer_ids'),
                )
                if touched:
                    assert_can_manage_account_targets(self.env, touched, allow_self=True)
        return super().write(vals)

    def unlink(self):
        if self and not _is_trusted_supreme_or_cli(self.env):
            linked_emps = self.env['hr.employee'].sudo().with_context(active_test=False).search([
                ('job_id', 'in', self.ids),
            ])
            linked_versions = self.env['hr.version'].sudo().with_context(active_test=False).search([
                ('job_id', 'in', self.ids),
            ])
            users = _users_for_employees(self.env, linked_emps | linked_versions.mapped('employee_id'))
            if users:
                assert_can_manage_account_targets(self.env, users, allow_self=False)
        return super().unlink()


class ProtectedHrDepartment(models.Model):
    _inherit = 'hr.department'

    def write(self, vals):
        if self and not _is_trusted_supreme_or_cli(self.env) and 'member_ids' in vals:
            _assert_profile_commands(self.env, {'employee_ids': vals.get('member_ids')})
        return super().write(vals)

    def unlink(self):
        if self and not _is_trusted_supreme_or_cli(self.env):
            linked_emps = self.env['hr.employee'].sudo().with_context(active_test=False).search([
                ('department_id', 'in', self.ids),
            ])
            linked_versions = self.env['hr.version'].sudo().with_context(active_test=False).search([
                ('department_id', 'in', self.ids),
            ])
            managers = self.sudo().with_context(active_test=False).mapped('manager_id')
            users = _users_for_employees(self.env, linked_emps | linked_versions.mapped('employee_id') | managers)
            if users:
                assert_can_manage_account_targets(self.env, users, allow_self=False)
        return super().unlink()


class ProtectedPartner(models.Model):
    _inherit = 'res.partner'

    def _tp_check_partner_admin_boundary(self, vals=None, unlink=False):
        if _is_trusted_supreme_or_cli(self.env):
            return
        if vals:
            _assert_profile_commands(self.env, vals)
        partners = self.sudo().with_context(active_test=False)
        users = partners.mapped('user_ids')
        employees = self.env['hr.employee'].sudo().with_context(active_test=False).search([
            ('work_contact_id', 'in', partners.ids),
        ])
        assert_can_manage_account_targets(self.env, users | employees.mapped('user_id'), allow_self=not unlink)
        if _is_trusted_original_or_cli(self.env):
            return
        own = (users | employees.mapped('user_id')).filtered(lambda u: u.id == account_actor_uid(self.env) and account_target_kind(u) == 'granted_admin')
        if own and vals:
            allowed = {'email', 'phone', 'mobile', 'lang', 'tz', 'image_1920', 'image_1024', 'image_512',
                       'image_256', 'image_128', 'signup_type', 'signup_token', 'signup_expiration'}
            if set(vals) - allowed:
                raise AccessError(self.env._('Thông tin của mình chỉ được sửa qua chức năng cá nhân được phép.'))
        if vals and vals.get('user_ids'):
            raise AccessError(self.env._('Không được đổi liên kết tài khoản đăng nhập trực tiếp từ liên hệ.'))

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_original_or_cli(self.env):
            for vals in vals_list:
                _assert_profile_commands(self.env, vals)
                if vals.get('user_ids') or self.env.context.get('default_user_ids'):
                    raise AccessError(self.env._('Không được đổi liên kết tài khoản đăng nhập trực tiếp từ liên hệ.'))
        return super().create(vals_list)

    def write(self, vals):
        self._tp_check_partner_admin_boundary(vals=vals, unlink=False)
        with _profile_audit_write_scope(self):
            audit_before = _profile_audit_snapshot(self, vals)
            result = super().write(vals)
            _record_profile_audit(self, vals, audit_before)
            return result

    def unlink(self):
        self._tp_check_partner_admin_boundary(unlink=True)
        return super().unlink()


_AUDIT_PROFILE_FIELDS = frozenset({
    'name', 'login', 'email', 'phone', 'mobile', 'work_email', 'work_phone', 'mobile_phone',
    'active', 'tp_hr_locked', 'partner_id', 'user_id', 'resource_id', 'employee_id',
    'work_contact_id', 'department_id', 'job_id', 'job_title', 'company_id', 'company_ids',
    'lang', 'tz', 'image_1920', 'image_1024', 'image_512', 'image_256', 'image_128',
})
_AUDIT_MODEL_PRIORITY = {
    'hr.employee': 5,
    'res.users': 4,
    'hr.version': 3,
    'resource.resource': 2,
    'res.partner': 1,
}
_BINARY_IMAGE_MAGIC = (b'\xff\xd8\xff', b'\x89PNG\r\n\x1a\n', b'GIF8', b'RIFF', b'<svg', b'<?xml')


def _image_audit_digest(val):
    if not val:
        return ''
    if hasattr(val, 'content'):
        raw = bytes(val.content or b'')
    elif hasattr(val, 'to_base64'):
        raw = val.to_base64()
        if isinstance(raw, str):
            raw = raw.encode('ascii', errors='ignore')
    elif isinstance(val, str):
        raw = val.encode('ascii', errors='ignore')
    else:
        raw = bytes(val)
    if not raw:
        return ''
    stripped = raw.lstrip()
    if not stripped.startswith(_BINARY_IMAGE_MAGIC):
        try:
            decoded = base64.b64decode(stripped, validate=True)
            if decoded:
                raw = decoded
        except Exception:
            pass
    return hashlib.sha256(raw).hexdigest()


def _audit_target_key(company_id, employee_ref, account_ref, fallback_key=''):
    if employee_ref:
        return (company_id, f'emp:{employee_ref}')
    if account_ref:
        return (company_id, f'usr:{account_ref}')
    return (company_id, fallback_key or 'other:0')


@contextlib.contextmanager
def _profile_audit_write_scope(records):
    cr = records.env.cr
    state = getattr(cr, '_tp_profile_audit_scope', None)
    if state is None:
        state = {'depth': 0, 'batch': None, 'dedicated': {}}
        cr._tp_profile_audit_scope = state
    is_outer = state['depth'] == 0
    if is_outer:
        state['batch'] = {}
        state['dedicated'] = {}
    state['depth'] += 1
    ok = False
    try:
        yield state
        ok = True
    finally:
        state['depth'] -= 1
        if is_outer:
            batch = state['batch']
            dedicated = state['dedicated']
            state['batch'] = None
            state['dedicated'] = {}
            if ok and batch:
                _flush_profile_audit_batch(records.env, batch, dedicated)


def _flush_profile_audit_batch(env, batch, dedicated):
    rows = []
    Audit = env['tp.hr.employee.audit'].sudo()
    now = fields.Datetime.now()
    recent_cutoff = now - timedelta(seconds=90)
    for target_key, entry in batch.items():
        changes = dict(entry['changes'])
        for primary_field, synced_field in (
            ('work_email', 'email'),
            ('work_phone', 'phone'),
            ('mobile_phone', 'mobile'),
        ):
            if (
                primary_field in changes
                and synced_field in changes
                and changes[synced_field].get('after') == changes[primary_field].get('after')
            ):
                changes.pop(synced_field, None)
        ded_actions = set(dedicated.get(target_key) or ())
        if not ded_actions and entry.get('account_ref'):
            ded_actions |= set(dedicated.get((entry['company_id'], f"usr:{entry['account_ref']}")) or ())
        if ded_actions - {'login_change'}:
            continue
        if 'login_change' in ded_actions:
            changes.pop('login', None)
        # Browser first-login auto-initialises an empty user timezone; do not pollute HR audit history.
        if (
            set(changes) == {'tz'}
            and not changes['tz'].get('before')
            and not entry['image_changed']
            and not entry['credential_changed']
            and entry.get('actor_id')
            and entry.get('actor_id') == entry.get('account_ref')
        ):
            continue
        if not changes and not entry['image_changed'] and not entry['credential_changed']:
            continue

        cred_kinds = sorted(entry.get('credential_kinds') or ())
        if not changes and (entry['image_changed'] or entry['credential_changed']):
            dup_domain = [
                ('action', '=', 'account_profile_change'),
                ('active', '=', True),
                ('company_id', '=', entry['company_id']),
                ('actor_id', '=', entry['actor_id']),
                ('create_date', '>=', recent_cutoff),
            ]
            if entry['employee_ref'] and entry['account_ref']:
                dup_domain += ['|', ('employee_ref', '=', entry['employee_ref']), ('account_ref', '=', entry['account_ref'])]
            elif entry['employee_ref']:
                dup_domain.append(('employee_ref', '=', entry['employee_ref']))
            elif entry['account_ref']:
                dup_domain.append(('account_ref', '=', entry['account_ref']))
            else:
                dup_domain = []
            if dup_domain:
                recent_dups = Audit.search(dup_domain).filtered(
                    lambda r: not ((r.snapshot or {}).get('changes') or {})
                    and bool((r.snapshot or {}).get('image_changed')) == bool(entry['image_changed'])
                    and bool((r.snapshot or {}).get('credential_changed')) == bool(entry['credential_changed'])
                    and sorted((r.snapshot or {}).get('credential_kinds') or ()) == cred_kinds
                )
                if recent_dups:
                    recent_dups.with_context(_tp_hide_audit=_HIDE).write({
                        'active': False,
                        'hidden_at': now,
                    })

        snap_payload = {
            'model': entry['model'],
            'record_id': entry['record_id'],
            'models': entry['models'],
            'changes': changes,
            'image_changed': entry['image_changed'],
            'credential_changed': entry['credential_changed'],
        }
        if cred_kinds:
            snap_payload['credential_kinds'] = cred_kinds

        rows.append({
            'action': 'account_profile_change',
            'employee_ref': entry['employee_ref'],
            'employee_name': entry['employee_name'],
            'employee_code': entry['employee_code'],
            'source_code': entry['source_code'],
            'company_id': entry['company_id'],
            'actor_id': entry['actor_id'],
            'actor_name': entry['actor_name'],
            'account_ref': entry['account_ref'],
            'account_login': entry['account_login'],
            'reason': env._(
                'Cập nhật tài khoản/hồ sơ qua %(model)s #%(id)s',
                model=entry['model'],
                id=entry['record_id'],
            ),
            'snapshot': snap_payload,
        })
    if rows:
        env['tp.hr.employee.audit']._tp_record(rows)


def _profile_audit_snapshot(records, vals):
    keys = set(vals) & (_AUDIT_PROFILE_FIELDS | _SELF_FIELDS) & set(records._fields)
    if 'image_1920' in keys:
        keys -= {'image_1024', 'image_512', 'image_256', 'image_128'}
    has_image = any(k.startswith('image_') for k in keys)
    recs = records.sudo().with_context(bin_size=False) if has_image else records.sudo()

    def value(record, key):
        if key.startswith('image_'):
            return _image_audit_digest(record[key])
        field = record._fields[key]
        if field.relational:
            return record[key].ids
        val = record[key]
        return val.isoformat() if hasattr(val, 'isoformat') else val
    return {record.id: {key: value(record, key) for key in keys} for record in recs}


def _record_profile_audit(records, vals, before):
    if (
        records.env.context.get('_tp_skip_profile_audit') is _SKIP_PROFILE_AUDIT
        or records.env.context.get('_tp_enti_image_sync') is _ENTI_IMAGE_SYNC
    ):
        return
    after = _profile_audit_snapshot(records, vals)
    actor = records.env['res.users'].sudo().browse(account_actor_uid(records.env))
    state = getattr(records.env.cr, '_tp_profile_audit_scope', None)
    batch = state['batch'] if (state and state['batch'] is not None) else {}
    flush_immediately = not (state and state['batch'] is not None)
    prio = _AUDIT_MODEL_PRIORITY.get(records._name, 0)
    Emp = records.env['hr.employee'].sudo().with_context(active_test=False)

    for record in records.sudo():
        old, new = before.get(record.id, {}), after.get(record.id, {})
        raw_changed = {key: {'before': old[key], 'after': new[key]} for key in old if old[key] != new[key]}
        image_changed = any(key.startswith('image_') for key in raw_changed)
        changed = {key: diff for key, diff in raw_changed.items() if not key.startswith('image_')}
        # Binary contents and credentials never enter the audit payload.
        cred_kinds = set()
        if set(vals) & {'password', 'new_password'}:
            cred_kinds.add('password')
        if 'totp_secret' in vals:
            cred_kinds.add('totp')
        credential_changed = bool(cred_kinds)
        if not changed and not credential_changed and not image_changed:
            continue
        if record._name == 'hr.employee':
            employees = record
        elif record._name == 'hr.version':
            employees = record.employee_id
        elif record._name == 'res.partner':
            employees = Emp.search([
                '|',
                ('work_contact_id', '=', record.id),
                ('user_id.partner_id', '=', record.id),
            ])
        else:
            field = {'res.users': 'user_id', 'resource.resource': 'resource_id'}[record._name]
            employees = Emp.search([(field, '=', record.id)])
        if record._name == 'res.partner' and not employees and not record.with_context(active_test=False).user_ids:
            continue
        emp = employees[:1]
        user = record if record._name == 'res.users' else (emp.user_id if emp else records.env['res.users'])
        if not user and record._name == 'res.partner':
            user = record.with_context(active_test=False).user_ids[:1]
        if not user and record._name == 'resource.resource':
            user = record.user_id
        company = emp.company_id if emp else (user.company_id if user else records.env.company)
        emp_ref = emp.id or 0
        acc_ref = user.id or 0
        target_key = _audit_target_key(company.id, emp_ref, acc_ref, f'{record._name}:{record.id}')

        entry = batch.get(target_key)
        if entry is None:
            entry = {
                'prio': prio,
                'model': record._name,
                'record_id': record.id,
                'models': [record._name],
                'employee_ref': emp_ref,
                'employee_name': emp.name if emp else (user.name if user else ''),
                'employee_code': emp.tp_employee_code if emp else False,
                'source_code': emp.tp_source_code if emp else False,
                'company_id': company.id,
                'actor_id': actor.id,
                'actor_name': actor.name,
                'account_ref': acc_ref,
                'account_login': user.login if user else '',
                'changes': {},
                'field_prios': {},
                'image_changed': False,
                'credential_changed': False,
                'credential_kinds': set(),
            }
            batch[target_key] = entry
        else:
            if record._name not in entry['models']:
                entry['models'].append(record._name)
            if prio > entry['prio']:
                entry['prio'] = prio
                entry['model'] = record._name
                entry['record_id'] = record.id
            if emp_ref and not entry['employee_ref']:
                entry['employee_ref'] = emp_ref
            if emp:
                entry['employee_name'] = emp.name or entry['employee_name']
                entry['employee_code'] = emp.tp_employee_code or entry['employee_code']
                entry['source_code'] = emp.tp_source_code or entry['source_code']
            if acc_ref and not entry['account_ref']:
                entry['account_ref'] = acc_ref
            if user and user.login:
                entry['account_login'] = user.login

        for key, diff in changed.items():
            prev_prio = entry['field_prios'].get(key, -1)
            if key not in entry['changes']:
                entry['changes'][key] = dict(diff)
                entry['field_prios'][key] = prio
            else:
                if prio > prev_prio:
                    entry['changes'][key]['before'] = diff['before']
                    entry['field_prios'][key] = prio
                entry['changes'][key]['after'] = diff['after']
                if entry['changes'][key]['before'] == entry['changes'][key]['after']:
                    entry['changes'].pop(key, None)
                    entry['field_prios'].pop(key, None)

        entry['image_changed'] = entry['image_changed'] or image_changed
        entry['credential_changed'] = entry['credential_changed'] or credential_changed
        entry['credential_kinds'].update(cred_kinds)

    if flush_immediately and batch:
        _flush_profile_audit_batch(records.env, batch, {})


class AccountProfileAudit(models.Model):
    _inherit = 'tp.hr.employee.audit'

    action = fields.Selection(selection_add=[('account_profile_change', 'Cập nhật hồ sơ')],
                              ondelete={'account_profile_change': 'cascade'})

    @api.model
    def _tp_record(self, vals_list):
        state = getattr(self.env.cr, '_tp_profile_audit_scope', None)
        now = fields.Datetime.now()
        for vals in vals_list:
            act = vals.get('action')
            if not act or act == 'account_profile_change':
                continue
            comp_id = vals.get('company_id') or self.env.company.id
            emp_ref = int(vals.get('employee_ref') or 0)
            acc_ref = int(vals.get('account_ref') or 0)
            if state is not None and state.get('batch') is not None:
                tkey = _audit_target_key(comp_id, emp_ref, acc_ref)
                state['dedicated'].setdefault(tkey, set()).add(act)
                if acc_ref:
                    state['dedicated'].setdefault((comp_id, f'usr:{acc_ref}'), set()).add(act)
            # Hide any shadow account_profile_change row already flushed in the same DB transaction timestamp.
            if emp_ref or acc_ref:
                domain = [
                    ('action', '=', 'account_profile_change'),
                    ('active', '=', True),
                    ('company_id', '=', comp_id),
                    ('create_date', '=', now),
                ]
                if emp_ref and acc_ref:
                    domain += ['|', ('employee_ref', '=', emp_ref), ('account_ref', '=', acc_ref)]
                elif emp_ref:
                    domain.append(('employee_ref', '=', emp_ref))
                else:
                    domain.append(('account_ref', '=', acc_ref))
                shadows = self.sudo().search(domain)
                if shadows:
                    shadows.with_context(_tp_hide_audit=_HIDE).write({
                        'active': False,
                        'hidden_at': now,
                    })
        return super()._tp_record(vals_list)


def _users_for_employees(env, employees):
    employees = employees.sudo().with_context(active_test=False)
    if not employees:
        return env['res.users'].sudo().browse()
    return (
        employees.mapped('user_id')
        | employees.mapped('work_contact_id.user_ids')
    ).sudo().with_context(active_test=False)


def _users_for_partners(env, partners):
    partners = partners.sudo().with_context(active_test=False)
    if not partners:
        return env['res.users'].sudo().browse()
    employees = env['hr.employee'].sudo().with_context(active_test=False).search([
        ('work_contact_id', 'in', partners.ids),
    ])
    return (
        partners.mapped('user_ids')
        | _users_for_employees(env, employees)
    ).sudo().with_context(active_test=False)


def _users_for_bank_accounts(env, banks):
    banks = banks.sudo().with_context(active_test=False)
    if not banks:
        return env['res.users'].sudo().browse()
    partners = banks.mapped('partner_id')
    employees = env['hr.employee'].sudo().with_context(active_test=False).search([
        ('bank_account_ids', 'in', banks.ids),
    ])
    if 'employee_id' in banks._fields:
        employees |= banks.mapped('employee_id')
    if 'employee_ids' in banks._fields:
        employees |= banks.mapped('employee_ids')
    return _users_for_partners(env, partners) | _users_for_employees(env, employees)


def _assert_profile_commands(env, vals):
    """Preflight profile inverse commands before their parent can write any fields."""
    command_specs = (
        ('employee_ids', 'hr.employee', False),
        ('version_ids', 'hr.version', False),
        ('tp_contract_document_ids', 'tp.hr.contract.document', False),
        ('bank_account_ids', 'res.partner.bank', True),
        ('bank_ids', 'res.partner.bank', True),
        ('resume_line_ids', 'hr.resume.line', True),
        ('employee_skill_ids', 'hr.employee.skill', True),
        ('current_employee_skill_ids', 'hr.employee.skill', True),
        ('certification_ids', 'hr.employee.skill', True),
    )
    for field, model, allow_self in command_specs:
        if model not in env:
            continue
        commands = vals.get(field, env.context.get('default_' + field, ()))
        for command in commands or ():
            if not isinstance(command, (list, tuple)) or not command:
                continue
            operation = command[0]
            ids = command[2] if operation == 6 else ([command[1]] if operation in (1, 2, 3, 4) else [])
            if ids:
                records = env[model].sudo().with_context(active_test=False).browse(ids)
                if model == 'res.partner.bank':
                    users = _users_for_bank_accounts(env, records)
                elif model == 'hr.employee':
                    users = _users_for_employees(env, records)
                else:
                    users = _users_for_employees(env, records.mapped('employee_id'))
                assert_can_manage_account_targets(env, users, allow_self=allow_self)
            if operation in (0, 1) and len(command) > 2 and isinstance(command[2], dict):
                _assert_profile_links(env, command[2])


def _assert_profile_links(env, vals, defaults=False):
    _assert_profile_commands(env, vals)
    for field, model in (('user_id', 'res.users'), ('resource_id', 'resource.resource'),
                         ('employee_id', 'hr.employee'), ('work_contact_id', 'res.partner')):
        value = vals.get(field, env.context.get('default_' + field) if defaults else None)
        if not value:
            continue
        linked = env[model].sudo().with_context(active_test=False).browse(value)
        if model == 'res.partner':
            linked._tp_check_partner_admin_boundary()
        else:
            users = linked if model == 'res.users' else linked.mapped('user_id')
            assert_can_manage_account_targets(env, users, allow_self=False)


class ProtectedResource(models.Model):
    _inherit = 'resource.resource'

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            for vals in vals_list:
                _assert_profile_links(self.env, vals, defaults=True)
        return super().create(vals_list)

    def write(self, vals):
        if not _is_trusted_supreme_or_cli(self.env):
            assert_can_manage_account_targets(self.env, self.sudo().mapped('user_id'), allow_self=True)
            _assert_profile_links(self.env, vals)
        if not _is_trusted_original_or_cli(self.env):
            own = self.sudo().filtered(lambda r: r.user_id.id == account_actor_uid(self.env) and account_target_kind(r.user_id) == 'granted_admin')
            if own and set(vals) - {'tz'}:
                raise AccessError(self.env._('Không được tự sửa tài nguyên định danh ngoài chức năng cá nhân.'))
        with _profile_audit_write_scope(self):
            audit_before = _profile_audit_snapshot(self, vals)
            result = super().write(vals)
            _record_profile_audit(self, vals, audit_before)
            return result

    def unlink(self):
        if not _is_trusted_supreme_or_cli(self.env):
            assert_can_manage_account_targets(self.env, self.sudo().mapped('user_id'), allow_self=False)
        return super().unlink()


class ProtectedHrVersion(models.Model):
    _inherit = 'hr.version'

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            for vals in vals_list:
                _assert_profile_links(self.env, vals, defaults=True)
        return super().create(vals_list)

    def write(self, vals):
        if not _is_trusted_supreme_or_cli(self.env):
            assert_can_manage_account_targets(self.env, self.sudo().mapped('employee_id.user_id'), allow_self=True)
            _assert_profile_links(self.env, vals)
        if not _is_trusted_original_or_cli(self.env):
            own = self.sudo().filtered(lambda r: r.employee_id.user_id.id == account_actor_uid(self.env)
                                      and account_target_kind(r.employee_id.user_id) == 'granted_admin')
            # hr.employee.write adds these when it forwards version fields (address, ID, marital...);
            # accept them only when they name the caller, so they cannot forge another author.
            stamps = set()
            if vals.get('last_modified_uid', self.env.uid) in (self.env.uid, account_actor_uid(self.env)):
                stamps = _VERSION_EDIT_STAMPS
            if own and set(vals) - _SELF_FIELDS - {'tz'} - stamps:
                raise AccessError(self.env._('Hồ sơ của mình chỉ được sửa thông tin cá nhân trong danh sách cho phép.'))
        with _profile_audit_write_scope(self):
            audit_before = _profile_audit_snapshot(self, vals)
            result = super().write(vals)
            _record_profile_audit(self, vals, audit_before)
            return result

    def unlink(self):
        if not _is_trusted_supreme_or_cli(self.env):
            assert_can_manage_account_targets(self.env, self.sudo().mapped('employee_id.user_id'), allow_self=False)
        return super().unlink()


def _satellite_employees_from_vals(model, vals, defaults=False):
    emp_id = vals.get('employee_id')
    if not emp_id and defaults:
        emp_id = model.env.context.get('default_employee_id')
    if not emp_id:
        return model.env['hr.employee'].sudo().browse()
    return model.env['hr.employee'].sudo().with_context(active_test=False).browse(emp_id)


def _check_employee_satellite_create(model, vals_list, allow_self):
    if _is_trusted_supreme_or_cli(model.env):
        return
    for vals in vals_list:
        _assert_profile_commands(model.env, vals)
        employees = _satellite_employees_from_vals(model, vals, defaults=True)
        assert_can_manage_account_targets(
            model.env, _users_for_employees(model.env, employees), allow_self=allow_self,
        )


def _check_employee_satellite_write(records, vals, allow_self):
    if not records or _is_trusted_supreme_or_cli(records.env):
        return
    _assert_profile_commands(records.env, vals)
    current_emps = records.sudo().with_context(active_test=False).mapped('employee_id')
    assert_can_manage_account_targets(
        records.env, _users_for_employees(records.env, current_emps), allow_self=allow_self,
    )
    if 'employee_id' in vals and vals.get('employee_id'):
        new_emp_id = vals['employee_id']
        relinking = any(
            rec.employee_id.id != new_emp_id
            for rec in records.sudo().with_context(active_test=False)
        )
        new_emps = records.env['hr.employee'].sudo().with_context(active_test=False).browse(new_emp_id)
        assert_can_manage_account_targets(
            records.env,
            _users_for_employees(records.env, new_emps),
            allow_self=bool(allow_self and not relinking),
        )


def _check_employee_satellite_unlink(records, allow_self):
    if not records or _is_trusted_supreme_or_cli(records.env):
        return
    current_emps = records.sudo().with_context(active_test=False).mapped('employee_id')
    assert_can_manage_account_targets(
        records.env, _users_for_employees(records.env, current_emps), allow_self=allow_self,
    )


class ProtectedPartnerBank(models.Model):
    _inherit = 'res.partner.bank'

    def _tp_bank_vals_target_users(self, vals, defaults=False):
        users = self.env['res.users'].sudo().browse()
        partner_id = vals.get('partner_id', self.env.context.get('default_partner_id') if defaults else None)
        if partner_id:
            users |= _users_for_partners(self.env, self.env['res.partner'].browse(partner_id))
        for emp_field in ('employee_id', 'employee_ids'):
            if emp_field not in self._fields:
                continue
            raw = vals.get(emp_field, self.env.context.get('default_' + emp_field) if defaults else None)
            if not raw:
                continue
            if isinstance(raw, int):
                users |= _users_for_employees(self.env, self.env['hr.employee'].browse(raw))
            elif isinstance(raw, (list, tuple)):
                for command in raw:
                    if not isinstance(command, (list, tuple)) or not command:
                        continue
                    op = command[0]
                    ids = command[2] if op == 6 else ([command[1]] if op in (1, 2, 3, 4) else [])
                    if ids:
                        users |= _users_for_employees(self.env, self.env['hr.employee'].browse(ids))
                    if op in (0, 1) and len(command) > 2 and isinstance(command[2], dict):
                        _assert_profile_links(self.env, command[2])
        return users

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            for vals in vals_list:
                target_users = self._tp_bank_vals_target_users(vals, defaults=True)
                assert_can_manage_account_targets(self.env, target_users, allow_self=True)
        return super().create(vals_list)

    def write(self, vals):
        if not self:
            return super().write(vals)
        if not _is_trusted_supreme_or_cli(self.env):
            current_users = _users_for_bank_accounts(self.env, self)
            assert_can_manage_account_targets(self.env, current_users, allow_self=True)
            if 'partner_id' in vals and vals.get('partner_id'):
                new_partner_id = vals['partner_id']
                relinking = any(
                    rec.partner_id.id != new_partner_id
                    for rec in self.sudo().with_context(active_test=False)
                )
                new_users = _users_for_partners(self.env, self.env['res.partner'].browse(new_partner_id))
                assert_can_manage_account_targets(self.env, new_users, allow_self=not relinking)
            extra_users = self._tp_bank_vals_target_users(
                {k: v for k, v in vals.items() if k != 'partner_id'}, defaults=False,
            )
            if extra_users:
                assert_can_manage_account_targets(self.env, extra_users, allow_self=False)
        return super().write(vals)

    def unlink(self):
        if self and not _is_trusted_supreme_or_cli(self.env):
            assert_can_manage_account_targets(
                self.env, _users_for_bank_accounts(self.env, self), allow_self=True,
            )
        return super().unlink()


class ProtectedHrContractDocument(models.Model):
    _inherit = 'tp.hr.contract.document'

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            ver_id = self.env.context.get('tp_contract_version_id')
            if ver_id:
                ver_emps = self.env['hr.version'].sudo().with_context(active_test=False).browse(ver_id).mapped('employee_id')
                assert_can_manage_account_targets(
                    self.env, _users_for_employees(self.env, ver_emps), allow_self=False,
                )
        _check_employee_satellite_create(self, vals_list, allow_self=False)
        return super().create(vals_list)

    def write(self, vals):
        _check_employee_satellite_write(self, vals, allow_self=False)
        return super().write(vals)

    def unlink(self):
        _check_employee_satellite_unlink(self, allow_self=False)
        return super().unlink()


class ProtectedHrResumeLine(models.Model):
    _inherit = 'hr.resume.line'

    @api.model_create_multi
    def create(self, vals_list):
        _check_employee_satellite_create(self, vals_list, allow_self=True)
        return super().create(vals_list)

    def write(self, vals):
        _check_employee_satellite_write(self, vals, allow_self=True)
        return super().write(vals)

    def unlink(self):
        _check_employee_satellite_unlink(self, allow_self=True)
        return super().unlink()


class ProtectedHrEmployeeSkill(models.Model):
    _inherit = 'hr.employee.skill'

    @api.model_create_multi
    def create(self, vals_list):
        _check_employee_satellite_create(self, vals_list, allow_self=True)
        return super().create(vals_list)

    def write(self, vals):
        _check_employee_satellite_write(self, vals, allow_self=True)
        return super().write(vals)

    def unlink(self):
        _check_employee_satellite_unlink(self, allow_self=True)
        return super().unlink()


class OriginalAdminOnlyMixin(models.AbstractModel):
    _name = 'tp.admin.original.only.mixin'
    _description = 'Restrict technical privilege-escalation models to Original Admin (DEC-054)'

    @api.model_create_multi
    def create(self, vals_list):
        _require_original_admin(self.env)
        return super().create(vals_list)

    def write(self, vals):
        _require_original_admin(self.env)
        return super().write(vals)

    def unlink(self):
        _require_original_admin(self.env)
        return super().unlink()


class ProtectedAccess(models.Model):
    _name = 'ir.access'
    _inherit = ['ir.access', 'tp.admin.original.only.mixin']


class ProtectedServerAction(models.Model):
    _name = 'ir.actions.server'
    _inherit = ['ir.actions.server', 'tp.admin.original.only.mixin']

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            if any(vals.get('state') == 'code' or vals.get('code') for vals in vals_list):
                raise AccessError(self.env._('Tạo hoặc chỉnh sửa mã Python thực thi trên máy chủ chỉ dành cho Admin hệ thống tối cao.'))
        return super().create(vals_list)

    def write(self, vals):
        if ('code' in vals or vals.get('state') == 'code') and not _is_trusted_supreme_or_cli(self.env):
            raise AccessError(self.env._('Tạo hoặc chỉnh sửa mã Python thực thi trên máy chủ chỉ dành cho Admin hệ thống tối cao.'))
        return super().write(vals)


class ProtectedCron(models.Model):
    _name = 'ir.cron'
    _inherit = ['ir.cron', 'tp.admin.original.only.mixin']

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_supreme_or_cli(self.env):
            if any(vals.get('state') == 'code' or vals.get('code') for vals in vals_list):
                raise AccessError(self.env._('Tạo hoặc chỉnh sửa mã Python của tác vụ định kỳ chỉ dành cho Admin hệ thống tối cao.'))
        return super().create(vals_list)

    def write(self, vals):
        if ('code' in vals or vals.get('state') == 'code') and not _is_trusted_supreme_or_cli(self.env):
            raise AccessError(self.env._('Tạo hoặc chỉnh sửa mã Python của tác vụ định kỳ chỉ dành cho Admin hệ thống tối cao.'))
        return super().write(vals)

    def method_direct_trigger(self):
        _require_original_admin(self.env)
        return super().method_direct_trigger()


class ProtectedModelMeta(models.Model):
    _name = 'ir.model'
    _inherit = ['ir.model', 'tp.admin.original.only.mixin']


class ProtectedModelFields(models.Model):
    _name = 'ir.model.fields'
    _inherit = ['ir.model.fields', 'tp.admin.original.only.mixin']


class ProtectedUiView(models.Model):
    _name = 'ir.ui.view'
    _inherit = ['ir.ui.view', 'tp.admin.original.only.mixin']


class ProtectedAsset(models.Model):
    _name = 'ir.asset'
    _inherit = ['ir.asset', 'tp.admin.original.only.mixin']


class ProtectedUiMenu(models.Model):
    _name = 'ir.ui.menu'
    _inherit = ['ir.ui.menu', 'tp.admin.original.only.mixin']


_SUPREME_PROTECTED_XMLIDS = frozenset({
    ('base', 'user_admin'),
    ('base', 'user_root'),
    ('base', 'public_user'),
    ('base', 'default_user'),
    ('base', 'group_system'),
    ('base', 'group_erp_manager'),
    ('base', 'group_user'),
})


class ProtectedModelData(models.Model):
    _inherit = 'ir.model.data'

    def _tp_check_supreme_xmlids(self, vals=None):
        if _is_trusted_supreme_or_cli(self.env):
            return
        msg = self.env._('Định danh hạt nhân bảo mật và tài khoản Tối cao chỉ do Admin hệ thống tối cao thay đổi.')
        if vals:
            mod = vals.get('module')
            name = vals.get('name')
            if mod == 'tp_admin_delegation' or (mod, name) in _SUPREME_PROTECTED_XMLIDS:
                raise AccessError(msg)
        for rec in self.sudo():
            if rec.module == 'tp_admin_delegation' or (rec.module, rec.name) in _SUPREME_PROTECTED_XMLIDS:
                raise AccessError(msg)
            if vals and ('res_id' in vals or 'model' in vals or 'module' in vals or 'name' in vals):
                eff_pair = (vals.get('module', rec.module), vals.get('name', rec.name))
                if eff_pair in _SUPREME_PROTECTED_XMLIDS or eff_pair[0] == 'tp_admin_delegation':
                    raise AccessError(msg)

    @api.model_create_multi
    def create(self, vals_list):
        ctx_model = self.env.context.get('default_model')
        ctx_module = self.env.context.get('default_module')
        if not _is_trusted_original_or_cli(self.env):
            if any((vals.get('model') or ctx_model) in _SENSITIVE_XMLID_MODELS
                   or (vals.get('module') or ctx_module) in ('base', 'tp_admin_delegation', 'tp_core', 'hr')
                   for vals in vals_list):
                raise AccessError(self.env._('Định danh hệ thống/bảo mật chỉ do Admin hệ thống thay đổi.'))
        if not _is_trusted_supreme_or_cli(self.env):
            for vals in vals_list:
                mod = vals.get('module') or ctx_module
                name = vals.get('name') or self.env.context.get('default_name')
                if mod == 'tp_admin_delegation' or (mod, name) in _SUPREME_PROTECTED_XMLIDS:
                    raise AccessError(self.env._('Định danh hạt nhân bảo mật và tài khoản Tối cao chỉ do Admin hệ thống tối cao thay đổi.'))
        return super().create(vals_list)

    def write(self, vals):
        _require_original_admin(self.env, self.env._('Định danh hệ thống/bảo mật chỉ do Admin hệ thống thay đổi.'))
        self._tp_check_supreme_xmlids(vals)
        return super().write(vals)

    def unlink(self):
        _require_original_admin(self.env, self.env._('Định danh hệ thống/bảo mật chỉ do Admin hệ thống thay đổi.'))
        self._tp_check_supreme_xmlids()
        return super().unlink()


class ProtectedModule(models.Model):
    _inherit = 'ir.module.module'

    def _tp_require_module_admin(self):
        _require_original_admin(
            self.env,
            self.env._('Cài đặt, nâng cấp hoặc gỡ ứng dụng hệ thống chỉ dành cho Admin hệ thống.'),
        )

    @api.model_create_multi
    def create(self, vals_list):
        self._tp_require_module_admin()
        return super().create(vals_list)

    def write(self, vals):
        self._tp_require_module_admin()
        return super().write(vals)

    def unlink(self):
        self._tp_require_module_admin()
        return super().unlink()

    def button_install(self):
        self._tp_require_module_admin()
        return super().button_install()

    def button_immediate_install(self):
        self._tp_require_module_admin()
        return super().button_immediate_install()

    def button_upgrade(self):
        self._tp_require_module_admin()
        return super().button_upgrade()

    def button_immediate_upgrade(self):
        self._tp_require_module_admin()
        return super().button_immediate_upgrade()

    def button_uninstall(self):
        self._tp_require_module_admin()
        return super().button_uninstall()

    def button_immediate_uninstall(self):
        self._tp_require_module_admin()
        return super().button_immediate_uninstall()

    def module_uninstall(self):
        self._tp_require_module_admin()
        return super().module_uninstall()


class ProtectedModuleUpdate(models.TransientModel):
    _inherit = 'base.module.update'

    def update_module(self):
        _require_original_admin(
            self.env,
            self.env._('Cập nhật danh sách ứng dụng hệ thống chỉ dành cho Admin hệ thống.'),
        )
        return super().update_module()


class ProtectedModuleUpgrade(models.TransientModel):
    _inherit = 'base.module.upgrade'

    def upgrade_module(self):
        _require_original_admin(
            self.env,
            self.env._('Áp dụng nâng cấp/gỡ ứng dụng hệ thống chỉ dành cho Admin hệ thống.'),
        )
        return super().upgrade_module()


class ProtectedModuleUninstall(models.TransientModel):
    _inherit = 'base.module.uninstall'

    def action_uninstall(self):
        _require_original_admin(
            self.env,
            self.env._('Gỡ ứng dụng hệ thống chỉ dành cho Admin hệ thống.'),
        )
        return super().action_uninstall()


class ProtectedConfigSettings(models.TransientModel):
    _inherit = 'res.config.settings'

    def _tp_require_settings_system_admin(self):
        _require_original_admin(
            self.env,
            self.env._('Cấu hình kỹ thuật hệ thống chỉ dành cho Admin hệ thống.'),
        )

    @api.model
    def default_get(self, fields_list):
        if not self.env.su:
            self._tp_require_settings_system_admin()
        return super().default_get(fields_list)

    @api.model_create_multi
    def create(self, vals_list):
        self._tp_require_settings_system_admin()
        return super().create(vals_list)

    def write(self, vals):
        self._tp_require_settings_system_admin()
        return super().write(vals)

    def execute(self):
        self._tp_require_settings_system_admin()
        return super(
            ProtectedConfigSettings,
            self.with_context(_tp_settings_execute=_SETTINGS_EXEC),
        ).execute()


class ProtectedConfig(models.Model):
    _inherit = 'ir.config_parameter'

    def _tp_is_sensitive_key(self, key):
        if not key:
            return False
        return key in _SENSITIVE_PARAM_EXACT or key.startswith(_SENSITIVE_PARAM_PREFIXES)

    def _tp_is_secret_value_key(self, key):
        if not key:
            return False
        return key in _SECRET_VALUE_PARAM_EXACT or key.startswith(_SECRET_VALUE_PARAM_PREFIXES)

    def _tp_is_non_secret_enti_key(self, key):
        return bool(key and key.startswith('tp_hr_attendance.enti_') and not self._tp_is_sensitive_key(key))

    def _tp_can_read_secret_params(self):
        return bool(self.env.su or _is_trusted_original_or_cli(self.env))

    def _tp_assert_can_read_secret_key(self, key):
        if self._tp_is_secret_value_key(key) and not self._tp_can_read_secret_params():
            raise AccessError(self.env._('Tham số bí mật hệ thống chỉ dành cho Admin hệ thống.'))

    def _access_domain(self, operation):
        domain = super()._access_domain(operation)
        if operation == 'read' and not self._tp_can_read_secret_params():
            secret_conds = [Domain('key', '=', k) for k in _SECRET_VALUE_PARAM_EXACT] + [
                Domain('key', '=like', f'{prefix}%') for prefix in _SECRET_VALUE_PARAM_PREFIXES
            ]
            domain &= ~Domain.OR(secret_conds)
        return domain

    def read(self, fields=None, load='_classic_read'):
        if not self._tp_can_read_secret_params():
            if any(self._tp_is_secret_value_key(rec.key) for rec in self.sudo()):
                raise AccessError(self.env._('Tham số bí mật hệ thống chỉ dành cho Admin hệ thống.'))
        return super().read(fields=fields, load=load)

    def export_data(self, fields_to_export):
        if not self._tp_can_read_secret_params():
            if any(self._tp_is_secret_value_key(rec.key) for rec in self.sudo()):
                raise AccessError(self.env._('Tham số bí mật hệ thống chỉ dành cho Admin hệ thống.'))
        return super().export_data(fields_to_export)

    @api.model
    def get_bool(self, key: str, default: Any = False):
        self._tp_assert_can_read_secret_key(key)
        return super().get_bool(key, default=default)

    @api.model
    def get_int(self, key: str, default: Any = 0):
        self._tp_assert_can_read_secret_key(key)
        return super().get_int(key, default=default)

    @api.model
    def get_float(self, key: str, default: Any = 0.0):
        self._tp_assert_can_read_secret_key(key)
        return super().get_float(key, default=default)

    @api.model
    def get_str(self, key: str, default: Any = ''):
        self._tp_assert_can_read_secret_key(key)
        return super().get_str(key, default=default)

    @api.model
    def get_param(self, key: str, default: Any = False):
        self._tp_assert_can_read_secret_key(key)
        parent = super()
        if hasattr(parent, 'get_param'):
            return parent.get_param(key, default=default)
        self.browse().check_access('read')
        value = self._get(key, 'str')[0]
        if value is None or not isinstance(value, str):
            return default
        return value

    @api.model_create_multi
    def create(self, vals_list):
        if not _is_trusted_original_or_cli(self.env):
            if any(self._tp_is_sensitive_key(v.get('key')) for v in vals_list):
                raise AccessError(self.env._('Tham số cấu hình bảo mật/hệ thống chỉ dành cho Admin hệ thống.'))
            in_settings = self.env.context.get('_tp_settings_execute') is _SETTINGS_EXEC
            sudo_enti_non_secret = self.env.su and all(
                self._tp_is_non_secret_enti_key(v.get('key')) for v in vals_list
            )
            if not (in_settings or sudo_enti_non_secret):
                raise AccessError(self.env._('Tham số cấu hình bảo mật/hệ thống chỉ dành cho Admin hệ thống.'))
        return super().create(vals_list)

    def write(self, vals):
        if not _is_trusted_original_or_cli(self.env):
            in_settings = self.env.context.get('_tp_settings_execute') is _SETTINGS_EXEC
            recs = self.sudo()
            for rec in recs:
                new_key = vals.get('key', rec.key)
                if self._tp_is_sensitive_key(rec.key) or self._tp_is_sensitive_key(new_key):
                    if not in_settings:
                        raise AccessError(self.env._('Tham số bảo mật hệ thống chỉ dành cho Admin hệ thống.'))
                    new_val = vals.get('value', rec.value)
                    if new_key != rec.key or (new_val or '') != (rec.value or ''):
                        raise AccessError(self.env._('Tham số bảo mật hệ thống chỉ dành cho Admin hệ thống.'))
            sudo_enti_non_secret = self.env.su and all(
                self._tp_is_non_secret_enti_key(rec.key)
                and self._tp_is_non_secret_enti_key(vals.get('key', rec.key))
                for rec in recs
            )
            if not (in_settings or sudo_enti_non_secret):
                raise AccessError(self.env._('Tham số cấu hình hệ thống trực tiếp chỉ dành cho Admin hệ thống.'))
        return super().write(vals)

    def unlink(self):
        if not _is_trusted_original_or_cli(self.env):
            recs = self.sudo()
            # Allow backend `.sudo()` (`env.su=True`) to purge legacy plaintext `enti_password` /
            # `enti_app_key` or clean non-secret ENTI runtime metadata when HR Manager / Granted Admin saves ENTI config.
            if self.env.su and all(
                rec.key in ('tp_hr_attendance.enti_password', 'tp_hr_attendance.enti_app_key')
                or self._tp_is_non_secret_enti_key(rec.key)
                for rec in recs
            ):
                return super().unlink()
            in_settings = self.env.context.get('_tp_settings_execute') is _SETTINGS_EXEC
            if not in_settings or any(self._tp_is_sensitive_key(rec.key) for rec in recs):
                raise AccessError(self.env._('Không được xóa tham số cấu hình bảo mật/hệ thống.'))
        return super().unlink()
