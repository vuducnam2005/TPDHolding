"""Multi-System-Administrator & Business-Admin provisioning (DEC-053 / DEC-054 / DEC-076).

Three user privilege levels + Supreme Admin protection:
- Supreme System Admin (`_tp_is_supreme_admin`): root/original System Admin (`group_supreme_admin` +
  `group_original_admin`), co-equal with granted System Admins in operational capabilities while protected
  against demotion/revocation/tampering by delegated accounts and able to demote/revoke granted
  System Admins.
- System Admin (`_tp_is_system_admin` / `_tp_is_original_admin`): either Supreme System Admin or an
  active internal user holding an active `admin_level='system_admin'` delegation ledger row paired with
  `tp_admin_delegation.group_original_admin`. Co-equal in all system, technical, security, Attendance
  (including self+other direct edit), Announcement, Request, AI, and delegation management capabilities.
- Admin (`_tp_is_granted_admin`): holds an active `admin_level='admin'` ledger row and receives
  `tp_admin_delegation.group_full_admin` for full business administration across all departments while
  retaining restrictions on delegation and System-Admin-only functions.
"""
import logging

from odoo import Command, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.fields import Domain

from odoo.addons.base.models.res_users import check_identity

_logger = logging.getLogger(__name__)

_LEDGER = object()
_MIGRATE = object()
_ADMIN_PROVISION = object()
LOCK_NAMESPACE = 761118
SYSTEM_GUARD_LOCK_KEY = 0

CORE_ADMIN_GROUP_XMLIDS = (
    'base.group_system',
    'tp_core.group_manager',
    'hr.group_hr_manager',
    'project.group_project_manager',
    'sales_team.group_sale_manager',
    'hr_timesheet.group_timesheet_manager',
    'maintenance.group_equipment_manager',
)
OPTIONAL_ADMIN_GROUP_XMLIDS = (
    'hr_recruitment.group_hr_recruitment_manager',
    'account.group_account_manager',
    'spreadsheet_dashboard.group_dashboard_manager',
    'hr_expense.group_hr_expense_manager',
    'product.group_product_manager',
)
SYSTEM_PROTECTED_USER_XMLIDS = (
    'base.user_root',
    'base.user_admin',
    'base.public_user',
    'base.template_portal_user',
    'base.template_portal_user_id',
    'base.default_user',
)

SUPREME_ADMIN_LABEL = 'Admin hệ thống tối cao'
SYSTEM_ADMIN_LABEL = 'Admin hệ thống'
ORIGINAL_ADMIN_LABEL = SYSTEM_ADMIN_LABEL
GRANTED_ADMIN_LABEL = 'Admin'
BUSINESS_USER_LABEL = 'Người dùng thông thường'

SUPREME_SCOPE_TEXT = (
    'Admin hệ thống tối cao (quản trị gốc): toàn quyền quản trị nghiệp vụ, cấu hình hệ thống/bảo mật, '
    'cấp/thay đổi/thu hồi cả Admin và Admin hệ thống (kể cả hạ quyền Admin hệ thống được phân quyền), '
    'tự sửa và sửa chấm công nhân viên.'
)
ORIGINAL_SCOPE_TEXT = (
    'Admin hệ thống: toàn quyền quản trị nghiệp vụ, cấu hình kỹ thuật/bảo mật, chấm công (gồm tự sửa công), '
    'thông báo, request, AI và cấp/thay đổi/thu hồi quyền Admin hoặc Admin hệ thống.'
)
GRANTED_SCOPE_TEXT = (
    'Admin: toàn quyền quản trị nghiệp vụ mọi phòng ban (gồm cả phòng của chính mình), giữ nguyên chức vụ/phòng ban; '
    'không được cấp/thu hồi quyền quản trị hoặc dùng chức năng chỉ dành riêng Admin hệ thống.'
)
BUSINESS_SCOPE_TEXT = 'Theo vai trò nhân viên và phân công nghiệp vụ.'

ADMIN_LEVEL_SELECTION = [
    ('admin', GRANTED_ADMIN_LABEL),
    ('system_admin', SYSTEM_ADMIN_LABEL),
]


def _system_protected_users(env):
    users = env['res.users'].sudo().browse()
    for xmlid in SYSTEM_PROTECTED_USER_XMLIDS:
        ref = env.ref(xmlid, raise_if_not_found=False)
        if ref and ref._name == 'res.users':
            users |= ref.sudo()
    return users


def _sync_full_admin_group_profile(env):
    """Ensure both `group_full_admin` (Admin) and `group_original_admin` (System Admin)
    imply all installed functional/system admin groups without ever implying each other or
    `group_supreme_admin`."""
    full_group = env.ref('tp_admin_delegation.group_full_admin', raise_if_not_found=False)
    orig_group = env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
    supreme_group = env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
    target_groups = env['res.groups'].sudo().browse()
    for xmlid in CORE_ADMIN_GROUP_XMLIDS + OPTIONAL_ADMIN_GROUP_XMLIDS:
        grp = env.ref(xmlid, raise_if_not_found=False)
        if grp and grp._name == 'res.groups':
            target_groups |= grp.sudo()
    excluded = (full_group.sudo() if full_group else env['res.groups']) | (
        orig_group.sudo() if orig_group else env['res.groups']
    ) | (supreme_group.sudo() if supreme_group else env['res.groups'])
    base_regular = env.ref('base.group_user_regular', raise_if_not_found=False)
    if base_regular and base_regular._name == 'res.groups':
        target_groups |= base_regular.sudo()
    target_groups -= excluded

    if full_group:
        full_group = full_group.sudo()
        missing_full = target_groups - full_group.implied_ids
        if missing_full:
            before_cnt = len(full_group.implied_ids)
            full_group.with_context(_tp_admin_migrate=_MIGRATE).write({
                'implied_ids': [Command.link(gid) for gid in missing_full.ids],
            })
            _logger.info(
                'Synced group_full_admin implied_ids (%s -> %s): added %s',
                before_cnt, len(full_group.implied_ids), sorted(missing_full.mapped('full_name')),
            )
    if orig_group:
        orig_group = orig_group.sudo()
        updates = {}
        missing_orig = target_groups - orig_group.implied_ids
        if missing_orig:
            updates['implied_ids'] = [Command.link(gid) for gid in missing_orig.ids]
        if orig_group.name != SYSTEM_ADMIN_LABEL:
            updates['name'] = SYSTEM_ADMIN_LABEL
        if updates:
            before_cnt = len(orig_group.implied_ids)
            orig_group.with_context(_tp_admin_migrate=_MIGRATE).write(updates)
            if missing_orig:
                _logger.info(
                    'Synced group_original_admin implied_ids (%s -> %s): added %s',
                    before_cnt, len(orig_group.implied_ids), sorted(missing_orig.mapped('full_name')),
                )

    import_mod_access = env.ref('base_import_module.access_base_import_module', raise_if_not_found=False)
    if orig_group and import_mod_access and import_mod_access._name == 'ir.access':
        if import_mod_access.sudo().group_id != orig_group.sudo():
            import_mod_access.sudo().with_context(_tp_admin_migrate=_MIGRATE).write({
                'group_id': orig_group.id,
            })
    return full_group.sudo() if full_group else env['res.groups']


