# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
import base64
from io import BytesIO

from PIL import Image

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged


def _img_b64(color, fmt="PNG"):
    buf = BytesIO()
    mode = "RGBA" if fmt == "PNG" else "RGB"
    fill = (*color, 255) if mode == "RGBA" else color[:3]
    Image.new(mode, (4, 4), fill).save(buf, format=fmt)
    return base64.b64encode(buf.getvalue()).decode("ascii")


@tagged("post_install", "-at_install", "tp_hr_workspace", "tp_tpd_five")
class TestAvatarSyncAndOrgMenu(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env["res.company"].create({"name": "TPD Test Identity Co"})
        group_user = cls.env.ref("base.group_user")
        group_hr = cls.env.ref("hr.group_hr_user")
        Users = cls.env["res.users"].with_context(no_reset_password=True)

        cls.u_staff = Users.create({
            "name": "Nhân Viên Avatar",
            "login": "av.staff@tanphat.test",
            "email": "av.staff@tanphat.test",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([group_user.id])],
        })
        cls.u_other = Users.create({
            "name": "Đồng Nghiệp Xem",
            "login": "av.other@tanphat.test",
            "email": "av.other@tanphat.test",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([group_user.id])],
        })
        cls.u_no_emp = Users.create({
            "name": "Tài Khoản Không Hồ Sơ",
            "login": "av.noemp@tanphat.test",
            "email": "av.noemp@tanphat.test",
            "company_id": cls.company.id,
            "company_ids": [Command.set([cls.company.id])],
            "group_ids": [Command.set([group_user.id, group_hr.id])],
        })
        # The cloned test DB can have retired TP901/902 and an exhausted sequence.
        # Codes are unique per company; use valid identities in this new QA company.
        codes = (f"TP{n:03d}" for n in range(1, 1000)
                 if not cls.env["hr.employee"]._tp_code_retired(f"TP{n:03d}"))
        cls.emp_staff = cls.env["hr.employee"].sudo().create({
            "name": "Nhân Viên Avatar",
            "tp_employee_code": next(codes),
            "company_id": cls.company.id,
            "user_id": cls.u_staff.id,
            "work_contact_id": cls.u_staff.partner_id.id,
        })
        cls.emp_no_user = cls.env["hr.employee"].sudo().create({
            "name": "Nhân Viên Chưa Có TK",
            "tp_employee_code": next(codes),
            "company_id": cls.company.id,
        })
        cls.ext_partner = cls.env["res.partner"].sudo().create({
            "name": "Khách Hàng Ngoài",
            "email": "customer@example.invalid",
        })

    def test_01_avatar_version_sync_rapid_noop_clear_and_non_employee(self):
        img_a = _img_b64((20, 90, 200), fmt="PNG")
        img_b = _img_b64((220, 50, 60), fmt="JPEG")

        UsersStaff = self.env["res.users"].with_user(self.u_staff)
        v0 = self.emp_staff._tp_get_avatar_version()
        s0 = int(v0.split("-")[0])
        UsersStaff.tp_save_my_profile({"image_1920": img_a})
        self.emp_staff.invalidate_recordset()
        self.u_staff.partner_id.invalidate_recordset()

        v1 = self.emp_staff._tp_get_avatar_version()
        self.assertEqual(v1, self.u_staff.partner_id._tp_get_avatar_version())
        self.assertEqual(v1, self.u_staff._tp_avatar_version())
        self.assertEqual(int(v1.split("-")[0]), s0 + 1)
        self.assertTrue(self.emp_staff.tp_avatar_manual)

        # No-op save with identical bytes must NOT bump sequence
        UsersStaff.tp_save_my_profile({"image_1920": img_a})
        self.emp_staff.invalidate_recordset()
        self.assertEqual(self.emp_staff._tp_get_avatar_version(), v1)

        # Rapid change A -> B -> A must produce strictly monotonic distinct tokens
        UsersStaff.tp_save_my_profile({"image_1920": img_b})
        self.emp_staff.invalidate_recordset()
        v2 = self.emp_staff._tp_get_avatar_version()
        self.assertEqual(int(v2.split("-")[0]), s0 + 2)
        self.assertNotEqual(v2, v1)
        self.assertEqual(v2, self.u_staff.partner_id._tp_get_avatar_version())

        UsersStaff.tp_save_my_profile({"image_1920": img_a})
        self.emp_staff.invalidate_recordset()
        v3 = self.emp_staff._tp_get_avatar_version()
        self.assertEqual(int(v3.split("-")[0]), s0 + 3)
        self.assertNotEqual(v3, v1)
        self.assertNotEqual(v3, v2)

        # Same version reflected across Org Chart & Version lookup RPC, customer contact excluded
        versions = self.env["res.users"].with_user(self.u_other).tp_get_avatar_versions({
            "hr.employee": [self.emp_staff.id],
            "res.partner": [self.u_staff.partner_id.id, self.ext_partner.id],
            "res.users": [self.u_staff.id],
        })
        self.assertEqual(versions["hr.employee"][str(self.emp_staff.id)]["version"], v3)
        self.assertEqual(versions["res.partner"][str(self.u_staff.partner_id.id)]["version"], v3)
        self.assertEqual(versions["res.users"][str(self.u_staff.id)]["version"], v3)
        self.assertNotIn(str(self.ext_partner.id), versions["res.partner"])

        # Direct res.users write also bumps monotonically across user/partner/employee
        self.u_staff.with_user(self.u_staff).write({"image_1920": img_b})
        self.emp_staff.invalidate_recordset()
        self.u_staff.partner_id.invalidate_recordset()
        v3b = self.emp_staff._tp_get_avatar_version()
        self.assertEqual(int(v3b.split("-")[0]), s0 + 4)
        self.assertEqual(v3b, self.u_staff._tp_avatar_version())

        # Clear avatar resets to empty '-0' token
        UsersStaff.tp_save_my_profile({"image_1920": False})
        self.emp_staff.invalidate_recordset()
        v4 = self.emp_staff._tp_get_avatar_version()
        self.assertEqual(int(v4.split("-")[0]), s0 + 5)
        self.assertTrue(v4.endswith("-0"))

        # Account WITHOUT hr.employee still saves avatar and gets version token
        v_no_emp_before = self.u_no_emp._tp_avatar_version()
        self.env["res.users"].with_user(self.u_no_emp).tp_save_my_preferences({"image_1920": img_a})
        self.u_no_emp.partner_id.invalidate_recordset()
        v_no_emp_after = self.u_no_emp._tp_avatar_version()
        self.assertGreater(int(v_no_emp_after.split("-")[0]), int(v_no_emp_before.split("-")[0]))
        self.assertFalse(v_no_emp_after.endswith("-0"))

    def test_02_metadata_write_protection_and_other_employee_isolation(self):
        img_a = _img_b64((10, 120, 80), fmt="PNG")
        before_no_user_ver = self.emp_no_user._tp_get_avatar_version()
        before_no_user_bytes = bytes(self.emp_no_user.with_context(bin_size=False).image_1920 or b"")
        self.env["res.users"].with_user(self.u_staff).tp_save_my_profile({"image_1920": img_a})
        self.emp_no_user.invalidate_recordset()
        self.assertEqual(self.emp_no_user._tp_get_avatar_version(), before_no_user_ver)
        self.assertEqual(bytes(self.emp_no_user.with_context(bin_size=False).image_1920 or b""), before_no_user_bytes)
        with self.assertRaises(AccessError):
            self.emp_staff.with_user(self.u_no_emp).write({"tp_avatar_manual": False})

    def test_03_organization_menu_order_org_chart_first(self):
        group_org = self.env.ref("tp_hr_workspace.menu_group_organization")
        child_menus = self.env["ir.ui.menu"].search(
            [("parent_id", "=", group_org.id), ("active", "=", True)],
            order="sequence asc, id asc",
        )
        m_hier = self.env.ref("tp_hr_workspace.menu_hierarchy")
        m_sub = self.env.ref("tp_hr_workspace.menu_subsidiaries")
        m_dept = self.env.ref("tp_hr_workspace.menu_departments")
        m_job = self.env.ref("tp_hr_workspace.menu_jobs")
        m_loc = self.env.ref("tp_hr_workspace.menu_locations")
        m_bank = self.env.ref("tp_hr_bank.menu_tp_bank", raise_if_not_found=False)

        expected = [m_hier.id, m_sub.id, m_dept.id, m_job.id, m_loc.id]
        actual = [m.id for m in child_menus if m.id in expected]
        self.assertEqual(actual, expected)
        if m_bank:
            self.assertNotEqual(m_bank.parent_id, group_org)
            self.assertEqual(m_bank.parent_id, self.env.ref("tp_partner.menu_group_directory"))

    def test_calendar_worklocations_do_not_prefetch_private_avatar_metadata(self):
        Partner = self.env["res.partner"]
        if not hasattr(Partner, "get_worklocation"):
            self.skipTest("Native hr_calendar is not installed")
        self.env.invalidate_all()
        locations = self.u_staff.partner_id.with_user(self.u_staff).get_worklocation("2027-03-15", "2027-03-21")
        self.assertIn(self.emp_staff.id, locations)
        self.assertEqual(locations[self.emp_staff.id]["user_id"], self.u_staff.id)
        with self.assertRaises(AccessError):
            self.emp_staff.with_user(self.u_staff).read(["tp_avatar_manual"])

    def test_04_avatar_validation_exif_svg_rejection_and_dedicated_rpc_rbac(self):
        """AVATAR-CROP-SYNC-001: backend validation blocks SVG/script/corrupt/oversized payloads,
        normalizes EXIF orientation upright, enforces RBAC on tp_update_avatar & tp_update_my_avatar,
        keeps other fields untouched, and never creates/mutates biometric face records."""
        # 1. Build a phone-like EXIF-rotated JPEG (raw 120x60 with Orientation=6 -> upright 60x120)
        exif = Image.Exif()
        exif[0x0112] = 6  # Rotate 90 CW
        exif_buf = BytesIO()
        Image.new("RGB", (120, 60), (40, 120, 210)).save(exif_buf, format="JPEG", exif=exif.tobytes())
        exif_b64 = base64.b64encode(exif_buf.getvalue()).decode("ascii")

        UsersStaff = self.env["res.users"].with_user(self.u_staff)
        self.emp_staff.sudo().write({"work_phone": "0901234567"})
        res = UsersStaff.tp_update_my_avatar(exif_b64)
        self.assertTrue(res["has_image"])
        self.assertEqual(res["employee_id"], self.emp_staff.id)
        self.assertEqual(res["partner_id"], self.u_staff.partner_id.id)
        self.assertEqual(res["version"], self.emp_staff.sudo()._tp_get_avatar_version())
        self.assertEqual(res["version"], self.u_staff.partner_id.sudo()._tp_get_avatar_version())
        # Other profile field untouched
        self.assertEqual(self.emp_staff.sudo().work_phone, "0901234567")

        # Verify saved image was EXIF-transposed upright (60x120) and EXIF tag stripped
        from odoo.addons.tp_hr_workspace.models.identity import _raw_avatar_bytes
        saved_raw = _raw_avatar_bytes(self.emp_staff.sudo().with_context(bin_size=False).image_1920)
        with Image.open(BytesIO(saved_raw)) as saved_img:
            self.assertEqual(saved_img.size, (60, 120))
            self.assertFalse(saved_img.getexif().get(0x0112))

        # Verify real-photo detection distinguishes raster photo vs Odoo default SVG
        self.assertIn(self.emp_staff.id, self.env["hr.employee"]._tp_real_avatar_ids([self.emp_staff.id]))
        self.assertTrue(self.u_staff.sudo()._tp_has_real_avatar())

        # 2. Reject SVG, script, executable, corrupted JPEG and oversized payloads across EVERY entry point
        svg_b64 = base64.b64encode(b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>').decode("ascii")
        html_b64 = base64.b64encode(b"<html><script>alert(1)</script></html>").decode("ascii")
        bad_jpg_b64 = base64.b64encode(b"\xff\xd8\xff\xe0corrupted-not-a-valid-jpeg").decode("ascii")
        big_b64 = base64.b64encode(b"\xff\xd8\xff" + b"\x00" * (5 * 1024 * 1024 + 64)).decode("ascii")
        for payload in (svg_b64, html_b64, bad_jpg_b64, big_b64):
            with self.assertRaises(ValidationError):
                UsersStaff.tp_update_my_avatar(payload)
            with self.assertRaises(ValidationError):
                self.emp_staff.with_user(self.u_no_emp).tp_update_avatar(payload)
            with self.assertRaises(ValidationError):
                self.emp_staff.with_user(self.u_no_emp).write({"image_1920": payload})

        # 3. Direct RPC RBAC: regular employee CANNOT call hr.employee.tp_update_avatar on colleagues or self
        good_b64 = _img_b64((15, 160, 90), fmt="PNG")
        with self.assertRaises(AccessError):
            self.emp_no_user.with_user(self.u_staff).tp_update_avatar(good_b64)
        with self.assertRaises(AccessError):
            self.emp_staff.with_user(self.u_other).tp_update_avatar(good_b64)

        # HR officer CAN update employee avatar via dedicated tp_update_avatar without altering other fields
        self.emp_no_user.sudo().write({"work_phone": "0988777666"})
        hr_res = self.emp_no_user.with_user(self.u_no_emp).tp_update_avatar(good_b64)
        self.assertTrue(hr_res["has_image"])
        self.assertEqual(hr_res["employee_id"], self.emp_no_user.id)
        self.assertEqual(self.emp_no_user.sudo().work_phone, "0988777666")

        # 4. Clearing avatar via tp_update_my_avatar(False) sets has_image=False & '-0' token
        clr = UsersStaff.tp_update_my_avatar(False)
        self.assertFalse(clr["has_image"])
        self.assertTrue(clr["version"].endswith("-0"))
        self.assertNotIn(self.emp_staff.id, self.env["hr.employee"]._tp_real_avatar_ids([self.emp_staff.id]))

        # 5. Strict biometric separation: avatar updates must NEVER touch tp.hr.attendance.face / task
        if "tp.hr.attendance.face" in self.env:
            face_before = self.env["tp.hr.attendance.face"].sudo().search_count([("employee_id", "=", self.emp_staff.id)])
            task_before = self.env["tp.hr.attendance.face.task"].sudo().search_count([])
            UsersStaff.tp_update_my_avatar(good_b64)
            self.assertEqual(
                self.env["tp.hr.attendance.face"].sudo().search_count([("employee_id", "=", self.emp_staff.id)]),
                face_before,
            )
            self.assertEqual(self.env["tp.hr.attendance.face.task"].sudo().search_count([]), task_before)
