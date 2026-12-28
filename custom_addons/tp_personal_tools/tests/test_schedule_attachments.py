# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""UI-TABLES-AUTO-FIT-AND-MEETING-DOCS-001 — Two-stage meeting attachments & security tests."""

import base64
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged

from odoo.addons.tp_personal_tools.models.personal_calendar import MAX_EVENT_ATTACHMENT_BYTES

DAY = "2027-06-16"


def _b64(text):
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


@tagged("post_install", "-at_install", "tp_personal_tools")
class TestScheduleAttachments(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        Dept = cls.env["hr.department"].sudo()
        cls.dept = Dept.create({"name": "Phòng Kiểm thử Tài liệu Họp", "company_id": cls.company.id})

        def mk(login, name, code):
            user = Users.create(
                {
                    "name": name,
                    "login": login,
                    "email": login,
                    "tz": "Asia/Ho_Chi_Minh",
                    "notification_type": "email",
                    "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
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
                }
            )
            return user, emp

        cls.org, cls.org_emp = mk("doc.org@tanphat.test", "Thư ký Tài liệu", "TP951")
        cls.host, cls.host_emp = mk("doc.host@tanphat.test", "Chủ trì Tài liệu", "TP952")
        cls.member, cls.member_emp = mk("doc.member@tanphat.test", "Thành viên Tài liệu", "TP953")
        cls.outsider, cls.outsider_emp = mk("doc.out@tanphat.test", "Người ngoài Tài liệu", "TP954")
        cls.room = cls.env["tp.meeting.room"].sudo().create(
            {"code": "DOC-R1", "name": "Phòng họp Tài liệu", "capacity": 16, "location": "Tầng 4"}
        )

    def _event(self, user):
        return self.env["calendar.event"].with_user(user)

    def _inbox(self, user):
        return self.env["mail.notification"].sudo().search(
            [("res_partner_id", "=", user.partner_id.id), ("notification_type", "=", "inbox")]
        ).mail_message_id.sorted("id")

    def _save(self, scope, user=None, members=None, host=None, attachments=None, **extra):
        schedule = {"scope": scope, "host_employee_id": host.id if host else 0}
        schedule.update(extra.pop("schedule", {}))
        vals = {
            "title": extra.pop("title", f"Họp {scope} đính kèm"),
            "date": extra.pop("date", DAY),
            "start_time": extra.pop("start_time", "09:00"),
            "duration_minutes": extra.pop("duration_minutes", 90),
            "schedule": schedule,
        }
        if scope == "internal":
            vals["room_id"] = self.room.id
        if members is not None:
            vals["participant_selection"] = {"mode": "individual", "employee_ids": [m.id for m in members]}
        if attachments is not None:
            vals["attachments"] = attachments
        vals.update(extra)
        res = self._event(user or self.org).tp_schedule_save(vals, "")
        self.assertTrue(res["ok"], res)
        return self.env["calendar.event"].browse(res["event"]["id"])

    def test_01_create_internal_and_external_with_pre_attachments_and_zero_email(self):
        Mail = self.env["mail.mail"].sudo()
        mail_before = Mail.search_count([])

        pre_files = [
            {"stage": "pre_meeting", "name": "Giay-moi-hop.pdf", "mimetype": "application/pdf", "base64": _b64("%PDF-1.4 demo")},
            {"stage": "pre_meeting", "name": "Chuong-trinh.docx", "mimetype": "application/vnd.openxmlformats-officedocument.wordprocessingml.document", "base64": _b64("PK docx")},
        ]
        ev_in = self._save(
            "internal",
            members=[self.member_emp],
            host=self.host_emp,
            attachments=pre_files,
            title="Họp giao ban có tài liệu",
        )
        ev_out = self._save(
            "external",
            start_time="14:00",
            members=[self.member_emp],
            host=self.host_emp,
            attachments=pre_files,
            title="Công tác hiện trường có tài liệu",
            schedule={"external_location": "Ban QLDA Tỉnh", "category": "external_mission"},
        )

        for ev in (ev_in, ev_out):
            atts = self.env["ir.attachment"].sudo().search(
                [("res_model", "=", "calendar.event"), ("res_id", "=", ev.id)], order="id asc"
            )
            self.assertEqual(len(atts), 2)
            self.assertTrue(all(not a.public and not a.access_token for a in atts))
            self.assertEqual(set(atts.mapped("tp_meeting_doc_stage")), {"pre_meeting"})
            detail = self._event(self.member).tp_schedule_detail(ev.id)
            self.assertEqual(detail["pre_attachment_count"], 2)
            self.assertEqual(detail["post_attachment_count"], 0)
            self.assertEqual(detail["attachment_count"], 2)
            self.assertEqual([a["name"] for a in detail["pre_attachments"]], ["Giay-moi-hop.pdf", "Chuong-trinh.docx"])
            self.assertTrue(all(not a["can_delete"] for a in detail["pre_attachments"]))

        member_inbox = self._inbox(self.member)
        self.assertGreaterEqual(len(member_inbox), 2)
        self.assertTrue(any("Đính kèm 2 tài liệu chuẩn bị cuộc họp" in (m.body or "") for m in member_inbox))
        self.assertEqual(Mail.search_count([]), mail_before, "No external email may be queued for meeting docs")

    def test_02_post_meeting_upload_by_host_syncs_inbox_detail_and_todo(self):
        Mail = self.env["mail.mail"].sudo()
        mail_before = Mail.search_count([])

        ev = self._save(
            "internal",
            user=self.org,
            host=self.host_emp,
            members=[self.member_emp],
            title="Họp nghiệm thu kỹ thuật",
        )
        inbox_before = len(self._inbox(self.member))

        # Designated host (not creator!) uploads 2 post-meeting documents via ScheduleDetail RPC.
        post_files = [
            {"name": "Bien-ban-hop.pdf", "mimetype": "application/pdf", "base64": _b64("%PDF-1.4 minutes")},
            {"name": "Anh-nghiem-thu.png", "mimetype": "image/png", "base64": _b64("PNGDATA")},
        ]
        res = self._event(self.host).tp_schedule_upload_attachments(ev.id, "post_meeting", post_files)
        self.assertTrue(res["ok"])
        self.assertEqual(res["post_attachment_count"], 2)
        self.assertEqual(res["pre_attachment_count"], 0)
        self.assertEqual(res["attachment_count"], 2)
        self.assertTrue(all(a["uploaded_by"] == self.host.name for a in res["post_attachments"]))
        self.assertTrue(all(a["can_preview"] for a in res["post_attachments"]))

        # Verify inbox notice sent to member (and org), 0 external emails.
        inbox_after = self._inbox(self.member)
        self.assertEqual(len(inbox_after), inbox_before + 1)
        latest = inbox_after[-1]
        self.assertIn("Tài liệu sau cuộc họp", latest.subject)
        self.assertIn("Bien-ban-hop.pdf", latest.body)
        self.assertEqual(Mail.search_count([]), mail_before)

        # Verify TodoDetailDrawer receives both pre & post attachments on member's linked task.
        task = self.env["project.task"].sudo().search(
            [("tp_calendar_event_id", "=", ev.id), ("tp_schedule_member_uid", "=", self.member.id)], limit=1
        )
        self.assertTrue(task)
        todo_detail = self.env["project.task"].with_user(self.member).tp_get_personal_task_detail(task.id)
        sched_block = todo_detail["schedule_event"]
        self.assertEqual(sched_block["post_attachment_count"], 2)
        self.assertEqual(
            [a["name"] for a in sched_block["post_attachments"]],
            ["Bien-ban-hop.pdf", "Anh-nghiem-thu.png"],
        )

        # Host can delete post-meeting attachment; member cannot.
        att_id = res["post_attachments"][0]["id"]
        with self.assertRaises(AccessError):
            self._event(self.member).tp_schedule_delete_attachment(ev.id, att_id)
        del_res = self._event(self.host).tp_schedule_delete_attachment(ev.id, att_id)
        self.assertEqual(del_res["post_attachment_count"], 1)

    def test_03_legacy_attachment_without_stage_defaults_to_pre_meeting(self):
        ev = self._save("external", user=self.org, members=[self.member_emp], title="Lịch cũ tương thích ngược")
        legacy = self.env["ir.attachment"].sudo().create(
            {
                "name": "Tai-lieu-cu.pdf",
                "raw": b"%PDF-1.4 legacy",
                "res_model": "calendar.event",
                "res_id": ev.id,
                "public": False,
                "company_id": self.company.id,
            }
        )
        self.assertFalse(legacy.tp_meeting_doc_stage)
        detail = self._event(self.member).tp_schedule_detail(ev.id)
        self.assertEqual(detail["pre_attachment_count"], 1)
        self.assertEqual(detail["post_attachment_count"], 0)
        self.assertEqual(detail["pre_attachments"][0]["stage"], "pre_meeting")

    def test_04_security_blocks_dangerous_files_oversize_non_editors_and_private_idor(self):
        ev = self._save("internal", user=self.org, members=[self.member_emp], title="Họp kiểm tra bảo mật")

        # 1. Dangerous extensions blocked (atomic: even with a valid file alongside, 0 saved).
        for bad_name in ("virus.exe", "script.bat", "hack.ps1", "evil.js", "xss.svg", "phish.html"):
            with self.assertRaises(ValidationError):
                self._event(self.org).tp_schedule_upload_attachments(
                    ev.id,
                    "pre_meeting",
                    [
                        {"name": "ok.pdf", "mimetype": "application/pdf", "base64": _b64("ok")},
                        {"name": bad_name, "mimetype": "application/octet-stream", "base64": _b64("bad")},
                    ],
                )
        self.assertEqual(
            self.env["ir.attachment"].sudo().search_count([("res_model", "=", "calendar.event"), ("res_id", "=", ev.id)]),
            0,
        )

        # 2. Oversized file (> 25 MB) blocked.
        with patch(
            "odoo.addons.tp_personal_tools.models.schedule_attachments.MAX_EVENT_ATTACHMENT_BYTES", 64
        ):
            with self.assertRaises(ValidationError):
                self._event(self.org).tp_schedule_upload_attachments(
                    ev.id,
                    "pre_meeting",
                    [{"name": "huge.pdf", "mimetype": "application/pdf", "base64": _b64("X" * 128)}],
                )
        self.assertEqual(MAX_EVENT_ATTACHMENT_BYTES, 25 * 1024 * 1024)

        # 3. Regular attendee cannot upload attachments.
        with self.assertRaises(AccessError):
            self._event(self.member).tp_schedule_upload_attachments(
                ev.id,
                "post_meeting",
                [{"name": "unauthorized.pdf", "mimetype": "application/pdf", "base64": _b64("no")}],
            )

        # 4. Private meeting hides attachments from outsiders in RPC, ORM, and ir.binary (/web/content).
        priv_ev = self._save(
            "external",
            user=self.org,
            start_time="15:00",
            privacy="private",
            title="Họp riêng tư tuyệt mật",
            attachments=[
                {"stage": "pre_meeting", "name": "Secret-plan.pdf", "mimetype": "application/pdf", "base64": _b64("top secret")}
            ],
        )
        priv_att = self.env["ir.attachment"].sudo().search(
            [("res_model", "=", "calendar.event"), ("res_id", "=", priv_ev.id)], limit=1
        )
        self.assertTrue(priv_att and not priv_att.public)

        out_detail = self._event(self.outsider).tp_schedule_detail(priv_ev.id)
        self.assertTrue(out_detail["is_private"])
        self.assertEqual(out_detail["pre_attachments"], [])
        self.assertEqual(out_detail["post_attachments"], [])
        self.assertEqual(out_detail["attachment_count"], 0)
        self.assertFalse(out_detail["can_manage_attachments"])

        self.assertFalse(
            self.env["ir.attachment"].with_user(self.outsider).search([("id", "=", priv_att.id)])
        )
        with self.assertRaises(AccessError):
            self.env["ir.attachment"].with_user(self.outsider).browse(priv_att.id).read(["name", "raw"])
        with self.assertRaises(AccessError):
            self.env["ir.binary"].with_user(self.outsider)._find_record(res_model="ir.attachment", res_id=priv_att.id)

        # 5. Cancelled schedule blocks upload/delete.
        self._event(self.org).tp_schedule_cancel(ev.id)
        with self.assertRaises(ValidationError):
            self._event(self.org).tp_schedule_upload_attachments(
                ev.id,
                "post_meeting",
                [{"name": "late.pdf", "mimetype": "application/pdf", "base64": _b64("late")}],
            )
