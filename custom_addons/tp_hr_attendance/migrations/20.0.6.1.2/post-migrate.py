# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""ATT-FIRST-LAST-HOTFIX-001 idempotent post-migration (tp_hr_attendance 20.0.6.1.2).

1. Switch existing ``device_gateway`` sources using ``punch_mode='auto'`` to ``'first_last'``
   so an accidental touch-screen state switch on the office ZKTeco terminal (e.g., stuck
   ``punch_state='5'`` / ``overtime_out``) never turns the morning check-in into check-out.
2. Re-project all mapped raw device events from ``2026-12-30`` onward (and any mapped event
   with non-default ``punch_state`` since ``active_from_date``) in ascending date order to
   automatically repair attendance day summaries & sessions while preserving 100% of
   approved corrections, ``clear_day`` tombstones, ``manual_note``, and ``late_override_set``.
"""
from collections import defaultdict
from datetime import date
import logging

from odoo import SUPERUSER_ID, api

from odoo.addons.tp_hr_attendance.models.attendance_common import DEFAULT_TZ, internal, local_now

_logger = logging.getLogger(__name__)

HOTFIX_REPROJECT_START_DATE = date(2026, 12, 30)


def migrate(cr, version):
    if not version:
        return
    env = api.Environment(cr, SUPERUSER_ID, {})
    Source = env["tp.hr.attendance.source"].sudo()
    Event = env["tp.hr.attendance.event"].sudo()
    Employee = env["hr.employee"].sudo().with_context(active_test=False)

    # 1. Switch device_gateway sources currently on 'auto' -> 'first_last'
    auto_sources = Source.search([
        ("kind", "=", "device_gateway"),
        ("punch_mode", "=", "auto"),
    ])
    if auto_sources:
        internal(auto_sources).write({"punch_mode": "first_last"})
        Source.flush_model(["punch_mode"])
        _logger.info(
            "ATT-FIRST-LAST-HOTFIX-001: switched %s device_gateway source(s) (%s) punch_mode auto -> first_last.",
            len(auto_sources),
            auto_sources.ids,
        )

    # 2. Collect all mapped (source_id, employee_id, local_date) pairs needing repair
    Event.flush_model(["source_id", "employee_id", "local_date", "state", "processing_state", "punch_state"])
    cr.execute("""
        SELECT DISTINCT e.source_id, e.employee_id, e.local_date
          FROM tp_su_kien_cham_cong_tho e
          JOIN tp_nguon_cham_cong s ON s.id = e.source_id
         WHERE s.kind = 'device_gateway'
           AND e.state = 'mapped'
           AND e.employee_id IS NOT NULL
           AND COALESCE(e.processing_state, '') NOT IN ('error', 'ignored', 'duplicate')
           AND (s.active_from_date IS NULL OR e.local_date >= s.active_from_date)
           AND (
               e.local_date >= %s
               OR COALESCE(e.punch_state, '') NOT IN ('0', '')
           )
         ORDER BY e.local_date ASC, e.source_id ASC, e.employee_id ASC
    """, [HOTFIX_REPROJECT_START_DATE])
    pairs = cr.fetchall()

    reprojected_count = 0
    changed_count = 0
    superseded_count = 0
    changed_dates_by_source = defaultdict(set)
    changed_emps_by_source = defaultdict(set)

    for source_id, emp_id, work_date in pairs:
        source = Source.browse(source_id).exists()
        employee = Employee.browse(emp_id).exists()
        if not source or not employee:
            continue
        proj = source._tp_device_project_employee_day(employee, work_date)
        reprojected_count += 1

        day_events = Event.search([
            ("source_id", "=", source.id),
            ("employee_id", "=", employee.id),
            ("local_date", "=", work_date),
            ("state", "=", "mapped"),
            ("processing_state", "not in", ("error", "ignored", "duplicate")),
        ])
        target_proc = proj["processing_state"]
        target_err = proj.get("error_message") or False
        stale_events = day_events.filtered(
            lambda ev, tp=target_proc, te=target_err: ev.processing_state != tp or (ev.error_message or False) != te
        )
        if stale_events:
            internal(stale_events).write({
                "processing_state": target_proc,
                "error_message": target_err,
            })

        if target_proc == "superseded_correction":
            superseded_count += 1
        if proj["changed"]:
            changed_count += 1
            changed_dates_by_source[source.id].add(work_date)
            changed_emps_by_source[source.id].add(employee.id)

    # 3. Broadcast realtime update for repaired dates per source
    for source_id, dates in changed_dates_by_source.items():
        source = Source.browse(source_id).exists()
        if not source or not dates:
            continue
        source._tp_notify_attendance_updated(
            dates=dates,
            health="ok",
            employee_ids=sorted(changed_emps_by_source[source_id]),
            change_type="punch_updated",
            received_clock=local_now(source.timezone or DEFAULT_TZ).strftime("%H:%M:%S"),
            queue_depth=source.queue_depth,
            pending_map_count=source._tp_gateway_pending_map_count(),
        )

    repaired_dates = sorted({d.isoformat() for dates in changed_dates_by_source.values() for d in dates})
    _logger.info(
        "ATT-FIRST-LAST-HOTFIX-001 (20.0.6.1.2): switched_sources=%s, checked_pairs=%s, "
        "repaired_days=%s, preserved_approved_corrections=%s, repaired_dates=%s.",
        len(auto_sources),
        reprojected_count,
        changed_count,
        superseded_count,
        repaired_dates,
    )