class DelegationUser(models.Model):
    _inherit = 'res.users'

    tp_admin_scope_revision = fields.Integer(default=0, readonly=True, copy=False)

    def _get_session_token_fields(self):
        # Granting or revoking full admin immediately invalidates pre-existing browser
        # sessions/tabs so stale session_info (isSystem / menus) cannot keep running.
        return super()._get_session_token_fields() | {'tp_admin_scope_revision'}

    def _tp_live_admin_level(self, company=None, lock=False):
        """Read active `tp.admin.delegation.admin_level` ('system_admin', 'admin', or '') via SQL."""
        self.ensure_one()
        if lock and not self.env.cr.readonly:
            self._tp_admin_lock()
        if company is not None:
            if not company.ids:
                return ''
            self.env.cr.execute(
                "SELECT COALESCE(admin_level, 'admin') FROM tp_uy_quyen_quan_tri "
                "WHERE user_id=%s AND company_id IN %s AND state='active' "
                "ORDER BY CASE WHEN COALESCE(admin_level, 'admin')='system_admin' THEN 0 ELSE 1 END, id DESC LIMIT 1",
                [self.id, tuple(company.ids)],
            )
        else:
            self.env.cr.execute(
                "SELECT COALESCE(admin_level, 'admin') FROM tp_uy_quyen_quan_tri "
                "WHERE user_id=%s AND state='active' "
                "ORDER BY CASE WHEN COALESCE(admin_level, 'admin')='system_admin' THEN 0 ELSE 1 END, id DESC LIMIT 1",
                [self.id],
            )
        row = self.env.cr.fetchone()
        return row[0] if row else ''

    def _tp_has_live_admin_grant(self, company=None, lock=False, level=None):
        """Read `tp_admin_delegation` directly via SQL, independent of `base.group_system`."""
        self.ensure_one()
        if lock and not self.env.cr.readonly:
            self._tp_admin_lock()
        sql = "SELECT 1 FROM tp_uy_quyen_quan_tri WHERE user_id=%s AND state='active'"
        params = [self.id]
        if company is not None:
            if not company.ids:
                return False
            sql += " AND company_id IN %s"
            params.append(tuple(company.ids))
        if level is not None:
            sql += " AND COALESCE(admin_level, 'admin')=%s"
            params.append(level)
        sql += " LIMIT 1"
        self.env.cr.execute(sql, params)
        return bool(self.env.cr.fetchone())

    def _tp_is_supreme_admin(self):
        """True only for active internal Supreme System Admin (`group_supreme_admin` + `group_original_admin`)."""
        self.ensure_one()
        user = self.sudo().with_context(active_test=False)
        if not user.active or user.share or not user.has_group('base.group_system'):
            return False
        if not user.has_group('tp_admin_delegation.group_supreme_admin'):
            return False
        if not user.has_group('tp_admin_delegation.group_original_admin'):
            return False
        return not user._tp_has_live_admin_grant()

    def _tp_is_system_admin(self, company=None, lock=False):
        """True for every active co-equal System Admin (Supreme Admin or active `system_admin` grant)."""
        self.ensure_one()
        user = self.sudo().with_context(active_test=False)
        if not user.active or user.share or not user.has_group('base.group_system'):
            return False
        if not user.has_group('tp_admin_delegation.group_original_admin'):
            return False
        if user._tp_is_supreme_admin():
            return True if company is None else bool(user.company_ids & company)
        live_any = user._tp_live_admin_level(lock=lock)
        if live_any:
            allowed = user.company_ids & (company if company is not None else self.env.companies)
            if not allowed:
                return False
            return user._tp_live_admin_level(company=allowed, lock=lock) == 'system_admin'
        # Fallback for direct `group_original_admin` test fixtures without a delegation row.
        return True if company is None else bool(user.company_ids & company)

    def _tp_is_original_admin(self, company=None, lock=False):
        """Co-equal System Admin authority (both Supreme Admin and granted `Admin hệ thống`)."""
        self.ensure_one()
        return self._tp_is_system_admin(company=company, lock=lock)

    def _tp_is_granted_admin(self, company=None, lock=False):
        """True only for an active internal regular `Admin` (`admin_level='admin'`), not System Admin."""
        self.ensure_one()
        user = self.sudo().with_context(active_test=False)
        if not user.active or user.share or not user.has_group('base.group_system'):
            return False
        if user._tp_is_system_admin(company=company, lock=lock):
            return False
        allowed = user.company_ids & self.env.companies
        if company is not None:
            allowed &= company
        if not allowed:
            return False
        return user._tp_live_admin_level(company=allowed, lock=lock) == 'admin'

    def _tp_admin_tier(self, company=None, lock=False):
        """Canonical authoritative tier: 'supreme_admin', 'system_admin', 'admin', or 'user'."""
        self.ensure_one()
        if self._tp_is_supreme_admin():
            return 'supreme_admin'
        if self._tp_is_system_admin(company=company, lock=lock):
            return 'system_admin'
        if self._tp_is_granted_admin(company=company, lock=lock):
            return 'admin'
        return 'user'

    def _tp_is_main_admin(self):
        """Full system business administration (Supreme Admin, System Admin, and regular Admin)."""
        self.ensure_one()
        user = self.sudo().with_context(active_test=False)
        return bool(
            user._tp_is_system_admin()
            or user._tp_is_granted_admin()
            or (user.active and not user.share and user.has_group('base.group_system')),
        )

    def _tp_admin_lock(self, exclusive=False):
        """Serialize grant/revoke and scope transitions across concurrent transactions."""
        self.ensure_one()
        function = 'pg_advisory_xact_lock' if exclusive else 'pg_advisory_xact_lock_shared'
        self.env.cr.execute(f'SELECT {function}(%s, %s)', [LOCK_NAMESPACE, self.id])
        if exclusive:
            self.env.cr.execute(
                'UPDATE res_users SET tp_admin_scope_revision=COALESCE(tp_admin_scope_revision, 0)+1 WHERE id=%s',
                [self.id],
            )
        self.env.cr.execute(
            'SELECT id FROM tp_uy_quyen_quan_tri WHERE user_id=%s ORDER BY id FOR SHARE',
            [self.id],
        )
        self.env.cr.execute('SELECT id FROM res_users WHERE id=%s FOR SHARE', [self.id])
        self.invalidate_recordset(['active', 'share', 'company_ids', 'group_ids', 'all_group_ids', 'tp_admin_scope_revision'])

    def _tp_has_admin_delegation(self, company=None, lock=False):
        """Legacy limited-department delegation is retired by DEC-053 (all grants are full admin)."""
        self.ensure_one()
        if lock and not self.env.cr.readonly:
            self._tp_admin_lock()
        return False

    def _tp_delegation_scope(self, company):
        self.ensure_one()
        return self.env['hr.department'].sudo().browse(), False

    def _tp_delegation_departments(self, company=None):
        self.ensure_one()
        return self.env['hr.department'].sudo().browse()

    def _tp_delegated_other_department(self, company, departments, lock=False):
        self.ensure_one()
        return False

    def _tp_delegation_domain(self, company_field='company_id', department_field='department_id'):
        self.ensure_one()
        return Domain.FALSE

    @api.model
    def get_tp_admin_capabilities(self):
        """Caller capability summary from single authoritative backend source."""
        user = self.env['res.users'].browse(self.env.uid)
        tier = user._tp_admin_tier() if user.exists() else 'user'
        supreme = tier == 'supreme_admin'
        system_admin = tier in ('supreme_admin', 'system_admin')
        regular_admin = tier == 'admin'
        full_admin = user._tp_is_main_admin() if user.exists() else False
        return {
            'level': 'main' if system_admin else 'delegated' if regular_admin else 'business',
            'admin_tier': tier,
            'admin_tier_label': (
                SYSTEM_ADMIN_LABEL if system_admin
                else GRANTED_ADMIN_LABEL if regular_admin
                else BUSINESS_USER_LABEL
            ),
            'is_supreme_admin': supreme,
            'is_system_admin': system_admin,
            'is_original_admin': system_admin,
            'is_full_admin': full_admin,
            'is_regular_admin': regular_admin,
            'can_manage_delegation': system_admin,
            'can_manage_system_admins': system_admin,
            'can_demote_system_admins': system_admin,
            'can_manage_supreme_admin': supreme,
            'can_self_edit_attendance': system_admin,
            'delegated': False,
            'scope': (
                SUPREME_SCOPE_TEXT if supreme
                else ORIGINAL_SCOPE_TEXT if system_admin
                else GRANTED_SCOPE_TEXT if regular_admin
                else ''
            ),
            'department_ids': [],
        }


