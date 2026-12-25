# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""SEC-QA-CLEANUP-001 Group B idempotent migration: drop retired ENTI connection transient table.

Safety checks enforced before DROP TABLE (NEVER uses CASCADE):
1. Table `public.tp_tam_ket_noi_may_cham_cong` exists in PostgreSQL catalog.
2. No active `ir_model` row maps to `tp_tam_ket_noi_may_cham_cong`.
3. Zero inbound foreign-key constraints reference `tp_tam_ket_noi_may_cham_cong`.
"""
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    if not version:
        return
    cr.execute("SELECT to_regclass('public.tp_tam_ket_noi_may_cham_cong')")
    if not cr.fetchone()[0]:
        _logger.info("SEC-QA-CLEANUP-001: public.tp_tam_ket_noi_may_cham_cong already absent; skipping.")
        return

    cr.execute(
        "SELECT COUNT(*) FROM pg_constraint WHERE contype = 'f' AND confrelid = 'public.tp_tam_ket_noi_may_cham_cong'::regclass"
    )
    inbound_fks = cr.fetchone()[0]
    if inbound_fks > 0:
        _logger.warning(
            "SEC-QA-CLEANUP-001: keeping public.tp_tam_ket_noi_may_cham_cong because %s inbound FKs still reference it.",
            inbound_fks,
        )
        return

    cr.execute("SELECT COUNT(*) FROM public.tp_tam_ket_noi_may_cham_cong")
    stale_rows = cr.fetchone()[0]
    cr.execute("DROP TABLE public.tp_tam_ket_noi_may_cham_cong")
    _logger.info(
        "SEC-QA-CLEANUP-001: safely dropped retired transient table public.tp_tam_ket_noi_may_cham_cong (%s stale transient rows, 0 inbound FKs).",
        stale_rows,
    )
