# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """Hide redundant cascade account_profile_change rows created within the same transaction."""
    env = api.Environment(cr, SUPERUSER_ID, {})
    hidden_count = env["tp.hr.employee.audit"]._tp_deduplicate_cascade_audit()
    _logger.info(
        "tp_hr_workspace migration 20.0.1.36.0 completed: hid %d duplicate cascade audit rows.",
        hidden_count,
    )
