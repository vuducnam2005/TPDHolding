# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""Pure Python unit tests for tp_branding.release_registry (no Odoo DB required)."""

import json
import os
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch


def _import_release_registry():
    import importlib.util

    root = Path(__file__).resolve().parents[3]
    tp_dir = root / 'custom_addons' / 'tp_branding'

    if 'odoo' not in sys.modules:
        odoo_pkg = types.ModuleType('odoo')
        odoo_pkg.__path__ = [str(root / 'odoo')]
        sys.modules['odoo'] = odoo_pkg
    if 'odoo.tools' not in sys.modules:
        tools_mod = types.ModuleType('odoo.tools')
        tools_mod.config = {}
        sys.modules['odoo.tools'] = tools_mod
        sys.modules['odoo'].tools = tools_mod
    if 'odoo.exceptions' not in sys.modules:
        exc_mod = types.ModuleType('odoo.exceptions')

        class _UserError(Exception):
            pass

        exc_mod.UserError = _UserError
        sys.modules['odoo.exceptions'] = exc_mod
        sys.modules['odoo'].exceptions = exc_mod
    if 'odoo.addons' not in sys.modules:
        addons_pkg = types.ModuleType('odoo.addons')
        addons_pkg.__path__ = []
        sys.modules['odoo.addons'] = addons_pkg
    if 'odoo.addons.tp_branding' not in sys.modules:
        pkg = types.ModuleType('odoo.addons.tp_branding')
        pkg.__path__ = [str(tp_dir)]
        sys.modules['odoo.addons.tp_branding'] = pkg

    def _load(subname, filename):
        fq = f'odoo.addons.tp_branding.{subname}'
        if fq in sys.modules:
            return sys.modules[fq]
        spec = importlib.util.spec_from_file_location(fq, str(tp_dir / filename))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[fq] = mod
        spec.loader.exec_module(mod)
        return mod

    _load('env_info', 'env_info.py')
    return _load('release_registry', 'release_registry.py')


rr = _import_release_registry()