class AdminDelegation(models.Model):
    _name = 'tp.admin.delegation'
    _table = 'tp_uy_quyen_quan_tri'
    _description = 'Sổ cấp và thu hồi quyền quản trị toàn hệ thống'
    _order = 'id desc'

    user_id = fields.Many2one('res.users', string='Tài khoản', required=True, ondelete='restrict', index=True, readonly=True)
    company_id = fields.Many2one('res.company', string='Công ty', required=True, ondelete='restrict', index=True, readonly=True)
    admin_level = fields.Selection(
        ADMIN_LEVEL_SELECTION,
        string='Mức quyền quản trị',
        required=True,
        default='admin',
        readonly=True,
    )
    state = fields.Selection(
        [('active', 'Đang hiệu lực (Quản trị viên)'), ('revoked', 'Đã thu hồi')],
        string='Trạng thái',
        required=True,
        readonly=True,
    )
    granted_by_id = fields.Many2one('res.users', string='Người cấp quyền', required=True, ondelete='restrict', readonly=True)
    granted_at = fields.Datetime(string='Thời điểm cấp quyền', required=True, readonly=True)
    grant_reason = fields.Text(string='Lý do cấp quyền', required=True, readonly=True)
    migrated_at = fields.Datetime(string='Thời điểm chuẩn hóa toàn hệ thống', readonly=True)
    revoked_by_id = fields.Many2one('res.users', string='Người thu hồi', ondelete='restrict', readonly=True)
    revoked_at = fields.Datetime(string='Thời điểm thu hồi', readonly=True)
    revoke_reason = fields.Text(string='Lý do thu hồi', readonly=True)

    _one_live = models.UniqueIndex(
        '(user_id, company_id) WHERE state=\'active\'',
        'Tài khoản đã được cấp quyền quản trị tại công ty này.',
    )
    _reason_required = models.Constraint('CHECK(length(btrim(grant_reason)) > 0)', 'Cần lý do cấp quyền.')
    _revoked_audit = models.Constraint(
        "CHECK(state != 'revoked' OR (revoked_by_id IS NOT NULL AND revoked_at IS NOT NULL AND length(btrim(revoke_reason)) > 0))",
        'Thu hồi phải giữ người thực hiện, thời điểm và lý do.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('_tp_delegation_ledger') is not _LEDGER:
            raise AccessError(self.env._('Chỉ Admin hệ thống được cấp hoặc thay đổi quyền quản trị qua thao tác đã xác thực.'))
        return super().create(vals_list)

    def write(self, vals):
        if (self.env.context.get('_tp_admin_migrate') is _MIGRATE
                and set(vals) <= {'migrated_at', 'admin_level'}):
            return super().write(vals)
        if (self.env.context.get('_tp_delegation_ledger') is not _LEDGER
                or set(vals) != {'state', 'revoked_by_id', 'revoked_at', 'revoke_reason'}
                or vals.get('state') != 'revoked'
                or any(row.state != 'active' for row in self)):
            raise AccessError(self.env._('Sổ cấp quyền quản trị không được sửa; chỉ Admin hệ thống được thu hồi/đổi cấp qua thao tác đã xác thực.'))
        return super().write(vals)

    def unlink(self):
        raise AccessError(self.env._('Giữ nguyên lịch sử cấp và thu hồi quyền quản trị.'))

    @api.model
    def _invalidate_security_and_sessions(self):
        self.env.flush_all()
        self.env.invalidate_all()
        self.env['ir.access']._clear_caches()
        self.env.transaction.invalidate_access_cache()
        self.env.transaction.invalidate_ormcache()

    @api.model
    def _normalize_desired_level(self, operation, admin_level=None):
        if operation in ('revoke', 'none'):
            return 'none'
        if operation in ('admin', 'system_admin'):
            if admin_level and admin_level != operation:
                raise UserError(self.env._('Mức quyền quản trị đích không khớp thao tác.'))
            return operation
        if operation in ('grant', 'set_level'):
            level = admin_level or 'admin'
            if level not in ('admin', 'system_admin', 'none') or (operation == 'grant' and level == 'none'):
                raise UserError(self.env._('Mức quyền quản trị đích không hợp lệ.'))
            return level
        raise UserError(self.env._('Thao tác phân quyền quản trị không hợp lệ.'))

    @api.model
    def _change(self, user, company, operation, reason, admin_level=None, source='rpc'):
        # Always authenticate the true caller (env.uid), never trusting env.su or client context.
        actor = self.env['res.users'].browse(self.env.uid)
        if not actor.exists() or not actor._tp_is_system_admin():
            raise AccessError(self.env._('Chỉ Admin hệ thống được cấp, thay đổi cấp hoặc thu hồi quyền quản trị.'))
        desired_level = self._normalize_desired_level(operation, admin_level=admin_level)
        if not isinstance(reason, str) or not reason.strip():
            raise UserError(self.env._('Vui lòng nhập lý do thay đổi quyền quản trị.'))
        if not user or not company or len(user) != 1 or len(company) != 1:
            raise AccessError(self.env._('Tài khoản hoặc công ty không hợp lệ.'))

        # Serialize globally across active System Admin checks and per actor/target in deterministic order.
        self.env.cr.execute('SELECT pg_advisory_xact_lock(%s, %s)', [LOCK_NAMESPACE, SYSTEM_GUARD_LOCK_KEY])
        for locked_uid in sorted({actor.id, user.id}):
            self.env['res.users'].browse(locked_uid)._tp_admin_lock(exclusive=(locked_uid == user.id))
        self.env.cr.execute(
            'SELECT id FROM res_users WHERE id IN %s ORDER BY id FOR UPDATE',
            [tuple(sorted({actor.id, user.id}))],
        )
        self.env.cr.execute(
            'SELECT id FROM tp_uy_quyen_quan_tri WHERE user_id=%s ORDER BY id FOR UPDATE',
            [user.id],
        )
        actor.invalidate_recordset()
        user.invalidate_recordset()
        if not actor._tp_is_system_admin():
            raise AccessError(self.env._('Quyền Admin hệ thống của bạn không còn hiệu lực.'))

        target = user.sudo().with_context(active_test=False)
        actor_companies = actor.sudo().company_ids & self.env.companies
        if company not in actor_companies or company not in target.company_ids:
            raise AccessError(self.env._('Tài khoản hoặc công ty không thuộc phạm vi quản lý.'))
        if set(target.company_ids.ids) - set(actor.sudo().company_ids.ids):
            raise AccessError(self.env._('Tài khoản đích có công ty ngoài phạm vi của bạn.'))

        protected = _system_protected_users(self.env)
        if target.id == actor.id or target in protected or target._tp_is_supreme_admin():
            raise AccessError(self.env._(
                'Không áp dụng thay đổi quyền quản trị lên tài khoản hệ thống, chính mình hoặc Admin hệ thống tối cao.',
            ))

        full_group = _sync_full_admin_group_profile(self.env)
        orig_group = self.env.ref('tp_admin_delegation.group_original_admin').sudo()
        supreme_group = self.env.ref('tp_admin_delegation.group_supreme_admin').sudo()
        group_system = self.env.ref('base.group_system').sudo()
        group_erp = self.env.ref('base.group_erp_manager').sudo()

        ledger = self.sudo().with_context(_tp_delegation_ledger=_LEDGER)
        current_rows = ledger.search([
            ('user_id', '=', target.id),
            ('company_id', '=', company.id),
            ('state', '=', 'active'),
        ])
        current_row = current_rows[:1]
        if current_row:
            before_level = current_row.admin_level or 'admin'
        elif orig_group in target.all_group_ids:
            before_level = 'system_admin'
        else:
            before_level = 'none'

        if desired_level == before_level:
            if desired_level == 'none':
                raise UserError(self.env._('Không có quyền quản trị viên đang hiệu lực để thu hồi.'))
            raise UserError(self.env._('Tài khoản hiện đang ở mức quyền đã chọn.'))

        now = fields.Datetime.now()
        clean_reason = reason.strip()

        # Check active internal account constraints when granting or upgrading.
        if desired_level in ('admin', 'system_admin') and (
            before_level == 'none' or (before_level == 'admin' and desired_level == 'system_admin')
        ):
            if (target.share or not target.active or getattr(target, 'tp_hr_locked', False)
                    or not target.has_group('base.group_user')):
                raise AccessError(self.env._('Chỉ cấp hoặc nâng quyền quản trị cho tài khoản nhân sự nội bộ đang mở.'))
        if before_level == 'none' and desired_level in ('admin', 'system_admin'):
            if ((group_system in target.all_group_ids or group_erp in target.all_group_ids)
                    and full_group not in target.group_ids and orig_group not in target.group_ids):
                raise UserError(self.env._(
                    'Tài khoản đang có quyền quản trị hệ thống từ nguồn nhóm khác; hãy kiểm tra lại trước khi cấp.',
                ))

        # Check last-System-Admin guard before removing System Admin status.
        if before_level == 'system_admin' and desired_level in ('admin', 'none'):
            root_user = self.env.ref('base.user_root', raise_if_not_found=False)
            other_sys_candidates = self.env['res.users'].sudo().search([
                ('active', '=', True),
                ('share', '=', False),
                ('id', 'not in', [target.id, root_user.id if root_user else 0]),
                ('tp_hr_locked', '=', False),
            ])
            remaining_sys = [u for u in other_sys_candidates if u._tp_is_system_admin()]
            if not remaining_sys:
                raise UserError(self.env._('Hệ thống phải luôn giữ ít nhất một Admin hệ thống đang hoạt động.'))

        if before_level == 'none':
            action_type = 'grant'
        elif desired_level == 'none':
            action_type = 'revoke'
        elif before_level == 'admin' and desired_level == 'system_admin':
            action_type = 'upgrade'
        else:
            action_type = 'downgrade'

        if current_rows:
            current_rows.write({
                'state': 'revoked',
                'revoked_by_id': actor.id,
                'revoked_at': now,
                'revoke_reason': clean_reason,
            })
            # Flush revocation BEFORE creating the replacement live row so partial UniqueIndex
            # `tp_admin_delegation_one_live` (`WHERE state='active'`) sees no live conflict.
            ledger.flush_model()

        new_delegation = ledger.browse()
        if desired_level in ('admin', 'system_admin'):
            new_delegation = ledger.create({
                'user_id': target.id,
                'company_id': company.id,
                'admin_level': desired_level,
                'state': 'active',
                'granted_by_id': actor.id,
                'granted_at': now,
                'migrated_at': now,
                'grant_reason': clean_reason,
            })

        # Flush ledger writes so SQL authority helpers see the new tier immediately.
        ledger.flush_model()
        remaining_live = ledger.search([
            ('user_id', '=', target.id),
            ('state', '=', 'active'),
        ])
        live_levels = {row.admin_level or 'admin' for row in remaining_live}
        cmds = []
        if 'system_admin' in live_levels:
            if orig_group not in target.group_ids:
                cmds.append(Command.link(orig_group.id))
            if full_group in target.group_ids:
                cmds.append(Command.unlink(full_group.id))
            if supreme_group in target.group_ids:
                cmds.append(Command.unlink(supreme_group.id))
        elif 'admin' in live_levels:
            if full_group not in target.group_ids:
                cmds.append(Command.link(full_group.id))
            if orig_group in target.group_ids:
                cmds.append(Command.unlink(orig_group.id))
            if supreme_group in target.group_ids:
                cmds.append(Command.unlink(supreme_group.id))
        else:
            for grp in (full_group, orig_group, supreme_group):
                if grp and grp in target.group_ids:
                    cmds.append(Command.unlink(grp.id))

        if cmds:
            target.with_context(_tp_admin_provision=_ADMIN_PROVISION).write({'group_ids': cmds})

        self._invalidate_security_and_sessions()
        target.invalidate_recordset()

        # Verify zero hidden/leftover admin authority after downgrade or revoke.
        if 'system_admin' not in live_levels:
            if orig_group in target.all_group_ids or target._tp_is_system_admin():
                raise UserError(self.env._('Không thể hoàn tất hạ/thu quyền vì nhóm Admin hệ thống vẫn còn hiệu lực.'))
        if not live_levels:
            still_admin = (
                target.has_group('base.group_system')
                or target.has_group('base.group_erp_manager')
                or orig_group in target.all_group_ids
                or full_group in target.all_group_ids
            )
            if still_admin:
                remaining_sources = (target.group_ids.filtered(
                    lambda g: bool(g.all_implied_ids & (group_system | group_erp | orig_group | full_group)),
                )).mapped('display_name')
                raise UserError(self.env._(
                    'Không thể xác nhận thu hồi vì tài khoản vẫn còn quyền quản trị từ nhóm: %(groups)s. '
                    'Vui lòng gỡ nguồn nhóm quản trị trực tiếp trước.',
                    groups=', '.join(remaining_sources) or 'base.group_system',
                ))

        from .guards import _assert_at_least_one_original_admin  # noqa: PLC0415

        _assert_at_least_one_original_admin(self.env)

        employee = self.env['hr.employee'].sudo().with_context(active_test=False).search([
            ('user_id', '=', target.id),
            ('company_id', '=', company.id),
        ], limit=1)
        self.env['tp.admin.delegation.history'].sudo().with_context(_tp_delegation_ledger=_LEDGER).create({
            'company_id': company.id,
            'user_id': target.id,
            'employee_id': employee.id or False,
            'delegation_id': (new_delegation or current_row).id or False,
            'action_type': action_type,
            'level_before': before_level,
            'level_after': desired_level,
            'actor_id': actor.id,
            'changed_at': now,
            'reason': clean_reason,
            'source': source if source in ('ui', 'rpc', 'migration') else 'rpc',
        })

        self._invalidate_security_and_sessions()
        if 'tp.hr.attendance.correction' in self.env:
            self.env['tp.hr.attendance.correction'].sudo()._tp_refresh_reviewers(companies=company)
        if 'bus.bus' in self.env:
            bus = self.env['bus.bus'].sudo()
            recipients = (target | actor).filtered(lambda u: u.active and not u.share and company in u.company_ids)
            if orig_group:
                recipients |= orig_group.sudo().user_ids.filtered(
                    lambda u: u.active and not u.share and company in u.company_ids,
                )
            for u in recipients:
                bus._sendone(u, 'tp_request/updated', {
                    'event': 'authority_changed',
                    'action_type': action_type,
                    'company_id': company.id,
                    'target_user_id': target.id,
                })
        _logger.info(
            'DEC-076 %s (%s -> %s) executed by system_admin uid=%s on target uid=%s company=%s source=%s',
            action_type, before_level, desired_level, actor.id, target.id, company.id, source,
        )
        return True

    @api.model
    def _migrate_admin_system_001(self):
        """Idempotently migrate existing admins to multi-System-Admin model without auto-promoting regular Admins."""
        full_group = _sync_full_admin_group_profile(self.env)
        orig_group = self.env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
        supreme_group = self.env.ref('tp_admin_delegation.group_supreme_admin', raise_if_not_found=False)
        group_system = self.env.ref('base.group_system', raise_if_not_found=False)
        if not full_group or not orig_group or not supreme_group or not group_system:
            return {}
        orig_group = orig_group.sudo()
        supreme_group = supreme_group.sudo()
        group_system = group_system.sudo()

        # 0. Backfill NULL admin_level rows on historical ledger entries strictly as 'admin' (never auto-promote).
        self.env.cr.execute(
            "UPDATE tp_uy_quyen_quan_tri SET admin_level = 'admin' WHERE admin_level IS NULL OR btrim(admin_level) = ''",
        )
        self.invalidate_model()

        non_human = self.env['res.users'].sudo().browse()
        for xmlid in ('base.user_root', 'base.public_user', 'base.template_portal_user',
                      'base.template_portal_user_id', 'base.default_user'):
            ref = self.env.ref(xmlid, raise_if_not_found=False)
            if ref and ref._name == 'res.users':
                non_human |= ref.sudo()

        self.env.cr.execute('SELECT DISTINCT user_id FROM tp_uy_quyen_quan_tri')
        ever_delegated_uids = {row[0] for row in self.env.cr.fetchall()}

        # 1. Seed group_original_admin + group_supreme_admin ONLY on base.user_admin and pre-existing
        #    original admins that have NEVER gone through tp.admin.delegation.
        candidates = self.env['res.users'].sudo().with_context(active_test=False).browse()
        user_admin = self.env.ref('base.user_admin', raise_if_not_found=False)
        if user_admin and not user_admin.sudo().share and user_admin.id not in ever_delegated_uids:
            candidates |= user_admin.sudo()
        existing_sys_users = self.env['res.users'].sudo().search([
            ('active', '=', True),
            ('share', '=', False),
            ('id', 'not in', list(ever_delegated_uids | set(non_human.ids))),
        ])
        for sys_user in existing_sys_users:
            if (orig_group in sys_user.group_ids and group_system in sys_user.all_group_ids) or (
                group_system in sys_user.all_group_ids and full_group not in sys_user.group_ids
            ):
                candidates |= sys_user

        supreme_seeded = []
        for orig_user in candidates:
            add_cmds = []
            if orig_group not in orig_user.group_ids:
                add_cmds.append(Command.link(orig_group.id))
            if supreme_group not in orig_user.group_ids:
                add_cmds.append(Command.link(supreme_group.id))
            if add_cmds:
                orig_user.with_context(_tp_admin_migrate=_MIGRATE).write({'group_ids': add_cmds})
                supreme_seeded.append(orig_user.id)

        # 2. Synchronize active delegation rows strictly by their explicit `admin_level`.
        active_rows = self.sudo().search([('state', '=', 'active')], order='id')
        now = fields.Datetime.now()
        migrated_uids = []
        already_uids = []
        skipped_uids = []
        protected = _system_protected_users(self.env)

        by_user = {}
        for row in active_rows:
            by_user.setdefault(row.user_id.id, self.sudo().browse())
            by_user[row.user_id.id] |= row

        for uid, user_rows in by_user.items():
            target_sudo = self.env['res.users'].sudo().with_context(active_test=False).browse(uid)
            if (not target_sudo.active or target_sudo.share or not target_sudo.has_group('base.group_user')
                    or target_sudo in protected):
                skipped_uids.append(target_sudo.id)
                continue
            levels = {r.admin_level or 'admin' for r in user_rows}
            want_orig = 'system_admin' in levels
            cmds = []
            if want_orig:
                if orig_group not in target_sudo.group_ids:
                    cmds.append(Command.link(orig_group.id))
                if full_group in target_sudo.group_ids:
                    cmds.append(Command.unlink(full_group.id))
                if supreme_group in target_sudo.group_ids:
                    cmds.append(Command.unlink(supreme_group.id))
            else:
                if full_group not in target_sudo.group_ids:
                    cmds.append(Command.link(full_group.id))
                if orig_group in target_sudo.group_ids:
                    cmds.append(Command.unlink(orig_group.id))
                if supreme_group in target_sudo.group_ids:
                    cmds.append(Command.unlink(supreme_group.id))

            changed = False
            if cmds:
                target_sudo.with_context(_tp_admin_provision=_ADMIN_PROVISION).write({'group_ids': cmds})
                self.env.cr.execute(
                    'UPDATE res_users SET tp_admin_scope_revision=COALESCE(tp_admin_scope_revision, 0)+1 WHERE id=%s',
                    [target_sudo.id],
                )
                migrated_uids.append(target_sudo.id)
                changed = True
            else:
                already_uids.append(target_sudo.id)
            unmarked = user_rows.filtered(lambda r: not r.migrated_at)
            if unmarked:
                unmarked.with_context(_tp_admin_migrate=_MIGRATE).write({'migrated_at': now})
                changed = True
            if changed:
                _logger.info(
                    'DEC-076 synchronized active grant user uid=%s (levels=%s)',
                    target_sudo.id, sorted(levels),
                )

        self._invalidate_security_and_sessions()
        return {
            'supreme_admin_ids': sorted(supreme_seeded),
            'original_admin_ids': sorted(candidates.ids),
            'migrated_user_ids': sorted(migrated_uids),
            'already_full_user_ids': sorted(already_uids),
            'skipped_user_ids': sorted(skipped_uids),
        }

    @api.model
    def _migrate_admin_full_001(self):
        """Compatibility entry point delegating to idempotent `_migrate_admin_system_001`."""
        return self._migrate_admin_system_001()

    @api.model
    def _cleanup_stale_technical_and_inactive_groups(self):
        """Audit-logged cleanup of lingering technical groups on non-System-Admins and admin groups on inactive users."""
        protected = _system_protected_users(self.env)
        grp_no_one = self.env.ref('base.group_no_one', raise_if_not_found=False)
        grp_cv = self.env.ref('hr_recruitment.group_applicant_cv_display', raise_if_not_found=False)
        grp_rec_user = self.env.ref('hr_recruitment.group_hr_recruitment_user', raise_if_not_found=False)
        grp_rec_mgr = self.env.ref('hr_recruitment.group_hr_recruitment_manager', raise_if_not_found=False)
        grp_full = self.env.ref('tp_admin_delegation.group_full_admin', raise_if_not_found=False)

        inactive_strip_xmlids = (
            'tp_admin_delegation.group_supreme_admin',
            'tp_admin_delegation.group_original_admin',
            'tp_admin_delegation.group_full_admin',
            'base.group_system',
            'base.group_erp_manager',
            'hr.group_hr_manager',
        )
        inactive_strip_groups = self.env['res.groups'].sudo().browse()
        for xid in inactive_strip_xmlids:
            g = self.env.ref(xid, raise_if_not_found=False)
            if g and g._name == 'res.groups':
                inactive_strip_groups |= g.sudo()

        active_grant_uids = set(
            self.sudo().search([('state', '=', 'active')]).mapped('user_id').ids
        )
        internal_users = self.env['res.users'].sudo().with_context(active_test=False).search([
            ('share', '=', False),
        ])

        cleaned_technical = []
        cleaned_inactive = []
        for u in internal_users:
            if u in protected:
                continue
            direct_gids = set(u.group_ids.ids)
            cmds = []
            removed_names = []

            if not u._tp_is_system_admin():
                if grp_no_one and grp_no_one.id in direct_gids:
                    cmds.append(Command.unlink(grp_no_one.id))
                    removed_names.append('base.group_no_one')
                if grp_cv and grp_cv.id in direct_gids:
                    allowed_cv = any(
                        rg and rg.sudo() in u.all_group_ids
                        for rg in (grp_rec_user, grp_rec_mgr, grp_full)
                    )
                    if not allowed_cv:
                        cmds.append(Command.unlink(grp_cv.id))
                        removed_names.append('hr_recruitment.group_applicant_cv_display')

            if not u.active and u.id not in active_grant_uids:
                for sg in inactive_strip_groups:
                    if sg.id in direct_gids:
                        cmds.append(Command.unlink(sg.id))
                        removed_names.append(sg.full_name)

            if cmds:
                u.with_context(_tp_admin_provision=_ADMIN_PROVISION, _tp_admin_migrate=_MIGRATE).write({
                    'group_ids': cmds,
                })
                self.env.cr.execute(
                    'UPDATE res_users SET tp_admin_scope_revision=COALESCE(tp_admin_scope_revision, 0)+1 WHERE id=%s',
                    [u.id],
                )
                entry = {'uid': u.id, 'login': u.login, 'active': u.active, 'removed': removed_names}
                if u.active:
                    cleaned_technical.append(entry)
                else:
                    cleaned_inactive.append(entry)
                _logger.info(
                    'RBAC-AUDIT-001 group hygiene cleaned uid=%s login=%s active=%s removed=%s',
                    u.id, u.login, u.active, removed_names,
                )

        if cleaned_technical or cleaned_inactive:
            self._invalidate_security_and_sessions()
        return {
            'cleaned_technical': cleaned_technical,
            'cleaned_inactive': cleaned_inactive,
        }


class AdminDelegationHistory(models.Model):
    _name = 'tp.admin.delegation.history'
    _table = 'tp_lich_su_uy_quyen_quan_tri'
    _description = 'Lịch sử cấp, chuyển cấp và thu hồi quyền quản trị'
    _order = 'changed_at desc, id desc'

    company_id = fields.Many2one('res.company', string='Công ty', required=True, ondelete='restrict', readonly=True)
    user_id = fields.Many2one('res.users', string='Tài khoản được tác động', required=True, ondelete='restrict', index=True, readonly=True)
    employee_id = fields.Many2one('hr.employee', string='Nhân viên liên kết', ondelete='set null', readonly=True)
    delegation_id = fields.Many2one('tp.admin.delegation', string='Bản ghi sổ quyền', ondelete='set null', readonly=True)
    action_type = fields.Selection(
        [
            ('grant', 'Cấp quyền mới'),
            ('upgrade', 'Nâng lên Admin hệ thống'),
            ('downgrade', 'Hạ xuống Admin'),
            ('revoke', 'Thu hồi quyền quản trị'),
            ('migration', 'Chuẩn hóa dữ liệu'),
        ],
        string='Thao tác',
        required=True,
        readonly=True,
    )
    level_before = fields.Selection(
        [
            ('none', BUSINESS_USER_LABEL),
            ('admin', GRANTED_ADMIN_LABEL),
            ('system_admin', SYSTEM_ADMIN_LABEL),
            ('supreme_admin', SUPREME_ADMIN_LABEL),
        ],
        string='Quyền trước',
        required=True,
        readonly=True,
    )
    level_after = fields.Selection(
        [
            ('none', BUSINESS_USER_LABEL),
            ('admin', GRANTED_ADMIN_LABEL),
            ('system_admin', SYSTEM_ADMIN_LABEL),
        ],
        string='Quyền sau',
        required=True,
        readonly=True,
    )
    actor_id = fields.Many2one('res.users', string='Người thực hiện', required=True, ondelete='restrict', readonly=True)
    changed_at = fields.Datetime(string='Thời điểm', required=True, readonly=True)
    reason = fields.Text(string='Lý do thay đổi', required=True, readonly=True)
    source = fields.Selection(
        [('ui', 'Giao diện'), ('rpc', 'Hệ thống / RPC'), ('migration', 'Migration')],
        string='Nguồn',
        required=True,
        default='ui',
        readonly=True,
    )

    def check_access(self, operation):
        if not self.env.su:
            caller = self.env['res.users'].browse(self.env.uid)
            if not caller.exists() or not caller._tp_is_system_admin():
                raise AccessError(self.env._('Nhật ký phân quyền quản trị chỉ dành cho Admin hệ thống.'))
        return super().check_access(operation)

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('_tp_delegation_ledger') is not _LEDGER:
            raise AccessError(self.env._('Không được ghi trực tiếp nhật ký chuyển cấp quyền quản trị.'))
        return super().create(vals_list)

    def write(self, vals):
        raise AccessError(self.env._('Nhật ký phân quyền quản trị chỉ đọc, không được chỉnh sửa.'))

    def unlink(self):
        raise AccessError(self.env._('Nhật ký phân quyền quản trị không được xóa.'))


class AdminEmployee(models.Model):
    _inherit = 'hr.employee'

    tp_admin_level = fields.Selection(
        [
            ('business', BUSINESS_USER_LABEL),
            ('delegated', GRANTED_ADMIN_LABEL),
            ('main', SYSTEM_ADMIN_LABEL),
        ],
        compute='_compute_tp_admin_level',
        string='Loại tài khoản',
    )
    tp_admin_scope = fields.Text(compute='_compute_tp_admin_level', string='Phạm vi quản trị')
    tp_can_manage_delegation = fields.Boolean(compute='_compute_tp_admin_level')
    tp_is_supreme_admin = fields.Boolean(compute='_compute_tp_admin_level')

    @api.depends('user_id', 'company_id')
    @api.depends_context('uid', 'allowed_company_ids')
    def _compute_tp_admin_level(self):
        from .guards import account_actor_uid, account_target_kind  # noqa: PLC0415

        caller = self.env['res.users'].browse(account_actor_uid(self.env))
        caller_is_sys = bool(caller.exists() and caller._tp_is_system_admin())
        for employee in self:
            user = employee.sudo().with_context(active_test=False).user_id
            kind = account_target_kind(user) if user else 'employee'
            is_supreme = kind == 'supreme_admin'
            if kind == 'supreme_admin':
                employee.tp_admin_level = 'main'
                employee.tp_admin_scope = SUPREME_SCOPE_TEXT
            elif kind == 'system_admin':
                employee.tp_admin_level = 'main'
                employee.tp_admin_scope = ORIGINAL_SCOPE_TEXT
            elif kind == 'granted_admin':
                employee.tp_admin_level = 'delegated'
                employee.tp_admin_scope = GRANTED_SCOPE_TEXT
            else:
                employee.tp_admin_level = 'business'
                employee.tp_admin_scope = BUSINESS_SCOPE_TEXT
            employee.tp_is_supreme_admin = is_supreme
            employee.tp_can_manage_delegation = caller_is_sys

    def _tp_admin_wizard_action(self, initial_choice=False):
        self.ensure_one()
        caller = self.env['res.users'].browse(self.env.uid)
        if not caller.exists() or not caller._tp_is_system_admin():
            raise AccessError(self.env._('Chỉ Admin hệ thống được cấp, thay đổi hoặc thu hồi quyền quản trị viên.'))
        self.check_access('read')
        if not self.user_id:
            raise UserError(self.env._('Cần tạo tài khoản cá nhân trước khi cấp quyền quản trị viên.'))
        vals = {'employee_id': self.id}
        if initial_choice in ('admin', 'system_admin', 'revoke'):
            vals['target_choice'] = initial_choice
            if initial_choice == 'revoke':
                vals['operation'] = 'revoke'
                vals['manage_choice'] = 'revoke'
            else:
                vals['operation'] = 'grant'
                vals['grant_choice'] = initial_choice
                vals['manage_choice'] = initial_choice
        wizard = self.env['tp.admin.delegation.wizard'].create(vals)
        return {
            'type': 'ir.actions.act_window',
            'res_model': wizard._name,
            'res_id': wizard.id,
            'view_mode': 'form',
            'target': 'new',
            'name': 'Cấp / Thay đổi quyền quản trị',
        }

    def action_tp_manage_admin_role(self):
        return self._tp_admin_wizard_action(initial_choice=False)

    def action_tp_grant_admin(self):
        return self._tp_admin_wizard_action(initial_choice=False)

    def action_tp_revoke_admin(self):
        return self._tp_admin_wizard_action(initial_choice='revoke')


class AdminDelegationWizard(models.TransientModel):
    _name = 'tp.admin.delegation.wizard'
    _table = 'tp_tam_uy_quyen_quan_tri'
    _description = 'Cấp, thay đổi cấp hoặc thu hồi quyền quản trị'

    employee_id = fields.Many2one('hr.employee', required=True, readonly=True, string='Nhân viên liên kết')
    user_id = fields.Many2one(related='employee_id.user_id', readonly=True, string='Người dùng')
    user_login = fields.Char(related='employee_id.user_id.login', readonly=True, string='Tên đăng nhập')
    expected_user_id = fields.Many2one('res.users', readonly=True)
    company_id = fields.Many2one(related='employee_id.company_id', readonly=True, string='Công ty')
    department_id = fields.Many2one(related='employee_id.department_id', readonly=True, string='Phòng ban')

    current_level = fields.Selection(
        [
            ('none', BUSINESS_USER_LABEL),
            ('admin', GRANTED_ADMIN_LABEL),
            ('system_admin', SYSTEM_ADMIN_LABEL),
            ('supreme_admin', SUPREME_ADMIN_LABEL),
        ],
        compute='_compute_current_state',
        string='Mức quyền hiện tại',
    )
    current_is_supreme = fields.Boolean(compute='_compute_current_state')
    target_is_self = fields.Boolean(compute='_compute_current_state')

    # Never pre-select the highest level by default! Both default to False.
    grant_choice = fields.Selection(
        [
            ('admin', 'Admin — Quản trị nghiệp vụ theo quyền Admin hiện tại (không cấp quyền quản trị cho người khác)'),
            ('system_admin', 'Admin hệ thống — Đầy đủ quyền quản trị hệ thống (cấp và thu hồi cả hai mức quyền)'),
        ],
        default=False,
        string='Mức quyền mới',
    )
    manage_choice = fields.Selection(
        [
            ('admin', 'Admin — Quản trị nghiệp vụ theo quyền Admin hiện tại (không cấp quyền quản trị cho người khác)'),
            ('system_admin', 'Admin hệ thống — Đầy đủ quyền quản trị hệ thống (cấp và thu hồi cả hai mức quyền)'),
            ('revoke', 'Thu hồi quyền quản trị — Trả về Người dùng thông thường (không khóa tài khoản)'),
        ],
        default=False,
        string='Mức quyền mới / Thao tác',
    )
    target_choice = fields.Selection(
        [
            ('admin', GRANTED_ADMIN_LABEL),
            ('system_admin', SYSTEM_ADMIN_LABEL),
            ('revoke', 'Thu hồi quyền quản trị'),
        ],
        default=False,
        string='Lựa chọn áp dụng',
    )
    # Kept for API / unit test backward compatibility (`operation`: 'grant' / 'revoke').
    operation = fields.Selection(
        [('grant', 'Cấp quyền quản trị viên'), ('revoke', 'Thu hồi quyền quản trị viên')],
        default=False,
        string='Thao tác',
    )
    reason = fields.Text(string='Lý do thay đổi')
    scope_preview = fields.Text(compute='_compute_preview', string='Xác nhận trước khi lưu')

    @api.depends('employee_id', 'user_id', 'company_id')
    def _compute_current_state(self):
        from .guards import account_actor_uid  # noqa: PLC0415

        caller_id = account_actor_uid(self.env)
        for wizard in self:
            user = wizard.employee_id.sudo().with_context(active_test=False).user_id
            company = wizard.company_id
            if not user:
                wizard.current_level = 'none'
                wizard.current_is_supreme = False
                wizard.target_is_self = False
            else:
                tier = user._tp_admin_tier(company=company if company else None)
                wizard.current_level = 'none' if tier == 'user' else tier
                wizard.current_is_supreme = tier == 'supreme_admin'
                wizard.target_is_self = user.id == caller_id

    @api.onchange('grant_choice')
    def _onchange_grant_choice(self):
        if self.grant_choice:
            self.target_choice = self.grant_choice
            self.manage_choice = self.grant_choice
            self.operation = 'grant'

    @api.onchange('manage_choice')
    def _onchange_manage_choice(self):
        if self.manage_choice:
            self.target_choice = self.manage_choice
            if self.manage_choice in ('admin', 'system_admin'):
                self.grant_choice = self.manage_choice
                self.operation = 'grant'
            else:
                self.operation = 'revoke'

    def _effective_target_choice(self):
        self.ensure_one()
        if self.current_level == 'none':
            choice = self.grant_choice or self.target_choice
            if not choice and self.operation == 'grant':
                choice = 'admin'
            return choice
        choice = self.manage_choice or self.target_choice
        if not choice:
            if self.operation == 'revoke':
                choice = 'revoke'
            elif self.operation == 'grant':
                choice = 'admin'
        return choice

    def check_access(self, operation):
        if not self.env.su:
            caller = self.env['res.users'].browse(self.env.uid)
            if not caller.exists() or not caller._tp_is_system_admin():
                raise AccessError(self.env._('Chỉ Admin hệ thống được cấp, thay đổi hoặc thu hồi quyền quản trị viên.'))
        return super().check_access(operation)

    @api.model_create_multi
    def create(self, vals_list):
        caller = self.env['res.users'].browse(self.env.uid)
        if not caller.exists() or not caller._tp_is_system_admin():
            raise AccessError(self.env._('Chỉ Admin hệ thống được cấp, thay đổi hoặc thu hồi quyền quản trị viên.'))
        for vals in vals_list:
            employee = self.env['hr.employee'].browse(vals.get('employee_id')).exists()
            employee.check_access('read')
            vals['expected_user_id'] = employee.user_id.id
            choice = vals.get('target_choice') or vals.get('manage_choice') or vals.get('grant_choice')
            if choice in ('admin', 'system_admin'):
                vals['target_choice'] = choice
                vals['grant_choice'] = choice
                vals['manage_choice'] = choice
                vals.setdefault('operation', 'grant')
            elif choice == 'revoke' or vals.get('operation') == 'revoke':
                vals['target_choice'] = 'revoke'
                vals['manage_choice'] = 'revoke'
                vals['operation'] = 'revoke'
        return super().create(vals_list)

    def write(self, vals):
        caller = self.env['res.users'].browse(self.env.uid)
        if not caller.exists() or not caller._tp_is_system_admin():
            raise AccessError(self.env._('Chỉ Admin hệ thống được cấp, thay đổi hoặc thu hồi quyền quản trị viên.'))
        if set(vals) & {'employee_id', 'expected_user_id'}:
            raise AccessError(self.env._('Tài khoản đích đã chốt khi mở hộp thoại; hãy mở lại nếu muốn đổi người nhận.'))
        synced = dict(vals)
        if 'grant_choice' in synced and synced['grant_choice'] in ('admin', 'system_admin'):
            synced['target_choice'] = synced['grant_choice']
            synced['manage_choice'] = synced['grant_choice']
            synced['operation'] = 'grant'
        elif synced.get('manage_choice'):
            synced['target_choice'] = synced['manage_choice']
            synced['operation'] = 'revoke' if synced['manage_choice'] == 'revoke' else 'grant'
        return super().write(synced)

    @api.depends('employee_id', 'user_id', 'current_level', 'grant_choice', 'manage_choice', 'target_choice', 'operation')
    def _compute_preview(self):
        level_labels = {
            'none': BUSINESS_USER_LABEL,
            'admin': GRANTED_ADMIN_LABEL,
            'system_admin': SYSTEM_ADMIN_LABEL,
            'supreme_admin': SUPREME_ADMIN_LABEL,
        }
        for wizard in self:
            emp = wizard.employee_id.sudo()
            login = emp.user_id.login or '—'
            dept_name = emp.department_id.name or 'Chưa khai báo'
            job_name = emp.job_id.name or emp.job_title or 'Chưa khai báo'
            before_label = level_labels.get(wizard.current_level, BUSINESS_USER_LABEL)
            if wizard.current_is_supreme:
                wizard.scope_preview = (
                    f'Tài khoản: {emp.name} ({login}) — {dept_name} / {job_name}.\n'
                    'Tài khoản này là Admin hệ thống tối cao (quản trị gốc), được bảo vệ; '
                    'không thể thay đổi cấp hoặc thu hồi qua hộp thoại này.'
                )
                continue
            if wizard.target_is_self:
                wizard.scope_preview = (
                    f'Tài khoản: {emp.name} ({login}).\n'
                    'Không được tự thay đổi hoặc tự thu hồi mức quyền quản trị của chính mình.'
                )
                continue
            choice = wizard._effective_target_choice()
            if not choice:
                wizard.scope_preview = (
                    f'Tài khoản được tác động: {emp.name} ({login}) — {dept_name} / {job_name}.\n'
                    f'Quyền hiện tại: {before_label}.\n'
                    'Vui lòng chọn rõ mức quyền mới (Admin hoặc Admin hệ thống) hoặc Thu hồi quyền quản trị trước khi xác nhận.'
                )
                continue
            after_label = BUSINESS_USER_LABEL if choice == 'revoke' else level_labels[choice]
            if choice == 'admin':
                scope_detail = (
                    '• Toàn quyền quản trị nghiệp vụ các phòng ban (gồm phòng của chính mình): HR, KH-KD, Dự án, Hợp đồng, Kho, Báo cáo, Yêu cầu, Chấm công (duyệt đề nghị & dữ liệu khuôn mặt nhân viên), Thông báo được cấp.\n'
                    '• Giữ nguyên chức vụ và phòng ban nhân sự; không được cấp/thu quyền quản trị hoặc dùng chức năng cấu hình/kỹ thuật chỉ dành cho Admin hệ thống (Quản trị chấm công & sửa công trực tiếp, Cài đặt hệ thống).'
                )
            elif choice == 'system_admin':
                scope_detail = (
                    '• Đồng cấp mọi quyền của Admin hệ thống: toàn bộ quyền nghiệp vụ + cấu hình hệ thống/kỹ thuật/bảo mật, Quản trị chấm công & sửa công trực tiếp (cả của mình và người khác), Toàn bộ thông báo & sổ quyền phát, Giám sát/Can thiệp Request, Cấu hình AI & Audit Log.\n'
                    '• Được cấp và thu hồi cả hai mức quyền Admin và Admin hệ thống (trừ tài khoản Admin hệ thống tối cao và chính mình).'
                )
            else:
                scope_detail = (
                    '• Gỡ hoàn toàn vai trò Admin / Admin hệ thống và hủy phiên đăng nhập/capability cũ ngay lập tức.\n'
                    '• Khác với khóa tài khoản: tài khoản KHÔNG bị khóa đăng nhập và vẫn giữ nguyên phòng ban, chức vụ cùng các quyền nhân viên/nghiệp vụ vốn có.'
                )
            wizard.scope_preview = (
                f'Tài khoản được tác động: {emp.name} ({login}) — {dept_name} / {job_name}\n'
                f'Quyền trước: {before_label}  →  Quyền sau: {after_label}\n'
                f'Phạm vi quyền sẽ có:\n{scope_detail}'
            )

    @check_identity
    def action_apply(self):
        self.ensure_one()
        caller = self.env['res.users'].browse(self.env.uid)
        if not caller.exists() or not caller._tp_is_system_admin():
            raise AccessError(self.env._('Chỉ Admin hệ thống được cấp, thay đổi hoặc thu hồi quyền quản trị viên.'))
        choice = self._effective_target_choice()
        if not choice:
            raise UserError(self.env._('Vui lòng chọn rõ mức quyền (Admin, Admin hệ thống) hoặc Thu hồi quyền quản trị.'))
        if not (self.reason or '').strip():
            raise UserError(self.env._('Nhập lý do cấp, chuyển cấp hoặc thu hồi quyền quản trị.'))
        self.employee_id.check_access('read')
        self.env.cr.execute('SELECT id FROM hr_employee WHERE id=%s FOR UPDATE', [self.employee_id.id])
        self.employee_id.invalidate_recordset(['user_id', 'company_id'])
        self.invalidate_recordset(['user_id', 'company_id'])
        if not self.user_id or self.user_id != self.expected_user_id:
            raise UserError(self.env._('Tài khoản đã đổi. Vui lòng mở lại hộp thoại.'))
        level_map = {'admin': 'admin', 'system_admin': 'system_admin', 'revoke': 'none'}
        desired = level_map[choice]
        action_texts = {
            'admin': 'Đã đặt mức quyền Admin',
            'system_admin': 'Đã đặt mức quyền Admin hệ thống',
            'revoke': 'Đã thu hồi quyền quản trị về Người dùng thông thường',
        }
        with self.env.cr.savepoint():
            self.env['tp.admin.delegation']._change(
                self.user_id,
                self.company_id,
                'set_level',
                self.reason,
                admin_level=desired,
                source='ui',
            )
            self.employee_id.message_post(
                body=self.env._(
                    '%(action)s cho %(login)s. Lý do: %(reason)s',
                    action=action_texts[choice],
                    login=self.user_id.login,
                    reason=self.reason.strip(),
                ),
            )
        return {'type': 'ir.actions.act_window_close'}
