# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
from datetime import datetime
from zoneinfo import ZoneInfo

from odoo import Command
from odoo.addons.tp_request.controllers.main import _safe_excel_cell
from odoo.addons.tp_request.models.request_common import UTC, add_company_working_hours, internal
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase


@tagged('post_install', '-at_install', 'tp_request')
class TestTpRequestReportsPdfSla(TransactionCase):

    @classmethod
    def _restore_sequence(cls, sequence_id, last_value, is_called):
        with cls.registry.cursor() as cr:
            cr.execute('SELECT setval(%s, %s, %s)', ['ir_sequence_%03d' % sequence_id, last_value, is_called])

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        emp_model = cls.env['hr.employee'].sudo()
        sequence = emp_model._tp_code_sequence()
        cls.env.cr.execute('SELECT last_value, is_called FROM ir_sequence_%03d' % sequence.id)
        cls.addClassCleanup(cls._restore_sequence, sequence.id, *cls.env.cr.fetchone())
        emp_model._tp_reset_code_sequence(emp_model._tp_code_floor())
        cls.env['tp.admin.delegation']._migrate_admin_full_001()

        cls.company = cls.env.company
        cls.orig_admin = cls.env.ref('base.user_admin')
        cls.orig_admin.sudo().write({'notification_type': 'inbox'})
        group_user = cls.env.ref('base.group_user')
        tp_user = cls.env.ref('tp_core.group_user')

        cls.dept = cls.env['hr.department'].sudo().create({
            'name': 'Phòng Kiểm Thử Báo Cáo',
            'company_id': cls.company.id,
        })

        def _mk_user(name, login):
            u = cls.env['res.users'].sudo().with_context(no_reset_password=True).create({
                'name': name,
                'login': login,
                'email': f'{login}@tp.local',
                'notification_type': 'inbox',
                'company_id': cls.company.id,
                'company_ids': [Command.set([cls.company.id])],
                'group_ids': [Command.set([group_user.id, tp_user.id])],
            })
            emp_model.create({
                'name': name,
                'user_id': u.id,
                'department_id': cls.dept.id,
                'company_id': cls.company.id,
            })
            return u

        cls.req_user = _mk_user('Rpt Requester', 'tp_rpt_req_user')
        cls.approver = _mk_user('Rpt Approver', 'tp_rpt_approver')
        cls.outsider = _mk_user('Rpt Outsider', 'tp_rpt_outsider')

        saved = cls.env['tp.request'].with_user(cls.orig_admin).tp_admin_save_type({
            'code': 'RPT_EXP_902',
            'name': 'Đề xuất chi phí kiểm thử & báo cáo',
            'category': 'finance',
            'handler_kind': 'expense_advance',
            'submitter_scope': 'all_internal',
            'allow_approved_amount': True,
            'sla_hours': 15.0,
            'steps': [{
                'sequence': 10,
                'name': 'Kế toán trưởng duyệt',
                'approver_rule': 'specific_users',
                'approver_user_ids': [cls.approver.id],
                'sla_hours': 15.0,
            }],
            'fields': [],
            'publish': True,
        })
        cls.rtype = cls.env['tp.request.type'].browse(saved['id'])

    def test_01_holiday_sla_and_nudge_cooldown(self):
        # 1) Holiday-aware SLA excludes global resource.calendar.leaves (resource_id=False)
        tz = ZoneInfo('Asia/Ho_Chi_Minh')
        # Pick a fixed future Monday 08:30 local -> 15h without holidays vs with Tue+Wed holidays
        mon_local = datetime(2027, 1, 4, 8, 30, tzinfo=tz)
        start_utc = mon_local.astimezone(UTC).replace(tzinfo=None)
        due_no_hol = add_company_working_hours(self.env, start_utc, 7.5, company=self.company)

        # Insert global company holiday covering Tuesday 2027-01-05 full day (and Wednesday 2027-01-06)
        hol_start = datetime(2027, 1, 5, 0, 0, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        hol_end = datetime(2027, 1, 6, 23, 59, tzinfo=tz).astimezone(UTC).replace(tzinfo=None)
        self.env['resource.calendar.leaves'].sudo().create({
            'name': 'Nghỉ lễ nội bộ test SLA',
            'resource_id': False,
            'company_id': self.company.id,
            'date_from': hol_start,
            'date_to': hol_end,
        })
        due_with_hol = add_company_working_hours(self.env, start_utc, 15.0, company=self.company)
        due_local_date = due_with_hol.replace(tzinfo=UTC).astimezone(tz).date()
        self.assertGreaterEqual(due_local_date.isoformat(), '2027-01-07')
        self.assertGreater(due_with_hol, due_no_hol)

        # 2) Nudge permissions + 60m cooldown
        Req = self.env['tp.request']
        res = Req.with_user(self.req_user).tp_save_request({
            'type_id': self.rtype.id,
            'title': 'Đề xuất thanh toán A&B <urgent>',
            'description': 'Cần duyệt & xuất PDF test XML safety (<script> & Co).',
            'requested_amount': 2000000,
        }, submit=True)
        req = Req.browse(res['id'])

        with self.assertRaises(AccessError):
            req.with_user(self.outsider).action_nudge_approver()

        n1 = req.with_user(self.req_user).action_nudge_approver(note='Nhờ anh duyệt sớm giúp')
        self.assertTrue(n1.get('ok'))
        self.assertIn('nudge', req.history_ids.mapped('action'))

        with self.assertRaises(UserError):
            req.with_user(self.req_user).action_nudge_approver(note='Nhắc spam')

    def test_02_history_reports_currency_and_pdf(self):
        Req = self.env['tp.request']
        vnd = self.company.currency_id
        usd = self.env['res.currency'].sudo().with_context(active_test=False).search([('name', '=', 'USD')], limit=1)
        if not usd:
            usd = self.env['res.currency'].sudo().create({'name': 'USD', 'symbol': '$'})
        elif not usd.active:
            usd.sudo().write({'active': True})

        r1_res = Req.with_user(self.req_user).tp_save_request({
            'type_id': self.rtype.id,
            'title': 'Chi phí VND duyệt & kiểm tra XML <tag>',
            'description': 'Thanh toán A & B > C',
            'requested_amount': 1500000,
        }, submit=True)
        r1 = Req.browse(r1_res['id'])
        # Pending PDF has "CHƯA PHÊ DUYỆT" & renders cleanly despite <>& chars
        pdf_pending, fname = self.env['tp.request.pdf.renderer'].with_user(self.req_user).render_request_pdf(r1.id)
        self.assertTrue(pdf_pending.startswith(b'%PDF-'))
        self.assertTrue(fname.endswith('.pdf'))

        # Outsider blocked from PDF print
        with self.assertRaises(AccessError):
            self.env['tp.request.pdf.renderer'].with_user(self.outsider).render_request_pdf(r1.id)

        # Approver approves r1 with adjusted approved_amount
        r1.with_user(self.approver).action_approve_step(
            note='Duyệt 1.2M', expected_version=r1.version, approved_amount=1200000,
        )
        pdf_ok, _ = self.env['tp.request.pdf.renderer'].with_user(self.req_user).render_request_pdf(r1.id)
        self.assertTrue(pdf_ok.startswith(b'%PDF-'))

        # Create USD request so reports MUST separate VND and USD
        r2_res = Req.with_user(self.req_user).tp_save_request({
            'type_id': self.rtype.id,
            'title': 'Chi phí ngoại tệ USD',
            'description': 'Mua bản quyền phần mềm quốc tế',
            'requested_amount': 500,
        }, submit=True)
        r2 = Req.browse(r2_res['id'])
        internal(r2).write({'currency_id': usd.id})

        # Global History ACL check
        hist_req = Req.with_user(self.req_user).tp_global_history_data({'search': 'Chi phí'})
        self.assertGreaterEqual(hist_req['total'], 2)
        hist_out = Req.with_user(self.outsider).tp_global_history_data({'search': 'Chi phí VND'})
        self.assertEqual(hist_out['total'], 0)

        # Reports Multi-currency separation & ACL isolation check
        rpt = Req.with_user(self.req_user).tp_reports_data({'preset': '30d', 'period_basis': 'submitted', 'type_id': self.rtype.id})
        self.assertEqual(rpt['kpis']['total'], 2)
        self.assertEqual(rpt['kpis']['approved'], 1)
        self.assertEqual(rpt['kpis']['pending'], 1)
        by_cur = {fc['currency_name']: fc for fc in rpt['financial_by_currency']}
        self.assertIn(vnd.name, by_cur)
        self.assertIn('USD', by_cur)
        self.assertEqual(by_cur[vnd.name]['requested_total'], 1500000.0)
        self.assertEqual(by_cur[vnd.name]['approved_total'], 1200000.0)
        self.assertEqual(by_cur['USD']['requested_total'], 500.0)

        # Outsider sees 0 on same filter
        rpt_out = Req.with_user(self.outsider).tp_reports_data({'preset': '30d', 'type_id': self.rtype.id})
        self.assertEqual(rpt_out['kpis']['total'], 0)

        # Excel formula neutralization check
        self.assertEqual(_safe_excel_cell('=CMD()'), "'=CMD()")
        self.assertEqual(_safe_excel_cell('+1+2'), "'+1+2")
        self.assertEqual(_safe_excel_cell(' -42'), "' -42")
        self.assertEqual(_safe_excel_cell('@SUM(A1)'), "'@SUM(A1)")
