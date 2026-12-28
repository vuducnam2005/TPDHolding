# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""GOOGLE-CALENDAR-AUTO-SYNC-001 — Unit & mocked Google Calendar API v3 test suite."""

import json
import os
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import MagicMock, patch

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged

from odoo.addons.tp_hr_workspace.models.my_profile import (
    _tp_normalize_calendar_email,
    _tp_resolve_employee_calendar_email,
)
from odoo.addons.tp_personal_tools.models.google_calendar_sync import (
    _gcal_clear_token_cache,
    _is_gcal_neutralized,
)


def _mock_response(status_code=200, payload=None, text=""):
    resp = MagicMock()
    resp.status_code = status_code
    if payload is not None:
        raw = json.dumps(payload).encode("utf-8")
        resp.content = raw
        resp.text = raw.decode("utf-8")
        resp.json.return_value = payload
    else:
        resp.content = text.encode("utf-8")
        resp.text = text
        resp.json.return_value = {}
    return resp


@tagged("post_install", "-at_install", "tp_personal_tools", "tp_google_calendar")
class TestGoogleCalendarSync(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        Dept = cls.env["hr.department"].sudo()
        cls.dept = Dept.create({"name": "Phòng Kiểm thử GCal", "company_id": cls.company.id})

        def mk_actor(login, name, code, priv_email=False, work_email=False, is_sysadmin=False):
            groups = [cls.env.ref("base.group_user").id]
            if is_sysadmin:
                groups.append(cls.env.ref("tp_admin_delegation.group_original_admin").id)
            user = Users.create(
                {
                    "name": name,
                    "login": login,
                    "email": login,
                    "tz": "Asia/Ho_Chi_Minh",
                    "notification_type": "email",
                    "company_id": cls.company.id,
                    "company_ids": [Command.set([cls.company.id])],
                    "group_ids": [Command.set(groups)],
                }
            )
            emp = cls.env["hr.employee"].sudo().create(
                {
                    "name": name,
                    "tp_employee_code": code,
                    "company_id": cls.company.id,
                    "department_id": cls.dept.id,
                    "user_id": user.id,
                    "work_contact_id": user.partner_id.id,
                    "private_email": priv_email,
                    "work_email": work_email,
                }
            )
            return user, emp

        cls.u_org, cls.emp_org = mk_actor(
            "gcal.org@tanphat.test",
            "Trưởng Phòng Tổ Chức",
            "TP951",
            priv_email="org.tpd@gmail.com",
            work_email="org@tanphat.local",
        )
        cls.u_m1, cls.emp_m1 = mk_actor(
            "gcal.m1@tanphat.test",
            "Nhân Viên Gmail",
            "TP952",
            priv_email="nv.m1@gmail.com",
            work_email="m1@tpdholding.vn",
        )
        cls.u_m2, cls.emp_m2 = mk_actor(
            "gcal.m2@tanphat.test",
            "Nhân Viên Chưa Email",
            "TP953",
            priv_email=False,
            work_email="m2@tanphat.local",
        )
        cls.u_out, cls.emp_out = mk_actor(
            "gcal.out@tanphat.test",
            "Đồng Nghiệp Ngoài Lịch",
            "TP954",
            priv_email="outsider@gmail.com",
        )
        cls.emp_no_acc = cls.env["hr.employee"].sudo().create(
            {
                "name": "Kỹ Sư Chưa Có Tài Khoản",
                "tp_employee_code": "TP955",
                "company_id": cls.company.id,
                "department_id": cls.dept.id,
                "private_email": "kysu.noacc@gmail.com",
            }
        )
        cls.room = cls.env["tp.meeting.room"].sudo().create(
            {
                "code": "GCAL-R1",
                "name": "Phòng Họp GCal",
                "capacity": 20,
                "location": "Tầng 5",
                "company_id": cls.company.id,
            }
        )

        # Future day relative to now so upcoming resync queries always include test events
        cls.future_day = (fields.Datetime.now() + timedelta(days=5)).strftime("%Y-%m-%d")

        # Write a temporary secret JSON outside the repository
        cls._tmpdir = tempfile.TemporaryDirectory()
        cls.secret_path = Path(cls._tmpdir.name) / "google_calendar_oauth.json"
        cls.secret_path.write_text(
            json.dumps(
                {
                    "client_id": "test-client-id.apps.googleusercontent.com",
                    "client_secret": "mock_client_secret_val",
                    "refresh_token": "mock_refresh_token_val",
                    "account_email": "calendar-bot@gmail.com",
                    "calendar_id": "primary",
                }
            ),
            encoding="utf-8",
        )
        cls.addClassCleanup(cls._tmpdir.cleanup)

    def setUp(self):
        super().setUp()
        _gcal_clear_token_cache()

    def _prod_env_patch(self):
        self.env["ir.config_parameter"].sudo().set_param("database.is_neutralized", "False")
        self.env["ir.config_parameter"].sudo().set_param("tp_personal_tools.gcal_neutralized", "False")
        return patch.dict(
            os.environ,
            {
                "TP_ENV_MODE": "production",
                "TP_GOOGLE_CALENDAR_OAUTH_FILE": str(self.secret_path),
            },
            clear=False,
        )

    def _save_schedule(self, scope, title, members=(), start="09:00", minutes=60, privacy="public", **extra):
        schedule = {"scope": scope, "host_employee_id": self.emp_org.id}
        schedule.update(extra.pop("schedule", {}))
        vals = {
            "title": title,
            "date": self.future_day,
            "start_time": start,
            "duration_minutes": minutes,
            "privacy": privacy,
            "schedule": schedule,
            "participant_selection": {"mode": "individual", "employee_ids": [m.id for m in members]},
        }
        if scope == "internal":
            vals["room_id"] = self.room.id
        vals.update(extra)
        res = self.env["calendar.event"].with_user(self.u_org).tp_schedule_save(vals, "")
        self.assertTrue(res["ok"], res)
        return self.env["calendar.event"].sudo().browse(res["event"]["id"])

    # ------------------------------------------------------------------
    # 1. Email resolution & PII isolation
    # ------------------------------------------------------------------
    def test_01_resolve_employee_calendar_email_and_pii_isolation(self):
        self.assertEqual(_tp_normalize_calendar_email("  Alice.Nguyen@Gmail.COM "), "alice.nguyen@gmail.com")
        self.assertEqual(_tp_normalize_calendar_email("bad@tanphat.local"), "")
        self.assertEqual(_tp_normalize_calendar_email("bad@corp.internal"), "")
        self.assertEqual(_tp_normalize_calendar_email("user@example.com"), "")
        self.assertEqual(_tp_normalize_calendar_email("not-an-email"), "")
        self.assertEqual(_tp_normalize_calendar_email("Alice <alice@gmail.com>"), "")

        # Prefers private_email when valid Gmail, ignores .local work_email
        self.assertEqual(_tp_resolve_employee_calendar_email(self.emp_org), "org.tpd@gmail.com")
        self.assertEqual(_tp_resolve_employee_calendar_email(self.emp_m1), "nv.m1@gmail.com")
        # Rejects fake .local work_email when private_email is empty
        self.assertEqual(_tp_resolve_employee_calendar_email(self.emp_m2), "")
        # Active employee without Odoo user account STILL resolves valid email
        self.assertEqual(_tp_resolve_employee_calendar_email(self.emp_no_acc), "kysu.noacc@gmail.com")

        # Prefers @gmail.com in work_email when private_email is non-Gmail
        self.emp_m2.write({"private_email": "m2@company.vn", "work_email": "m2.real@gmail.com"})
        self.assertEqual(_tp_resolve_employee_calendar_email(self.emp_m2), "m2.real@gmail.com")

        # Archived employee -> excluded
        self.emp_no_acc.write({"active": False})
        self.assertEqual(_tp_resolve_employee_calendar_email(self.emp_no_acc), "")

        # Public colleague directory / participant picker MUST NOT expose private_email
        opts = self.env["calendar.event"].with_user(self.u_org).tp_meeting_participant_options(
            self.room.id, "employees", "Gmail"
        )
        self.assertNotIn("nv.m1@gmail.com", json.dumps(opts))

        # Self profile returns calendar_sync only for logged-in user
        my_prof = self.env["res.users"].with_user(self.u_m1).tp_get_my_profile()
        self.assertEqual(my_prof["calendar_sync"]["email"], "nv.m1@gmail.com")
        self.assertEqual(my_prof["calendar_sync"]["source"], "private_email")

    # ------------------------------------------------------------------
    # 2. Internal & External sync payload + security flags + 0 mail.mail
    # ------------------------------------------------------------------
    def test_02_internal_and_external_upsert_payload_and_zero_odoo_mail(self):
        Mail = self.env["mail.mail"].sudo()
        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        mails_before = Mail.search_count([])

        ev_in = self._save_schedule(
            "internal",
            "Họp Giao Ban Tuần",
            members=[self.emp_m1, self.emp_m2, self.emp_no_acc],
            start="09:00",
            minutes=90,
            schedule={"category": "internal_briefing", "preparation_note": "Chuẩn bị báo cáo tuần"},
        )
        ev_ext = self._save_schedule(
            "external",
            "Làm việc Ban QLDA Tỉnh",
            members=[self.emp_m1],
            start="14:00",
            minutes=120,
            schedule={
                "category": "external_client",
                "external_location": "Sở Xây Dựng, TP. Đà Nẵng",
                "partner_unit_name": "Ban QLDA Miền Trung",
            },
        )

        # ZERO internal SMTP mail.mail created
        self.assertEqual(Mail.search_count([]), mails_before)
        self.assertTrue(ev_in.tp_in_app_meeting and ev_ext.tp_in_app_meeting)
        self.assertEqual(ev_in.tp_gcal_sync_state, "pending")
        self.assertEqual(ev_ext.tp_gcal_sync_state, "pending")

        calls = []

        def fake_request(method, url, **kwargs):
            calls.append((method, url, kwargs))
            gid = "gcal_in_001" if len(calls) == 1 else "gcal_ext_002"
            return _mock_response(200, {"id": gid, "status": "confirmed"})

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_test_1", "expires_in": 3600})), \
             patch("requests.request", side_effect=fake_request):
            stats = Outbox._process_pending_jobs(limit=20)

        self.assertEqual(stats["synced"], 2)
        self.assertEqual(stats["errors"], 0)
        self.assertEqual(len(calls), 2)

        # Verify internal meeting payload
        method_in, url_in, kw_in = calls[0]
        self.assertEqual(method_in, "POST")
        self.assertIn("/calendars/primary/events", url_in)
        self.assertEqual(kw_in["params"], {"sendUpdates": "all"})
        body_in = kw_in["json"]
        self.assertEqual(body_in["summary"], "[TPD · Họp nội bộ] Họp Giao Ban Tuần")
        self.assertIn("Phòng Họp GCal (Tầng 5) — TPD Holding", body_in["location"])
        self.assertEqual(body_in["start"]["timeZone"], "Asia/Ho_Chi_Minh")
        self.assertEqual(body_in["end"]["timeZone"], "Asia/Ho_Chi_Minh")
        self.assertIs(body_in["guestsCanModify"], False)
        self.assertIs(body_in["guestsCanInviteOthers"], False)
        self.assertIs(body_in["guestsCanSeeOtherGuests"], False)
        self.assertEqual(
            body_in["reminders"],
            {"useDefault": False, "overrides": [{"method": "popup", "minutes": 30}, {"method": "popup", "minutes": 10}]},
        )
        emails_in = {a["email"] for a in body_in["attendees"]}
        # Includes org, m1, and accountless employee with valid Gmail; excludes m2 (.local)
        self.assertEqual(emails_in, {"org.tpd@gmail.com", "nv.m1@gmail.com", "kysu.noacc@gmail.com"})

        # Verify external trip payload
        body_ext = calls[1][2]["json"]
        self.assertEqual(body_ext["summary"], "[TPD · Công tác] Làm việc Ban QLDA Tỉnh")
        self.assertEqual(body_ext["location"], "Sở Xây Dựng, TP. Đà Nẵng")
        self.assertIn("Ban QLDA Miền Trung", body_ext["description"])
        self.assertIn("https://tpdholding.vn/app/van-phong-so/lich-hop-cong-tac/", body_ext["description"])
        self.assertIs(body_ext["guestsCanSeeOtherGuests"], False)

        # Verify stored sync state and PII-free detail payload
        ev_in.invalidate_recordset()
        self.assertEqual(ev_in.tp_gcal_event_id, "gcal_in_001")
        self.assertEqual(ev_in.tp_gcal_sync_state, "synced")
        self.assertEqual(ev_in.tp_gcal_recipient_count, 3)

        detail = self.env["calendar.event"].with_user(self.u_m1).tp_schedule_detail(ev_in.id)
        self.assertEqual(detail["gcal_sync"]["state"], "synced")
        self.assertIn("3 thành viên", detail["gcal_sync"]["label"])
        self.assertNotIn("org.tpd@gmail.com", json.dumps(detail))
        self.assertNotIn("kysu.noacc@gmail.com", json.dumps(detail))

    # ------------------------------------------------------------------
    # 3. Coalescing edits -> PATCH, cancel & unlink -> DELETE
    # ------------------------------------------------------------------
    def test_03_coalesce_patch_cancel_and_unlink_delete(self):
        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        ev = self._save_schedule("internal", "Họp Dự Án A", members=[self.emp_m1], start="10:00", minutes=60)

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_2", "expires_in": 3600})), \
             patch("requests.request", return_value=_mock_response(200, {"id": "gcal_patch_99"})):
            Outbox._process_pending_jobs(limit=20)
        self.assertEqual(ev.tp_gcal_event_id, "gcal_patch_99")

        # 3 rapid edits coalesce into a single pending outbox row
        ev.with_user(self.u_org).write({"name": "Họp Dự Án A (Đổi lần 1)"})
        ev.with_user(self.u_org).write({"name": "Họp Dự Án A (Đổi lần 2)"})
        ev.with_user(self.u_org).write({"name": "Họp Dự Án A (Chốt)"})
        pending = Outbox.search([("event_id", "=", ev.id), ("state", "=", "pending")])
        self.assertEqual(len(pending), 1)
        self.assertEqual(pending.operation, "upsert")

        calls = []

        def fake_patch(method, url, **kwargs):
            calls.append((method, url, kwargs))
            return _mock_response(200, {"id": "gcal_patch_99"})

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_2", "expires_in": 3600})), \
             patch("requests.request", side_effect=fake_patch):
            Outbox._process_pending_jobs(limit=20)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "PATCH")
        self.assertIn("/calendars/primary/events/gcal_patch_99", calls[0][1])
        self.assertEqual(calls[0][2]["json"]["summary"], "[TPD · Họp nội bộ] Họp Dự Án A (Chốt)")

        # Cancel event -> DELETE on Google Calendar
        self.env["calendar.event"].with_user(self.u_org).tp_schedule_cancel(ev.id)
        del_calls = []

        def fake_delete(method, url, **kwargs):
            del_calls.append((method, url, kwargs))
            return _mock_response(204, text="")

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_2", "expires_in": 3600})), \
             patch("requests.request", side_effect=fake_delete):
            Outbox._process_pending_jobs(limit=20)

        self.assertEqual(len(del_calls), 1)
        self.assertEqual(del_calls[0][0], "DELETE")
        self.assertIn("/calendars/primary/events/gcal_patch_99", del_calls[0][1])
        self.assertFalse(ev.tp_gcal_event_id)

        # Physical unlink of a synced event preserves snapshot gcal_event_id and still DELETEs
        ev2 = self._save_schedule("external", "Công tác Xóa Hẳn", members=[self.emp_m1], start="13:00", minutes=60)
        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_2", "expires_in": 3600})), \
             patch("requests.request", return_value=_mock_response(200, {"id": "gcal_unlink_77"})):
            Outbox._process_pending_jobs(limit=20)
        self.assertEqual(ev2.tp_gcal_event_id, "gcal_unlink_77")

        ev2.with_user(self.u_org).unlink()
        unlink_del_calls = []

        def fake_unlink_del(method, url, **kwargs):
            unlink_del_calls.append((method, url, kwargs))
            return _mock_response(204, text="")

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_2", "expires_in": 3600})), \
             patch("requests.request", side_effect=fake_unlink_del):
            Outbox._process_pending_jobs(limit=20)

        self.assertEqual(len(unlink_del_calls), 1)
        self.assertEqual(unlink_del_calls[0][0], "DELETE")
        self.assertIn("/calendars/primary/events/gcal_unlink_77", unlink_del_calls[0][1])

    # ------------------------------------------------------------------
    # 4. Self-service profile email update & account lock auto-resync
    # ------------------------------------------------------------------
    def test_04_profile_email_update_and_account_lock_auto_resync(self):
        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        # Create upcoming meeting where u_m2 has no valid email yet (only org has email)
        ev = self._save_schedule("external", "Họp Bổ Sung Email", members=[self.emp_m2], start="15:00", minutes=60)

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_3", "expires_in": 3600})), \
             patch("requests.request", return_value=_mock_response(200, {"id": "gcal_resync_55"})):
            Outbox._process_pending_jobs(limit=20)
        self.assertEqual(ev.tp_gcal_recipient_count, 1)  # only org.tpd@gmail.com

        # Employee u_m2 adds Gmail via "Hồ sơ của tôi" -> auto-enqueues resync!
        self.env["res.users"].with_user(self.u_m2).tp_save_my_profile({"private_email": "nv.m2.new@gmail.com"})
        self.assertEqual(Outbox.search_count([("event_id", "=", ev.id), ("state", "=", "pending")]), 1)

        patch_calls = []

        def capture_patch(method, url, **kwargs):
            patch_calls.append((method, url, kwargs))
            return _mock_response(200, {"id": "gcal_resync_55"})

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_3", "expires_in": 3600})), \
             patch("requests.request", side_effect=capture_patch):
            Outbox._process_pending_jobs(limit=20)

        self.assertEqual(len(patch_calls), 1)
        emails_after_add = {a["email"] for a in patch_calls[0][2]["json"]["attendees"]}
        self.assertEqual(emails_after_add, {"org.tpd@gmail.com", "nv.m2.new@gmail.com"})

        # Employee changes Gmail -> old email removed, new email added
        self.env["res.users"].with_user(self.u_m2).tp_save_my_profile({"private_email": "nv.m2.changed@gmail.com"})
        patch_calls.clear()
        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_3", "expires_in": 3600})), \
             patch("requests.request", side_effect=capture_patch):
            Outbox._process_pending_jobs(limit=20)
        emails_after_change = {a["email"] for a in patch_calls[0][2]["json"]["attendees"]}
        self.assertEqual(emails_after_change, {"org.tpd@gmail.com", "nv.m2.changed@gmail.com"})

        # Locking u_m2's account immediately revokes their email from upcoming Google Calendar event
        self.u_m2.sudo().write({"active": False})
        patch_calls.clear()
        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_3", "expires_in": 3600})), \
             patch("requests.request", side_effect=capture_patch):
            Outbox._process_pending_jobs(limit=20)
        self.assertEqual(len(patch_calls), 1)
        emails_after_lock = {a["email"] for a in patch_calls[0][2]["json"]["attendees"]}
        self.assertEqual(emails_after_lock, {"org.tpd@gmail.com"})

    # ------------------------------------------------------------------
    # 5. Private events & DEV/Test hard neutralization
    # ------------------------------------------------------------------
    def test_05_private_event_and_neutralized_hard_block(self):
        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        ev_priv = self._save_schedule(
            "internal",
            "Họp Chiến Lược Mật",
            members=[self.emp_m1],
            start="16:00",
            minutes=60,
            privacy="private",
        )

        # Outsider sees hidden private detail with gcal_sync=None
        outsider_detail = self.env["calendar.event"].with_user(self.u_out).tp_schedule_detail(ev_priv.id)
        self.assertTrue(outsider_detail["is_private"])
        self.assertIsNone(outsider_detail["gcal_sync"])

        # Hard neutralization: database.is_neutralized = True blocks ALL outbound HTTP even in production env var
        self.env["ir.config_parameter"].sudo().set_param("database.is_neutralized", "True")
        with patch.dict(os.environ, {"TP_ENV_MODE": "production", "TP_GOOGLE_CALENDAR_OAUTH_FILE": str(self.secret_path)}), \
             patch("requests.post") as mock_post, \
             patch("requests.request") as mock_req:
            self.assertTrue(_is_gcal_neutralized(self.env))
            res = Outbox._process_pending_jobs(limit=20)
            self.assertTrue(res["neutralized"])
            self.assertEqual(res["processed"], 0)
            test_res = Outbox._test_connection_and_retry()
            self.assertTrue(test_res["neutralized"])
            mock_post.assert_not_called()
            mock_req.assert_not_called()

        # Hard neutralization: TP_ENV_MODE != 'production' blocks ALL outbound HTTP even if is_neutralized=False
        self.env["ir.config_parameter"].sudo().set_param("database.is_neutralized", "False")
        with patch.dict(os.environ, {"TP_ENV_MODE": "dev_review", "TP_GOOGLE_CALENDAR_OAUTH_FILE": str(self.secret_path)}), \
             patch("requests.post") as mock_post, \
             patch("requests.request") as mock_req:
            self.assertTrue(_is_gcal_neutralized(self.env))
            res = Outbox._process_pending_jobs(limit=20)
            self.assertTrue(res["neutralized"])
            mock_post.assert_not_called()
            mock_req.assert_not_called()

        # When un-neutralized in production, private event sends visibility='private' only to allowed attendees
        priv_calls = []

        def capture_priv(method, url, **kwargs):
            priv_calls.append(kwargs["json"])
            return _mock_response(200, {"id": "gcal_priv_88"})

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_4", "expires_in": 3600})), \
             patch("requests.request", side_effect=capture_priv):
            Outbox._process_pending_jobs(limit=20)
        self.assertEqual(len(priv_calls), 1)
        self.assertEqual(priv_calls[0]["visibility"], "private")
        self.assertIs(priv_calls[0]["guestsCanSeeOtherGuests"], False)
        self.assertNotIn("outsider@gmail.com", {a["email"] for a in priv_calls[0]["attendees"]})

    # ------------------------------------------------------------------
    # 6. Admin security gate & transient error backoff + secret redaction
    # ------------------------------------------------------------------
    def test_06_admin_settings_security_and_retry_backoff(self):
        # Regular user cannot invoke admin test/retry RPC or read outbox directly
        with self.assertRaises(AccessError):
            self.env["tp.meeting.room"].with_user(self.u_m1).tp_room_settings_gcal_test_retry()
        with self.assertRaises(AccessError):
            self.env["tp.google.calendar.outbox"].with_user(self.u_m1).search([])

        Outbox = self.env["tp.google.calendar.outbox"].sudo()
        ev = self._save_schedule("external", "Họp Thử Retry", members=[self.emp_m1], start="11:00", minutes=30)

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_5", "expires_in": 3600})), \
             patch("requests.request", return_value=_mock_response(503, text="Backend error Bearer secret_token_xyz_123")):
            stats = Outbox._process_pending_jobs(limit=20)

        self.assertEqual(stats["errors"], 1)
        ev.invalidate_recordset()
        self.assertEqual(ev.tp_gcal_sync_state, "error")
        self.assertNotIn("secret_token_xyz_123", ev.tp_gcal_last_error or "")
        self.assertIn("[REDACTED]", ev.tp_gcal_last_error or "")

        job = Outbox.search([("event_id", "=", ev.id)], order="id desc", limit=1)
        self.assertEqual(job.state, "pending")
        self.assertEqual(job.retry_count, 1)
        self.assertTrue(job.next_retry_at)

        # Admin retry button clears backoff, tests connection, and pushes queued event cleanly
        def fake_retry(method, url, **kwargs):
            if method == "GET":
                return _mock_response(200, {"summary": "calendar-bot@gmail.com", "items": []})
            return _mock_response(200, {"id": "gcal_retried_101"})

        with self._prod_env_patch(), \
             patch("requests.post", return_value=_mock_response(200, {"access_token": "tok_5", "expires_in": 3600})), \
             patch("requests.request", side_effect=fake_retry):
            res = self.env["tp.meeting.room"].with_user(self.env.ref("base.user_admin")).tp_room_settings_gcal_test_retry()

        self.assertTrue(res["ok"], res)
        ev.invalidate_recordset()
        self.assertEqual(ev.tp_gcal_sync_state, "synced")
        self.assertEqual(ev.tp_gcal_event_id, "gcal_retried_101")
