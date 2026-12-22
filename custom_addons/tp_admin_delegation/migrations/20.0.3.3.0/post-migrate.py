"""Idempotent upgrade migration syncing 3-tier admin implied groups (incl. hr_recruitment for hr.job).

Never creates new admin grants, never revives revoked grants, and never auto-promotes regular Admins.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    if 'tp.admin.delegation' not in env:
        return
    full_grp = env.ref('tp_admin_delegation.group_full_admin', raise_if_not_found=False)
    orig_grp = env.ref('tp_admin_delegation.group_original_admin', raise_if_not_found=False)
    before = {
        'active_grants': env['tp.admin.delegation'].sudo().search_count([('state', '=', 'active')]),
        'revoked_grants': env['tp.admin.delegation'].sudo().search_count([('state', '=', 'revoked')]),
        'full_implied_count': len(full_grp.sudo().implied_ids) if full_grp else 0,
        'orig_implied_count': len(orig_grp.sudo().implied_ids) if orig_grp else 0,
    }
    report = env['tp.admin.delegation']._migrate_admin_system_001()
    after = {
        'active_grants': env['tp.admin.delegation'].sudo().search_count([('state', '=', 'active')]),
        'revoked_grants': env['tp.admin.delegation'].sudo().search_count([('state', '=', 'revoked')]),
        'full_implied_count': len(full_grp.sudo().implied_ids) if full_grp else 0,
        'orig_implied_count': len(orig_grp.sudo().implied_ids) if orig_grp else 0,
    }
    _logger.info(
        'tp_admin_delegation 20.0.3.3.0 migration complete: before=%s after=%s report=%s',
        before, after, report,
    )
