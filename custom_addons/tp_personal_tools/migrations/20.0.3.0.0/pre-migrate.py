# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).


def migrate(cr, version):
    """Create the stored flag beforehand, so the ORM does not recompute (and re-date) every event."""
    cr.execute("ALTER TABLE calendar_event ADD COLUMN IF NOT EXISTS tp_schedule_cancelled boolean DEFAULT false")
    cr.execute("ALTER TABLE calendar_event ALTER COLUMN tp_schedule_cancelled DROP DEFAULT")
