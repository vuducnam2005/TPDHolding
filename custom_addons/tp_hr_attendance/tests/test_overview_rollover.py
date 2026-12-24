"""ATT-OVERVIEW-ROLLOVER-001 (DEC-089): Server-clock & midnight rollover tests (simulated clock only, zero OS clock mutation)."""
from datetime import date, datetime, timedelta
import threading
from unittest.mock import patch

from odoo.exceptions import AccessError
from odoo.tests import tagged

from .common import AttendanceCase
from odoo.addons.tp_hr_attendance.models.attendance_common import DEFAULT_TZ, internal


@tagged('post_install', '-at_install', 'tp_att_rollover')
class TestOverviewRollover(AttendanceCase):
    def setUp(self):
        super().setUp()
        self.source = internal(self.env['tp.hr.attendance.source']).create({
            'name': 'Synthetic Device Rollover',
            'namespace': 'synthetic-device-rollover',
            'kind': 'device_gateway',
            'company_id': self.company.id,
            'timezone': DEFAULT_TZ,
            'state': 'ready',
            'live_enabled': True,
            'gateway_status': 'ok',
            'device_online': True,
            'last_heartbeat_at': datetime(2026, 12, 8, 16, 59, 0),
            'last_device_seen_at': datetime(2026, 12, 8, 16, 59, 0),
            'last_success_at': datetime(2026, 12, 8, 16, 55, 0),
        })
        self.DayModel = type(self.env['tp.hr.attendance.day'])

    def _seed_dec8_punches(self):
        d8 = date(2026, 12, 8)
        self.seed(self.emp_a, d8, '08:10', None, late=0)
        self.seed(self.emp_b, d8, '08:05', '17:30', late=5)

    def test_01_midnight_rollover_follow_current_vs_pinned_and_zero_state(self):
        """Scenarios 1, 2, 6, 13, 15: 23:59 -> 00:00 rollover with 0 punches, pinned dates stay, Dec 8 untouched."""
        self._seed_dec8_punches()
        Day = self.env_for(self.manager)['tp.hr.attendance.day']
        t_before = datetime(2026, 12, 8, 16, 59, 30)  # 23:59:30+07:00
        t_after = datetime(2026, 12, 8, 17, 0, 5)    # 00:00:05+07:00 on 2026-12-09
        d8, d9 = date(2026, 12, 8), date(2026, 12, 9)

        # Fake approved leave note on Dec 9 for emp_b so we also verify approved notes follow rollover day.
        leaves = {
            (self.emp_b.id, d9): {
                'unit': 'full_day',
                'label': 'Nghỉ phép đã duyệt — cả ngày',
                'handler_kind': 'leave_request',
                'requests': [],
            },
        }
        with patch.object(self.DayModel, '_tp_leave_days', lambda _s, _c, _ids, _st, _en: dict(leaves)):
            with patch.object(self.DayModel, '_tp_now_utc', return_value=t_before):
                before = Day.tp_overview({'mode': 'day', 'date': '', 'follow_current': True, 'status': 'all'})
                self.assertEqual(before['today'], '2026-12-08')
                self.assertEqual(before['date'], '2026-12-08')
                self.assertEqual(before['server_time']['tz'], 'Asia/Ho_Chi_Minh')
                self.assertEqual(before['server_time']['now_label'], '23:59:30 08/12/2026')
                self.assertEqual(before['server_time']['next_day'], '2026-12-09')
                self.assertEqual(before['server_time']['ms_until_next_day'], 30000)
                self.assertEqual(before['groups']['date'], '2026-12-08')
                self.assertEqual(before['groups']['counts']['working'], 1)
                self.assertEqual(before['groups']['counts']['done'], 1)
                self.assertEqual(len(before['recent']), 3)

            # Advance past midnight VN time WITHOUT any new punch / bus event; gateway stays healthy at 00:00:05.
            internal(self.source).write({
                'last_success_at': t_after - timedelta(seconds=20),
                'last_heartbeat_at': t_after - timedelta(seconds=10),
                'last_device_seen_at': t_after - timedelta(seconds=10),
            })
            with patch.object(self.DayModel, '_tp_now_utc', return_value=t_after):
                after = Day.tp_overview({'mode': 'day', 'date': '', 'follow_current': True, 'status': 'all'})
                self.assertEqual(after['today'], '2026-12-09')
                self.assertEqual(after['date'], '2026-12-09')
                self.assertEqual(after['start'], '2026-12-09')
                self.assertEqual(after['end'], '2026-12-09')
                self.assertEqual(after['server_time']['now_label'], '00:00:05 09/12/2026')
                self.assertEqual(after['groups']['date'], '2026-12-09')
                self.assertTrue(after['groups']['is_today'])
                self.assertEqual(after['groups']['counts']['working'], 0)
                self.assertEqual(after['groups']['counts']['done'], 0)
                self.assertEqual(after['recent'], [])
                self.assertEqual(after['recent_info']['date'], '2026-12-09')
                # Source health stays ok at 00:00 even with 0 punches in recent list
                self.assertEqual(after['source']['health'], 'ok')

                # Never mark employees absent at 00:00; Dec 9 approved leave note renders cleanly.
                by_emp = {r['employee_id']: r for r in after['rows']}
                self.assertNotIn('absent', {r['state'] for r in after['rows']})
                self.assertEqual(by_emp[self.emp_a.id]['state'], 'no_source')
                self.assertEqual(by_emp[self.emp_b.id]['state'], 'leave')
                self.assertIn('Nghỉ phép đã duyệt — cả ngày', by_emp[self.emp_b.id]['day_note'])

                # Explicit follow_current=True overrides stale client date if ever sent
                forced_follow = Day.tp_overview({'mode': 'day', 'date': '2026-12-08', 'follow_current': True})
                self.assertEqual(forced_follow['date'], '2026-12-09')

                # Group dialog parity on rolled-over day
                for grp in ('working', 'done', 'not_started', 'unknown'):
                    gd = Day.tp_overview_group({
                        'mode': 'day',
                        'date': '',
                        'follow_current': True,
                        'group': grp,
                        'class_date': after['groups']['date'],
                    })
                    self.assertEqual(gd['class_date'], '2026-12-09')
                    self.assertEqual(gd['group_total'], after['groups']['counts'][grp], grp)
                    self.assertEqual(gd['server_time']['today'], '2026-12-09')

                # Historical / pinned date stays pinned even past midnight
                pinned = Day.tp_overview({'mode': 'day', 'date': '2026-12-08', 'follow_current': False})
                self.assertEqual(pinned['today'], '2026-12-09')
                self.assertEqual(pinned['date'], '2026-12-08')
                self.assertEqual(pinned['groups']['date'], '2026-12-08')
                self.assertFalse(pinned['groups']['is_today'])
                self.assertEqual(pinned['groups']['counts']['working'], 1)
                self.assertEqual(len(pinned['recent']), 3)

                # Range mode stays pinned too
                rng = Day.tp_overview({'mode': 'range', 'from': '2026-12-07', 'to': '2026-12-08'})
                self.assertEqual((rng['start'], rng['end'], rng['today']), ('2026-12-07', '2026-12-08', '2026-12-09'))

        # Verify historical Dec 8 data was NEVER deleted, zeroed, or fabricated with fake out_time
        day8_a = self.day(self.emp_a, d8)
        day8_b = self.day(self.emp_b, d8)
        self.assertEqual((day8_a.in_time, day8_a.out_time), ('08:10', ''))
        self.assertEqual((day8_b.in_time, day8_b.out_time), ('08:05', '17:30'))
        self.assertFalse(self.day(self.emp_a, d9))

    def test_02_week_month_year_boundary_rollover(self):
        """Scenario 8: current week / month / year modes roll forward when follow_current=True, stay pinned when False."""
        Day = self.env_for(self.manager)['tp.hr.attendance.day']

        # Sunday 2026-12-13 23:59+07 -> Monday 2026-12-14 00:01+07
        with patch.object(self.DayModel, '_tp_now_utc', return_value=datetime(2026, 12, 13, 16, 59, 0)):
            w1 = Day.tp_overview({'mode': 'week', 'date': '', 'follow_current': True})
            self.assertEqual((w1['start'], w1['end']), ('2026-12-07', '2026-12-13'))
        with patch.object(self.DayModel, '_tp_now_utc', return_value=datetime(2026, 12, 13, 17, 1, 0)):
            w2 = Day.tp_overview({'mode': 'week', 'date': '', 'follow_current': True})
            self.assertEqual((w2['today'], w2['start'], w2['end']), ('2026-12-14', '2026-12-14', '2026-12-20'))
            w_pinned = Day.tp_overview({'mode': 'week', 'date': '2026-12-07', 'follow_current': False})
            self.assertEqual((w_pinned['today'], w_pinned['start'], w_pinned['end']), ('2026-12-14', '2026-12-07', '2026-12-13'))

        # Thursday 2026-12-31 23:59+07 -> Friday 2027-01-01 00:01+07 (month + year rollover)
        with patch.object(self.DayModel, '_tp_now_utc', return_value=datetime(2026, 12, 31, 16, 59, 0)):
            m1 = Day.tp_overview({'mode': 'month', 'date': '', 'follow_current': True})
            self.assertEqual((m1['start'], m1['end']), ('2026-12-01', '2026-12-31'))
        with patch.object(self.DayModel, '_tp_now_utc', return_value=datetime(2026, 12, 31, 17, 1, 0)):
            m2 = Day.tp_overview({'mode': 'month', 'date': '', 'follow_current': True})
            self.assertEqual((m2['today'], m2['start'], m2['end']), ('2027-01-01', '2027-01-01', '2027-01-31'))
            m_pinned = Day.tp_overview({'mode': 'month', 'date': '2026-12-01', 'follow_current': False})
            self.assertEqual((m_pinned['today'], m_pinned['start'], m_pinned['end']), ('2027-01-01', '2026-12-01', '2026-12-31'))

    def test_03_viewer_read_only_rollover_and_public_denied(self):
        """Continuous display #8/#9: read-only viewer gets current day safely without edit/export; public user denied."""
        self._seed_dec8_punches()
        ViewerDay = self.env_for(self.viewer)['tp.hr.attendance.day']
        t_after = datetime(2026, 12, 8, 17, 0, 5)
        with patch.object(self.DayModel, '_tp_now_utc', return_value=t_after):
            ov = ViewerDay.tp_overview({'mode': 'day', 'date': '', 'follow_current': True})
            self.assertEqual(ov['today'], '2026-12-09')
            self.assertFalse(ov['can_admin_edit'])
            self.assertFalse(ov['can_export'])
            self.assertEqual(ov['server_time']['tz'], 'Asia/Ho_Chi_Minh')
        with self.assertRaises(AccessError):
            self.env(user=self.env.ref('base.public_user'))['tp.hr.attendance.day'].tp_overview(
                {'mode': 'day', 'date': '', 'follow_current': True},
            )

    def test_04_recent_department_and_job_title_batch_and_permissions(self):
        """ATT-OVERVIEW-LAYOUT-001: recent rows return department & canonical job_id/job_title via employee_id,
        keep multiple punches per employee, never fabricate 'Nhân viên' or substitute department/admin,
        and respect regular-user read ACL + company scope without widening via sudo."""
        from odoo import Command
        from odoo.addons.tp_organization.models.hr_employee import _ROSTER_WRITE

        d8 = date(2026, 12, 8)
        job_head = self.env['hr.job'].create({'name': 'Trưởng phòng', 'company_id': self.company.id})
        job_dir = self.env['hr.job'].create({'name': 'Giám đốc', 'company_id': self.company.id})

        # emp_a: job_id='Trưởng phòng' + custom job_title -> canonical job_id wins over free-text description
        self.emp_a.write({'job_id': job_head.id, 'job_title': 'Trưởng phòng chi tiết'})
        # emp_b: NO job_id, ONLY job_title -> falls back cleanly to job_title
        self.emp_b.write({'job_id': False, 'job_title': 'Kỹ sư hiện trường'})

        # emp_empty: NO department, NO job_id, NO job_title, AND holds admin group -> must still return '' (no fallback!)
        admin_user = self.env['res.users'].create({
            'name': 'att001.synthetic.emptypos',
            'login': 'att001.synthetic.emptypos',
            'company_id': self.company.id,
            'company_ids': [Command.set([self.company.id])],
            'group_ids': [Command.set([
                self.env.ref('base.group_user').id,
                self.env.ref('base.group_system').id,
            ])],
        })
        Employee = self.env['hr.employee'].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        emp_empty = Employee.create({
            'name': 'Synthetic Trống Phòng Chức Vụ',
            'company_id': self.company.id,
            'department_id': False,
            'job_id': False,
            'job_title': False,
            'tp_source_code': '993',
            'tp_employee_code': 'TP993',
            'user_id': admin_user.id,
        })

        # Cross-company employee must NEVER leak into this company's recent rows
        other_company = self.env['res.company'].create({'name': 'Synthetic Other Attendance Co'})
        other_dept = self.env['hr.department'].create({'name': 'Phòng Công Ty Khác', 'company_id': other_company.id})
        emp_other = self.env['hr.employee'].with_company(other_company).with_context(_tp_roster_write=_ROSTER_WRITE).create({
            'name': 'Synthetic Người Công Ty Khác',
            'company_id': other_company.id,
            'department_id': other_dept.id,
            'job_id': job_dir.id,
            'tp_source_code': '994',
            'tp_employee_code': 'TP994',
        })
        other_src = internal(self.env['tp.hr.attendance.source']).create({
            'name': 'Other Co Source', 'namespace': f'other-co-src-{other_company.id}', 'kind': 'enti_api',
            'company_id': other_company.id, 'timezone': DEFAULT_TZ, 'state': 'ready', 'live_enabled': True,
        })
        other_enti = self.env['tp.hr.attendance.enti.day'].sudo().create({
            'source_id': other_src.id, 'key_nv': f'other-{emp_other.id}', 'work_date': d8,
            'employee_id': emp_other.id, 'vao_dau': '08:00',
            'check_in_dt': datetime(2026, 12, 8, 1, 0, 0), 'state': 'applied',
        })
        other_enti._tp_project_to_canonical()

        # Seed multiple punches for emp_b (IN + OUT) and single punches for emp_a & emp_empty
        self.seed(self.emp_a, d8, '08:10', None, late=0)
        self.seed(self.emp_b, d8, '08:05', '17:30', late=5)
        self.seed(emp_empty, d8, '08:15', None, late=0)

        t_check = datetime(2026, 12, 8, 11, 0, 0)  # 18:00+07:00
        # Check BOTH HR Manager and plain regular internal viewer (base.group_user, NO HR group)
        for actor in (self.manager, self.viewer):
            Day = self.env_for(actor)['tp.hr.attendance.day']
            with patch.object(self.DayModel, '_tp_now_utc', return_value=t_check):
                ov = Day.tp_overview({'mode': 'day', 'date': '2026-12-08', 'follow_current': False})
            recent = ov['recent']
            self.assertFalse(any(r['employee_id'] == emp_other.id for r in recent))
            # emp_b has 2 valid marks (17:30 out and 08:05 in) — must NEVER be merged into 1 row
            rows_b = [r for r in recent if r['employee_id'] == self.emp_b.id]
            self.assertEqual([r['time'] for r in rows_b], ['17:30', '08:05'])
            for row_b in rows_b:
                self.assertEqual(row_b['department'], self.dept_other.name)
                self.assertEqual(row_b['job_title'], 'Kỹ sư hiện trường')
                self.assertIn('location', row_b)  # backward-compatible payload key preserved

            row_a = next(r for r in recent if r['employee_id'] == self.emp_a.id)
            self.assertEqual(row_a['department'], self.dept.name)
            self.assertEqual(row_a['job_title'], 'Trưởng phòng')

            row_empty = next(r for r in recent if r['employee_id'] == emp_empty.id)
            self.assertEqual(row_empty['department'], '')
            self.assertEqual(row_empty['job_title'], '')

            # Order stays newest first: 17:30 > 08:15 > 08:10 > 08:05
            times = [r['time'] for r in recent if r['employee_id'] in (self.emp_a.id, self.emp_b.id, emp_empty.id)]
            self.assertEqual(times, ['17:30', '08:15', '08:10', '08:05'])

    def test_05_recent_avatar_fields_homonyms_batch_and_updates(self):
        """AVATAR-CROP-SYNC-001: recent marks include versioned public avatar_128 URL strictly by employee_id
        (even for homonyms), distinguish real uploaded photos from empty/SVG placeholders, and advance version
        immediately after avatar update."""
        import base64
        from io import BytesIO
        from PIL import Image
        from odoo.addons.tp_organization.models.hr_employee import _ROSTER_WRITE

        buf1 = BytesIO()
        Image.new('RGB', (64, 64), (30, 100, 220)).save(buf1, format='JPEG')
        img1 = base64.b64encode(buf1.getvalue()).decode('ascii')

        buf2 = BytesIO()
        Image.new('RGB', (64, 64), (210, 60, 40)).save(buf2, format='JPEG')
        img2 = base64.b64encode(buf2.getvalue()).decode('ascii')

        d9 = date(2026, 12, 9)
        Employee = self.env['hr.employee'].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        emp_hom_photo = Employee.create({
            'name': 'Nguyễn Văn Trùng Tên',
            'company_id': self.company.id,
            'department_id': self.dept.id,
            'tp_source_code': '995',
            'tp_employee_code': 'TP995',
            'image_1920': img1,
        })
        emp_hom_empty = Employee.create({
            'name': 'Nguyễn Văn Trùng Tên',
            'company_id': self.company.id,
            'department_id': self.dept.id,
            'tp_source_code': '996',
            'tp_employee_code': 'TP996',
            'image_1920': False,
        })
        self.seed(emp_hom_photo, d9, '08:10', None, late=0)
        self.seed(emp_hom_empty, d9, '08:20', None, late=0)

        t_check = datetime(2026, 12, 9, 10, 0, 0)
        for actor in (self.manager, self.viewer):
            Day = self.env_for(actor)['tp.hr.attendance.day']
            with patch.object(self.DayModel, '_tp_now_utc', return_value=t_check):
                ov = Day.tp_overview({'mode': 'day', 'date': '2026-12-09', 'follow_current': False})
            recent = ov['recent']
            r_photo = next(r for r in recent if r['employee_id'] == emp_hom_photo.id)
            r_empty = next(r for r in recent if r['employee_id'] == emp_hom_empty.id)
            self.assertTrue(r_photo['has_avatar'])
            self.assertIn(f"/web/image/hr.employee.public/{emp_hom_photo.id}/avatar_128?unique=", r_photo['avatar_url'])
            self.assertTrue(r_photo['avatar_version'])
            self.assertFalse(r_empty['has_avatar'])
            self.assertEqual(r_empty['avatar_url'], '')

        # Updating photo via tp_update_avatar immediately advances avatar_version & URL in recent payload
        old_ver = emp_hom_photo.sudo()._tp_get_avatar_version()
        emp_hom_photo.sudo().tp_update_avatar(img2)
        new_ver = emp_hom_photo.sudo()._tp_get_avatar_version()
        self.assertNotEqual(old_ver, new_ver)
        with patch.object(self.DayModel, '_tp_now_utc', return_value=t_check):
            ov2 = self.env_for(self.viewer)['tp.hr.attendance.day'].tp_overview(
                {'mode': 'day', 'date': '2026-12-09', 'follow_current': False},
            )
        r_photo_after = next(r for r in ov2['recent'] if r['employee_id'] == emp_hom_photo.id)
        self.assertEqual(r_photo_after['avatar_version'], new_ver)
        self.assertIn(f'unique={new_ver}', r_photo_after['avatar_url'])

    def test_06_recent_returns_all_day_punches_not_capped_at_10(self):
        """ATT-RECENT-ALL-001: Recent attendance table returns ALL valid marks of the selected day
        (no artificial 10-row cap), ordered newest-first, with accurate total & people_count and
        department/company scoping for both HR Manager and regular viewer."""
        from odoo.addons.tp_hr_attendance.models.attendance_figures import recent_marks
        from odoo.addons.tp_organization.models.hr_employee import _ROSTER_WRITE

        d10 = date(2026, 12, 10)
        Employee = self.env['hr.employee'].with_company(self.company).with_context(_tp_roster_write=_ROSTER_WRITE)
        created = []
        for idx in range(13):
            dept = self.dept if idx % 2 == 0 else self.dept_other
            emp = Employee.create({
                'name': f'Synthetic Chấm Công {idx + 1:02d}',
                'company_id': self.company.id,
                'department_id': dept.id,
                'tp_source_code': str(800 + idx),
                'tp_employee_code': f'TP{800 + idx}',
            })
            created.append(emp)

        # Seed 15 distinct employees (emp_a, emp_b + 13 created) with 18 total valid marks on d10
        self.seed(self.emp_a, d10, '08:01', '17:05', late=0)
        self.seed(self.emp_b, d10, '08:02', '17:10', late=0)
        for idx, emp in enumerate(created):
            in_t = f'08:{10 + idx:02d}'
            out_t = '17:20' if idx == 0 else None
            self.seed(emp, d10, in_t, out_t, late=0)

        t_check = datetime(2026, 12, 10, 11, 0, 0)  # 18:00+07:00
        for actor in (self.manager, self.viewer):
            Day = self.env_for(actor)['tp.hr.attendance.day']
            with patch.object(self.DayModel, '_tp_now_utc', return_value=t_check):
                ov = Day.tp_overview({'mode': 'day', 'date': '2026-12-10', 'follow_current': False})
            recent = ov['recent']
            self.assertEqual(len(recent), 18, 'Must return all 18 marks of the day without stopping at 10')
            self.assertEqual(ov['recent_info']['total'], 18)
            self.assertEqual(ov['recent_info']['people_count'], 15)
            self.assertEqual(ov['recent_info']['title'], 'Chấm công gần nhất')
            # Strictly newest first: 17:20 >= 17:10 >= 17:05 >= 08:22 >= ... >= 08:01
            times = [r['time'] for r in recent]
            self.assertEqual(times, sorted(times, reverse=True))
            self.assertEqual(times[0], '17:20')
            self.assertEqual(times[-1], '08:01')

            # Department filter still scopes recent rows & counters accurately
            with patch.object(self.DayModel, '_tp_now_utc', return_value=t_check):
                ov_dept = Day.tp_overview({
                    'mode': 'day', 'date': '2026-12-10', 'follow_current': False,
                    'department_id': self.dept.id,
                })
            # emp_a (2 marks) + created even indices 0,2,4,6,8,10,12 (7 employees, idx=0 has 2 marks -> 8 marks) = 10 marks, 8 people
            self.assertEqual(len(ov_dept['recent']), 10)
            self.assertEqual(ov_dept['recent_info']['total'], 10)
            self.assertEqual(ov_dept['recent_info']['people_count'], 8)
            self.assertTrue(all(r['department'] == self.dept.name for r in ov_dept['recent']))

        # Explicit limit parameter on recent_marks helper remains supported
        sample = [
            {'key': f'k{i}', 'at': datetime(2026, 12, 10, 8, i), 'kind': 'in', 'order': i}
            for i in range(15)
        ]
        self.assertEqual(len(recent_marks(sample)), 15)
        self.assertEqual(len(recent_marks(sample, limit=5)), 5)
