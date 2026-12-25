import base64
from datetime import timedelta
from io import BytesIO
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from odoo import fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from .test_delegation import DelegationCase
from odoo.addons.tp_hr_workspace.models import audit_cleanup


def _make_png_b64(color):
    buf = BytesIO()
    Image.new('RGB', (32, 32), color=color).save(buf, format='PNG')
    return base64.b64encode(buf.getvalue()).decode('ascii')


@tagged('post_install', '-at_install', 'tp_audit_cleanup')
class TestAuditCleanup(DelegationCase):
    def row(self, **values):
        return self.env['tp.hr.employee.audit']._tp_record([dict({
            'action': 'permanent_delete', 'employee_ref': 987654,
            'employee_code': 'TP998', 'source_code': '998',
            'company_id': self.company.id, 'reason': 'Xóa hồ sơ nhập nhầm',
        }, **values)])

    def test_readable_reason_preserves_original_and_old_data(self):
        row = self.row(action='account_profile_change',
                       reason='Cập nhật tài khoản/hồ sơ qua hr.employee #39',
                       snapshot={'model': 'hr.employee', 'changes': {'department_id': {'before': 1, 'after': 2}}, 'image_changed': True})
        self.assertEqual(row.reason_display, 'Cập nhật phòng ban, ảnh đại diện.')
        self.assertIn('hr.employee', row.reason)
        self.assertEqual(self.row(reason='Theo đề nghị của nhân viên').reason_display, 'Theo đề nghị của nhân viên')

    def test_staff_denied_and_direct_write_unlink_always_denied(self):
        row = self.row()
        with self.assertRaises(AccessError):
            row.with_user(self.users[2]).action_hide_from_list()
        for actor in (self.admin, self.users[2]):
            for operation in (lambda a=actor: row.with_user(a).write({'active': False}),
                              lambda a=actor: row.with_user(a).unlink()):
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    operation()

    def test_each_cleanup_requires_correct_password_and_keeps_tombstone(self):
        row = self.row()
        service = row.with_user(self.admin)
        action = service.action_hide_from_list()
        wizard = self.env['tp.hr.audit.cleanup'].with_user(self.admin).browse(action['res_id'])
        fake_request = SimpleNamespace(session=SimpleNamespace(uid=self.admin.id))
        with patch.object(audit_cleanup, 'request', fake_request):
            with self.assertRaises(UserError):
                wizard.action_confirm()
            with patch.object(type(self.env['hr.employee']), '_tp_verify_admin_password', return_value='Mật khẩu không đúng'):
                with self.assertRaises(UserError):
                    wizard.with_context(password='wrong-synthetic').action_confirm()
            self.assertTrue(row.active)
            with patch.object(type(self.env['hr.employee']), '_tp_verify_admin_password', return_value='') as verify:
                wizard.with_context(password='synthetic').action_confirm()
                verify.assert_called_once()
        self.assertFalse(row.active)
        self.assertEqual(row.hidden_by_id, self.admin)
        self.assertFalse(self.env['tp.hr.employee.audit'].search([('id', '=', row.id)]))
        self.assertIn(row, self.env['tp.hr.employee.audit']._tp_removed_identities(self.company.id, ['998']))
        self.env.cr.execute('SELECT employee_code FROM tp_nhat_ky_ho_so_nhan_vien WHERE id=%s', [row.id])
        self.assertEqual(self.env.cr.fetchone()[0], 'TP998')

    def test_delegated_admin_allowed_and_revoke_blocks_confirmation(self):
        self.grant(self.users[0])
        row = self.row()
        action = row.with_user(self.users[0]).action_hide_from_list()
        wizard = self.env['tp.hr.audit.cleanup'].with_user(self.users[0]).browse(action['res_id'])
        self.grant(self.users[0], operation='revoke')
        with patch.object(audit_cleanup, 'request', SimpleNamespace(session=SimpleNamespace(uid=self.users[0].id))):
            with self.assertRaises(AccessError):
                wizard.with_context(password='synthetic').action_confirm()
        self.assertTrue(row.active)

    def test_single_edit_cascading_models_creates_only_one_audit_row(self):
        Audit = self.env['tp.hr.employee.audit']
        emp = self.employees[0].with_user(self.admin)
        before_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)

        img1 = _make_png_b64((30, 120, 220))
        emp.write({'image_1920': img1})
        created_1 = Audit.search([('id', 'not in', list(before_ids)), ('employee_ref', '=', emp.id)])
        self.assertEqual(len(created_1), 1, 'One avatar update across employee/user/partner must create 1 audit row')
        self.assertEqual(created_1.action, 'account_profile_change')
        self.assertEqual(created_1.reason_display, 'Cập nhật ảnh đại diện.')
        self.assertIn('Đã cập nhật ảnh mới', str(created_1.change_details_html))

        # Saving identical normalized image bytes must not create duplicate audit noise.
        current_b64 = emp.sudo().with_context(bin_size=False).image_1920
        if hasattr(current_b64, 'to_base64'):
            current_b64 = current_b64.to_base64()
        if isinstance(current_b64, bytes):
            current_b64 = current_b64.decode('ascii')
        after_first_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)
        emp.write({'image_1920': current_b64})
        noop_rows = Audit.search([('id', 'not in', list(after_first_ids)), ('employee_ref', '=', emp.id)])
        self.assertFalse(noop_rows, 'No-op avatar write must not record a new audit row')

        # Multi-field edit cascading hr.employee -> hr.version -> resource.resource -> res.users -> res.partner
        after_noop_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)
        emp.write({
            'name': 'Synthetic Consolidated Employee',
            'job_title': 'Kỹ sư trưởng',
            'work_email': 'consolidated@example.invalid',
            'work_phone': '02499998888',
            'mobile_phone': '0911222333',
        })
        created_2 = Audit.search([('id', 'not in', list(after_noop_ids)), ('employee_ref', '=', emp.id)])
        self.assertEqual(len(created_2), 1, 'Multi-model profile edit must consolidate into exactly 1 audit row')
        self.assertIn('họ và tên', created_2.reason_display)
        self.assertIn('chức danh', created_2.reason_display)
        self.assertIn('email công việc', created_2.reason_display)
        self.assertNotIn(', email,', created_2.reason_display)
        self.assertIn('Synthetic Consolidated Employee', str(created_2.change_details_html))

    def test_dedicated_lock_and_login_actions_do_not_leave_shadow_profile_rows(self):
        Audit = self.env['tp.hr.employee.audit']
        target_user = self.users[2]
        target_emp = self.employees[2]
        baseline_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)

        target_user.with_user(self.admin)._tp_set_account_lock(True, 'Tạm khóa kiểm thử')
        lock_rows = Audit.search([('id', 'not in', list(baseline_ids)), ('account_ref', '=', target_user.id)])
        self.assertEqual(lock_rows.mapped('action'), ['account_lock'])

        after_lock_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)
        target_user.with_user(self.admin)._tp_set_account_lock(False, '.')
        unlock_rows = Audit.search([('id', 'not in', list(after_lock_ids)), ('account_ref', '=', target_user.id)])
        self.assertEqual(unlock_rows.mapped('action'), ['account_unlock'])
        self.assertIn('Mở khóa tài khoản đăng nhập', unlock_rows.reason_display)

        after_unlock_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)
        target_emp.with_user(self.admin).action_change_user_login('synthetic.clean.renamed.login')
        rename_rows = Audit.search([('id', 'not in', list(after_unlock_ids)), ('employee_ref', '=', target_emp.id)])
        self.assertEqual(rename_rows.mapped('action'), ['login_change'])

    def test_historical_cascade_deduplication_merges_display_and_preserves_tombstones(self):
        Audit = self.env['tp.hr.employee.audit']
        emp = self.employees[0]
        user = self.users[0]
        baseline_all = Audit.sudo().with_context(active_test=False).search_count([])

        # Simulate 4 legacy cascade rows written at the exact same transaction timestamp
        r_res, r_emp, r_ptr, r_usr = Audit._tp_record([
            {
                'action': 'account_profile_change',
                'employee_ref': emp.id,
                'employee_name': emp.name,
                'employee_code': emp.tp_employee_code,
                'company_id': self.company.id,
                'account_ref': user.id,
                'reason': f'Cập nhật tài khoản/hồ sơ qua resource.resource #{emp.resource_id.id}',
                'snapshot': {'model': 'resource.resource', 'record_id': emp.resource_id.id,
                             'changes': {'user_id': {'before': [], 'after': [user.id]}},
                             'image_changed': False, 'credential_changed': False},
            },
            {
                'action': 'account_profile_change',
                'employee_ref': emp.id,
                'employee_name': emp.name,
                'employee_code': emp.tp_employee_code,
                'company_id': self.company.id,
                'account_ref': user.id,
                'reason': f'Cập nhật tài khoản/hồ sơ qua hr.employee #{emp.id}',
                'snapshot': {'model': 'hr.employee', 'record_id': emp.id,
                             'changes': {'user_id': {'before': [], 'after': [user.id]}},
                             'image_changed': False, 'credential_changed': False},
            },
            {
                'action': 'account_profile_change',
                'employee_ref': 0,
                'employee_name': user.name,
                'company_id': self.company.id,
                'account_ref': user.id,
                'reason': f'Cập nhật tài khoản/hồ sơ qua res.partner #{user.partner_id.id}',
                'snapshot': {'model': 'res.partner', 'record_id': user.partner_id.id,
                             'changes': {}, 'image_changed': True, 'credential_changed': False},
            },
            {
                'action': 'account_profile_change',
                'employee_ref': emp.id,
                'employee_name': emp.name,
                'employee_code': emp.tp_employee_code,
                'company_id': self.company.id,
                'account_ref': user.id,
                'reason': f'Cập nhật tài khoản/hồ sơ qua res.users #{user.id}',
                'snapshot': {'model': 'res.users', 'record_id': user.id,
                             'changes': {}, 'image_changed': True, 'credential_changed': False},
            },
        ])
        tombstone = self.row(employee_code='TP997', source_code='997')

        hidden = Audit._tp_deduplicate_cascade_audit()
        self.assertGreaterEqual(hidden, 3)
        self.assertEqual(Audit._tp_deduplicate_cascade_audit(), 0, 'Deduplication must be idempotent')

        # Zero physical deletion
        self.assertEqual(Audit.sudo().with_context(active_test=False).search_count([]), baseline_all + 5)
        self.assertTrue(r_emp.active)
        self.assertFalse(r_res.active)
        self.assertFalse(r_ptr.active)
        self.assertFalse(r_usr.active)
        self.assertTrue(tombstone.active)
        self.assertIn(tombstone, Audit._tp_removed_identities(self.company.id, ['997']))

        # Surviving hr.employee row must display merged changes from hidden res.users/res.partner siblings
        r_emp.invalidate_recordset(['reason_display', 'change_details_html', 'audit_ui_payload'])
        self.assertIn('tài khoản của nhân viên', r_emp.reason_display)
        self.assertIn('ảnh đại diện', r_emp.reason_display)

    def test_consecutive_duplicate_profile_saves_and_specific_ui_payload(self):
        Audit = self.env['tp.hr.employee.audit']
        # Normalize any pre-existing historical duplicates in the test DB snapshot first.
        Audit._tp_deduplicate_cascade_audit()
        self.assertEqual(Audit._tp_deduplicate_cascade_audit(), 0)

        emp = self.employees[1]
        user = self.users[1]
        base_dt = fields.Datetime.now() - timedelta(hours=2)

        # Simulate two back-to-back identical avatar-only saves 18 seconds apart (TP057 / TP037 pattern)
        dup_a, dup_b = Audit._tp_record([
            {
                'action': 'account_profile_change',
                'employee_ref': emp.id,
                'employee_name': emp.name,
                'employee_code': emp.tp_employee_code,
                'company_id': self.company.id,
                'account_ref': user.id,
                'account_login': user.login,
                'reason': f'Cập nhật tài khoản/hồ sơ qua hr.employee #{emp.id}',
                'snapshot': {'model': 'hr.employee', 'record_id': emp.id, 'changes': {},
                             'image_changed': True, 'credential_changed': False},
            },
            {
                'action': 'account_profile_change',
                'employee_ref': emp.id,
                'employee_name': emp.name,
                'employee_code': emp.tp_employee_code,
                'company_id': self.company.id,
                'account_ref': user.id,
                'account_login': user.login,
                'reason': f'Cập nhật tài khoản/hồ sơ qua hr.employee #{emp.id}',
                'snapshot': {'model': 'hr.employee', 'record_id': emp.id, 'changes': {},
                             'image_changed': True, 'credential_changed': False},
            },
        ])
        self.env.cr.execute(
            'UPDATE tp_nhat_ky_ho_so_nhan_vien SET create_date = %s WHERE id = %s',
            [base_dt, dup_a.id],
        )
        self.env.cr.execute(
            'UPDATE tp_nhat_ky_ho_so_nhan_vien SET create_date = %s WHERE id = %s',
            [base_dt + timedelta(seconds=18), dup_b.id],
        )
        (dup_a | dup_b).invalidate_recordset(['create_date'])

        hidden = Audit._tp_deduplicate_cascade_audit()
        self.assertEqual(hidden, 1, 'Consecutive identical technical save within 180s must collapse to 1 active row')
        self.assertFalse(dup_a.active)
        self.assertTrue(dup_b.active)

        # Password change must record specific credential_kinds and render clear Vietnamese diff without raw JSON
        before_pwd_ids = set(Audit.sudo().with_context(active_test=False).search([]).ids)
        user.with_user(self.admin).write({'password': 'SyntheticNewPassword!2026'})
        pwd_row = Audit.search([('id', 'not in', list(before_pwd_ids)), ('account_ref', '=', user.id)])
        self.assertEqual(len(pwd_row), 1)
        self.assertEqual(pwd_row.snapshot.get('credential_kinds'), ['password'])
        self.assertIn('mật khẩu đăng nhập', pwd_row.reason_display)
        payload = pwd_row.audit_ui_payload
        self.assertTrue(payload['person']['initials'])
        self.assertEqual(payload['items'][0]['field'], 'Mật khẩu đăng nhập')
        self.assertIn('Đã đặt mật khẩu mới', payload['items'][0]['after'])
        self.assertNotIn('model', str(pwd_row.change_details_html))
        self.assertNotIn('Mã chấm công', str(pwd_row.detail_meta_html))
