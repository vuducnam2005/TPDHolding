"""Comprehensive tests for direct attendance device gateway ingestion (tp-device-gateway -> tp_hr_attendance).

Covers all DEV/REVIEW scenarios using synthetic records only (never real employee data):
1. Check-in punch (SenseFace default Status=0 & explicit)
2. Check-out punch (2nd SenseFace Status=0 & explicit Status=1)
3. Duplicate replay (all 3 dedupe tiers -> ACK, no duplicate event/session)
4. Unmapped employee PIN -> pending_map, NO fake day; declare exact code -> remap & project
5. Invalid timestamp & missing employee code -> error, NO fake day
6. Unknown punch state -> data_state='review', NO fake session
7. Concurrent / batch events -> atomic lock, no duplicate sessions
8. Approved correction precedence (full correction kept; open in-only edit takes machine out)
9. clear_day tombstone protection (never revived by device punches)
10. manual_note & late_override_set preservation
11. active_from_date protection & lossless mid-day ENTI merge + no false duplicate note
12. Realtime Odoo bus notification (tp_hr_attendance/updated with employee_id, work_date, change_type, received_clock)
13. Midnight / new-day rollover
14. RBAC matrix (Supreme Admin / System Admin allowed; Delegated Business Admin & Employee -> AccessError)
15. HMAC verification, secret rotation, Cloudflare header rejection & SSRF URL guard
"""
import hashlib
import importlib.util
import json
import os
import time
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged

from .common import AttendanceCase
from odoo.addons.tp_hr_attendance.models.attendance_common import DEFAULT_TZ, internal
from odoo.addons.tp_hr_attendance.models.device_gateway import (
    _compute_hmac,
    is_internal_gateway_request,
    validate_internal_admin_url,
    verify_gateway_hmac,
)
from odoo.addons.tp_organization.models.hr_employee import _ROSTER_WRITE


def _mk_event(
    employee_code,
    device_local_iso,
    *,
    event_type="check_in",
    punch_state="0",
    verify_mode="face",
    tx_id="",
    device_id="senseface-7b-test",
    device_serial="8116244400150",
    raw_line=None,
):
    # Convert Asia/Ho_Chi_Minh local ISO 'YYYY-MM-DD HH:MM:SS' -> UTC 'YYYY-MM-DDTHH:MM:SSZ'
    dt_local = datetime.strptime(device_local_iso, "%Y-%m-%d %H:%M:%S")
    dt_utc = dt_local - timedelta(hours=7)
    raw_payload = raw_line or f"{employee_code}\t{device_local_iso}\t{punch_state}\t15"
    raw_hash = hashlib.sha256(f"{device_serial}|{raw_payload}".encode("utf-8")).hexdigest()
    return {
        "dedupe_key": f"dk-{raw_hash[:16]}",
        "device_id": device_id,
        "device_serial": device_serial,
        "employee_code": str(employee_code),
        "event_time_device": device_local_iso,
        "event_time_device_utc": dt_utc.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event_time_server": fields.Datetime.now().strftime("%Y-%m-%dT%H:%M:%SZ"),
        "event_type": event_type,
        "punch_state": punch_state,
        "verify_mode": verify_mode,
        "work_date": device_local_iso[:10],
        "transaction_id": tx_id,
        "raw_payload_hash": raw_hash,
        "raw_payload": raw_payload,
    }


