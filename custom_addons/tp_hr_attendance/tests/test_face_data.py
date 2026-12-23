"""Comprehensive tests for TPD Face Data management, 3-tier Admin RBAC, lifecycle sync, and ENTI retirement."""
import base64
from datetime import date
from io import BytesIO
from unittest.mock import patch

from PIL import Image, ImageDraw

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged

from .common import AttendanceCase
from odoo.addons.tp_hr_attendance.models.attendance_common import DEFAULT_TZ, internal
from odoo.addons.tp_hr_attendance.models.face_data import validate_and_normalize_face_photo
from odoo.addons.tp_organization.models.hr_employee import _ROSTER_WRITE, _TP_DELETE


def _make_portrait_b64(width=600, height=800, fmt="JPEG", color=(180, 145, 120), pattern=True):
    """Generate a synthetic textured portrait-shaped image (no external AI, no real human photo)."""
    img = Image.new("RGB", (width, height), (235, 238, 242))
    if pattern:
        draw = ImageDraw.Draw(img)
        # Draw high-contrast synthetic oval/features so luma & stddev pass real photo quality checks
        cx, cy = width // 2, int(height * 0.44)
        rx, ry = int(width * 0.28), int(height * 0.25)
        draw.ellipse((cx - rx, cy - ry, cx + rx, cy + ry), fill=color, outline=(70, 55, 45), width=4)
        draw.ellipse((cx - rx // 2, cy - ry // 4, cx - rx // 5, cy), fill=(35, 35, 40))
        draw.ellipse((cx + rx // 5, cy - ry // 4, cx + rx // 2, cy), fill=(35, 35, 40))
        draw.rectangle((cx - rx // 2, cy + ry, cx + rx // 2, height - 10), fill=(40, 75, 120))
    buf = BytesIO()
    img.save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode("ascii")


@tagged("post_install", "-at_install", "tp_face_data")
class TestFaceDataManagement(AttendanceCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        Users = cls.env["res.users"].with_context(no_reset_password=True)
        cls.supreme_admin = Users.create({
            "name": "Synthetic Supreme Admin Face",
            "login": "face.synthetic.supreme",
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
            "name": "Synthetic System Admin Face",
            "login": "face.synthetic.sysadmin",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
        })
        cls.delegated_admin = Users.create({
            "name": "Synthetic Delegated Admin Face",
            "login": "face.synthetic.delegated",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
        })
        cls.delegated_admin_2 = Users.create({
            "name": "Synthetic Delegated Admin Face 2",
            "login": "face.synthetic.delegated2",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([cls.env.ref("base.group_user").id])],
        })
        if "tp.admin.delegation" in cls.env:
            Deleg = cls.env["tp.admin.delegation"].with_user(cls.supreme_admin).with_context(
                allowed_company_ids=[cls.company.id],
            )
            Deleg._change(cls.system_admin, cls.company, "grant", "Test system admin", admin_level="system_admin")
            Deleg._change(cls.delegated_admin, cls.company, "grant", "Test delegated admin 1", admin_level="admin")
            Deleg._change(cls.delegated_admin_2, cls.company, "grant", "Test delegated admin 2", admin_level="admin")

        Emp = cls.env["hr.employee"].with_company(cls.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        cls.emp_supreme = Emp.create({
            "name": "Synthetic Supreme Emp",
            "company_id": cls.company.id,
            "department_id": cls.dept.id,
            "tp_source_code": "995",
            "tp_employee_code": "TP995",
            "user_id": cls.supreme_admin.id,
        })
        cls.emp_deleg2 = Emp.create({
            "name": "Synthetic Peer Admin Emp",
            "company_id": cls.company.id,
            "department_id": cls.dept.id,
            "tp_source_code": "996",
            "tp_employee_code": "TP996",
            "user_id": cls.delegated_admin_2.id,
        })

        cls.gw_source = internal(cls.env["tp.hr.attendance.source"]).create({
            "name": "SenseFace 7B Test",
            "namespace": f"gw-face-{cls.company.id}",
            "kind": "device_gateway",
            "company_id": cls.company.id,
            "timezone": DEFAULT_TZ,
            "state": "ready",
            "live_enabled": True,
            "gateway_id": f"gw-face-{cls.company.id}",
            "gateway_admin_url": "http://127.0.0.1:18092",
            "device_id": "senseface-7b-test",
            "device_serial": "8116244400150",
            "device_ip": "192.168.1.74",
            "device_port": 8091,
            "device_online": True,
            "location_name": "VP Tấn Phát",
        })
        internal(cls.env["tp.hr.attendance.source.code"]).create([
            {"source_id": cls.gw_source.id, "external_code": "60", "employee_id": cls.emp_a.id},
            {"source_id": cls.gw_source.id, "external_code": "37", "employee_id": cls.emp_b.id},
        ])

    def _mock_gw(self):
        dispatched = []

        def fake_call(rec, method, path, payload=None, timeout=8.0):
            dispatched.append((method, path, payload))
            if path == "/internal/commands":
                return 200, {
                    "ok": True,
                    "created": True,
                    "command": {
                        "cmd_id": 1000 + len(dispatched),
                        "command_uid": payload["command_uid"],
                        "status": "queued",
                        "data_version": payload.get("data_version", 0),
                    },
                    "superseded_uids": [],
                }
            if path == "/internal/capabilities":
                return 200, {"ok": True, "capabilities": [], "snapshots": []}
            return 200, {"ok": True}

        return dispatched, patch.object(type(self.gw_source), "_tp_call_gateway_admin", fake_call)

    def _deliver_step_ack(self, task, *, status="succeeded", return_code=0, pin_snapshot=None, serial=None):
        meta = {}
        if pin_snapshot is not None:
            meta["pin_snapshot"] = pin_snapshot
        return self.env["tp.hr.attendance.face.profile"].sudo().tp_receive_gateway_command_results({
            "commands": [{
                "command_uid": task.current_command_uid,
                "device_serial": serial or task.device_serial,
                "pin": task.pin,
                "operation_type": task.operation_type,
                "data_version": task.data_version,
                "status": status,
                "return_code": return_code,
                "response_meta": meta,
            }],
        })

    # 1, 2, 3. 3-Tier Admin RBAC, Regular Employee Block & DEC-062/076 Protection
    def test_01_three_tier_admin_rbac_and_protected_admin_boundary(self):
        portrait = _make_portrait_b64()
        Face = self.env["tp.hr.attendance.face.profile"]

        # Regular employee & non-admin HR manager MUST be blocked everywhere
        for denied_user in (self.viewer, self.manager):
            DeniedFace = self.env_for(denied_user)["tp.hr.attendance.face.profile"]
            with self.assertRaises(AccessError):
                DeniedFace.tp_face_overview()
            with self.assertRaises(AccessError):
                DeniedFace.tp_face_register_photo(self.emp_a.id, portrait, self.gw_source.id)
            with self.assertRaises(AccessError):
                DeniedFace.tp_face_validate_preview(portrait)
            # Menu hidden from regular user and non-admin HR manager
            visible = self.env_for(denied_user)["ir.ui.menu"]._visible_menu_ids()
            menu = self.env.ref("tp_hr_attendance.menu_face_data")
            self.assertNotIn(menu.id, visible)

        # ALL THREE admin tiers see menu AND can open overview & register regular employee
        menu = self.env.ref("tp_hr_attendance.menu_face_data")
        dispatched, gw_patch = self._mock_gw()
        with gw_patch:
            for admin_user in (self.supreme_admin, self.system_admin, self.delegated_admin):
                vis = self.env_for(admin_user)["ir.ui.menu"]._visible_menu_ids()
                self.assertIn(menu.id, vis, f"Menu missing for {admin_user.login}")
                ov = self.env_for(admin_user)["tp.hr.attendance.face.profile"].tp_face_overview()
                self.assertIn("rows", ov)
                res = self.env_for(admin_user)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                    self.emp_a.id, portrait, self.gw_source.id,
                )
                self.assertTrue(res["ok"])

            # DEC-062/DEC-076: Delegated Admin CANNOT touch Supreme Admin or peer Admin's face!
            with self.assertRaises(AccessError):
                self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                    self.emp_supreme.id, portrait, self.gw_source.id,
                )
            with self.assertRaises(AccessError):
                self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                    self.emp_deleg2.id, portrait, self.gw_source.id,
                )
            # System Admin CANNOT touch Supreme Admin's face!
            with self.assertRaises(AccessError):
                self.env_for(self.system_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                    self.emp_supreme.id, portrait, self.gw_source.id,
                )
            # Supreme Admin CAN manage everyone including self
            res_sup = self.env_for(self.supreme_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_supreme.id, portrait, self.gw_source.id,
            )
            self.assertTrue(res_sup["ok"])

            # Delegated Admin still CANNOT modify gateway config/secrets!
            with self.assertRaises(AccessError):
                self.env_for(self.delegated_admin)["tp.hr.attendance.source"].tp_gateway_test_connection(self.gw_source.id)

            # Direct ORM write/create/read of vault blob blocked for non-internal callers
            with self.assertRaises(AccessError):
                self.env_for(self.delegated_admin)["tp.hr.attendance.face.blob"].search([]).read(["image_b64"])
            with self.assertRaises(AccessError):
                self.env_for(self.supreme_admin)["tp.hr.attendance.face.profile"].browse(res_sup["profile_id"]).write({"sync_state": "confirmed"})

    # 4, 5, 6, 7, 8. Multi-step Register, Extraction Fail, Replace + Rollback, Avatar Isolation, Invalid Image
    def test_02_register_verify_replace_rollback_avatar_isolation_and_validation(self):
        # Image validation rejects bad files
        with self.assertRaises(ValidationError):
            validate_and_normalize_face_photo(base64.b64encode(b"%PDF-1.4 fake pdf content").decode("ascii"))
        with self.assertRaises(ValidationError):
            validate_and_normalize_face_photo(_make_portrait_b64(width=120, height=160))
        with self.assertRaises(ValidationError):
            validate_and_normalize_face_photo(_make_portrait_b64(width=600, height=800, pattern=False))
        with self.assertRaises(ValidationError):
            validate_and_normalize_face_photo(_make_portrait_b64(width=1200, height=350))

        # Remember employee's existing avatar (must stay untouched!)
        orig_avatar = self.emp_a.sudo().image_1920
        portrait_v1 = _make_portrait_b64(color=(175, 135, 110))
        portrait_v2 = _make_portrait_b64(color=(160, 120, 95))

        dispatched, gw_patch = self._mock_gw()
        with gw_patch:
            # 1. Delegated Admin registers face v1
            res1 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_a.id, portrait_v1, self.gw_source.id,
            )
            prof = self.env["tp.hr.attendance.face.profile"].sudo().browse(res1["profile_id"])
            task1 = self.env["tp.hr.attendance.face.task"].sudo().browse(res1["task_id"])
            self.assertEqual(prof.sync_state, "pending_send")
            self.assertEqual(self.emp_a.sudo().image_1920, orig_avatar)  # Avatar strictly untouched!

            # Step 0 USERINFO -> sent -> succeeded -> advances to Step 1 BIOPHOTO
            self._deliver_step_ack(task1, status="sent")
            self.assertEqual(prof.sync_state, "processing")
            self._deliver_step_ack(task1, status="succeeded")
            self.assertEqual(task1.current_step_index, 1)
            self.assertTrue(dispatched[-1][2].get("photo_b64"))
            self.assertIn("Format=1", dispatched[-1][2]["command_text"])
            self.assertIn("Url={{PHOTO_URL}}", dispatched[-1][2]["command_text"])

            # Step 1 BIOPHOTO Return=0 -> STILL NOT confirmed until Step 2 verify_biodata!
            self._deliver_step_ack(task1, status="succeeded")
            self.assertEqual(task1.current_step_index, 2)
            self.assertEqual(task1.state, "verifying")
            self.assertNotEqual(prof.sync_state, "confirmed")

            # Step 2 verify_biodata confirms biodata_face_count=1 (40.1) -> NOW confirmed!
            self._deliver_step_ack(task1, status="succeeded", pin_snapshot={
                "pin": "60", "user_exists": True, "biodata_face_count": 1, "biophoto_count": 1,
                "bio_major_ver": "40", "bio_minor_ver": "1",
            })
            self.assertEqual(prof.sync_state, "confirmed")
            self.assertEqual(prof.device_biodata_count, 1)
            self.assertEqual(prof.device_bio_version, "40.1")
            self.assertEqual(task1.state, "verified")

            # 2. Replace photo v2 -> simulate device BIODATA=0 extraction failure -> rollback preserved!
            res2 = self.env_for(self.system_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_a.id, portrait_v2, self.gw_source.id, expected_version=prof.data_version,
            )
            task2 = self.env["tp.hr.attendance.face.task"].sudo().browse(res2["task_id"])
            self.assertEqual(
                self.env["tp.hr.attendance.face.blob"].sudo().search_count([("profile_id", "=", prof.id), ("slot", "=", "rollback")]),
                1,
            )
            self._deliver_step_ack(task2, status="succeeded")  # USERINFO
            self._deliver_step_ack(task2, status="succeeded")  # BIOPHOTO Return=0
            self._deliver_step_ack(task2, status="succeeded", pin_snapshot={
                "pin": "60", "user_exists": True, "biodata_face_count": 0, "biophoto_count": 1,
            })
            self.assertEqual(prof.sync_state, "error")
            self.assertEqual(task2.state, "failed")
            self.assertIn("BIODATA = 0", prof.last_error)

            # Rollback to v1 succeeds and restores confirmed state!
            rb_res = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_rollback_photo(prof.id)
            task_rb = self.env["tp.hr.attendance.face.task"].sudo().browse(rb_res["task_id"])
            self._deliver_step_ack(task_rb, status="succeeded")  # USERINFO
            self._deliver_step_ack(task_rb, status="succeeded")  # BIOPHOTO
            self._deliver_step_ack(task_rb, status="succeeded", pin_snapshot={
                "pin": "60", "user_exists": True, "biodata_face_count": 1, "bio_major_ver": "40", "bio_minor_ver": "1",
            })
            self.assertEqual(prof.sync_state, "confirmed")

            # Changing profile avatar does NOT enqueue any face task
            tasks_before = self.env["tp.hr.attendance.face.task"].sudo().search_count([("profile_id", "=", prof.id)])
            self.emp_a.sudo().write({"image_1920": portrait_v2})
            tasks_after = self.env["tp.hr.attendance.face.task"].sudo().search_count([("profile_id", "=", prof.id)])
            self.assertEqual(tasks_before, tasks_after)

    # 9, 10, 11, 12, 14. Delete Face, Archive/Unarchive, Offline Delete Tombstone, Conflicts & History Preservation
    def test_03_delete_archive_unarchive_tombstone_conflicts_and_history_intact(self):
        # Seed historical attendance + approved correction before any face delete
        work_date = date(2026, 12, 10)
        day = self.seed(self.emp_a, work_date, "08:25", "17:05", late=0)
        self.assertTrue(day.exists())

        portrait = _make_portrait_b64()
        dispatched, gw_patch = self._mock_gw()
        with gw_patch:
            # Register & confirm emp_a (PIN 60)
            r = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_a.id, portrait, self.gw_source.id,
            )
            prof_a = self.env["tp.hr.attendance.face.profile"].sudo().browse(r["profile_id"])
            t = self.env["tp.hr.attendance.face.task"].sudo().browse(r["task_id"])
            self._deliver_step_ack(t)
            self._deliver_step_ack(t)
            self._deliver_step_ack(t, pin_snapshot={"pin": "60", "user_exists": True, "biodata_face_count": 1, "bio_major_ver": "40", "bio_minor_ver": "1"})
            self.assertEqual(prof_a.sync_state, "confirmed")

            # Optimistic concurrency conflict check (2 admins editing simultaneously)
            with self.assertRaises(ValidationError):
                self.env_for(self.system_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                    self.emp_a.id, portrait, self.gw_source.id, expected_version=0,
                )

            # Archive emp_a -> automatic suspend_archive (keeps vault blob!)
            self.emp_a.sudo().write({"active": False})
            self.assertEqual(prof_a.desired_state, "archived_suspended")
            self.assertEqual(prof_a.sync_state, "pending_suspend")
            self.assertTrue(prof_a.has_stored_photo)
            t_susp = prof_a.active_task_id.sudo()
            # Wrong-serial callback must be ignored!
            self._deliver_step_ack(t_susp, serial="WRONG-SN-999")
            self.assertEqual(t_susp.current_step_index, 0)
            # Complete 3 steps: DELETE BIOPHOTO -> DELETE BIODATA -> verify_biodata (0)
            self._deliver_step_ack(t_susp)
            self._deliver_step_ack(t_susp)
            self._deliver_step_ack(t_susp, pin_snapshot={"pin": "60", "user_exists": True, "biodata_face_count": 0})
            self.assertEqual(prof_a.sync_state, "suspended")

            # Unarchive emp_a -> automatic restore_unarchive with exact PIN 60!
            self.emp_a.sudo().write({"active": True})
            self.assertEqual(prof_a.desired_state, "active")
            self.assertEqual(prof_a.sync_state, "pending_send")
            t_rest = prof_a.active_task_id.sudo()
            self.assertEqual(t_rest.operation_type, "restore_unarchive")
            self._deliver_step_ack(t_rest)
            self._deliver_step_ack(t_rest)
            self._deliver_step_ack(t_rest, pin_snapshot={"pin": "60", "user_exists": True, "biodata_face_count": 1, "bio_major_ver": "40", "bio_minor_ver": "1"})
            self.assertEqual(prof_a.sync_state, "confirmed")

            # Permanent delete face -> wipes vault blobs, preserves attendance history, blocks auto-restore on unarchive!
            del_res = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_delete(prof_a.id, expected_version=prof_a.data_version)
            t_del = self.env["tp.hr.attendance.face.task"].sudo().browse(del_res["task_id"])
            self.assertEqual(prof_a.sync_state, "pending_delete")
            self._deliver_step_ack(t_del)
            self._deliver_step_ack(t_del)
            self._deliver_step_ack(t_del, pin_snapshot={"pin": "60", "user_exists": True, "biodata_face_count": 0})
            self.assertEqual(prof_a.sync_state, "deleted_confirmed")
            self.assertTrue(prof_a.permanently_deleted)
            self.assertFalse(prof_a.has_stored_photo)
            self.assertEqual(self.env["tp.hr.attendance.face.blob"].sudo().search_count([("profile_id", "=", prof_a.id)]), 0)
            # Attendance history completely intact!
            self.assertTrue(self.day(self.emp_a, work_date).exists())
            self.assertEqual(self.day(self.emp_a, work_date).in_time, "08:25")

            # Archive then unarchive after permanent delete MUST NOT restore deleted face!
            self.emp_a.sudo().write({"active": False})
            self.emp_a.sudo().write({"active": True})
            self.assertEqual(prof_a.sync_state, "deleted_confirmed")

            # Add v1 then Delete v2 while offline -> v1 superseded, stale v1 callback ignored!
            r_add = self.env_for(self.system_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_b.id, portrait, self.gw_source.id,
            )
            prof_b = self.env["tp.hr.attendance.face.profile"].sudo().browse(r_add["profile_id"])
            t_add_v1 = self.env["tp.hr.attendance.face.task"].sudo().browse(r_add["task_id"])
            r_del = self.env_for(self.system_admin)["tp.hr.attendance.face.profile"].tp_face_delete(prof_b.id)
            self.assertEqual(t_add_v1.state, "superseded")
            # Late callback for v1 MUST NOT revive confirmed state!
            self._deliver_step_ack(t_add_v1, pin_snapshot={"pin": "37", "user_exists": True, "biodata_face_count": 1})
            self.assertEqual(prof_b.sync_state, "pending_delete")

            # Account/Employee delete while device offline -> creates tombstone & blocks PIN reuse until confirmed!
            Emp = self.env["hr.employee"].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
            emp_temp = Emp.create({
                "name": "Synthetic Temp Delete Emp",
                "company_id": self.company.id,
                "department_id": self.dept.id,
                "tp_source_code": "997",
                "tp_employee_code": "TP997",
            })
            r_tmp = self.env_for(self.system_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                emp_temp.id, portrait, self.gw_source.id, pin_override="88",
            )
            prof_tmp = self.env["tp.hr.attendance.face.profile"].sudo().browse(r_tmp["profile_id"])
            emp_temp.sudo().with_context(_tp_employee_delete=_TP_DELETE).unlink()

            # Tombstone survives employee deletion with exact PIN 88 and pending_delete status!
            self.assertTrue(prof_tmp.exists())
            self.assertTrue(prof_tmp.is_employee_deleted)
            self.assertEqual(prof_tmp.pin, "88")
            self.assertEqual(prof_tmp.sync_state, "pending_delete")

            # PIN reuse guard MUST block assigning PIN 88 to another employee while tombstone is pending!
            with self.assertRaises(UserError):
                internal(self.env["tp.hr.attendance.source.code"]).create({
                    "source_id": self.gw_source.id,
                    "external_code": "88",
                    "employee_id": self.emp_b.id,
                })

            # Complete tombstone 4 steps (DELETE BIOPHOTO -> DELETE BIODATA -> DELETE USERINFO -> verify_userinfo)
            t_tomb = prof_tmp.active_task_id.sudo()
            for _ in range(3):
                self._deliver_step_ack(t_tomb)
            self._deliver_step_ack(t_tomb, pin_snapshot={"pin": "88", "user_exists": False, "biodata_face_count": 0})
            self.assertEqual(prof_tmp.sync_state, "deleted_confirmed")

            # Now PIN 88 is reconciled and safe to reuse if needed!
            self.env["tp.hr.attendance.face.profile"].sudo()._tp_check_pin_reuse_safe(self.gw_source, "88", target_employee_id=self.emp_b.id)

    def test_06_department_ordering_and_avatar_fields(self):
        """Rows follow Danh sách nhân viên (department tp_sequence, employee sequence) and expose avatar metadata."""
        Dept = self.env["hr.department"].sudo()
        dept_first = Dept.create({"name": "Ban Giam Doc Face Test", "company_id": self.company.id, "tp_sequence": 1})
        dept_second = Dept.create({"name": "Phong Ky Thuat Face Test", "company_id": self.company.id, "tp_sequence": 20})
        Emp = self.env["hr.employee"].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        emp_first = Emp.create({
            "name": "Zed Exec Emp",
            "company_id": self.company.id,
            "department_id": dept_first.id,
            "tp_source_code": "911",
            "tp_employee_code": "TP911",
            "image_1920": _make_portrait_b64(width=320, height=320),
        })
        emp_second = Emp.create({
            "name": "Alpha Tech Emp",
            "company_id": self.company.id,
            "department_id": dept_second.id,
            "tp_source_code": "912",
            "tp_employee_code": "TP912",
        })
        internal(self.env["tp.hr.attendance.source.code"]).create([
            {"source_id": self.gw_source.id, "external_code": "911", "employee_id": emp_first.id},
            {"source_id": self.gw_source.id, "external_code": "912", "employee_id": emp_second.id},
        ])

        ov = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({})
        rows = ov["rows"]
        idx_first = next(i for i, r in enumerate(rows) if r["employee_id"] == emp_first.id)
        idx_second = next(i for i, r in enumerate(rows) if r["employee_id"] == emp_second.id)
        self.assertLess(idx_first, idx_second, "Department with smaller tp_sequence must appear before alphabetically earlier employee in later department!")
        row_first = rows[idx_first]
        row_second = rows[idx_second]
        self.assertTrue(row_first["has_real_avatar"])
        self.assertIn(f"/web/image/hr.employee.public/{emp_first.id}/avatar_128", row_first["avatar_url"])
        self.assertEqual(row_first["employee_initials"], "ZE")
        self.assertEqual(row_first["department_sequence"], 1)
        self.assertFalse(row_second["has_real_avatar"])
        self.assertEqual(row_second["avatar_url"], "")
        self.assertEqual(row_second["employee_initials"], "AE")

    def test_07_redesign_ui_statuses_add_guard_and_no_face_attendance_notice(self):
        """Verify 6 clean UI statuses, unprofiled active employees, mode='add' guard, rollback preservation, and no_face overview notice."""
        portrait1 = _make_portrait_b64(color=(175, 135, 110))
        portrait2 = _make_portrait_b64(color=(155, 115, 90))
        Emp = self.env["hr.employee"].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        emp_unprof = Emp.create({
            "name": "Chua Co Mat Emp",
            "company_id": self.company.id,
            "department_id": self.dept.id,
            "tp_source_code": "919",
            "tp_employee_code": "TP919",
        })

        # 1. Unprofiled active employee appears in tp_face_overview as "Chưa có dữ liệu"
        ov0 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({})
        unprof_row = next((r for r in ov0["rows"] if r["employee_id"] == emp_unprof.id), None)
        self.assertIsNotNone(unprof_row)
        self.assertEqual(unprof_row["ui_sync_state"], "no_data")
        self.assertEqual(unprof_row["ui_sync_state_label"], "Chưa có dữ liệu")
        self.assertEqual(unprof_row["ui_face_state_label"], "Chưa có dữ liệu")

        dispatched, gw_patch = self._mock_gw()
        with gw_patch:
            # 2. Register & confirm emp_a
            r1 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_a.id, portrait1, self.gw_source.id, mode="add",
            )
            prof_a = self.env["tp.hr.attendance.face.profile"].sudo().browse(r1["profile_id"])
            t1 = self.env["tp.hr.attendance.face.task"].sudo().browse(r1["task_id"])
            self._deliver_step_ack(t1)
            self._deliver_step_ack(t1)
            self._deliver_step_ack(t1, pin_snapshot={"pin": "60", "user_exists": True, "biodata_face_count": 1, "bio_major_ver": "40", "bio_minor_ver": "1"})
            self.assertEqual(prof_a.sync_state, "confirmed")

            # 3. mode='add' MUST reject adding again for employee with active face data!
            with self.assertRaises(ValidationError):
                self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                    self.emp_a.id, portrait2, self.gw_source.id, mode="add",
                )

            # 4. Edit (replace) failure preserves working face + friendly Vietnamese error (no BIODATA/PIN jargon)
            r2 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_a.id, portrait2, self.gw_source.id, expected_version=prof_a.data_version, mode="edit",
            )
            t2 = self.env["tp.hr.attendance.face.task"].sudo().browse(r2["task_id"])
            self._deliver_step_ack(t2, status="failed", return_code=-1001)
            ov_err = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({"ui_sync_state": "error"})
            row_a = next((r for r in ov_err["rows"] if r["employee_id"] == self.emp_a.id), None)
            self.assertIsNotNone(row_a)
            self.assertEqual(row_a["ui_sync_state"], "error")
            self.assertEqual(row_a["ui_face_state_label"], "Đã có dữ liệu")
            self.assertTrue(row_a["has_active_face"])
            self.assertIn("slot=active", row_a["current_photo_url"])
            self.assertNotIn("BIODATA", row_a["ui_last_error"])
            self.assertNotIn("mã trả về", row_a["ui_last_error"])

            # 5. Today's attendance overview flags employees without face data (or deleted face) as reason='no_face'
            #    while preserving past days and confirmed face employees!
            r3 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_a.id, portrait1, self.gw_source.id, mode="edit",
            )
            t3 = self.env["tp.hr.attendance.face.task"].sudo().browse(r3["task_id"])
            self._deliver_step_ack(t3)
            self._deliver_step_ack(t3)
            self._deliver_step_ack(t3, pin_snapshot={"pin": "60", "user_exists": True, "biodata_face_count": 1})

            r_b = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                self.emp_b.id, portrait1, self.gw_source.id, mode="add",
            )
            prof_b = self.env["tp.hr.attendance.face.profile"].sudo().browse(r_b["profile_id"])
            t_b_del = self.env["tp.hr.attendance.face.task"].sudo().browse(
                self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_delete(prof_b.id)["task_id"],
            )
            self._deliver_step_ack(t_b_del)
            self._deliver_step_ack(t_b_del)
            self._deliver_step_ack(t_b_del, pin_snapshot={"pin": "37", "user_exists": True, "biodata_face_count": 0})
            self.assertEqual(prof_b.sync_state, "deleted_confirmed")

            # Verify _tp_groups + day_group classification on a workday (today)
            from odoo.addons.tp_hr_attendance.models.attendance_figures import day_group
            test_workday = date(2026, 12, 18)  # Friday
            people = {self.emp_a.id: {"id": self.emp_a.id}, self.emp_b.id: {"id": self.emp_b.id}, emp_unprof.id: {"id": emp_unprof.id}}
            cells = {
                (eid, test_workday): {"state": "no_punch", "in": "", "out": "", "scheduled": True, "covered": True}
                for eid in people
            }
            strip = {"connected": True, "auto": True, "health": "ok"}
            summary = self.env_for(self.delegated_admin)["tp.hr.attendance.day"]._tp_groups(
                people, cells, test_workday, test_workday, strip,
            )
            self.assertEqual(summary["reasons"].get("no_face"), 2)
            self.assertEqual(day_group(cells[self.emp_b.id, test_workday], True), ("unknown", "no_face"))
            self.assertEqual(day_group(cells[emp_unprof.id, test_workday], True), ("unknown", "no_face"))
            # emp_a HAS confirmed face -> classified as not_started (NOT no_face)!
            self.assertEqual(day_group(cells[self.emp_a.id, test_workday], True), ("not_started", ""))
            # Past day MUST NOT be tagged no_face!
            past_day = date(2026, 12, 17)
            past_cells = {(self.emp_b.id, past_day): {"state": "absent", "in": "", "out": "", "scheduled": True}}
            self.env_for(self.delegated_admin)["tp.hr.attendance.day"]._tp_groups(
                {self.emp_b.id: {"id": self.emp_b.id}}, past_cells, past_day, test_workday, strip,
            )
            self.assertFalse(past_cells[self.emp_b.id, past_day].get("no_face_data"))

    def test_08_face_console_shows_biometric_photo_never_profile_avatar(self):
        """Face Data screen must display ONLY biometric/machine scan photos, NEVER profile avatars."""
        from odoo.addons.tp_hr_attendance.controllers.device_gateway import _resolve_protected_face_photo

        avatar_v1 = _make_portrait_b64(color=(210, 80, 70), width=400, height=400)
        avatar_v2 = _make_portrait_b64(color=(60, 140, 210), width=400, height=400)
        machine_scan_b64 = _make_portrait_b64(color=(120, 195, 130), width=480, height=640)
        vault_scan_b64 = _make_portrait_b64(color=(180, 140, 100), width=480, height=640)

        Emp = self.env["hr.employee"].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        emp_machine = Emp.create({
            "name": "Legacy Machine Face Emp",
            "company_id": self.company.id,
            "department_id": self.dept.id,
            "tp_source_code": "921",
            "tp_employee_code": "TP921",
            "image_1920": avatar_v1,
        })
        emp_no_face = Emp.create({
            "name": "Avatar Only No Face Emp",
            "company_id": self.company.id,
            "department_id": self.dept.id,
            "tp_source_code": "922",
            "tp_employee_code": "TP922",
            "image_1920": avatar_v1,
        })

        # Create historical attendance-machine photo (ENTI archive) + confirmed face profile with no vault blob yet
        enti_src = self.seed_source()
        internal(self.env["tp.hr.attendance.enti.employee.image"]).create({
            "source_id": enti_src.id,
            "key_nv": "921",
            "ma_nv": "TP921",
            "ten_nv": emp_machine.name,
            "employee_id": emp_machine.id,
            "enti_image_1920": machine_scan_b64,
            "mapping_state": "mapped",
            "state": "downloaded",
        })
        # Also attach a historical machine photo to supreme admin to verify delegated admin NEVER gets its URL
        internal(self.env["tp.hr.attendance.enti.employee.image"]).create({
            "source_id": enti_src.id,
            "key_nv": "995",
            "ma_nv": "TP995",
            "ten_nv": self.emp_supreme.name,
            "employee_id": self.emp_supreme.id,
            "enti_image_1920": machine_scan_b64,
            "mapping_state": "mapped",
            "state": "downloaded",
        })
        internal(self.env["tp.hr.attendance.face.profile"]).create({
            "source_id": self.gw_source.id,
            "device_serial": self.gw_source.device_serial,
            "employee_id": self.emp_supreme.id,
            "employee_name_snap": self.emp_supreme.name,
            "employee_code_snap": self.emp_supreme.tp_employee_code,
            "pin": "995",
            "desired_state": "active",
            "sync_state": "confirmed",
            "device_user_exists": True,
            "device_biodata_count": 1,
            "has_stored_photo": False,
        })
        prof_machine = internal(self.env["tp.hr.attendance.face.profile"]).create({
            "source_id": self.gw_source.id,
            "device_serial": self.gw_source.device_serial,
            "employee_id": emp_machine.id,
            "employee_name_snap": emp_machine.name,
            "employee_code_snap": emp_machine.tp_employee_code,
            "pin": "921",
            "desired_state": "active",
            "sync_state": "confirmed",
            "device_user_exists": True,
            "device_biodata_count": 1,
            "has_stored_photo": False,
        })

        # 1. Profile with historical machine photo MUST serve /tp/attendance/face/photo/<id>, NEVER profile avatar
        ov1 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({})
        row_m = next(r for r in ov1["rows"] if r["employee_id"] == emp_machine.id)
        row_nf = next(r for r in ov1["rows"] if r["employee_id"] == emp_no_face.id)
        row_sup = next(r for r in ov1["rows"] if r["employee_id"] == self.emp_supreme.id)
        self.assertFalse(row_sup["can_mutate"])
        self.assertFalse(row_sup["has_face_photo"])
        self.assertEqual(row_sup["face_photo_url"], "")
        self.assertEqual(row_sup["current_photo_url"], "")

        self.assertTrue(row_m["has_face_photo"])
        self.assertEqual(row_m["face_photo_source"], "device_history")
        self.assertIn(f"/tp/attendance/face/photo/{prof_machine.id}?", row_m["face_photo_url"])
        self.assertEqual(row_m["current_photo_url"], row_m["face_photo_url"])
        self.assertNotIn("/web/image/", row_m["face_photo_url"])
        self.assertNotIn("/web/image/", row_m["current_photo_url"])

        # Served bytes MUST be the historical machine JPEG, NOT the employee's profile avatar
        raw_machine, mime_machine = _resolve_protected_face_photo(self.env, prof_machine, want_slot="current")
        self.assertEqual(mime_machine, "image/jpeg")
        self.assertEqual(raw_machine, base64.b64decode(machine_scan_b64))
        self.assertNotEqual(raw_machine, base64.b64decode(avatar_v1))

        # 2. Unprofiled employee WITH a profile avatar MUST have EMPTY face_photo_url & current_photo_url
        self.assertTrue(row_nf["has_real_avatar"])
        self.assertFalse(row_nf["has_face_photo"])
        self.assertEqual(row_nf["face_photo_url"], "")
        self.assertEqual(row_nf["current_photo_url"], "")
        self.assertEqual(row_nf["face_photo_source"], "")
        self.assertFalse(row_nf["photo_is_face_vault"])

        # Also check selectable_employees in Add modal never falls back to profile avatar
        sel_nf = next(e for e in ov1["employees"] if e["id"] == emp_no_face.id)
        self.assertEqual(sel_nf["face_photo_url"], "")
        self.assertEqual(sel_nf["current_photo_url"], "")

        # 3. Changing employee's profile avatar MUST NOT affect face_photo_url or served biometric bytes
        emp_machine.sudo().write({"image_1920": avatar_v2})
        ov2 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({})
        row_m2 = next(r for r in ov2["rows"] if r["employee_id"] == emp_machine.id)
        self.assertEqual(row_m2["face_photo_url"], row_m["face_photo_url"])
        self.assertEqual(row_m2["face_photo_source"], "device_history")
        raw_after_av, _ = _resolve_protected_face_photo(self.env, prof_machine, want_slot="current")
        self.assertEqual(raw_after_av, base64.b64decode(machine_scan_b64))

        # 4. Replacing face photo via vault switches source to 'vault' and keeps profile avatar untouched
        dispatched, gw_patch = self._mock_gw()
        with gw_patch:
            r_edit = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_register_photo(
                emp_machine.id, vault_scan_b64, self.gw_source.id, expected_version=prof_machine.data_version, mode="edit",
            )
            t_edit = self.env["tp.hr.attendance.face.task"].sudo().browse(r_edit["task_id"])
            # While pending_send, slot=active still resolves the active machine scan photo
            raw_pending, _ = _resolve_protected_face_photo(self.env, prof_machine, want_slot="active")
            self.assertEqual(raw_pending, base64.b64decode(machine_scan_b64))
            # Confirm on device
            self._deliver_step_ack(t_edit)
            self._deliver_step_ack(t_edit)
            self._deliver_step_ack(t_edit, pin_snapshot={"pin": "921", "user_exists": True, "biodata_face_count": 1})

            ov3 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({})
            row_m3 = next(r for r in ov3["rows"] if r["employee_id"] == emp_machine.id)
            self.assertEqual(row_m3["face_photo_source"], "vault")
            raw_vault, _ = _resolve_protected_face_photo(self.env, prof_machine, want_slot="current")
            self.assertNotEqual(raw_vault, base64.b64decode(machine_scan_b64))
            self.assertNotEqual(raw_vault, base64.b64decode(avatar_v2))

            # 5. Deleting face profile removes face_photo_url completely (never falls back to ENTI or avatar)
            t_del = self.env["tp.hr.attendance.face.task"].sudo().browse(
                self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_delete(prof_machine.id)["task_id"],
            )
            self._deliver_step_ack(t_del)
            self._deliver_step_ack(t_del)
            self._deliver_step_ack(t_del, pin_snapshot={"pin": "921", "user_exists": True, "biodata_face_count": 0})
            ov4 = self.env_for(self.delegated_admin)["tp.hr.attendance.face.profile"].tp_face_overview({})
            row_m4 = next(r for r in ov4["rows"] if r["employee_id"] == emp_machine.id)
            self.assertFalse(row_m4["has_face_photo"])
            self.assertEqual(row_m4["face_photo_url"], "")
            self.assertEqual(row_m4["current_photo_url"], "")
            raw_deleted, _ = _resolve_protected_face_photo(self.env, prof_machine, want_slot="current")
            self.assertEqual(raw_deleted, b"")
