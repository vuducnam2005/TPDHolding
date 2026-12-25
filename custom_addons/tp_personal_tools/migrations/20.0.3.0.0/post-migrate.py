# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
import logging

_logger = logging.getLogger(__name__)


def migrate(cr, version):
    """MEETING-SCHEDULE-GOV-001: every existing room booking becomes a "Trong công ty" schedule.

    Plain SQL on the new columns only: no record is created or deleted, `write_date` stays as it is,
    and nobody receives a notice or a task for a meeting booked before this release. Such a meeting
    gets its member tasks the next time it is changed.
    """
    cr.execute(
        """
        UPDATE calendar_event
           SET tp_schedule_scope = 'internal',
               tp_schedule_category = COALESCE(tp_schedule_category, 'internal_professional'),
               tp_schedule_cancelled = (active IS NOT TRUE OR tp_room_booking_state = 'cancelled')
         WHERE tp_room_id IS NOT NULL
           AND tp_schedule_scope IS NULL
        """,
    )
    _logger.info("tp_personal_tools 20.0.3.0.0: %s room bookings marked as internal schedules.", cr.rowcount)
