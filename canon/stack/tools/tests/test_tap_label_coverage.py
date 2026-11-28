"""A duplicate tapped through a sheet and a tappable switch in the same tree."""
import argparse
import os
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
state = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))
os.environ.setdefault('FROSTLINE_STATE', state.name)
import frostline_core as F  # noqa: E402
import session_store_fake as SSF  # noqa: E402,F401


class TapLabelCoverage(unittest.TestCase):
    def setUp(self):
        self.args = argparse.Namespace(label='Show Borders', wait=0, index=None, hold=0, no_settle=False)
        self.covered = {'i': 1, 'label': 'Show Borders', 'cls': 'UILabel', 'c': [40, 100], 'f': [10, 80, 60, 40],
                        'vis': True, 'hit': False, 'hit_by': 3}
        self.switch = {'i': 2, 'label': 'Show Borders', 'cls': 'UISwitch', 'c': [330, 100], 'f': [310, 80, 40, 40],
                       'vis': True, 'hit': True}
        self.overlay = {'i': 3, 'cls': 'SheetBackdrop', 'c': [40, 100], 'f': [0, 0, 200, 874], 'vis': True}

    def test_refresh_prefers_actionable_control_and_names_covering_view(self):
        initial = [dict(self.covered, hit=True)]
        final = [self.covered, self.switch]
        with mock.patch.object(F, 'live_session', return_value={}), \
                mock.patch.object(F, 'find_nodes', side_effect=[(initial, initial), (final, [*final, self.overlay])]), \
                mock.patch.object(F, 'watch_screen', return_value={'wall_ms': 300, 'settled': True}), \
                mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})):
            result = F.cmd_tap_label(self.args)
        self.assertEqual(result['tap'], [330, 100])
        self.assertEqual(result['cls'], 'UISwitch')
        self.assertEqual(result['covered_by'], [{'cls': 'SheetBackdrop', 'frame': self.overlay['f']}])
        self.assertNotIn('occluded_tap', result)

    def test_the_quiet_wait_is_skipped_only_for_a_screen_that_was_already_still(self) -> None:
        """age of the last screen change, animation pending, FROSTLINE_TAP_CREDIT -> whether tap-label watches the screen"""
        cases = ((0.3, False, None, False), (0.25, False, None, False), (0.2, False, None, True), (None, False, None, True),
                 (9.0, True, None, True), (9.0, False, '0', True))
        for age, pending, flag, waits in cases:
            env = {} if flag is None else {'FROSTLINE_TAP_CREDIT': flag}
            with self.subTest(age=age, pending=pending, flag=flag), mock.patch.dict(os.environ, env), \
                    mock.patch.object(F, 'live_session', return_value={}), \
                    mock.patch.object(F, 'find_nodes', return_value=([self.switch], [self.switch])) as find, \
                    mock.patch.object(F, '_last_present_age', return_value=age), \
                    mock.patch.object(F, 'animation_pending', return_value=pending), \
                    mock.patch.object(F, 'watch_screen', return_value={'wall_ms': 250, 'settled': True}) as watch, \
                    mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})):
                result = F.cmd_tap_label(self.args)
            self.assertEqual((watch.call_count, find.call_count), (1, 2) if waits else (0, 1))
            self.assertEqual(result['settle']['waited_ms'], 250 if waits else 0)

    def test_strict_hit_reports_the_receiver_without_dispatching_the_tap(self):
        self.args.strict_hit = self.args.no_settle = True
        with mock.patch.object(F, 'live_session', return_value={}), \
                mock.patch.object(F, 'find_nodes', return_value=([self.covered], [self.covered, self.overlay])), \
                mock.patch.object(F.time, 'time', side_effect=[0, 3]), mock.patch.object(F, 'send_plan') as send:
            with self.assertRaises(F.Fail) as result:
                F.cmd_tap_label(self.args)
        send.assert_not_called()
        self.assertEqual(result.exception.extra['covered_by'][0]['cls'], 'SheetBackdrop')


    def test_unique_rejects_duplicate_before_hit_ranking(self) -> None:
        self.args.unique = True
        matches = [self.covered, self.switch]
        with (mock.patch.object(F, 'live_session', return_value={}),
              mock.patch.object(F, 'find_nodes', return_value=(matches, matches)),
              mock.patch.object(F, 'send_plan') as send):
            for command in (F.cmd_find, F.cmd_tap_label):
                with self.assertRaises(F.Fail) as result:
                    command(self.args)
                self.assertEqual(result.exception.kind, 'ambiguous')
                self.assertEqual(result.exception.extra['count'], 2)
        send.assert_not_called()

    def test_unique_refuses_covered_match_even_when_unsafe_override_is_set(self) -> None:
        self.args.unique = self.args.no_settle = self.args.allow_occluded = True
        with (mock.patch.object(F, 'live_session', return_value={}),
              mock.patch.object(F, 'find_nodes', return_value=([self.covered], [self.covered, self.overlay])),
              mock.patch.object(F, 'send_plan') as send):
            with self.assertRaises(F.Fail) as result:
                F.cmd_tap_label(self.args)
        self.assertEqual(result.exception.kind, 'occluded')
        send.assert_not_called()

    def test_unique_refuses_changed_settled_match(self) -> None:
        self.args.unique = True
        with (mock.patch.object(F, 'live_session', return_value={}),
              mock.patch.object(F, 'find_nodes', side_effect=[([self.switch], [self.switch]), ([], [])]),
              mock.patch.object(F, 'watch_screen', return_value={'wall_ms': 300, 'settled': True}),
              mock.patch.object(F, 'send_plan') as send):
            with self.assertRaises(F.Fail) as result:
                F.cmd_tap_label(self.args)
        self.assertEqual(result.exception.kind, 'selection-changed')
        send.assert_not_called()


