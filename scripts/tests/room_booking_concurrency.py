# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
# OFFICE-ROOM-002 - two independent transactions booking the same room slot.
#
# Run inside `odoo-bin shell` (env is provided), on a TEST or DEV database only:
#   python odoo-bin shell -c <conf> -d <db> --no-http < scripts/tests/room_booking_concurrency.py
#
# Each worker opens its OWN cursor (own PostgreSQL connection), takes its snapshot, waits on a
# barrier so both are in flight together, calls the public RPC `tp_room_book`, holds the
# transaction 1.5 s and commits - wrapped in Odoo's own `retrying()` exactly like an HTTP
# request. Expected: same room -> exactly one ok, the other a business conflict, never two
# overlapping confirmed bookings after commit; different rooms -> both ok.
# Uses a dedicated QA room and the admin user; everything it creates is deleted at the end.
# ASCII only (piped through Windows PowerShell 5.1).

import json
import threading
import time
from datetime import date, datetime, timedelta

from odoo import SUPERUSER_ID, api
from odoo.http.retrying import retrying
from odoo.exceptions import ValidationError

assert env.cr.dbname in ("tp_tanphat_test", "tp_tanphat_review"), "QA writes require the isolated test/DEV DB"  # noqa: F821

REGISTRY = env.registry  # noqa: F821  (odoo shell global)
UID = env.ref("base.user_admin").id  # noqa: F821
STAMP = str(int(time.time()))
DAY = (date.today() + timedelta(days=400)).isoformat()


def setup_rooms():
    with REGISTRY.cursor() as cr:
        senv = api.Environment(cr, SUPERUSER_ID, {})
        Room = senv["tp.meeting.room"]
        ids = [
            Room.create({"code": "QA-CONC-%s-%s" % (STAMP, n), "name": "QA concurrency %s %s" % (STAMP, n), "capacity": 6}).id
            for n in (1, 2)
        ]
        cr.commit()
        return ids


def worker(results, idx, room_id, start, barrier, hold=1.5):
    attempts = {"n": 0}
    with REGISTRY.cursor() as cr:
        wenv = api.Environment(cr, UID, {"tz": "Asia/Ho_Chi_Minh"})

        def call():
            attempts["n"] += 1
            cr.execute("SELECT 1")  # snapshot taken now (REPEATABLE READ)
            if attempts["n"] == 1:
                barrier.wait(timeout=30)
            res = wenv["tp.meeting.room"].tp_room_book(
                {
                    "room_id": room_id,
                    "date": DAY,
                    "start_time": start,
                    "duration_minutes": 60,
                    "title": "QA concurrency %s worker %s" % (STAMP, idx),
                },
                "qa-conc-%s-%s-%s-%s" % (STAMP, room_id, start.replace(":", ""), idx),
            )
            time.sleep(hold)  # keep the room lock while the other transaction queues on it
            return res

        t0 = time.time()
        try:
            res = retrying(call, wenv, close_on_commit=False)
            cr.commit()
            results[idx] = {
                "ok": bool(res.get("ok")),
                "conflict": (res.get("conflict") or {}).get("slot_label"),
                "message_has_model_name": "calendar.event" in json.dumps(res, default=str),
                "attempts": attempts["n"],
                "seconds": round(time.time() - t0, 2),
            }
        except Exception as exc:  # noqa: BLE001 - reported, never swallowed silently
            cr.rollback()
            results[idx] = {"ok": False, "error": "%s: %s" % (type(exc).__name__, exc), "attempts": attempts["n"]}


