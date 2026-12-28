# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Backend release-status guards for direct /web/action/load, /web/action/run, and RPC calls."""

from odoo.exceptions import AccessError
from odoo.http import request, route

from odoo.addons.web.controllers.action import Action, MissingActionError
from odoo.addons.web.controllers.dataset import DataSet
from odoo.addons.web.controllers.utils import clean_action, is_user_internal

from odoo.addons.tp_branding.release_registry import (
    UNRELEASED_ACTION_TAG,
    UNRELEASED_MESSAGE,
    find_unreleased_feature_for_action,
    find_unreleased_feature_for_model,
    find_unreleased_feature_for_rpc,
    require_feature_released,
)


def _build_unreleased_client_action(feature, requested=''):
    return {
        'id': False,
        'type': 'ir.actions.client',
        'tag': UNRELEASED_ACTION_TAG,
        'name': 'Chức năng chưa được phát hành',
        'target': 'current',
        'params': {
            'feature_key': feature['key'],
            'feature_label': feature['label'],
            'requested': str(requested or ''),
            'message': UNRELEASED_MESSAGE,
        },
    }


def _resolve_action_xmlid(env, action_model, action_id):
    if not action_model or not action_id:
        return ''
    env.cr.execute(
        """
        SELECT module || '.' || name
        FROM ir_model_data
        WHERE model = %s AND res_id = %s
        LIMIT 1
        """,
        (action_model, int(action_id)),
    )
    row = env.cr.fetchone()
    return row[0] if row else ''


_SYSTEM_ADMIN_ONLY_MODELS = frozenset({
    'res.config.settings',
    'ir.module.module',
    'base.module.update',
    'base.module.upgrade',
    'base.module.uninstall',
    'ir.actions.server',
    'tp.admin.delegation',
    'tp.admin.delegation.history',
})
_SYSTEM_ADMIN_ONLY_XMLIDS = frozenset({
    'base.action_res_users',
    'base_setup.action_general_configuration',
    'base.action_res_config_settings',
    'base.open_module_tree',
    'base.action_server_action',
    'tp_admin_delegation.action_tp_admin_delegation_history',
    'tp_hr_attendance.action_sources',
    'tp_hr_attendance.action_source_records',
    'tp_hr_attendance.action_events',
    'tp_hr_attendance.action_rules',
})
_SYSTEM_ADMIN_ONLY_PATHS = frozenset({
    'settings',
    'apps',
    'users',
    'nguon-cham-cong',
    'cham-cong-ban-ghi-nguon',
    'cham-cong-su-kien-cham-cong',
})


def _enforce_system_admin_only_action(env, action_dict=None, xmlid='', res_model='', path=''):
    effective_model = res_model or (action_dict.get('res_model') if isinstance(action_dict, dict) else '') or ''
    effective_path = path or (action_dict.get('path') if isinstance(action_dict, dict) else '') or ''
    if (
        xmlid not in _SYSTEM_ADMIN_ONLY_XMLIDS
        and effective_model not in _SYSTEM_ADMIN_ONLY_MODELS
        and effective_path not in _SYSTEM_ADMIN_ONLY_PATHS
    ):
        return
    user = env.user
    is_sys_admin = user._tp_is_system_admin() if hasattr(user, '_tp_is_system_admin') else user._is_system()
    if not is_sys_admin:
        raise AccessError(env._('Chức năng quản trị kỹ thuật hệ thống chỉ dành cho Admin hệ thống.'))


