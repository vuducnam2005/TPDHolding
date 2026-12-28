import logging

from odoo import SUPERUSER_ID, api

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """SUBSIDIARY-ORG-001: Initialize subsidiaries (XN22.12, Công nghệ, TACICO) & detach their departments cleanly."""
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    _logger.info('Running tp_organization 20.0.3.0.0 SUBSIDIARY-ORG-001 migration...')
    # Ensure hr_employee_public SQL view includes tp_subsidiary_id before any public reads.
    env['hr.employee.public'].init()
    summary = env['tp.subsidiary']._tp_run_subsidiary_migration()
    _logger.info('Completed tp_organization 20.0.3.0.0 migration: %s', summary)
