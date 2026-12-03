import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS.parent))

import frostline_surprise as S


class Surprise(unittest.TestCase):
    def test_new_baseline_full_result_and_visual_change_full_result(self):
        def result(gen, pixels):
            return {'ok': True, 'settled': True, 'settle_ms': 250, 'gen': gen, 'rows': [{'label': 'full'}],
                    '_surprise': {'scope': 'same', 'tree': 'same', 'pixels': pixels,
                                  'pins': [{'ref': f'@e1~s{gen}', 'role': 'button', 'label': 'Next'}]}}

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, XDG_STATE_HOME=root):
            self.assertEqual(S.apply('/caller/project', 'step', True, result(1, 'pix1'))['rows'], [{'label': 'full'}])
            same = S.apply('/caller/project', 'step', True, result(2, 'pix1'))
            self.assertEqual(same['surprise'], 'as expected')
            self.assertEqual(same['rows'][0]['ref'], '@e1~s2')
            self.assertEqual(S.apply('/caller/project', 'step', True, result(3, None))['rows'], [{'label': 'full'}])
            self.assertEqual(S.apply('/caller/project', 'step', True, result(4, 'pix2'))['rows'], [{'label': 'full'}])

    def test_masks_cover_declared_rectangles_only(self):
        raw = bytearray(3 * 2 * 4)
        masks = [(1, 0, 1, 1)]
        pixel = S.pixels_digest(raw, 3, 2, masks)
        raw[4] = 1
        self.assertEqual(pixel, S.pixels_digest(raw, 3, 2, masks))
        raw[12] = 1
        self.assertNotEqual(pixel, S.pixels_digest(raw, 3, 2, masks))
        self.assertIsNone(S.pixels_digest(raw[:-1], 3, 2, masks))

    def test_requested_pin_is_included_even_if_other_controls_rank_first(self):
        rows = [{'ref': '@e1~s2', 'role': 'button', 'label': 'Changed', 'c': [10, 10]},
                {'ref': '@e2~s2', 'role': 'field', 'label': 'Next', 'c': [20, 40]}]
        config = {'keep': ['Next'], 'visual': False, 'masks': []}
        evidence = S.observe(rows, rows, {'appeared': rows[:1]}, config, 'tree', 'tap', 'app', None)
        self.assertEqual([p['label'] for p in evidence['pins']], ['Next', 'Changed'])
        config['keep'] = ['Missing']
        self.assertIsNone(S.observe(rows, rows, {}, config, 'tree', 'tap', 'app', None))

    def test_surprise_configuration_requests_the_settled_rows_it_needs(self):
        import frostline_core as F

        config = '--surprise-config={"visual":false,"masks":[],"keep":[]}'
        parser = F.parser()
        for argv in (['tap', '201', '310'], ['swipe', '22', '800', '24', '150'], ['gesture', 'pinch', '201', '310', '2']):
            with self.subTest(argv=argv):
                self.assertFalse(F.action_rows_requested(parser.parse_args(argv)))
                self.assertTrue(F.action_rows_requested(parser.parse_args(argv + [config])))

    def test_disqualified_actions_never_acknowledge_and_effect_is_kept(self):
        good_effect = {'screen_changed': True, 'tree_changed': True, 'covered': False, 'target_hittable': True}

        def make(gen, **overrides):
            base = {'ok': True, 'settled': True, 'settle_ms': 250, 'gen': gen, 'effect': dict(good_effect),
                    'rows': [{'label': 'full'}],
                    '_surprise': {'scope': 'same', 'tree': 'same', 'pixels': None,
                                  'pins': [{'ref': f'@e1~s{gen}', 'role': 'button', 'label': 'Next'}]}}
            base.update(overrides)
            return base

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, XDG_STATE_HOME=root):
            S.apply('/caller/project', 'step', False, make(1))
            ack = S.apply('/caller/project', 'step', False, make(2))
            self.assertEqual(ack['surprise'], 'as expected')
            self.assertEqual(ack['effect'], good_effect)
            for label, bad in (
                    ('ok-false', make(3, ok=False)),
                    ('no-effect', make(4, effect={'screen_changed': False, 'tree_changed': False, 'note': 'no effect'})),
                    ('covered', make(5, effect=dict(good_effect, covered=True, target_hittable=False))),
                    ('stale-screen', make(6, effect=dict(good_effect, screen_may_be_stale=True, note='Screen may be stale'))),
                    ('failed-submit', make(7, submit={'ok': False, 'error': 'timeout'})),
                    ('submit-false', make(8, submit=False)),
                    ('submit-note', make(9, submit={'key': 'return', 'ok': True, 'note': 'no return key on keyboard'})),
                    ('type-warning', make(10, warning='no focused text input')),
                    ('check-unverified', make(11, check='unverified: the tree could not be read after typing'))):
                with self.subTest(case=label):
                    got = S.apply('/caller/project', 'step', False, bad)
                    self.assertNotIn('surprise', got)
                    for key in ('submit', 'warning', 'check'):
                        if key in bad:
                            self.assertEqual(got[key], bad[key])

    def test_mismatch_does_not_overwrite_baseline(self):
        def make(gen, tree):
            return {'ok': True, 'settled': True, 'settle_ms': 200, 'gen': gen,
                    'effect': {'screen_changed': True, 'tree_changed': True},
                    'rows': [{'label': 'full'}],
                    '_surprise': {'scope': 'same', 'tree': tree, 'pixels': None,
                                  'pins': [{'ref': f'@e1~s{gen}', 'role': 'button', 'label': 'Next'}]}}

        with tempfile.TemporaryDirectory() as root, patch.dict(os.environ, XDG_STATE_HOME=root):
            self.assertNotIn('surprise', S.apply('/caller/project', 'step', False, make(1, 'good')))
            self.assertNotIn('surprise', S.apply('/caller/project', 'step', False, make(2, 'broken')))
            self.assertNotIn('surprise', S.apply('/caller/project', 'step', False, make(3, 'broken')),
                             'repeating a broken screen must not match because the mismatch did not overwrite baseline.json')
            self.assertEqual(S.apply('/caller/project', 'step', False, make(4, 'good'))['surprise'], 'as expected')

    def test_only_hashes_unfiltered_rows_and_leading_device_is_configured(self):
        buttons = [{'ref': '@e1~s2', 'role': 'button', 'label': 'Pay', 'c': [20, 20]}]
        full_ok = buttons + [{'role': 'text', 'label': 'Ready', 'c': [20, 60]}]
        full_err = buttons + [{'role': 'text', 'label': 'Payment failed', 'c': [20, 60]}]
        cfg = {'keep': [], 'visual': False, 'masks': []}
        ev1 = S.observe(full_ok, buttons, {}, cfg, 'scr', 'tap', ['d1', 'buttons'], None, full_after=full_ok)
        ev2 = S.observe(full_ok, buttons, {}, cfg, 'scr', 'tap', ['d1', 'buttons'], None, full_after=full_err)
        self.assertNotEqual(ev1['tree'], ev2['tree'], 'unfiltered rows must catch an added text error under --only')
        self.assertTrue(S.configured(['--device', 'd1', 'tap', '10', '20', '--surprise-key', 'k']))
        self.assertTrue(S.configured(['--device=d1', 'tap', '10', '20', '--surprise-key=k']))
