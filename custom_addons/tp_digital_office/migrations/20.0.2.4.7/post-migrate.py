# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Backfill tp_assigner_user_id & tp_verifier_user_id on existing meeting-minute tasks (BUG-020)."""


def migrate(cr, version):
    if not version:
        return
    cr.execute(
        """
        SELECT column_name
        FROM information_schema.columns
        WHERE table_name = 'project_task'
          AND column_name IN ('tp_assigner_user_id', 'tp_verifier_user_id')
        """
    )
    cols = {r[0] for r in cr.fetchall()}
    if not {"tp_assigner_user_id", "tp_verifier_user_id"} <= cols:
        return
    cr.execute(
        """
        UPDATE project_task pt
        SET tp_assigner_user_id = COALESCE(pt.tp_assigner_user_id, m.chair_user_id, m.secretary_user_id, m.issued_by_id, pt.create_uid),
            tp_verifier_user_id = COALESCE(pt.tp_verifier_user_id, m.chair_user_id, m.secretary_user_id, m.issued_by_id, pt.create_uid)
        FROM tp_dau_viec_bien_ban_hop ai
        JOIN tp_bien_ban_hop m ON m.id = ai.minute_id
        WHERE ai.task_id = pt.id
          AND (pt.tp_assigner_user_id IS NULL OR pt.tp_verifier_user_id IS NULL)
        """
    )