def _enforce_module_role_action_guards(env, action_dict=None, xmlid='', res_model='', path=''):
    """Enforce backend action-level RBAC for Equipment (BUG-025) and CRM (BUG-027)."""
    effective_model = res_model or (action_dict.get('res_model') if isinstance(action_dict, dict) else '') or ''
    effective_path = path or (action_dict.get('path') if isinstance(action_dict, dict) else '') or ''
    effective_tag = (action_dict.get('tag') if isinstance(action_dict, dict) else '') or ''
    user = env.user

    # 1. Kho thiết bị văn phòng: only system/business admins or live department equipment delegates
    is_equip_target = (
        xmlid.startswith(('tp_equipment.', 'maintenance.'))
        or effective_tag.startswith('tp_equipment.')
        or effective_model in ('maintenance.equipment', 'maintenance.request', 'maintenance.equipment.category')
        or effective_model.startswith('tp.equipment.')
        or effective_path == 'thiet-bi'
        or effective_path.startswith('thiet-bi-')
    )
    if is_equip_target and not user.has_group('base.group_system'):
        allowed_delegate = False
        if effective_model and effective_model in env and hasattr(env[effective_model], '_tp_equipment_delegate_check'):
            try:
                env[effective_model]._tp_equipment_delegate_check()
                allowed_delegate = True
            except AccessError:
                allowed_delegate = False
        if not allowed_delegate:
            raise AccessError(
                env._('Bạn không có quyền truy cập Kho thiết bị văn phòng. Liên hệ quản trị hệ thống nếu cần.')
            )

    # 2. CRM: only users holding tp_partner.group_partner_viewer (or system/business admin)
    is_crm_target = (
        xmlid.startswith(('tp_partner.', 'crm.', 'contacts.', 'tp_crm_project_bridge.'))
        or effective_tag.startswith('tp_partner.')
        or effective_model.startswith(('tp.partner.', 'crm.'))
        or effective_path in ('doi-tac', 'contacts', 'crm')
        or effective_path.startswith(('doi-tac-', 'crm-'))
    )
    if is_crm_target:
        viewer_grp = env.ref('tp_partner.group_partner_viewer', raise_if_not_found=False)
        if viewer_grp and not (user.has_group('tp_partner.group_partner_viewer') or user.has_group('base.group_system')):
            raise AccessError(
                env._('Bạn không có quyền truy cập phân hệ CRM. Vui lòng liên hệ quản trị viên nếu cần cấp quyền.')
            )


def _require_internal_session_user():
    uid = request.session.uid
    if not uid or not is_user_internal(uid):
        raise AccessError(request.env._('Chức năng chỉ dành cho tài khoản nhân sự nội bộ.'))


