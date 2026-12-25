# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
from odoo.exceptions import AccessError, ValidationError
from odoo.tests.common import TransactionCase, tagged


@tagged('post_install', '-at_install', 'tp_request')
class TestTpRequestStepFieldsExec(TransactionCase):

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
        cls.tp_group = cls.env.ref('tp_core.group_user')
        group_user = cls.env.ref('base.group_user')

        cls.dept = cls.env['hr.department'].sudo().create({
            'name': 'Phòng Thử Nghiệm Bước Duyệt',
            'company_id': cls.company.id,
        })

        def _mk_user(name, login):
            u = cls.env['res.users'].sudo().with_context(no_reset_password=True).create({
                'name': name,
                'login': login,
                'email': f'{login}@tp.local',
                'notification_type': 'inbox',
                'company_id': cls.company.id,
                'company_ids': [(6, 0, [cls.company.id])],
                'group_ids': [(6, 0, [group_user.id, cls.tp_group.id])],
            })
            emp = emp_model.create({
                'name': name,
                'user_id': u.id,
                'department_id': cls.dept.id,
                'company_id': cls.company.id,
            })
            return u, emp

        cls.requester, cls.emp_req = _mk_user('Req Step User', 'tp_req_step_tester')
        cls.app1, cls.emp_app1 = _mk_user('Approver One', 'tp_app_step_one')
        cls.app2, cls.emp_app2 = _mk_user('Approver Two', 'tp_app_step_two')
        cls.exec_lead, cls.emp_exec1 = _mk_user('Executor Lead', 'tp_exec_step_lead')
        cls.exec_colleague, cls.emp_exec2 = _mk_user('Executor Colleague', 'tp_exec_step_colleague')
        cls.outsider, cls.emp_out = _mk_user('Outside Observer', 'tp_step_outsider')

        cls.private_project = cls.env['project.project'].sudo().create({
            'name': 'Dự án Mật Cầu Dây Văng',
            'tp_managed': True,
            'tp_code': 'PRJ-SECRET-901',
            'privacy_visibility': 'followers',
            'company_id': cls.company.id,
        })
        # Grant app1 access to private_project, keep requester outside project
        cls.env['tp.project.assignment'].sudo().create({
            'project_id': cls.private_project.id,
            'user_id': cls.app1.id,
            'role': 'reader',
            'active': True,
        })

        # Admin creates a rich request type with requester, step-level (seq 10), executor fields, and allow_approved_amount
        req_model = cls.env['tp.request'].with_user(cls.orig_admin)
        saved = req_model.tp_admin_save_type({
            'code': 'TEST_STEP_FIN_901',
            'name': 'Đề xuất mua sắm kèm duyệt & cấp phát',
            'category': 'finance',
            'handler_kind': 'expense_advance',
            'submitter_scope': 'all_internal',
            'requires_execution': True,
            'executor_mode': 'specific_users',
            'executor_user_ids': [cls.exec_lead.id],
            'allow_approved_amount': True,
            'allow_recall_to_draft': True,
            'allow_duplicate': True,
            'steps': [
                {
                    'sequence': 10,
                    'name': 'Thẩm định ngân sách (2 người)',
                    'approver_rule': 'specific_users',
                    'approver_user_ids': [cls.app1.id, cls.app2.id],
                    'approval_policy': 'all_required',
                    'sla_hours': 24,
                },
            ],
            'fields': [
                {
                    'code': 'muc_dich_mua',
                    'label': 'Mục đích đề xuất',
                    'field_type': 'char',
                    'required': True,
                    'filled_by': 'requester',
                    'step_sequence': 0,
                },
                {
                    'code': 'y_kien_ngan_sach',
                    'label': 'Mã hạng mục ngân sách duyệt',
                    'field_type': 'char',
                    'required': True,
                    'filled_by': 'approver_step',
                    'step_sequence': 10,
                },
                {
                    'code': 'du_an_ap_dung',
                    'label': 'Dự án hạch toán',
                    'field_type': 'relation',
                    'relation_model': 'project.project',
                    'required': False,
                    'filled_by': 'approver_step',
                    'step_sequence': 10,
                },
                {
                    'code': 'so_phieu_xuat_kho',
                    'label': 'Số phiếu xuất / bàn giao',
                    'field_type': 'char',
                    'required': True,
                    'filled_by': 'executor',
                    'step_sequence': 0,
                },
            ],
            'publish': True,
        })
        cls.rtype = cls.env['tp.request.type'].browse(saved['id'])

    def test_01_step_fields_approved_amount_and_executor_assign(self):
        Req = self.env['tp.request']
        # 1. Requester creates & submits WITHOUT approver_step or executor required fields
        #    and tries to forge an approver_step key inside custom_values
        res = Req.with_user(self.requester).tp_save_request({
            'type_id': self.rtype.id,
            'title': 'Đề nghị tạm ứng thiết bị công trình',
            'description': 'Cần cấp chi phí mua sắm theo định mức.',
            'requested_amount': 5000000,
            'custom_values': {
                'muc_dich_mua': 'Mua máy trắc địa',
                'y_kien_ngan_sach': 'FORGED-BY-REQUESTER',
            },
        }, submit=True)
        self.assertTrue(res.get('ok'), msg=res)
        req = Req.browse(res['id'])
        # Forged approver key was stripped from requester custom_values_json
        self.assertNotIn('FORGED-BY-REQUESTER', req.custom_values_json or '')

        # Direct ORM write to approved_amount must fail guardrails
        with self.assertRaises(AccessError):
            req.with_user(self.requester).write({'approved_amount': 9999999})
        with self.assertRaises(AccessError):
            req.with_user(self.app1).write({'approved_amount': 9999999})

        # 2. Approver 1 attempts to approve without required step field -> rejected cleanly before state transition
        with self.cr.savepoint():
            with self.assertRaises(ValidationError):
                req.with_user(self.app1).action_approve_step(
                    note='OK', expected_version=req.version, step_values={},
                )
        self.assertEqual(req.approval_state, 'pending')

        # 3. Approver 1 approves with required step field (including project relation) + approved_amount
        req.with_user(self.app1).action_approve_step(
            note='Thẩm định lần 1 đạt',
            expected_version=req.version,
            step_values={
                'y_kien_ngan_sach': 'NS-2026-01',
                'du_an_ap_dung': self.private_project.id,
            },
            approved_amount=4250000,
            approved_amount_note='Cắt giảm phụ kiện dự phòng',
        )
        self.assertEqual(req.approval_state, 'pending')
        self.assertTrue(req.approved_amount_set)
        self.assertEqual(req.approved_amount, 4250000.0)

        # 4. Approver 2 approves on same all_required step with own distinct value (must NOT clobber app1)
        req.with_user(self.app2).action_approve_step(
            note='Thẩm định lần 2 đạt',
            expected_version=req.version,
            step_values={'y_kien_ngan_sach': 'NS-2026-02'},
        )
        self.assertEqual(req.approval_state, 'approved')
        self.assertEqual(req.execution_state, 'pending')
        app_vals = req.step_field_value_ids.filtered(
            lambda v: v.phase == 'approver_step' and v.field_code == 'y_kien_ngan_sach',
        )
        self.assertEqual(set(app_vals.mapped('author_user_id').ids), {self.app1.id, self.app2.id})
        self.assertEqual(set(app_vals.mapped('value_display')), {'NS-2026-01', 'NS-2026-02'})

        # Project relation redaction for requester who is NOT assigned to private_project
        req_detail = Req.with_user(self.requester).tp_detail_data(req.id)
        proj_rows = [r for r in req_detail['step_field_values'] if r['field_code'] == 'du_an_ap_dung']
        self.assertEqual(len(proj_rows), 1)
        self.assertIn('giới hạn quyền xem', proj_rows[0]['value_display'])
        # Approver 1 sees full private project name
        app1_detail = Req.with_user(self.app1).tp_detail_data(req.id)
        proj_rows_app1 = [r for r in app1_detail['step_field_values'] if r['field_code'] == 'du_an_ap_dung']
        self.assertIn('PRJ-SECRET-901', proj_rows_app1[0]['value_display'])

        # 3-layer money summary values exposed accurately
        self.assertEqual(req_detail['expense']['requested_amount'], 5000000.0)
        self.assertEqual(req_detail['expense']['approved_amount'], 4250000.0)
        self.assertTrue(req_detail['expense']['approved_amount_set'])
        self.assertEqual(req_detail['expense']['settlement_state'], 'pending_disbursement')

        # 5. Executor assignment rules: requester blocked, pool lead cannot assign outsider unless admin adds/assigns
        with self.assertRaises(AccessError):
            req.with_user(self.requester).action_assign_executor(self.exec_colleague.id, expected_version=req.version)
        with self.assertRaises(AccessError):
            req.with_user(self.exec_lead).action_assign_executor(self.exec_colleague.id, expected_version=req.version)

        # Admin assigns exec_colleague -> succeeds and grants execution & read capability
        assign_res = req.with_user(self.orig_admin).action_assign_executor(
            self.exec_colleague.id, note='Giao phụ trách bàn giao trực tiếp', expected_version=req.version,
        )
        self.assertEqual(assign_res['assigned_executor_id'], self.exec_colleague.id)
        self.assertIn(self.exec_colleague, req.executor_user_ids)

        # 6. Assigned executor must enter required executor field before completing execution
        with self.cr.savepoint():
            with self.assertRaises(ValidationError):
                req.with_user(self.exec_colleague).action_complete_execution(
                    'Đã bàn giao xong', expected_version=req.version, step_values={},
                )
        req.with_user(self.exec_colleague).action_complete_execution(
            'Đã chi & xuất kho đầy đủ',
            expected_version=req.version,
            step_values={'so_phieu_xuat_kho': 'PXK-2026-088'},
        )
        self.assertEqual(req.execution_state, 'done')
        exec_vals = req.step_field_value_ids.filtered(lambda v: v.phase == 'executor')
        self.assertEqual(exec_vals.value_display, 'PXK-2026-088')

    def test_02_admin_type_config_history_and_compare(self):
        Req = self.env['tp.request']
        with self.assertRaises(AccessError):
            Req.with_user(self.requester).tp_admin_type_history(self.rtype.id)

        # Modify allow_approved_amount and SLA, save draft then compare vs initial history entry
        Req.with_user(self.orig_admin).tp_admin_save_type({
            'id': self.rtype.id,
            'code': self.rtype.code,
            'name': self.rtype.name,
            'category': self.rtype.category,
            'handler_kind': self.rtype.handler_kind,
            'submitter_scope': self.rtype.submitter_scope,
            'sla_hours': 48.0,
            'allow_approved_amount': False,
            'steps': [{'sequence': 10, 'name': 'Thẩm định ngân sách v2', 'approver_rule': 'specific_users', 'approver_user_ids': [self.app1.id], 'sla_hours': 48.0}],
            'fields': [],
            'publish': False,
        })
        hist = Req.with_user(self.orig_admin).tp_admin_type_history(self.rtype.id)
        entries = hist['entries']
        self.assertGreaterEqual(len(entries), 2)
        cmp_res = Req.with_user(self.orig_admin).tp_admin_compare_type_history(
            self.rtype.id, entries[-1]['id'], 'current',
        )
        self.assertFalse(cmp_res['identical'])
        diff_labels = {d['label'] for d in cmp_res['diffs']}
        self.assertIn('Chốt số tiền duyệt', diff_labels)
        self.assertIn('SLA chung (giờ)', diff_labels)