class StatusBarCoverage(unittest.TestCase):
    def tap(self, orientation: int, visible: bool, profile: dict[str, Any], node: dict[str, Any]) -> list[float]:
        node = {'label': 'Go', 'cls': 'UIButton', 'button': True, 'vis': True, **node}
        tree = {'windows': [{'hidden': not visible, 'alpha': 1, 'cls': 'FSBBandWindow'}]}
        args = argparse.Namespace(label='Go', wait=0, index=None, hold=80, no_settle=True, unique=True)
        with (mock.patch.object(F, 'live_session', return_value={}),
              mock.patch.object(F, 'find_nodes', return_value=([node], [node])),
              mock.patch.object(F, 'get_tree', return_value=tree),
              mock.patch.object(F, 'scene_orientation', return_value=orientation),
              mock.patch.object(F, 'screen_size', return_value=tuple(profile['screen']['points'])),
              mock.patch.object(F, 'session_device_type', return_value={'id': profile['id']}),
              mock.patch.object(F.DEV, 'resolve_type', return_value=profile),
              mock.patch.object(F, 'plan_tap', side_effect=lambda *point: point),
              mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as send):
            result = F.cmd_tap_label(args)
        self.assertTrue(result['ok'])
        self.assertEqual(send.call_args.args[1], (*result['tap'], 80))
        return result['tap']

    def test_portrait_landscape_and_hidden_status_bar(self) -> None:
        phone = F.DEV.resolve_type('iphone-17', devices=F._devices_dir())
        node = {'f': [100, 30, 80, 32], 'c': [140, 46]}
        self.assertEqual(self.tap(1, True, phone, node), [140, 58])
        self.assertEqual(self.tap(3, True, phone, node), [140, 46])
        self.assertEqual(self.tap(1, False, phone, node), [140, 46])

    def test_ipad_uses_its_profile_band(self) -> None:
        tablet = {'id': 'ipad-fixture', 'screen': {'points': [820, 1180]}, 'chrome': {'status_bar_height': 24}}
        node = {'f': [100, 12, 80, 20], 'c': [140, 22]}
        self.assertEqual(self.tap(1, True, tablet, node), [140, 28])

    def test_hittable_node_inside_visible_band_can_still_be_tapped(self) -> None:
        phone = F.DEV.resolve_type('iphone-17', devices=F._devices_dir())
        node = {'f': [100, 18, 80, 26], 'c': [140, 31]}
        with self.assertRaises(F.Fail) as refused:
            self.tap(1, True, phone, node)
        self.assertEqual(refused.exception.kind, 'occluded')
        self.assertEqual(self.tap(1, True, phone, {**node, 'hit': True}), [140, 37.5])


if __name__ == '__main__':
    unittest.main()
