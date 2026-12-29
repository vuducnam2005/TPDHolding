"""Idempotent post-migration 20.0.3.2.0: reorder canonical subsidiaries to Công nghệ (10) -> TACICO (20) -> XN22.12 (30)."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if 'tp.subsidiary' in env:
        env['tp.subsidiary']._tp_sync_canonical_subsidiary_sequences()
