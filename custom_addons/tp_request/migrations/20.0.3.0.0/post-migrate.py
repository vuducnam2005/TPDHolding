# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Idempotent post-migration 20.0.3.0.0: ensure AUTH_PASSWORD_RESET system request type exists."""
from odoo import SUPERUSER_ID, api


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    if 'tp.request' in env:
        env['tp.request'].sudo()._tp_ensure_password_reset_request_type()
