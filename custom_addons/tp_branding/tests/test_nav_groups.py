# Part of TANPHAT ONE. License LGPL-3 (see LICENSE of the Odoo distribution).
"""NAV-GROUPS-001: static checks of the group navigation (no database needed)."""
import os
import re
import xml.etree.ElementTree as ET

from odoo.tests import BaseCase, tagged

from odoo.addons.tp_branding import release_registry as rr
from odoo.addons.tp_branding.brand_routes import ROUTE_DEFINITIONS

ADDONS = os.path.normpath(os.path.join(os.path.dirname(__file__), '..', '..'))
PATH_RE = re.compile(r'^[a-z][a-z0-9_-]*$')


def _records(rel_path, model):
    tree = ET.parse(os.path.join(ADDONS, rel_path))
    out = {}
    for rec in tree.getroot().iter('record'):
        if rec.get('model') != model:
            continue
        fields = {f.get('name'): (f.text or f.get('eval') or f.get('ref') or '') for f in rec.findall('field')}
        out[rec.get('id')] = fields
    return out


@tagged('post_install', '-at_install')
class TestNavGroups(BaseCase):

    def test_nav_page_actions_are_static_and_routed(self):
        actions = _records('tp_web_home/views/tp_web_home_nav_actions.xml', 'ir.actions.client')
        # 3 group hubs + 12 section pages (HR&HC 6, Văn phòng số 4, Lập KH 2).
        self.assertEqual(len(actions), 15)
        routes = {r['action_xml_id']: r for r in ROUTE_DEFINITIONS}
        paths = set()
        for xmlid, fields in actions.items():
            self.assertEqual(fields['tag'], 'tp_web_home.nav_page', xmlid)
            path = fields['path']
            self.assertRegex(path, PATH_RE)
            self.assertFalse(path.startswith(('m-', 'action-')), path)
            self.assertNotIn(path, paths)
            paths.add(path)
            params = fields['params']
            self.assertIn("'group'", params)
            self.assertIn("'section'", params)
            route = routes.get(f'tp_web_home.{xmlid}')
            self.assertTrue(route, f'missing brand route for {xmlid}')
            self.assertTrue(route['url'].startswith('/app/ung-dung/'), route['url'])
            self.assertEqual(route['native_slug'], path)
            self.assertNotIn('action_tag', route, 'nav pages are resolved by XML ID, not by the shared tag')

        # HĐQT removed completely; Planning uses 2 peer sections with legacy aliases.
        self.assertFalse(any('hoi-dong-quan-tri' in r['url'] or 'action_nav_board' in r['action_xml_id'] for r in ROUTE_DEFINITIONS))
        plans_route = routes['tp_web_home.action_nav_planning_plans']
        reports_route = routes['tp_web_home.action_nav_planning_reports']
        self.assertIn('/app/ung-dung/lap-ke-hoach-bao-cao/muc-tieu-quy', plans_route['aliases'])
        self.assertIn('/app/ung-dung/lap-ke-hoach-bao-cao/theo-doi-duyet', reports_route['aliases'])

    def test_release_registry_declares_navigation_and_room_booking(self):
        spec = rr.FEATURE_BY_KEY['home.navigation_groups']
        self.assertTrue(spec['production'])
        self.assertIn('/app/ung-dung', spec['url_prefixes'])
        calendar = rr.FEATURE_BY_KEY['personal_tools.calendar']
        self.assertTrue(calendar['production'])
        self.assertIn('tp_personal_tools.menu_meeting_room_booking', calendar['menu_xmlids'])
        self.assertIn('tp_personal_tools.action_meeting_room_booking', calendar['action_xmlids'])
        # Withdrawn features stay withdrawn (no restore through the new navigation); KH-KD removed by KD-PRUNE-001.
        self.assertNotIn('kd.workspace', rr.FEATURE_BY_KEY)
        for key in ('contracts.workspace', 'personal_tools.discuss'):
            self.assertFalse(rr.FEATURE_BY_KEY[key]['production'], key)

    def test_room_booking_reuses_calendar_events(self):
        actions = _records('tp_personal_tools/views/personal_menus_and_views.xml', 'ir.actions.act_window')
        legacy = actions['action_meeting_room_booking']
        self.assertEqual(legacy['res_model'], 'calendar.event')
        self.assertIn('tp_room_booking', legacy['context'])
        # OFFICE-ROOM-002: the canonical path moved to the room board client action.
        clients = _records('tp_personal_tools/views/personal_menus_and_views.xml', 'ir.actions.client')
        board = clients['action_room_booking_board']
        self.assertEqual(board['tag'], 'tp_personal_tools.room_booking')
        self.assertEqual(board['path'], 'dat-phong-hop')
        menus = _records('tp_personal_tools/views/personal_menus_and_views.xml', 'ir.ui.menu')
        menu = menus['menu_meeting_room_booking']
        self.assertEqual(menu['parent_id'], 'calendar.mail_menu_calendar')
        self.assertEqual(menu['action'], 'tp_personal_tools.action_room_booking_board')
        route = next(r for r in ROUTE_DEFINITIONS if r['action_xml_id'] == 'tp_personal_tools.action_room_booking_board')
        self.assertEqual(route['native_slug'], 'dat-phong-hop')
        self.assertIn('tp_personal_tools.action_meeting_room_booking', route['extra_action_xml_ids'])