class TestReleaseRegistryUnit(unittest.TestCase):

    def test_feature_keys_unique_and_non_empty(self):
        keys = [spec['key'] for spec in rr.RELEASE_FEATURES]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertGreaterEqual(len(keys), 20)
        for spec in rr.RELEASE_FEATURES:
            self.assertTrue(spec['addon'], spec['key'])
            self.assertTrue(spec['basis'], spec['key'])

    def test_production_vs_dev_review_states(self):
        with patch.dict(os.environ, {'TP_ENV_MODE': 'production'}, clear=False):
            self.assertEqual(rr.get_release_mode(None), 'production')
            self.assertTrue(rr.is_feature_released(None, 'hr.workspace'))
            self.assertTrue(rr.is_feature_released(None, 'personal_tools.todo'))
            self.assertTrue(rr.is_feature_released(None, 'personal_tools.calendar'))
            self.assertTrue(rr.is_feature_released(None, 'digital_office.announcements'))
            self.assertTrue(rr.is_feature_released(None, 'enterprise_ops.ai_assistant'))

            for withdrawn_key in (
                'contracts.workspace',
                'personal_tools.discuss',
                'home.placeholder_departments',
                'hr.department_workspace',
                'digital_office.meeting_minutes',
                'reporting.workspace',
                'enterprise_governance.workspace',
                'enterprise_ops.recruitment',
                'enterprise_ops.payroll_reconcile',
                'enterprise_ops.survey_equipment',
                'platform.legacy_menus',
                'odoo.raw_default_apps',
            ):
                self.assertFalse(rr.is_feature_released(None, withdrawn_key), withdrawn_key)

        with patch.dict(os.environ, {'TP_ENV_MODE': 'dev_review'}, clear=False):
            self.assertEqual(rr.get_release_mode(None), 'dev_review')
            for spec in rr.RELEASE_FEATURES:
                self.assertTrue(rr.is_feature_released(None, spec['key']), spec['key'])

    def test_url_matching_blocks_unreleased_without_touching_released_siblings(self):
        with patch.dict(os.environ, {'TP_ENV_MODE': 'production'}, clear=False):
            blocked_urls = (
                '/app/bao-cao',
                '/app/bao-cao/tong-quan',
                '/app/bao-cao/ca-nhan/12',
                '/app/bao-cao-tong-quan',
                '/app/quan-tri/bao-cao-uy-quyen',
                '/app/dieu-hanh',
                '/app/dieu-hanh/tong-quan',
                '/app/du-an/wbs-tien-do',
                '/app/du-an/ho-so-nas',
                '/app/du-an/danh-muc-nen',
                '/app/nhan-su/phong-ban-cua-toi',
                '/app/van-phong-so/bien-ban-hop',
                '/app/tuyen-dung',
                '/app/nhan-su/doi-soat-luong',
                '/app/thiet-bi/khao-sat',
                '/app/contacts',
                '/app/invoicing',
                '/app/expenses',
                '/app/m-tp.report.document',
                '/app/m-tp.project.dossier/5',
                '/app/hop-dong',
                '/app/hop-dong/phien-ban',
                '/app/du-an/danh-muc-hang-muc',
                '/app/ca-nhan/trao-doi',
                '/app/ca-nhan/trao-doi/12',
                '/app/discuss',
                '/app/trao-doi',
            )
            for path in blocked_urls:
                self.assertIsNotNone(rr.find_unreleased_feature_for_url(None, path), path)

            allowed_urls = (
                '/app',
                '/app/trang-chu',
                '/app/nhan-su/nhan-vien/44',
                '/app/cham-cong/bang-cong',
                '/app/de-nghi/cua-toi',
                '/app/thiet-bi/danh-sach',
                '/app/van-phong-so',
                '/app/van-phong-so/thong-bao',
                '/app/dieu-hanh/tro-ly-ai',
                '/app/de-nghi/bao-cao',
                '/app/ca-nhan/cong-viec',
                '/app/ca-nhan/cong-viec/tao-moi',
                '/app/ca-nhan/lich-lam-viec',
                '/app/crm',
                '/app/quan-tri/cai-dat',
            )
            for path in allowed_urls:
                self.assertIsNone(rr.find_unreleased_feature_for_url(None, path), path)

            # KD-PRUNE-001: legacy /app/khkd/* and /app/ke-hoach-kinh-doanh are no longer unreleased features; they fall through to clean 404.
            for removed_kd_path in ('/app/khkd/tong-quan', '/app/ke-hoach-kinh-doanh'):
                self.assertIsNone(rr.find_unreleased_feature_for_url(None, removed_kd_path), removed_kd_path)

    def test_shared_models_not_globally_blocked_by_rpc_guard(self):
        with patch.dict(os.environ, {'TP_ENV_MODE': 'production'}, clear=False):
            # Shared models stay open for released workflows; only dedicated WBS/Recruitment RPC methods block.
            for shared_model in (
                'project.project',
                'project.task',
                'crm.lead',
                'res.partner',
                'hr.employee',
                'hr.department',
                'maintenance.equipment',
                'maintenance.request',
                'tp.announcement',
            ):
                self.assertIsNone(rr.find_unreleased_feature_for_rpc(None, shared_model, 'search_read'))
                self.assertIsNone(rr.find_unreleased_feature_for_rpc(None, shared_model, 'write'))

            # Dedicated unreleased RPCs on shared models MUST block.
            self.assertEqual(
                rr.find_unreleased_feature_for_rpc(None, 'project.project', 'tp_wbs_workspace_data')['key'],
                'enterprise_governance.workspace',
            )
            self.assertEqual(
                rr.find_unreleased_feature_for_rpc(None, 'hr.applicant', 'tp_recruitment_workspace_data')['key'],
                'enterprise_ops.recruitment',
            )
            self.assertEqual(
                rr.find_unreleased_feature_for_rpc(None, 'maintenance.equipment', 'tp_survey_workspace_data')['key'],
                'enterprise_ops.survey_equipment',
            )
            self.assertEqual(
                rr.find_unreleased_feature_for_rpc(None, 'tp.report.document', 'search_read')['key'],
                'reporting.workspace',
            )
            self.assertEqual(
                rr.find_unreleased_feature_for_rpc(None, 'tp.contract', 'search_read')['key'],
                'contracts.workspace',
            )
            self.assertEqual(
                rr.find_unreleased_feature_for_rpc(None, 'discuss.channel', 'tp_list_share_targets')['key'],
                'personal_tools.discuss',
            )
            self.assertIsNone(rr.find_unreleased_feature_for_rpc(None, 'discuss.channel', 'search_read'))

    def test_production_overrides_and_malformed_json_ignored(self):
        env_vals = {
            'TP_ENV_MODE': 'production',
            rr._ENV_OVERRIDES_KEY: json.dumps({'digital_office.meeting_minutes': True, 'unknown.key': True}),
        }
        with patch.dict(os.environ, env_vals, clear=False):
            self.assertTrue(rr.is_feature_released(None, 'digital_office.meeting_minutes'))
            self.assertNotIn('unknown.key', rr.get_feature_states(None))
            self.assertFalse(rr.is_feature_released(None, 'reporting.workspace'))

        with patch.dict(os.environ, {'TP_ENV_MODE': 'production', rr._ENV_OVERRIDES_KEY: '{bad json'}, clear=False):
            self.assertFalse(rr.is_feature_released(None, 'digital_office.meeting_minutes'))


if __name__ == '__main__':
    unittest.main()