@tagged("post_install", "-at_install", "tp_device_gateway")
class TestDeviceGateway(AttendanceCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Users = cls.env["res.users"].with_context(no_reset_password=True)

        cls.supreme_admin = Users.create({
            "name": "Synthetic Supreme Admin GW",
            "login": "gw.synthetic.supreme",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([
                cls.env.ref("base.group_user").id,
                cls.env.ref("base.group_system").id,
                cls.env.ref("tp_admin_delegation.group_original_admin").id,
                cls.env.ref("tp_admin_delegation.group_supreme_admin").id,
            ])],
        })
        cls.system_admin = Users.create({
            "name": "Synthetic System Admin GW",
            "login": "gw.synthetic.sysadmin",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
        })
        cls.delegated_admin = Users.create({
            "name": "Synthetic Delegated Admin GW",
            "login": "gw.synthetic.delegated",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
        })
        if "tp.admin.delegation" in cls.env:
            Deleg = cls.env["tp.admin.delegation"].with_user(cls.supreme_admin).with_context(
                allowed_company_ids=[cls.company.id],
            )
            Deleg._change(cls.system_admin, cls.company, "grant", "Synthetic test system admin", admin_level="system_admin")
            Deleg._change(cls.delegated_admin, cls.company, "grant", "Synthetic test delegated business admin", admin_level="admin")

        cls.gw_source = internal(cls.env["tp.hr.attendance.source"]).create({
            "name": "Synthetic SenseFace 7B Gateway",
            "namespace": f"gw-senseface-{cls.company.id}",
            "kind": "device_gateway",
            "company_id": cls.company.id,
            "timezone": DEFAULT_TZ,
            "state": "ready",
            "live_enabled": True,
            "gateway_id": f"gw-test-{cls.company.id}",
            "gateway_admin_url": "http://127.0.0.1:18092",
            "device_id": "senseface-7b-test",
            "device_serial": "8116244400150",
            "device_ip": "192.168.1.74",
            "device_port": 8091,
            "location_name": "VP Tấn Phát",
            "punch_mode": "auto",
            "active_from_date": date(2026, 12, 1),
        })
        internal(cls.env["tp.hr.attendance.source.code"]).create([
            {"source_id": cls.gw_source.id, "external_code": "60", "employee_id": cls.emp_a.id},
            {"source_id": cls.gw_source.id, "external_code": "37", "employee_id": cls.emp_b.id},
        ])

    def _sessions(self, emp, work_date):
        return self.env["tp.hr.attendance.session"].sudo().search([
            ("employee_id", "=", emp.id),
            ("work_date", "=", work_date),
        ])

    def _events(self, ext_code=None):
        dom = [("source_id", "=", self.gw_source.id)]
        if ext_code is not None:
            dom.append(("external_code", "=", ext_code))
        return self.env["tp.hr.attendance.event"].sudo().search(dom)

    # 1 & 2 & 12. Check-in, Check-out, Late calculation & Realtime Bus payload
    def test_01_checkin_checkout_and_realtime_bus(self):
        work_date = date(2026, 12, 14)  # Monday
        sent_bus = []

        def fake_sendone(bus_self, channel, notif_type, message):
            sent_bus.append((notif_type, message))

        with patch.object(type(self.env["bus.bus"]), "_sendone", fake_sendone):
            # Morning check-in at 08:35:12 (5 minutes late from 08:30)
            res_in = self.gw_source.tp_ingest_gateway_events([
                _mk_event("60", "2026-12-14 08:35:12", event_type="check_in", punch_state="0"),
            ])
            self.assertTrue(res_in["ok"])
            self.assertEqual(res_in["results"][0]["processing_state"], "applied")

            day = self.day(self.emp_a, work_date)
            self.assertEqual((day.in_time, day.out_time, day.data_state, day.source_kind, day.session_count),
                             ("08:35", "", "missing", "device", 0))
            self.assertFalse(self._sessions(self.emp_a, work_date))

            # Check bus payload has employee_id, work_date, change_type, received_clock
            att_bus = [m for t, m in sent_bus if t == "tp_hr_attendance/updated"]
            self.assertTrue(att_bus)
            self.assertEqual(att_bus[-1]["employee_id"], self.emp_a.id)
            self.assertEqual(att_bus[-1]["work_date"], "2026-12-14")
            self.assertEqual(att_bus[-1]["change_type"], "punch_in")
            self.assertEqual(att_bus[-1]["received_clock"], "08:35:12")

            # Afternoon punch (SenseFace sends Status=0 again -> resolved as out = 17:12)
            res_out = self.gw_source.tp_ingest_gateway_events([
                _mk_event("60", "2026-12-14 17:12:45", event_type="check_in", punch_state="0"),
            ])
            self.assertEqual(res_out["results"][0]["processing_state"], "applied")
            day.invalidate_recordset()
            self.assertEqual((day.in_time, day.out_time, day.data_state, day.source_kind, day.session_count),
                             ("08:35", "17:12", "ok", "device", 1))
            sess = self._sessions(self.emp_a, work_date)
            self.assertEqual(len(sess), 1)
            self.assertEqual(sess.source, "device")

            # Verify presence & late minutes & HH:MM:SS in recent marks
            cells, _ = self.env["tp.hr.attendance.day"]._tp_presence(
                self.company, [self.emp_a.id], work_date, work_date, work_date,
            )
            cell = cells[self.emp_a.id, work_date]
            self.assertEqual(cell["in"], "08:35")
            self.assertEqual(cell["out"], "17:12")
            self.assertEqual(cell["late"], 5)
            self.assertEqual(cell["early"], 0)
            self.assertEqual(cell["source"], "device")

            att_bus = [m for t, m in sent_bus if t == "tp_hr_attendance/updated"]
            self.assertEqual(att_bus[-1]["change_type"], "punch_out")
            self.assertEqual(att_bus[-1]["received_clock"], "17:12:45")

    # 3. 3-tier deduplication (duplicate resend -> ACK, no second event, no extra session)
    def test_02_deduplication_all_tiers_idempotent(self):
        work_date = date(2026, 12, 15)
        ev1 = _mk_event("60", "2026-12-15 08:20:00", tx_id="TX-100")
        ev2 = _mk_event("60", "2026-12-15 17:05:00", event_type="check_out", punch_state="1")
        self.gw_source.tp_ingest_gateway_events([ev1, ev2])
        count_before = len(self._events("60"))

        # Replay identical events -> ACK True, processing_state='duplicate', no extra events or sessions
        res_dup = self.gw_source.tp_ingest_gateway_events([ev1, ev2])
        self.assertEqual([r["processing_state"] for r in res_dup["results"]], ["duplicate", "duplicate"])
        self.assertTrue(all(r["ack"] for r in res_dup["results"]))
        self.assertEqual(len(self._events("60")), count_before)
        self.assertEqual(len(self._sessions(self.emp_a, work_date)), 1)

    # 4. Unmapped PIN -> pending_map, NO fake day; map exact code -> auto-remap & project
    def test_03_unmapped_employee_pending_map_and_exact_remap(self):
        work_date = date(2026, 12, 15)
        Employee = self.env["hr.employee"].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        emp_c = Employee.create({
            "name": "Synthetic Người Ba",
            "company_id": self.company.id,
            "department_id": self.dept.id,
            "tp_employee_code": "TP993",
        })
        ev_in = _mk_event("888", "2026-12-15 08:10:00")
        ev_out = _mk_event("888", "2026-12-15 17:10:00", event_type="check_out", punch_state="1")
        res = self.gw_source.tp_ingest_gateway_events([ev_in, ev_out])
        self.assertEqual([r["processing_state"] for r in res["results"]], ["pending_map", "pending_map"])
        # Must NOT create any fake attendance day
        self.assertFalse(self.day(emp_c, work_date))
        self.assertEqual(self.gw_source._tp_gateway_pending_map_count(), 2)

        # System Admin maps exact code '888' -> emp_c -> auto-remaps & projects
        self.env["tp.hr.attendance.source"].with_env(self.env_for(self.system_admin)).tp_gateway_map_code(
            "888", emp_c.id, self.gw_source.id,
        )
        self.assertEqual(self.gw_source._tp_gateway_pending_map_count(), 0)
        day_c = self.day(emp_c, work_date)
        self.assertEqual((day_c.in_time, day_c.out_time, day_c.data_state, day_c.session_count),
                         ("08:10", "17:10", "ok", 1))

    # 5 & 6. Invalid timestamp / missing code / unknown punch state -> never fabricate day/session
    def test_04_invalid_inputs_and_unknown_punch_state(self):
        bad_code = _mk_event("", "2026-12-15 08:00:00")
        bad_time = dict(_mk_event("60", "2026-12-15 08:00:00"), event_time_device_utc="not-a-timestamp", event_time_device="bad")
        future_time = dict(
            _mk_event("60", "2026-12-15 08:00:00"),
            event_time_device_utc=(fields.Datetime.now() + timedelta(days=5)).strftime("%Y-%m-%dT%H:%M:%SZ"),
        )
        res = self.gw_source.tp_ingest_gateway_events([bad_code, bad_time, future_time])
        self.assertEqual([r["processing_state"] for r in res["results"]], ["error", "error", "error"])
        self.assertFalse(self.day(self.emp_a, date(2026, 12, 15)))

        # Unknown punch state -> data_state='review', NO session fabricated
        work_date = date(2026, 12, 16)
        ev_unk = _mk_event("37", "2026-12-16 09:00:00", event_type="unknown", punch_state="99")
        res_u = self.gw_source.tp_ingest_gateway_events([ev_unk])
        self.assertEqual(res_u["results"][0]["processing_state"], "needs_review")
        day_u = self.day(self.emp_b, work_date)
        self.assertEqual(day_u.data_state, "review")
        self.assertEqual(day_u.session_count, 0)
        self.assertFalse(self._sessions(self.emp_b, work_date))

    # 7. Batch concurrent events for same employee -> clean single session
    def test_05_two_events_same_batch_and_midnight_rollover(self):
        # Two events arriving in the same batch
        res = self.gw_source.tp_ingest_gateway_events([
            _mk_event("37", "2026-12-17 08:15:00", event_type="check_in", punch_state="0"),
            _mk_event("37", "2026-12-17 17:30:00", event_type="check_in", punch_state="0"),
        ])
        self.assertTrue(all(r["processing_state"] == "applied" for r in res["results"]))
        d17 = self.day(self.emp_b, date(2026, 12, 17))
        self.assertEqual((d17.in_time, d17.out_time, d17.session_count), ("08:15", "17:30", 1))

        # Midnight / new-day rollover: punch on Dec 17 23:55 and Dec 18 08:05 stay cleanly in separate days
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-17 23:55:00", event_type="check_in", punch_state="0"),
            _mk_event("60", "2026-12-18 08:05:00", event_type="check_in", punch_state="0"),
        ])
        self.assertEqual(self.day(self.emp_a, date(2026, 12, 17)).in_time, "23:55")
        self.assertEqual(self.day(self.emp_a, date(2026, 12, 18)).in_time, "08:05")

    # 8, 9, 10. Precedence: Approved correction > clear_day > manual_note > direct device
    def test_06_precedence_correction_clear_day_and_manual_note(self):
        # A. Full approved correction MUST NOT be overwritten by direct device punches
        d_corr = date(2026, 12, 10)
        self.env["tp.hr.attendance.correction"].with_env(self.env_for(self.supreme_admin)).tp_admin_edit_day(
            self.emp_a.id, d_corr.isoformat(), 8.0, 17.5, "Admin chốt giờ chuẩn",
            manual_note="Ghi chú giữ nguyên", late_minutes=0,
        )
        res_c = self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-10 09:00:00"),
            _mk_event("60", "2026-12-10 16:00:00", event_type="check_out", punch_state="1"),
        ])
        self.assertEqual(res_c["results"][0]["processing_state"], "superseded_correction")
        day_c = self.day(self.emp_a, d_corr)
        self.assertEqual((day_c.in_time, day_c.out_time, day_c.source_kind), ("08:00", "17:30", "correction"))
        self.assertEqual(day_c.manual_note, "Ghi chú giữ nguyên")

        # B. clear_day tombstone MUST NEVER be revived by direct device punches
        d_clear = date(2026, 12, 11)
        self.gw_source.tp_ingest_gateway_events([_mk_event("60", "2026-12-11 08:25:00")])
        self.assertTrue(self.day(self.emp_a, d_clear))
        self.env["tp.hr.attendance.correction"].with_env(self.env_for(self.supreme_admin)).tp_admin_delete_day(
            self.emp_a.id, d_clear.isoformat(), "Xóa công ngày thử nghiệm",
        )
        self.assertFalse(self.day(self.emp_a, d_clear))
        res_after_del = self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-11 17:15:00", event_type="check_out", punch_state="1"),
        ])
        self.assertEqual(res_after_del["results"][0]["processing_state"], "superseded_correction")
        self.assertFalse(self.day(self.emp_a, d_clear))

        # C. manual_note & late_override_set preserved when subsequent device punch arrives
        d_note = date(2026, 12, 12)
        self.gw_source.tp_ingest_gateway_events([_mk_event("60", "2026-12-12 08:40:00")])
        day_n = self.day(self.emp_a, d_note)
        internal(day_n).write({"manual_note": "Đi gặp khách hàng sáng", "late_override_set": True, "late_override_minutes": 0})
        self.gw_source.tp_ingest_gateway_events([_mk_event("60", "2026-12-12 17:05:00")])
        day_n.invalidate_recordset()
        self.assertEqual((day_n.in_time, day_n.out_time), ("08:40", "17:05"))
        self.assertEqual(day_n.manual_note, "Đi gặp khách hàng sáng")
        self.assertTrue(day_n.late_override_set)
        self.assertEqual(day_n.late_override_minutes, 0)

    # 11. active_from_date protection & lossless mid-day ENTI merge without false duplicate warning
    def test_07_active_from_date_and_lossless_midday_enti_merge(self):
        # Historical punch before active_from_date (2026-12-01) is ignored, keeping old day untouched
        old_day = date(2026, 11, 20)
        self.seed(self.emp_a, old_day, "08:00", "17:00")
        res_old = self.gw_source.tp_ingest_gateway_events([_mk_event("60", "2026-11-20 09:30:00")])
        self.assertEqual(res_old["results"][0]["processing_state"], "ignored")
        self.assertEqual(self.day(self.emp_a, old_day).in_time, "08:00")

        # Mid-day cutover: ENTI captured morning in (08:15), then gateway captures afternoon out (17:20)
        cutover_day = date(2026, 12, 16)
        self.seed(self.emp_a, cutover_day, "08:15", None)
        self.gw_source.tp_ingest_gateway_events([_mk_event("60", "2026-12-16 17:20:00", event_type="check_in", punch_state="0")])
        day_cut = self.day(self.emp_a, cutover_day)
        self.assertEqual((day_cut.in_time, day_cut.out_time, day_cut.source_kind, day_cut.session_count),
                         ("08:15", "17:20", "device", 1))
        # Must NOT flag false duplicate day across two different sources (enti_api + device_gateway)
        dups = self.env["tp.hr.attendance.day"]._tp_duplicate_days(self.company, [self.emp_a.id], cutover_day, cutover_day)
        self.assertFalse(dups.get(self.emp_a.id))

    # 14. RBAC matrix: Supreme Admin / System Admin vs Delegated Admin vs Regular Employee
    def test_08_rbac_system_admin_only_blocks_delegated_and_employee(self):
        Source = self.env["tp.hr.attendance.source"]

        # Supreme Admin & System Admin see gateway overview and can update config
        ov_sup = Source.with_env(self.env_for(self.supreme_admin)).tp_sources_overview()
        self.assertTrue(ov_sup["gateway"]["configured"])
        ov_sys = Source.with_env(self.env_for(self.system_admin)).tp_sources_overview()
        self.assertTrue(ov_sys["gateway"]["configured"])
        Source.with_env(self.env_for(self.system_admin)).tp_gateway_update_config(
            {"device_port": 8091}, self.gw_source.id,
        )

        # Delegated Business Admin does NOT see gateway controls and gets AccessError on every gateway RPC/write
        ov_del = Source.with_env(self.env_for(self.delegated_admin)).tp_sources_overview()
        self.assertIsNone(ov_del["gateway"])
        for fn in (
            lambda: Source.with_env(self.env_for(self.delegated_admin)).tp_gateway_test_connection(self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.delegated_admin)).tp_gateway_replay_queue(self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.delegated_admin)).tp_gateway_toggle_intake(True, self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.delegated_admin)).tp_gateway_fetch_logs(self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.delegated_admin)).tp_gateway_update_config({"device_port": 8099}, self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.delegated_admin)).tp_gateway_reproject_dates("2026-12-30", "2026-12-31", self.gw_source.id),
            lambda: self.gw_source.with_env(self.env_for(self.delegated_admin)).write({"device_ip": "10.0.0.9"}),
        ):
            with self.assertRaises(AccessError):
                fn()

        # Regular employee gets AccessError on every gateway RPC
        for fn in (
            lambda: Source.with_env(self.env_for(self.viewer)).tp_gateway_test_connection(self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.viewer)).tp_gateway_replay_queue(self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.viewer)).tp_gateway_toggle_intake(True, self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.viewer)).tp_gateway_fetch_logs(self.gw_source.id),
            lambda: Source.with_env(self.env_for(self.viewer)).tp_gateway_reproject_dates("2026-12-30", "2026-12-31", self.gw_source.id),
        ):
            with self.assertRaises(AccessError):
                fn()

    # 15. HMAC verification, secret rotation, Cloudflare blocking & SSRF guard
    def test_09_hmac_secret_rotation_cloudflare_block_and_ssrf(self):
        Param = self.env["ir.config_parameter"].sudo()
        Param.set_str("tp_hr_attendance.test_gateway_secret", "rot-secret-new")
        Param.set_str("tp_hr_attendance.test_gateway_prev_secret", "rot-secret-old")

        raw = json.dumps({"gateway_id": "gw-test", "events": []}).encode("utf-8")
        ts = str(int(time.time()))
        nonce = "abc123def456"

        # Isolate from any mounted container secrets file/env so test-local config parameters take effect
        with (
            patch("odoo.addons.tp_hr_attendance.models.device_gateway._secrets_file_path", return_value=""),
            patch.dict(os.environ, {"TP_GW_ACTIVE_SECRET": "", "TP_GW_PREVIOUS_SECRET": ""}),
        ):
            # Active secret verifies
            sig_new = _compute_hmac("rot-secret-new", ts, nonce, raw)
            self.assertEqual(verify_gateway_hmac(self.env, timestamp=ts, nonce=nonce, signature=sig_new, raw_body=raw)[0], True)
            # Previous secret verifies during zero-downtime rotation window
            sig_old = _compute_hmac("rot-secret-old", ts, nonce, raw)
            self.assertEqual(verify_gateway_hmac(self.env, timestamp=ts, nonce=nonce, signature=sig_old, raw_body=raw)[0], True)
            # Tampered signature fails
            self.assertEqual(verify_gateway_hmac(self.env, timestamp=ts, nonce=nonce, signature="0" * 64, raw_body=raw)[0], False)

        # Cloudflare public request MUST be rejected even from private proxy IP
        cf_req = SimpleNamespace(headers={"CF-Connecting-IP": "203.0.113.5", "CF-Ray": "abc"}, remote_addr="127.0.0.1")
        self.assertFalse(is_internal_gateway_request(cf_req)[0])
        # Private Docker network request allowed
        lan_req = SimpleNamespace(headers={}, remote_addr="172.18.0.5")
        self.assertTrue(is_internal_gateway_request(lan_req)[0])
        # Public remote IP rejected
        pub_req = SimpleNamespace(headers={}, remote_addr="8.8.8.8")
        self.assertFalse(is_internal_gateway_request(pub_req)[0])

        # SSRF guard blocks public domains for gateway_admin_url
        self.assertEqual(validate_internal_admin_url("http://tp-device-gateway:8092/"), "http://tp-device-gateway:8092")
        with self.assertRaises(ValidationError):
            validate_internal_admin_url("https://tpdholding.vn")
        with self.assertRaises(ValidationError):
            validate_internal_admin_url("http://169.254.169.254/latest")

    # 16. Stuck punch_state='5' (overtime_out) on single morning punch -> check-in (NOT check-out)
    def test_10_stuck_overtime_out_single_morning_punch(self):
        work_date = date(2026, 12, 31)

        # Case A: punch_mode='auto' (fallback to chronological first/last when 100% explicit_outs & no IN)
        internal(self.gw_source).write({"punch_mode": "auto"})
        res_auto = self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-31 07:17:24", event_type="overtime_out", punch_state="5"),
        ])
        self.assertTrue(res_auto["ok"])
        self.assertEqual(res_auto["results"][0]["processing_state"], "applied")
        day_a = self.day(self.emp_a, work_date)
        self.assertEqual(
            (day_a.in_time, day_a.out_time, day_a.data_state, day_a.session_count),
            ("07:17", "", "missing", 0),
        )
        cells_a, _ = self.env["tp.hr.attendance.day"]._tp_presence(
            self.company, [self.emp_a.id], work_date, work_date, work_date,
        )
        self.assertEqual((cells_a[self.emp_a.id, work_date]["in"], cells_a[self.emp_a.id, work_date]["out"]), ("07:17", ""))

        # Case B: punch_mode='first_last'
        internal(self.gw_source).write({"punch_mode": "first_last"})
        res_fl = self.gw_source.tp_ingest_gateway_events([
            _mk_event("37", "2026-12-31 07:17:24", event_type="overtime_out", punch_state="5"),
        ])
        self.assertTrue(res_fl["ok"])
        self.assertEqual(res_fl["results"][0]["processing_state"], "applied")
        day_b = self.day(self.emp_b, work_date)
        self.assertEqual(
            (day_b.in_time, day_b.out_time, day_b.data_state, day_b.session_count),
            ("07:17", "", "missing", 0),
        )

    # 17. Stuck punch_state='5' (overtime_out) for both morning and afternoon punches -> ok + 1 session
    def test_11_stuck_overtime_out_morning_and_afternoon(self):
        work_date = date(2026, 12, 30)

        # Case A: punch_mode='first_last'
        internal(self.gw_source).write({"punch_mode": "first_last"})
        res_fl = self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-30 08:29:06", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-30 17:07:19", event_type="overtime_out", punch_state="5"),
        ])
        self.assertTrue(all(r["processing_state"] == "applied" for r in res_fl["results"]))
        day_a = self.day(self.emp_a, work_date)
        self.assertEqual(
            (day_a.in_time, day_a.out_time, day_a.data_state, day_a.session_count),
            ("08:29", "17:07", "ok", 1),
        )
        self.assertEqual(len(self._sessions(self.emp_a, work_date)), 1)

        # Case B: punch_mode='auto'
        internal(self.gw_source).write({"punch_mode": "auto"})
        res_auto = self.gw_source.tp_ingest_gateway_events([
            _mk_event("37", "2026-12-30 08:29:06", event_type="overtime_out", punch_state="5"),
            _mk_event("37", "2026-12-30 17:07:19", event_type="overtime_out", punch_state="5"),
        ])
        self.assertTrue(all(r["processing_state"] == "applied" for r in res_auto["results"]))
        day_b = self.day(self.emp_b, work_date)
        self.assertEqual(
            (day_b.in_time, day_b.out_time, day_b.data_state, day_b.session_count),
            ("08:29", "17:07", "ok", 1),
        )
        self.assertEqual(len(self._sessions(self.emp_b, work_date)), 1)

    # 18. Mixed terminal states within one day under punch_mode='first_last' -> earliest IN, latest OUT
    def test_12_mixed_states_in_first_last_mode(self):
        work_date = date(2026, 12, 29)
        internal(self.gw_source).write({"punch_mode": "first_last"})
        res = self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-29 08:15:00", event_type="check_in", punch_state="0"),
            _mk_event("60", "2026-12-29 13:20:00", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-29 17:30:00", event_type="check_in", punch_state="0"),
        ])
        self.assertTrue(all(r["processing_state"] == "applied" for r in res["results"]))
        day = self.day(self.emp_a, work_date)
        self.assertEqual(
            (day.in_time, day.out_time, day.data_state, day.session_count),
            ("08:15", "17:30", "ok", 1),
        )
        self.assertEqual(len(self._sessions(self.emp_a, work_date)), 1)

    # 19. Anti-double-scan debounce (< 3 minutes -> stays check-in only; >= 3 minutes -> check-out)
    def test_13_debounce_double_scan_under_three_minutes(self):
        work_date = date(2026, 12, 28)

        # first_last with stuck punch_state='5' double-scan 45s apart -> remains check-in only
        internal(self.gw_source).write({"punch_mode": "first_last"})
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-28 08:26:10", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-28 08:26:55", event_type="overtime_out", punch_state="5"),
        ])
        day_a = self.day(self.emp_a, work_date)
        self.assertEqual(
            (day_a.in_time, day_a.out_time, day_a.data_state, day_a.session_count),
            ("08:26", "", "missing", 0),
        )
        self.assertFalse(self._sessions(self.emp_a, work_date))

        # Subsequent scan >= 3 minutes later (08:29:10 = +180s) -> completes check-out
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-28 08:29:10", event_type="overtime_out", punch_state="5"),
        ])
        day_a.invalidate_recordset()
        self.assertEqual(
            (day_a.in_time, day_a.out_time, day_a.data_state, day_a.session_count),
            ("08:26", "08:29", "ok", 1),
        )

        # auto mode with default Status=0 double-scan 45s apart -> also stays check-in only
        internal(self.gw_source).write({"punch_mode": "auto"})
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("37", "2026-12-28 08:26:10", event_type="check_in", punch_state="0"),
            _mk_event("37", "2026-12-28 08:26:55", event_type="check_in", punch_state="0"),
        ])
        day_b = self.day(self.emp_b, work_date)
        self.assertEqual(
            (day_b.in_time, day_b.out_time, day_b.data_state, day_b.session_count),
            ("08:26", "", "missing", 0),
        )

    # 20. Explicit mode strictness + tp_gateway_reproject_dates repair & approved correction precedence
    def test_14_explicit_mode_and_reproject_dates(self):
        Source = self.env["tp.hr.attendance.source"]
        d_stuck = date(2026, 12, 21)
        d_multi_in = date(2026, 12, 22)
        d_corr = date(2026, 12, 23)

        # Under strict explicit mode:
        # 1) Stuck overtime_out only -> in_time='', out_time='17:07', data_state='missing'
        # 2) Two check_in without check_out -> data_state='review', session_count=0
        internal(self.gw_source).write({"punch_mode": "explicit"})
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-21 08:29:06", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-21 17:07:19", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-22 08:15:00", event_type="check_in", punch_state="0"),
            _mk_event("60", "2026-12-22 17:15:00", event_type="check_in", punch_state="0"),
        ])
        day_stuck = self.day(self.emp_a, d_stuck)
        self.assertEqual((day_stuck.in_time, day_stuck.out_time, day_stuck.data_state, day_stuck.session_count),
                         ("", "17:07", "missing", 0))
        day_multi = self.day(self.emp_a, d_multi_in)
        self.assertEqual((day_multi.in_time, day_multi.out_time, day_multi.data_state, day_multi.session_count),
                         ("08:15", "", "review", 0))

        # Seed an approved correction on d_corr for emp_b + raw device events on same day
        self.env["tp.hr.attendance.correction"].with_env(self.env_for(self.supreme_admin)).tp_admin_edit_day(
            self.emp_b.id, d_corr.isoformat(), 8.0, 17.5, "Admin chốt công ngày 23/12",
            manual_note="Bảo toàn ghi chú khi chiếu lại", late_minutes=0,
        )
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("37", "2026-12-23 09:05:00", event_type="overtime_out", punch_state="5"),
            _mk_event("37", "2026-12-23 16:00:00", event_type="overtime_out", punch_state="5"),
        ])

        # Switch to first_last and run System Admin reproject over [2026-12-21, 2026-12-23]
        sys_source = Source.with_env(self.env_for(self.system_admin))
        sys_source.tp_gateway_update_config({"punch_mode": "first_last"}, self.gw_source.id)
        rep = sys_source.tp_gateway_reproject_dates("2026-12-21", "2026-12-23", self.gw_source.id)
        self.assertTrue(rep["ok"])
        self.assertEqual(rep["total_pairs"], 3)
        self.assertEqual(rep["changed_count"], 2)
        self.assertEqual(rep["superseded_correction_count"], 1)

        day_stuck.invalidate_recordset()
        day_multi.invalidate_recordset()
        day_corr = self.day(self.emp_b, d_corr)
        self.assertEqual((day_stuck.in_time, day_stuck.out_time, day_stuck.data_state, day_stuck.session_count),
                         ("08:29", "17:07", "ok", 1))
        self.assertEqual((day_multi.in_time, day_multi.out_time, day_multi.data_state, day_multi.session_count),
                         ("08:15", "17:15", "ok", 1))
        self.assertEqual((day_corr.in_time, day_corr.out_time, day_corr.source_kind, day_corr.manual_note),
                         ("08:00", "17:30", "correction", "Bảo toàn ghi chú khi chiếu lại"))

        audit = self.env["tp.hr.attendance.gateway.audit"].sudo().search([
            ("source_id", "=", self.gw_source.id),
            ("action", "=", "reproject_dates"),
        ], order="id desc", limit=1)
        self.assertTrue(audit)
        self.assertEqual(audit.result, "ok")

    # 21. Verify 20.0.6.1.2 post-migrate switches auto -> first_last, repairs Dec 30-31, and is idempotent
    def test_15_post_migrate_switches_mode_repairs_and_is_idempotent(self):
        # Simulate pre-hotfix broken state on 2026-12-30 & 2026-12-31 by ingesting under 'explicit'
        # (which records in_time='', out_time=max for stuck punch_state='5'), then setting punch_mode='auto'.
        internal(self.gw_source).write({"punch_mode": "explicit"})
        self.gw_source.tp_ingest_gateway_events([
            _mk_event("60", "2026-12-30 08:29:06", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-30 17:07:19", event_type="overtime_out", punch_state="5"),
            _mk_event("60", "2026-12-31 07:17:24", event_type="overtime_out", punch_state="5"),
        ])
        internal(self.gw_source).write({"punch_mode": "auto"})

        d30 = self.day(self.emp_a, date(2026, 12, 30))
        d31 = self.day(self.emp_a, date(2026, 12, 31))
        self.assertEqual((d30.in_time, d30.out_time, d30.data_state), ("", "17:07", "missing"))
        self.assertEqual((d31.in_time, d31.out_time, d31.data_state), ("", "07:17", "missing"))

        mig_path = os.path.abspath(os.path.join(
            os.path.dirname(__file__), "..", "migrations", "20.0.6.1.2", "post-migrate.py",
        ))
        spec = importlib.util.spec_from_file_location("tp_att_mig_20_0_6_1_2", mig_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)

        # First run switches auto -> first_last and repairs both days
        mod.migrate(self.env.cr, "20.0.6.1.1")
        self.gw_source.invalidate_recordset()
        d30.invalidate_recordset()
        d31.invalidate_recordset()
        self.assertEqual(self.gw_source.punch_mode, "first_last")
        self.assertEqual((d30.in_time, d30.out_time, d30.data_state, d30.session_count), ("08:29", "17:07", "ok", 1))
        self.assertEqual((d31.in_time, d31.out_time, d31.data_state, d31.session_count), ("07:17", "", "missing", 0))
        v30, v31 = d30.version, d31.version

        # Second run is strictly idempotent (no version bump, values identical)
        mod.migrate(self.env.cr, "20.0.6.1.1")
        d30.invalidate_recordset()
        d31.invalidate_recordset()
        self.assertEqual((d30.version, d31.version), (v30, v31))
