# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 Group B idempotent migration: drop orphan column `current_user_id` on `tp_tam_tai_khoan_nhan_vien`.

Safety checks enforced before ALTER TABLE ... DROP COLUMN (NEVER uses CASCADE):
1. Column `current_user_id` exists on `public.tp_tam_tai_khoan_nhan_vien`.
2. No `ir_model_fields` row still registers `current_user_id` on `tp.hr.account.wizard`.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT attnum
          FROM pg_attribute
         WHERE attrelid = to_regclass('public.tp_tam_tai_khoan_nhan_vien')
           AND attname = 'current_user_id'
           AND NOT attisdropped
        """
    )
    row = cr.fetchone()
    if not row:
        _logger.info("SEC-QA-CLEANUP-001: tp_tam_tai_khoan_nhan_vien.current_user_id already absent; skipping.")
        return

    cr.execute(
        "SELECT COUNT(*) FROM ir_model_fields WHERE model = 'tp.hr.account.wizard' AND name = 'current_user_id' AND store = TRUE"
    )
    if cr.fetchone()[0] > 0:
        _logger.warning("SEC-QA-CLEANUP-001: current_user_id still stored in ir_model_fields; skipping drop.")
        return

    cr.execute("ALTER TABLE public.tp_tam_tai_khoan_nhan_vien DROP COLUMN current_user_id")
    _logger.info("SEC-QA-CLEANUP-001: safely dropped orphan column public.tp_tam_tai_khoan_nhan_vien.current_user_id.")
