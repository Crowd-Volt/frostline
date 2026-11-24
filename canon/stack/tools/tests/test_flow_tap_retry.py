"""tapOn retryTapIfNoChange (Maestro default true): one more tap only when nothing changed. Mocked device."""
import unittest
from pathlib import Path
from unittest.mock import patch
from test_flow_maestro import F
from _activity import Sequence


def btn(label='Text me a code'):
    return dict(i=1, label=label, f=[118, 498, 268, 56], c=[252, 526], vis=True, button=True)


def frame(*boxes):
    """r7: the screen as the activity record sees it: a state per frame; a box drawn is one update damaging that box"""
    if not boxes:
        return 'still'
    x0, y0, x1, y1 = boxes[-1]
    return (('frame', *boxes), (x0, y0, x1 - x0, y1 - y0))


class TapRetry(unittest.TestCase):
    def run_tap(self, frames, trees, arg=None):
        taps = []
        frames, trees = list(frames), list(trees)
        with patch.object(F, 'flow_find', side_effect=lambda s, sel, t: (btn(), trees[0])), \
             patch.object(F, 'get_tree', side_effect=lambda s: {'nodes': trees[-1]}), \
             patch.object(F, 'screen_activity', side_effect=Sequence(frames).read), \
             patch.object(F, 'screen_size', return_value=(402, 874)), \
             patch.object(F, 'flow_frame', side_effect=AssertionError('the tap retry read pixels')), \
             patch.object(F, 'send_plan', side_effect=lambda s, plan, **k: taps.append(plan)), \
             patch.object(F, 'flow_settle', return_value=True), patch.object(F, 'plan_tap', side_effect=lambda x, y, **k: (x, y)), \
             patch.object(F, '_ready_to_tap', return_value={'waited': False}):
            out = F.flow_step({}, {'cmd': 'tapOn', 'arg': arg or {'text': 'Text me a code'}}, Path('/tmp'), {'session': {'device': 't'}})
        return out, taps

    def test_no_change_taps_once_more(self):
        same = [btn()]
        out, taps = self.run_tap([frame(), frame()], [same, same])
        self.assertEqual(len(taps), 2)
        self.assertTrue(out['retried'])

    def test_blinking_caret_is_still_no_change(self):
        same = [btn()]
        out, taps = self.run_tap([frame(), frame((85, 300, 87, 324))], [same, same])
        self.assertEqual(len(taps), 2)

    def test_pixel_or_tree_change_means_no_retry(self):
        same = [btn()]
        out, taps = self.run_tap([frame(), frame((20, 400, 60, 440))], [same, same])   # a checkbox redraw
        self.assertEqual(len(taps), 1)
        self.assertNotIn('retried', out)
        out, taps = self.run_tap([frame(), frame()], [same, [btn(), dict(btn('Confirm'), i=2, f=[0, 0, 10, 10])]])
        self.assertEqual(len(taps), 1)

    def test_opt_out(self):
        same = [btn()]
        out, taps = self.run_tap([frame(), frame()], [same, same], {'text': 'Text me a code', 'retryTapIfNoChange': False})
        self.assertEqual(len(taps), 1)


class EnabledViaTraits(unittest.TestCase):
    def test_trait_read_only_for_unmarked_nodes_with_diag_verbs(self):
        calls = []
        def fake(s, verb, arg, timeout=0):
            calls.append(arg)
            return {'lines': [{'result': '(long) %d' % (256 if arg == 'N:1 accessibilityTraits' else 1)}]}
        diag = {'variant': 'diagverbs'}
        with patch.object(F, 'text_cmd', side_effect=fake):
            self.assertIs(F._node_disabled(diag, dict(btn(), i=1)), True)
            self.assertIs(F._node_disabled(diag, dict(btn(), i=2)), False)
            self.assertIs(F._node_disabled(diag, dict(btn(), disabled=True)), True)
            self.assertIsNone(F._node_disabled({'variant': ''}, dict(btn(), i=1)))
            hits = [dict(btn(), i=1), dict(btn(), i=2)]
            self.assertEqual([h['i'] for h in F._enabled_hits(diag, hits, {'enabled': True})], [2])
            self.assertEqual(len(F._enabled_hits(diag, hits, {'enabled': False})), 2)
        self.assertEqual(calls, ['N:1 accessibilityTraits', 'N:2 accessibilityTraits', 'N:1 accessibilityTraits', 'N:2 accessibilityTraits'])


if __name__ == '__main__':
    unittest.main()
