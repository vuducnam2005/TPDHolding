"""RBAC-AUDIT-001 group hygiene migration (20.0.3.3.5).

1. Re-runs idempotent 3-tier admin sync (`_migrate_admin_system_001`).
2. Revokes lingering technical/recruitment groups (`base.group_no_one`,
   `hr_recruitment.group_applicant_cv_display`) from non-System-Admin internal accounts.
3. Strips lingering admin groups from inactive (`active=False`) accounts that hold no active delegation.
Never grants privileges to any account.
"""
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    env = api.Environment(cr, SUPERUSER_ID, {})
    if 'tp.admin.delegation' not in env:
        return
    Delegation = env['tp.admin.delegation']
    sync_report = Delegation._migrate_admin_system_001()
    hygiene_report = Delegation._cleanup_stale_technical_and_inactive_groups()
    _logger.info(
        'tp_admin_delegation 20.0.3.3.5 migration complete: sync=%s hygiene=%s',
        sync_report,
        hygiene_report,
    )
