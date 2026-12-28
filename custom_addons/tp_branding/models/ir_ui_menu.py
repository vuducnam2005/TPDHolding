# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Central server-side menu release filtering (decoupled from RBAC groups)."""

from copy import deepcopy

from odoo import api, models

from odoo.addons.tp_branding.release_registry import (
    get_unreleased_menu_xmlids,
    is_feature_released,
)


class TpReleaseIrUiMenu(models.Model):
    _inherit = 'ir.ui.menu'

    @api.model
    def _tp_resolve_menu_ids_by_xmlids(self, xmlids):
        if not xmlids:
            return []
        clauses = []
        params = []
        for xid in sorted(xmlids):
            if '.' in xid:
                mod, name = xid.split('.', 1)
                clauses.append('(module = %s AND name = %s)')
                params.extend([mod, name])
        if not clauses:
            return []
        query = f"""
            SELECT res_id
            FROM ir_model_data
            WHERE model = 'ir.ui.menu' AND ({' OR '.join(clauses)})
        """
        self.env.cr.execute(query, tuple(params))
        return [int(r[0]) for r in self.env.cr.fetchall() if r[0]]

    @api.model
    def _tp_blocked_menu_ids_for_release(self):
        xmlids = set(get_unreleased_menu_xmlids(self.env))
        user = self.env.user
        is_restricted_business_admin = bool(
            hasattr(user, '_tp_is_system_admin')
            and not user._tp_is_system_admin()
            and (
                (hasattr(user, '_tp_is_granted_admin') and user._tp_is_granted_admin())
                or user.has_group('tp_admin_delegation.group_full_admin')
            )
        )
        if not user._is_system() or is_restricted_business_admin:
            xmlids.add('base.menu_management')
        if is_restricted_business_admin:
            xmlids.add('base.menu_administration')
        root_ids = self._tp_resolve_menu_ids_by_xmlids(xmlids)
        if not root_ids:
            return set()
        descendants = self.sudo().with_context(active_test=False).search([('id', 'child_of', root_ids)])
        return set(descendants.ids) | set(root_ids)

    @api.model
    def _visible_menu_ids(self, debug=False):
        visible = set(super()._visible_menu_ids(debug=debug))
        blocked = self._tp_blocked_menu_ids_for_release()
        if blocked:
            visible -= blocked
        return frozenset(visible)

    @api.model
    def load_menus(self, debug):
        result = deepcopy(super().load_menus(debug))
        blocked = self._tp_blocked_menu_ids_for_release()
        if blocked:
            for mid in blocked:
                result.pop(mid, None)
        valid_ids = {k for k in result.keys() if isinstance(k, int)}
        for _key, entry in list(result.items()):
            if not isinstance(entry, dict):
                continue
            children = entry.get('children') or []
            entry['children'] = [cid for cid in children if cid not in blocked and cid in valid_ids]

        if not is_feature_released(self.env, 'digital_office.meeting_minutes'):
            do_ids = self._tp_resolve_menu_ids_by_xmlids(('tp_digital_office.menu_digital_office_root',))
            for do_id in do_ids:
                if do_id in result and isinstance(result[do_id], dict):
                    result[do_id]['name'] = 'Thông báo nội bộ'
        return result
