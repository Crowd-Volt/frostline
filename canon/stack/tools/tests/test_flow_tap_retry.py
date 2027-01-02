"""tapOn retryTapIfNoChange (Maestro default true): one more tap only when nothing changed. Mocked device."""
import unittest
from pathlib import Path
from unittest.mock import patch
from _scratch import scratch_dir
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
    def run_tap(self, frames, trees, arg=None, cpu: list | None = None):
        taps = []
        frames, trees, cpu = list(frames), list(trees), list(cpu or [])
        with patch.object(F, '_app_cpu_wait', side_effect=lambda s: cpu.pop(0) if cpu else None), \
             patch.object(F.time, 'sleep'), \
             patch.object(F, 'flow_find', side_effect=lambda s, sel, t, *top: (btn(), trees[0])), \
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

    def test_a_starved_app_is_waited_for_then_retried(self) -> None:
        # reliability 12-16: the app's cgroup waited for a CPU 90% of the tap's settle; a 0.25 s step later it had its CPU
        same = [btn()]
        out, taps = self.run_tap([frame(), frame()], [same, same], cpu=[(0.0, 0), (1.0, 900_000), (1.25, 910_000)])
        self.assertEqual(len(taps), 2)
        self.assertTrue(out['retried'])
        self.assertFalse(out['starved']['gave_up'])

    def test_an_app_starved_throughout_is_never_tapped_twice(self) -> None:
        # lab 6, 16 flows at once: the first tap had worked, the app drew it later; a retry hit the next screen
        same = [btn()]
        cpu = [(0.0, 0)] + [(1.0 + k / 4, 900_000 + k * 250_000) for k in range(16)]
        out, taps = self.run_tap([frame(), frame()], [same, same], cpu=cpu)
        self.assertEqual(len(taps), 1)
        self.assertNotIn('retried', out)
        self.assertTrue(out['starved']['gave_up'])

    def test_an_app_with_its_cpu_is_judged_at_once(self) -> None:
        same = [btn()]
        out, taps = self.run_tap([frame(), frame()], [same, same], cpu=[(0.0, 0), (1.0, 50_000)])
        self.assertEqual(len(taps), 2)
        self.assertNotIn('starved', out)

    def test_opt_out(self):
        same = [btn()]
        out, taps = self.run_tap([frame(), frame()], [same, same], {'text': 'Text me a code', 'retryTapIfNoChange': False})
        self.assertEqual(len(taps), 1)

    def test_repeated_taps_go_in_one_plan_and_are_never_sent_again(self) -> None:
        same = [btn()]
        for arg, taps, apart in (({'repeat': 3}, 3, 60), ({'repeat': 2, 'delay': 500}, 2, 460), ({'repeat': '2', 'delay': 0}, 2, 40)):
            with self.subTest(arg=arg):
                out, plans = self.run_tap([frame(), frame()], [same, same], {'text': 'Text me a code', **arg})
                self.assertEqual(plans, [[F.step(F.STEP_DOWN, 252, 526, 40), F.step(F.STEP_UP, 252, 526, apart)] * taps])
                self.assertNotIn('retried', out)


class TakenOptions(unittest.TestCase):
    """what the table of commands names is taken: the check of the selector refused all of it"""

    def read(self, step: str) -> dict:
        flow = Path(scratch_dir(self.addCleanup)) / 'flow.yaml'
        flow.write_text('appId: a.b\n---\n- ' + step + '\n')
        return F.flow_load(flow)[1][0]

    def test_a_tap_takes_what_the_table_says(self) -> None:
        for cmd in ('tapOn', 'longPressOn', 'doubleTapOn'):
            for key in sorted(F.COMMAND_KEYS[cmd] - F.SELECTOR_KEYS):
                value = {'waitToSettleTimeoutMs': 500, 'repeat': 2, 'delay': 300}.get(key, True)
                with self.subTest(cmd=cmd, key=key):
                    self.assertEqual(self.read(f'{cmd}: {{text: A, {key}: {str(value).lower()}}}')['arg'][key], value)

    def test_others_do_not_and_numbers_are_checked(self) -> None:
        for step in ('assertVisible: {text: A, repeat: 2}', 'longPressOn: {text: A, repeat: 2}', 'tapOn: {text: A, below: {text: B, delay: 1}}',
                     'tapOn: {text: A, repeat: 0}', 'tapOn: {text: A, repeat: many}', 'tapOn: {text: A, delay: -1}', 'tapOn: {text: A, repeat: 1000}'):
            with self.subTest(step=step), self.assertRaises(F.FlowSpecError):
                self.read(step)

    def test_erase_text_alone_erases_fifty(self) -> None:
        sent: list = []
        with patch.object(F, 'text_cmd', return_value={}), patch.object(F, 'send_plan', side_effect=lambda s, plan, **k: sent.append(plan)):
            for step in ('eraseText', 'eraseText: 3', 'eraseText: {charactersToErase: 4}'):
                F.flow_step({}, self.read(step), Path('/tmp'), {'session': {'device': 't'}})
        self.assertEqual([len(p) for p in sent], [len(F.plan_keys([F.KEYS['backspace']] * n, gap_ms=25)) for n in (50, 3, 4)])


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