def run_pair(room_a, room_b, start_a, start_b):
    results = {}
    barrier = threading.Barrier(2)
    threads = [
        threading.Thread(target=worker, args=(results, 1, room_a, start_a, barrier)),
        threading.Thread(target=worker, args=(results, 2, room_b, start_b, barrier)),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    return results


def overlapping_confirmed(room_id):
    with REGISTRY.cursor() as cr:
        cr.execute(
            """
            SELECT count(*) FROM calendar_event a JOIN calendar_event b
              ON a.id < b.id AND a.tp_room_id = b.tp_room_id
             AND a.tp_booking_start < b.tp_booking_stop AND a.tp_booking_stop > b.tp_booking_start
             WHERE a.tp_room_id = %s AND a.active AND b.active
               AND a.tp_room_booking_state = 'confirmed' AND b.tp_room_booking_state = 'confirmed'
            """,
            [room_id],
        )
        return cr.fetchone()[0]


def cleanup(room_ids):
    with REGISTRY.cursor() as cr:
        senv = api.Environment(cr, SUPERUSER_ID, {"active_test": False})
        events = senv["calendar.event"].search(
            ["|", ("tp_room_id", "in", room_ids), ("name", "=like", "QA concurrency%" + STAMP)])
        n = len(events)
        if "tp_calendar_event_id" in senv["project.task"]._fields:
            senv["project.task"].search([("tp_calendar_event_id", "in", events.ids)]).unlink()
        events.unlink()
        senv["tp.meeting.room"].browse(room_ids).unlink()
        cr.commit()
        return n


def booking(room_id, start="09:00", **extra):
    return {"room_id": room_id, "date": DAY, "start_time": start,
            "duration_minutes": 60, "title": "QA concurrency " + STAMP, **extra}


def transact(call, stamp=None):
    with REGISTRY.cursor() as cr:
        wenv = api.Environment(cr, UID, {"tz": "Asia/Ho_Chi_Minh"})
        if stamp:
            # Deterministic real-world case: separate transaction timestamps within one second.
            cr._now = stamp
        result = call(wenv)
        cr.commit()
        return result


def race_calls(calls):
    barrier = threading.Barrier(2)
    results = {}

    def run(idx, call):
        attempts = 0
        with REGISTRY.cursor() as cr:
            wenv = api.Environment(cr, UID, {"tz": "Asia/Ho_Chi_Minh"})

            def attempt():
                nonlocal attempts
                attempts += 1
                cr.execute("SELECT 1")
                if attempts == 1:
                    barrier.wait(timeout=30)
                res = call(wenv)
                time.sleep(.5)
                return res

            try:
                res = retrying(attempt, wenv, close_on_commit=False)
                cr.commit()
                results[idx] = {"ok": bool(res.get("ok")), "attempts": attempts}
            except ValidationError as exc:
                cr.rollback()
                results[idx] = {"ok": False, "validation": str(exc), "attempts": attempts}
            except Exception as exc:  # noqa: BLE001
                cr.rollback()
                results[idx] = {"ok": False, "error": repr(exc), "attempts": attempts}

    threads = [threading.Thread(target=run, args=(idx, call)) for idx, call in enumerate(calls)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(120)
    assert not any(thread.is_alive() for thread in threads), "Concurrent QA workers did not finish"
    return results


def extended_cases(room1, room2):
    cases = []
    Room = lambda w: w["tp.meeting.room"]
    fixed = datetime(2026, 12, 11, 1, 0, 0)
    first = transact(lambda w: Room(w).tp_room_book(booking(room1, "20:00")), fixed.replace(microsecond=100000))
    event_id = first["event"]["id"]
    old = transact(lambda w: Room(w).tp_room_booking_form_data(event_id))["write_date"]
    updated = transact(lambda w: Room(w).tp_room_book(booking(room1, "20:00", event_id=event_id,
                         expected_write_date=old, title="QA concurrency newer " + STAMP)), fixed.replace(microsecond=200000))
    for operation in ("edit", "cancel"):
        rejected = False
        try:
            transact(lambda w: Room(w).tp_room_cancel_booking(event_id, old) if operation == "cancel" else
                     Room(w).tp_room_book(booking(room1, "20:00", event_id=event_id, expected_write_date=old,
                                                title="QA concurrency stale " + STAMP)), fixed.replace(microsecond=300000))
        except ValidationError:
            rejected = True
        cases.append({"case": "same-second stale " + operation, "pass": rejected,
                      "old_token": old, "new_token": updated["event"]["write_date"]})

    # Same authorized organizer in two independent sessions; no permission weakening.
    fresh = transact(lambda w: Room(w).tp_room_booking_form_data(event_id))["write_date"]
    results = race_calls([
        lambda w: Room(w).tp_room_book(booking(room1, "20:00", event_id=event_id, expected_write_date=fresh, title="QA concurrency edit A " + STAMP)),
        lambda w: Room(w).tp_room_book(booking(room1, "20:00", event_id=event_id, expected_write_date=fresh, title="QA concurrency edit B " + STAMP)),
    ])
    cases.append({"case": "edit/edit", "results": results,
                  "pass": sum(r["ok"] for r in results.values()) == 1 and
                  all(r["ok"] or "validation" in r for r in results.values())})

    original = transact(lambda w: Room(w).tp_room_book(booking(room2, "22:00")))["event"]
    results = race_calls([
        lambda w: Room(w).tp_room_book(booking(room1, "22:00", event_id=original["id"], expected_write_date=original["write_date"])),
        lambda w: Room(w).tp_room_book(booking(room1, "22:00")),
    ])
    cases.append({"case": "edit/book", "results": results,
                  "pass": sum(r["ok"] for r in results.values()) == 1 and not any("error" in r for r in results.values())})

    original = transact(lambda w: Room(w).tp_room_book(booking(room2, "23:00")))["event"]
    results = race_calls([
        lambda w: Room(w).tp_room_cancel_booking(original["id"], original["write_date"]),
        lambda w: Room(w).tp_room_book(booking(room2, "23:00")),
    ])
    # A booking can conflict before cancellation commits, or succeed after retry; cancellation must succeed.
    cases.append({"case": "cancel/book", "results": results,
                  "pass": results[0]["ok"] and not any("error" in r for r in results.values())})

    # MEETING-SCHEDULE-GOV-001: the new form shares the room lock; trips outside never queue on it.
    Event = lambda w: w["calendar.event"]
    inside = {"schedule": {"scope": "internal", "category": "internal_briefing"}}
    results = race_calls([
        lambda w: Event(w).tp_schedule_save(booking(room1, "06:00", **inside)),
        lambda w: Room(w).tp_room_book(booking(room1, "06:30")),
    ])
    cases.append({"case": "schedule form/room board", "results": results,
                  "pass": sum(r["ok"] for r in results.values()) == 1 and not any("error" in r for r in results.values())})
    trip = {"schedule": {"scope": "external", "category": "external_mission"}}
    results = race_calls([
        lambda w: Event(w).tp_schedule_save(booking(0, "06:00", title="QA concurrency trip A " + STAMP, **trip)),
        lambda w: Event(w).tp_schedule_save(booking(0, "06:00", title="QA concurrency trip B " + STAMP, **trip)),
    ])
    cases.append({"case": "two trips same hour", "results": results, "pass": all(r["ok"] for r in results.values())})
    return cases


room1, room2 = setup_rooms()
report = {"db": env.cr.dbname, "day": DAY, "rounds": []}  # noqa: F821
try:
    # 1) same room, same slot - 3 rounds at different hours
    for hour in ("08:00", "10:00", "14:00"):
        res = run_pair(room1, room1, hour, hour)
        oks = sum(1 for r in res.values() if r.get("ok"))
        report["rounds"].append({"case": "same room same slot " + hour, "results": res, "ok_count": oks, "pass": oks == 1})
    # 2) same room, partial overlap (16:00 vs 16:30, 60 min each)
    res = run_pair(room1, room1, "16:00", "16:30")
    oks = sum(1 for r in res.values() if r.get("ok"))
    report["rounds"].append({"case": "same room partial overlap", "results": res, "ok_count": oks, "pass": oks == 1})
    # 3) different rooms, same slot - both succeed
    res = run_pair(room1, room2, "18:00", "18:00")
    oks = sum(1 for r in res.values() if r.get("ok"))
    report["rounds"].append({"case": "different rooms same slot", "results": res, "ok_count": oks, "pass": oks == 2})
    report["rounds"].extend(extended_cases(room1, room2))
    report["overlapping_confirmed_after_commit"] = overlapping_confirmed(room1) + overlapping_confirmed(room2)
    report["pass"] = all(r["pass"] for r in report["rounds"]) and report["overlapping_confirmed_after_commit"] == 0
finally:
    report["cleanup_events_deleted"] = cleanup([room1, room2])
print("ROOM_CONCURRENCY_REPORT " + json.dumps(report, ensure_ascii=True, default=str))  # noqa: T201 - odoo shell report line parsed by the operator
assert report["pass"], "Room concurrency regression failed; inspect the report above"
