"""Item 4 (agent-loop lane): deterministic `locate` (label folding, role words, position words, next-to, ordinals)
and exact ambiguity rule (resolved iff best >= 0.8 and best - runner_up >= 0.2; acts on nothing when ambiguous)."""
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_locate as LOC
import frostline_look as LK


def _load(name):
    spec = importlib.util.spec_from_file_location('fl_loc_' + name, TOOLS / (name + '.py'))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


F = _load('frostline_core')


NODES = [
    {'i': 0, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Back', 'c': [38.0, 84.0], 'f': [16.0, 62.0, 44.0, 44.0], 'vis': True},
    # Unlabeled top-right icon button
    {'i': 1, 'p': -1, 'cls': 'UIButton', 'button': True, 'c': [368.0, 84.0], 'f': [346.0, 62.0, 44.0, 44.0], 'vis': True},
    # Accented + punctuated button
    {'i': 2, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Café — Résumé!', 'c': [201.0, 150.0], 'f': [40.0, 128.0, 322.0, 44.0], 'vis': True},
    # Fields
    {'i': 3, 'p': -1, 'cls': 'UILabel', 'label': 'Email', 'c': [60.0, 220.0], 'f': [20.0, 210.0, 80.0, 20.0], 'vis': True},
    {'i': 4, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Username', 'c': [230.0, 220.0], 'f': [120.0, 200.0, 220.0, 40.0], 'vis': True},
    {'i': 5, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Work email', 'c': [201.0, 280.0], 'f': [20.0, 260.0, 362.0, 40.0], 'vis': True},
    # Duplicate buttons (for ambiguity & ordinal tests)
    {'i': 6, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Add', 'c': [100.0, 400.0], 'f': [40.0, 378.0, 120.0, 44.0], 'vis': True},
    {'i': 7, 'p': -1, 'cls': 'UIButton', 'button': True, 'label': 'Add', 'c': [300.0, 400.0], 'f': [240.0, 378.0, 120.0, 44.0], 'vis': True},
    # Text "Past" AND tab "Past" (role word disambiguates!)
    {'i': 8, 'p': -1, 'cls': 'UILabel', 'label': 'Past', 'c': [80.0, 520.0], 'f': [20.0, 508.0, 120.0, 24.0], 'vis': True},
    {'i': 9, 'p': -1, 'cls': '_UITabButton', 'button': True, 'label': 'Upcoming', 'c': [100.0, 822.0], 'f': [53.0, 795.0, 94.0, 54.0], 'vis': True},
    {'i': 10, 'p': -1, 'cls': '_UITabButton', 'button': True, 'label': 'Past', 'c': [201.0, 822.0], 'f': [154.0, 795.0, 94.0, 54.0], 'vis': True},
    {'i': 11, 'p': -1, 'cls': 'UISwitch', 'button': True, 'label': 'Notifications', 'c': [340.0, 600.0], 'f': [315.0, 585.0, 50.0, 30.0], 'vis': True},
]


from frostline_commands import tap  # noqa: E402
from frostline_commands.specs import TAP as TAP_SPEC  # noqa: E402


class DeterministicLocate(unittest.TestCase):
    def setUp(self):
        self.rows = LK.rows_of(NODES, 402, 874, gen=1)

    def test_exact_folded_accent_and_punctuation(self):
        res = LOC.locate(self.rows, 'cafe resume', gen=1)
        self.assertTrue(res['resolved'], res)
        self.assertFalse(res['ambiguous'])
        self.assertEqual(res['match']['label'], 'Café — Résumé!')
        self.assertEqual(res['match']['score'], 1.0)
        self.assertLessEqual(len(res['candidates']), 5)

    def test_role_word_disambiguates_past_tab_from_past_text(self):
        res = LOC.locate(self.rows, 'the past tab', gen=1)
        self.assertTrue(res['resolved'], res)
        self.assertEqual(res['match']['role'], 'tab')
        self.assertEqual(res['match']['label'], 'Past')
        self.assertGreaterEqual(res['match']['score'], 0.8)
        lead = res['candidates'][0]['score'] - res['candidates'][1]['score']
        self.assertGreaterEqual(lead, 0.2)

    def test_position_and_icon_finds_unlabeled_top_right_button(self):
        res = LOC.locate(self.rows, 'top right icon', gen=1)
        self.assertTrue(res['resolved'], res)
        self.assertEqual(res['match']['c'], [368.0, 84.0])
        self.assertIn('unlabeled', res['match'].get('desc', ''))

    def test_next_to_anchor_and_below_anchor(self):
        res = LOC.locate(self.rows, 'field next to Email', gen=1)
        self.assertTrue(res['resolved'], res)
        self.assertEqual(res['match']['label'], 'Username')

        res2 = LOC.locate(self.rows, 'field below Email', gen=1)
        self.assertTrue(res2['resolved'], res2)
        self.assertEqual(res2['match']['label'], 'Work email')

    def test_ordinals_pick_second_add_and_last_tab(self):
        # Plain "Add" is AMBIGUOUS because two buttons tie at 1.0!
        amb = LOC.locate(self.rows, 'Add', gen=1)
        self.assertFalse(amb['resolved'])
        self.assertTrue(amb['ambiguous'])
        self.assertIsNone(amb['match'])
        self.assertEqual(len([c for c in amb['candidates'] if c['label'] == 'Add']), 2)

        # "the second Add button" resolves cleanly to the right-side Add!
        res = LOC.locate(self.rows, 'the second Add button', gen=1)
        self.assertTrue(res['resolved'], res)
        self.assertEqual(res['match']['c'], [300.0, 400.0])

        # "the last tab" resolves to Past tab
        res_last = LOC.locate(self.rows, 'the last tab', gen=1)
        self.assertTrue(res_last['resolved'], res_last)
        self.assertEqual(res_last['match']['label'], 'Past')

    def test_ambiguity_rule_thresholds_exact(self):
        # No match -> ambiguous, resolved=False
        none_res = LOC.locate(self.rows, 'nonexistent widget xyz', gen=1)
        self.assertFalse(none_res['resolved'])
        self.assertTrue(none_res['ambiguous'])
        self.assertEqual(none_res['candidates'], [])

        # Weak match (< 0.8) -> ambiguous even with no runner-up
        weak = LOC.locate(self.rows, 'work email address extra words here', gen=1)
        self.assertFalse(weak['resolved'])
        self.assertTrue(weak['ambiguous'])

    def test_colocated_uikit_twin_resolves_while_distinct_duplicate_stays_ambiguous(self):
        # Twin nodes at the same physical tap centre (0.2 pt apart, as T3Code's Address UITextField + placeholder)
        twin_rows = LK.rows_of([
            {'i': 0, 'p': -1, 'cls': 'UILabel', 'label': 'Address', 'c': [66.0, 442.7], 'f': [16.0, 430.0, 100.0, 25.0], 'vis': True},
            {'i': 1, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Address', 'c': [241.2, 442.7], 'f': [126.0, 422.0, 230.0, 40.0], 'vis': True},
            {'i': 2, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': '192.168.1.100:3773', 'c': [241.2, 442.5], 'f': [126.0, 422.0, 230.0, 40.0], 'vis': True},
            {'i': 3, 'p': -1, 'cls': 'UITextField', 'field': True, 'label': 'Code', 'c': [241.2, 489.3], 'f': [126.0, 470.0, 230.0, 40.0], 'vis': True},
        ], 402, 874, gen=1)
        res = LOC.locate(twin_rows, 'field next to Address', gen=1)
        self.assertTrue(res['resolved'], res)
        self.assertEqual(res['match']['c'][0], 241.2)


class CliLocate(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.TemporaryDirectory()
        self.addCleanup(self.td.cleanup)
        self.s = {'id': 'sess-loc', 'state': 'ready', 'run': self.td.name}
        patcher = mock.patch.object(F, 'STATE', Path(self.td.name))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tap_locate_acts_on_resolved_and_refuses_ambiguous(self):
        p = F.parser()
        a_amb = p.parse_args(['tap', '--locate', 'Add'])
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'send_plan') as sp:
            with self.assertRaises(F.Fail) as ctx:
                TAP_SPEC.handler(TAP_SPEC.bind(a_amb), F.CommandHost(vars(F)))
            self.assertEqual(ctx.exception.kind, 'ambiguous')
            self.assertTrue(ctx.exception.extra['ambiguous'])
            self.assertFalse(ctx.exception.extra['resolved'])
            sp.assert_not_called()   # MUST ACT ON NOTHING!

        a_ok = p.parse_args(['tap', '--locate', 'the past tab'])
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'send_plan', return_value=(1, {'status': 'done'})) as sp:
            out = TAP_SPEC.handler(TAP_SPEC.bind(a_ok), F.CommandHost(vars(F)))
            self.assertTrue(out['ok'])
            self.assertEqual((out['x'], out['y']), (201.0, 822.0))
            located = out['located']
            assert isinstance(located, dict)
            self.assertEqual(located['label'], 'Past')
            sp.assert_called_once()

    def test_type_locate_refuses_ambiguous_and_types_into_resolved_field(self):
        p = F.parser()
        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1):
            with self.assertRaises(F.Fail) as ctx:
                F.cmd_type(p.parse_args(['type', '--locate', 'Add', 'hello']))
            self.assertEqual(ctx.exception.kind, 'ambiguous')

        with mock.patch.object(F, 'live_session', return_value=self.s), \
             mock.patch.object(F, 'get_tree', return_value={'nodes': NODES}), \
             mock.patch.object(F, 'scene_orientation', return_value=1), \
             mock.patch.object(F, 'text_cmd', return_value={'status': 'ok', 'still_first_responder': True}), \
             mock.patch.object(tap, 'tap_point', return_value={'ok': True}), \
             mock.patch.object(F, '_type_text', return_value={'ok': True, 'text': 'alice'}):
            out = F.cmd_type(p.parse_args(['type', '--locate', 'field next to Email', 'alice']))
            self.assertTrue(out['ok'])
            self.assertEqual(out['located']['label'], 'Username')



if __name__ == '__main__':
    unittest.main()
