"""Idempotent post-migration 20.0.3.1.0: normalize 'Bộ phận Công nghệ' -> 'Công nghệ' & 'Bộ phận TACICO' -> 'TACICO'."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if 'tp.subsidiary' in env:
        env['tp.subsidiary']._tp_run_subsidiary_migration()