class TpReleaseActionController(Action):

    @route('/web/action/load', type='jsonrpc', auth='user', readonly=True)
    def load(self, action_id, context=None):
        _require_internal_session_user()
        if context:
            request.update_context(**context)

        raw_requested = action_id
        Actions = request.env['ir.actions.actions']
        resolved_xmlid = ''
        try:
            numeric_id = int(action_id)
        except (ValueError, TypeError):
            raw_str = str(action_id or '').strip()
            unreleased_pre = find_unreleased_feature_for_action(
                request.env,
                xmlid=raw_str if '.' in raw_str else '',
                tag=raw_str if '.' in raw_str else '',
                path=raw_str if '.' not in raw_str else '',
            )
            if unreleased_pre:
                return _build_unreleased_client_action(unreleased_pre, requested=raw_requested)
            _enforce_system_admin_only_action(
                request.env,
                xmlid=raw_str if '.' in raw_str else '',
                path=raw_str if '.' not in raw_str else '',
            )
            _enforce_module_role_action_guards(
                request.env,
                xmlid=raw_str if '.' in raw_str else '',
                path=raw_str if '.' not in raw_str else '',
            )
            try:
                if '.' in raw_str:
                    action = request.env.ref(raw_str)
                    assert action._name.startswith('ir.actions.')
                    resolved_xmlid = raw_str
                else:
                    action = Actions.sudo().search([('path', '=', raw_str)], limit=1)
                    assert action
                numeric_id = action.id
            except Exception as exc:
                raise MissingActionError(request.env._('The action “%s” does not exist.', action_id)) from exc

        base_action = Actions.browse([numeric_id]).sudo().read(['type'])
        if not base_action:
            raise MissingActionError(request.env._('The action “%s” does not exist', action_id))

        action_type = base_action[0]['type']
        resolved_xmlid = resolved_xmlid or _resolve_action_xmlid(request.env, action_type, numeric_id)

        if action_type == 'ir.actions.act_window':
            result = request.env[action_type].sudo().browse([numeric_id])._get_action_dict()
            cleaned = clean_action(result, env=request.env) if result else False
        else:
            recs = request.env[action_type].sudo().browse([numeric_id]).read()
            cleaned = clean_action(recs[0], env=request.env) if recs else False

        if isinstance(cleaned, dict):
            unreleased = find_unreleased_feature_for_action(
                request.env,
                action_dict=cleaned,
                xmlid=resolved_xmlid,
            )
            if unreleased:
                return _build_unreleased_client_action(unreleased, requested=raw_requested)
            _enforce_system_admin_only_action(
                request.env,
                action_dict=cleaned,
                xmlid=resolved_xmlid,
            )
            _enforce_module_role_action_guards(
                request.env,
                action_dict=cleaned,
                xmlid=resolved_xmlid,
            )
        return cleaned

    @route('/web/action/run', type='jsonrpc', auth='user')
    def run(self, action_id, context=None):
        _require_internal_session_user()
        if context:
            request.update_context(**context)
        action = request.env['ir.actions.server'].browse([int(action_id)])
        xmlid = _resolve_action_xmlid(request.env, 'ir.actions.server', action.id)
        unreleased = find_unreleased_feature_for_action(
            request.env,
            xmlid=xmlid,
            path=getattr(action.sudo(), 'path', ''),
            res_model=getattr(action.sudo(), 'model_name', ''),
        )
        if unreleased:
            return _build_unreleased_client_action(unreleased, requested=xmlid or action.id)
        _enforce_system_admin_only_action(
            request.env,
            xmlid=xmlid,
            path=getattr(action.sudo(), 'path', ''),
            res_model=getattr(action.sudo(), 'model_name', ''),
        )
        _enforce_module_role_action_guards(
            request.env,
            xmlid=xmlid,
            path=getattr(action.sudo(), 'path', ''),
            res_model=getattr(action.sudo(), 'model_name', ''),
        )
        result = super().run(action_id, context=None)
        if isinstance(result, dict):
            res_xid = result.get('xml_id') or _resolve_action_xmlid(
                request.env, result.get('type'), result.get('id'),
            )
            unreleased_res = find_unreleased_feature_for_action(
                request.env,
                action_dict=result,
                xmlid=res_xid,
            )
            if unreleased_res:
                return _build_unreleased_client_action(unreleased_res, requested=res_xid or result.get('id'))
        return result

    @route('/web/action/load_breadcrumbs', type='jsonrpc', auth='user', readonly=True)
    def load_breadcrumbs(self, actions):
        _require_internal_session_user()
        sanitized = []
        blocked_indexes = {}
        for idx, entry in enumerate(actions or ()):
            if isinstance(entry, dict) and entry.get('model') and not entry.get('action'):
                if find_unreleased_feature_for_model(request.env, entry.get('model')):
                    blocked_indexes[idx] = {'error': UNRELEASED_MESSAGE}
                    continue
            sanitized.append((idx, entry))

        results_map = dict(blocked_indexes)
        if sanitized:
            parent_results = super().load_breadcrumbs([entry for _idx, entry in sanitized])
            for (orig_idx, _entry), res in zip(sanitized, parent_results):
                results_map[orig_idx] = res
        return [results_map.get(i, {'error': UNRELEASED_MESSAGE}) for i in range(len(actions or ()))]


class TpReleaseDataSetController(DataSet):

    def _tp_enforce_release_gate(self, model, method):
        _require_internal_session_user()
        feature = find_unreleased_feature_for_rpc(request.env, model, method)
        if not feature:
            return
        if model in (feature.get('dedicated_models') or ()) and model in request.env:
            # Preserve normal RBAC ACL behavior before returning release-status block.
            request.env[model].check_access('read')
        require_feature_released(request.env, feature['key'])

    @route(['/web/dataset/call_kw', '/web/dataset/call_kw/<path:path>'], type='jsonrpc', auth='user', readonly=DataSet._call_kw_readonly)
    def call_kw(self, model, method, args, kwargs, path=None):
        self._tp_enforce_release_gate(model, method)
        return super().call_kw(model, method, args, kwargs, path=path)

    @route(['/web/dataset/call_button', '/web/dataset/call_button/<path:path>'], type='jsonrpc', auth='user', readonly=DataSet._call_kw_readonly)
    def call_button(self, model, method, args, kwargs, path=None):
        self._tp_enforce_release_gate(model, method)
        return super().call_button(model, method, args, kwargs, path=path)
