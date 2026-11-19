"""DJ trace audit 2026-11-18, section 4 row 12. The founder's agent called
    wait_for {label: "Development Build", gone: true, timeout: 180}   (then 150, then 120)
and got, each time,
    ok:false, error:timeout, "'Development Build' is still on screen after 180.0 s",
    next: frostline wait-for "Development Build" --gone --timeout 360   (longer), or frostline screenshot to see why
while the dev launcher's alert "Error loading app" / "Failed to connect to http://127.0.0.1:18471" was on screen: 6.5 minutes.
These tests fail on that code: the wait must stop for the alert, say what it reads, and never suggest a longer wait."""
import argparse
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
_state = tempfile.TemporaryDirectory()
os.environ.setdefault('FROSTLINE_STATE', _state.name)
spec = importlib.util.spec_from_file_location('fl_wff', HERE / 'frostline.py')
fl = importlib.util.module_from_spec(spec)
sys.argv = ['frostline']
spec.loader.exec_module(fl)
mspec = importlib.util.spec_from_file_location('fl_wff_mcp', HERE / 'frostline_mcp.py')
mcp = importlib.util.module_from_spec(mspec)
mspec.loader.exec_module(mcp)

TRACE_NEXT = 'frostline wait-for "Development Build" --gone --timeout 360   (longer), or frostline screenshot to see why'
TITLE, WHY = 'Error loading app', 'Failed to connect to http://127.0.0.1:18471'


def launcher(alert=None, sheet=None):
    """the dev launcher's screen as the labelled tree and as the tree of every view; alert = an alert on top, sheet = the
    same words in plain labels (no alert class)"""
    lab = [{'i': 0, 'p': -1, 'cls': 'UILabel', 'label': 'Development Build', 'vis': True, 'c': [200, 80], 'f': [0, 60, 402, 40]},
           {'i': 1, 'p': -1, 'cls': 'UITextField', 'label': 'Enter URL manually', 'vis': True, 'c': [200, 297], 'f': [20, 280, 362, 34]}]
    full = [dict(n) for n in lab]
    if alert:
        full += [{'i': 2, 'p': -1, 'cls': '_UIAlertControllerView', 'vis': True, 'c': [201, 437], 'f': [66, 360, 270, 150]},
                 {'i': 3, 'p': 2, 'cls': 'UILabel', 'label': alert[0], 'vis': True, 'c': [201, 390], 'f': [82, 380, 238, 20]},
                 {'i': 4, 'p': 2, 'cls': 'UILabel', 'label': alert[1], 'vis': True, 'c': [201, 420], 'f': [82, 404, 238, 32]},
                 {'i': 5, 'p': 2, 'cls': '_UIAlertControllerActionView', 'label': 'OK', 'button': True, 'vis': True, 'c': [201, 488], 'f': [66, 466, 270, 44]}]
        # the labelled tree: the same labelled rows, parents not listed
        lab += [{'i': 2, 'p': -1, 'cls': 'UILabel', 'label': alert[0], 'vis': True, 'c': [201, 390], 'f': [82, 380, 238, 20]},
                {'i': 3, 'p': -1, 'cls': 'UILabel', 'label': alert[1], 'vis': True, 'c': [201, 420], 'f': [82, 404, 238, 32]},
                {'i': 4, 'p': -1, 'cls': '_UIAlertControllerActionView', 'label': 'OK', 'button': True, 'vis': True, 'c': [201, 488], 'f': [66, 466, 270, 44]}]
    if sheet:
        rows = [{'i': 2, 'p': -1, 'cls': 'RCTTextView', 'label': sheet[0], 'vis': True, 'c': [201, 390], 'f': [82, 380, 238, 20]},
                {'i': 3, 'p': -1, 'cls': 'RCTTextView', 'label': sheet[1], 'vis': True, 'c': [201, 420], 'f': [82, 404, 238, 32]}]
        lab += rows
        full += [dict(r) for r in rows]
    return lab, full


class Dev:
    """a fake device with a clock; `at` seconds after the start the screen becomes `then`"""

    def __init__(self, first, then=None, at=None):
        self.t, self.count, self.reads = 100.0, 7, 0
        self.first, self.then, self.at = first, then, (100.0 + at if at is not None else None)

    def clock(self):
        return self.t

    def sleep(self, d):
        before = self.t
        self.t += d
        if self.at is not None and before < self.at <= self.t:
            self.count += 1

    def screen(self):
        return self.then if (self.at is not None and self.t >= self.at) else self.first

    def tree(self):
        self.reads += 1
        return {'status': 'ok', 'run_ms': 40.0, 'nodes': [dict(n) for n in self.screen()[0]]}

    def full(self, s, all_nodes=False, **k):
        return {'status': 'ok', 'nodes': [dict(n) for n in self.screen()[1]]}

    def frame(self, s):
        return b"stable frame".rjust(fl.STATUS_ROWS * fl.ROW + 20)

    def run(self, **kw):
        real = fl.TreeWait

        def make(s, period=0.25):
            return real(s, period, read=self.tree, count=lambda: self.count, clock=self.clock, sleep=self.sleep)
        a = argparse.Namespace(**dict(dict(label='Development Build', contains=False, gone=True, timeout=180.0, fail_if=None,
                                           ignore_alerts=False), **kw))
        with mock.patch.object(fl, 'live_session', return_value={}), mock.patch.object(fl, 'session_time_scale', return_value=1), \
                mock.patch.object(fl, 'TreeWait', make), mock.patch.object(fl.time, 'time', self.clock), \
                mock.patch.object(fl, 'get_tree', self.full), mock.patch.object(fl, 'frame_bytes', self.frame), mock.patch.object(fl, 'scene_orientation', return_value=1):
            return fl.cmd_wait_for(a)


class TraceRow12(unittest.TestCase):
    def test_the_wait_stops_for_the_error_alert_instead_of_waiting_180_s(self):
        dev = Dev(launcher(), launcher(alert=(TITLE, WHY)), at=12.0)
        with self.assertRaises(fl.Fail) as e:
            dev.run()
        x = e.exception
        self.assertEqual(x.kind, 'expectation')
        self.assertLess(dev.t - 100.0, 12.0 + 1.0)   # the trace: 181 s
        self.assertIn(TITLE, x.message)
        self.assertIn(WHY, x.message)
        self.assertTrue(x.extra['stopped_early'])
        self.assertEqual(x.extra['alerts'][-1]['buttons'], ['OK'])
        self.assertEqual(x.extra['alerts'][-1]['text'], [TITLE, WHY])
        self.assertIn('tap-label "OK"', x.extra['next'])
        self.assertNotIn('(longer)', x.extra['next'])
        self.assertNotIn('--timeout 360', x.extra['next'])
        self.assertNotEqual(x.extra['next'], TRACE_NEXT)

    def test_an_error_alert_already_visible_stops_the_wait(self):
        dev = Dev(launcher(alert=(TITLE, WHY)))   # the second and third waits of the trace began under the alert
        with self.assertRaises(fl.Fail) as e:
            dev.run(timeout=150.0)
        x = e.exception
        self.assertEqual(x.kind, 'expectation')
        self.assertTrue(x.extra['stopped_early'])
        self.assertLess(dev.t - 100.0, 1)
        self.assertIn(WHY, x.message)
        self.assertNotIn('(longer)', x.extra['next'])
        self.assertIn('cannot help', x.extra['next'])

    def test_fail_if_ends_the_wait_at_the_first_read_that_shows_the_label(self):
        dev = Dev(launcher(alert=(TITLE, WHY)))
        with self.assertRaises(fl.Fail) as e:
            dev.run(fail_if=['error loading'])
        x = e.exception
        self.assertEqual((x.kind, x.extra['failed_on'], x.extra['fail_if']), ('expectation', TITLE, 'error loading'))
        self.assertLess(dev.t - 100.0, 1.0)
        self.assertEqual(fl.EXIT[x.kind], 16)

    def test_builtin_error_text_without_an_alert_class_stops_immediately(self):
        dev = Dev(launcher(), launcher(sheet=(TITLE, WHY)), at=5.0)
        with self.assertRaises(fl.Fail) as e:
            dev.run(timeout=20.0)
        x = e.exception
        self.assertEqual(x.kind, 'expectation')
        self.assertLess(dev.t - 100.0, 6)
        self.assertIn(TITLE, x.message)
        self.assertEqual(x.extra['appeared'][0]['label'], TITLE)
        self.assertAlmostEqual(x.extra['appeared'][0]['after_s'], 5.0, delta=2.5)
        self.assertNotIn('(longer)', x.extra['next'])

    def test_ignore_alerts_waits_the_whole_timeout_and_still_names_the_alert(self):
        dev = Dev(launcher(), launcher(alert=(TITLE, WHY)), at=2.0)
        with self.assertRaises(fl.Fail) as e:
            dev.run(timeout=30.0, ignore_alerts=True)
        self.assertEqual(e.exception.kind, 'timeout')
        self.assertGreaterEqual(dev.t - 100.0, 30.0)
        self.assertIn(TITLE, e.exception.message)

    def test_an_alert_without_error_words_stops_the_wait(self):
        dev = Dev(launcher(), launcher(alert=('Allow notifications?', 'You can change this later')), at=2.0)
        with self.assertRaises(fl.Fail) as e:
            dev.run(timeout=30.0)
        self.assertEqual(e.exception.kind, 'expectation')
        self.assertLess(dev.t - 100.0, 3)
        self.assertIn('Allow notifications?', e.exception.message)

    def test_a_plain_timeout_with_nothing_new_on_screen_keeps_the_old_next(self):
        dev = Dev(launcher())
        with self.assertRaises(fl.Fail) as e:
            dev.run()
        self.assertEqual(e.exception.message, "'Development Build' is still on screen after 180.0 s")   # the trace's line
        self.assertEqual(e.exception.extra['next'], TRACE_NEXT)
        self.assertNotIn('alerts', e.exception.extra)

    def test_positive_timeout_names_a_visible_label_extension(self):
        node = {'i': 0, 'label': 'Big bundle r18 edit3', 'vis': True, 'c': [200, 90]}
        hidden = dict(node, i=1, label='Big bundle r18 edit1', vis=False)
        secure = dict(node, i=2, label='Big bundle r18 private', secure=True)
        tree = [node, hidden, secure]
        with self.assertRaises(fl.Fail) as failure:
            Dev((tree, tree)).run(label='Big bundle r18', gone=False, timeout=2.0)
        error = failure.exception
        self.assertEqual(error.kind, 'timeout')
        self.assertEqual(error.extra['near_matches'], ['Big bundle r18 edit3'])
        self.assertIn('Did you mean', error.message)
        self.assertEqual(error.extra['next'], 'frostline wait-for "Big bundle r18" --contains')

    def test_mcp_keeps_hints_and_builds_a_callable_retry(self):
        raw = {'ok': False, 'error': 'timeout', 'near_matches': ['Big bundle r18 edit3'],
               'next': 'frostline wait-for "Big bundle r18" --contains'}
        response = json.loads(mcp.shape_result('wait_for', {'device': 'tool-test'}, json.dumps(raw), 5))
        self.assertEqual(response['near_matches'], raw['near_matches'])
        self.assertEqual(response['next'], {'tool': 'cli', 'arguments': {
            'argv': ['wait-for', 'Big bundle r18', '--contains'], 'device': 'tool-test'}})

    def test_still_screen_names_the_visible_spelling_without_matching_it(self):
        node = {'i': 0, 'label': 'Development Build', 'vis': True, 'c': [200, 90]}
        with self.assertRaises(fl.Fail) as failure:
            Dev(([node], [node])).run(label='Developement Build', gone=False, timeout=30.0)
        error = failure.exception
        self.assertTrue(error.extra['stopped_early'])
        self.assertEqual(error.extra['near_matches'], ['Development Build'])
        self.assertEqual(error.extra['next'], 'frostline wait-for "Development Build"')

    def test_gone_distinguishes_initial_absence_from_a_seen_transition(self):
        absent = ([], [])
        initial = Dev(absent).run()
        self.assertFalse(initial['seen'])
        self.assertIn('never seen', initial['note'])
        waiting = Dev(absent)
        with self.assertRaises(fl.Fail) as failure:
            waiting.run(appear_within='2s')
        self.assertEqual(failure.exception.kind, 'timeout')
        self.assertIn('did not appear', failure.exception.message)

    def test_gone_checks_for_the_busy_label_before_disappearance(self):
        # Masked DJ seq 255: the first probe was before the Boogieing indicator appeared.
        absent = ([], [])
        busy = launcher(sheet=('Boogieing', 'Checking prices'))
        dev = Dev(absent, busy, at=1)
        first_transition = dev.screen
        dev.screen = lambda: absent if dev.t >= 104 else first_transition()
        result = dev.run(label='Boogieing', appear_within=3, timeout=8)
        self.assertTrue(result['seen'])
        self.assertGreaterEqual(dev.t - 100, 4)

    def test_a_gone_wait_cannot_succeed_behind_a_known_error(self):
        gone = ([n for n in launcher(alert=(TITLE, WHY))[0] if n['label'] != 'Development Build'], [])
        dev = Dev(launcher(), gone, at=1.0)
        with self.assertRaises(fl.Fail) as err:
            dev.run()
        self.assertEqual(err.exception.extra['failed_on'], TITLE)


    def test_still_home_feed_stops_buy_now_wait_with_visible_labels(self):
        # Masked DJ seq 547: “Buy now” never appeared on this feed.
        screen = launcher(sheet=('This weekend', 'Time Warp NYC'))
        dev = Dev(screen)
        with self.assertRaises(fl.Fail) as err:
            dev.run(label='Buy now', timeout=60, gone=False)
        self.assertEqual(err.exception.kind, 'expectation')
        self.assertIn('Time Warp NYC', err.exception.extra['visible'])
        self.assertGreaterEqual(dev.t - 100, 10)
        self.assertLess(dev.t - 100, 12)

    def test_feed_error_stops_message_wait_at_the_first_poll(self):
        # Masked DJ seq 638/652: the failed feed cannot open the composer.
        dev = Dev(launcher(sheet=("Couldn't load your feed", 'Pull down to try again.')))
        with self.assertRaises(fl.Fail) as err:
            dev.run(label='Message DJ', timeout=20, gone=False, contains=True)
        self.assertEqual(err.exception.extra['failed_on'], "Couldn't load your feed")
        self.assertEqual(err.exception.extra['polls'], 1)

    def test_pixel_motion_and_explicit_opt_out_allow_late_arrival(self):
        for moving in (False, True):
            with self.subTest(moving=moving):
                dev = Dev(launcher(), launcher(sheet=('DJ', 'Try again later')), at=20)
                if moving:
                    dev.frame = lambda s: bytes(fl.STATUS_ROWS * fl.ROW) + str(dev.t).encode()
                args = {} if moving else {'still_for': 0}
                self.assertEqual(dev.run(label='DJ', timeout=25, gone=False, **args)['node']['label'], 'DJ')


class FreshLabelEvidence(unittest.TestCase):
    def test_stale_only_timeout_does_not_suggest_repeating_without_new(self):
        screen = launcher(sheet=('Buy now', 'Previous card'))
        with tempfile.TemporaryDirectory() as run:
            fl.remember_action({'run': run}, screen[0])
            evidence = fl.read_action_evidence({'run': run})
        with mock.patch.object(fl, 'read_action_evidence', return_value=evidence):
            with self.assertRaises(fl.Fail) as err:
                Dev(screen).run(label='Buy now', new=True, gone=False, timeout=1)
        self.assertIn('no new visible node', err.exception.message)
        self.assertEqual(err.exception.extra['next'], 'frostline look')

    def test_same_price_row_is_stale_after_relayout_and_ax_reindex(self):
        # Masked DJ seq 562: "$" matched the old Joshwa list row.
        row = {'i': 12, 'vis': True, 'label': 'Joshwa, 99 Scott · tech house, from $42',
               'cls': 'RCTViewComponentView', 'c': [201, 183]}
        with tempfile.TemporaryDirectory() as run:
            fl.remember_action({'run': run}, [row])
            evidence = fl.read_action_evidence({'run': run})
        relaid = dict(row, i=42, c=[201, 180])
        available = dict(row, label='Time Warp NYC from $112')
        self.assertEqual(fl.match(fl.fresh_nodes([relaid, available], evidence), '$', True), [available])

    def test_own_message_cannot_satisfy_a_response_wait(self):
        # Masked DJ seq 670: the only match was the text just typed into the composer.
        text = '2 for time warp nyc friday'
        typed = {'i': 48, 'vis': True, 'label': text, 'cls': 'RCTParagraphComponentView', 'c': [279.3, 684]}
        response = dict(typed, i=52, label='Time Warp NYC tickets')
        with tempfile.TemporaryDirectory() as run:
            fl.remember_action({'run': run}, [], text)
            fl.remember_action({'run': run}, [], carry_echo=True)  # return submitted the composer
            self.assertNotIn(text, (Path(run) / 'last-action.json').read_text())
            evidence = fl.read_action_evidence({'run': run})
        self.assertEqual(fl.match(fl.fresh_nodes([typed, response], evidence), 'Time Warp NYC', True), [response])

    def test_one_additional_instance_of_the_same_label_counts_as_new(self):
        # Masked DJ seq 558: two Buy now nodes, one from the previous offer.
        before = {'i': 42, 'vis': True, 'label': 'Buy now', 'cls': 'RCTViewComponentView', 'c': [268.5, 587.3]}
        after = dict(before, i=43, c=[268.5, 645])
        with tempfile.TemporaryDirectory() as run:
            fl.remember_action({'run': run}, [before])
            evidence = fl.read_action_evidence({'run': run})
        self.assertEqual(fl.fresh_nodes([before, after], evidence), [after])


class Surface(unittest.TestCase):
    def test_mcp_passes_fail_if_as_one_word_each_and_the_served_route_allows_it(self):
        self.assertEqual(mcp.argv_for('wait_for', {'label': 'Development Build', 'gone': True, 'fail_if': ['Error loading app', '--x'],
                                                   'ignore_alerts': True, 'timeout': 180}),
                         ['wait-for', '--gone', '--fail-if=Error loading app', '--fail-if=--x', '--ignore-alerts', '--timeout=180', '--',
                          'Development Build'])
        sspec = importlib.util.spec_from_file_location('fl_wff_serve', HERE / 'frostline_serve.py')
        serve = importlib.util.module_from_spec(sspec)
        sspec.loader.exec_module(serve)
        table = next(v for v in vars(serve).values() if isinstance(v, dict) and 'wait-for' in v and isinstance(v['wait-for'], tuple))
        self.assertEqual(table['wait-for'][2]['--fail-if'], 'T+')
        self.assertEqual(table['wait-for'][2]['--ignore-alerts'], 'F')

    def test_the_parser_takes_the_new_options(self):
        a = fl.parser().parse_args(['wait-for', 'Development Build', '--gone', '--fail-if', 'Error loading app', '--fail-if', 'x'])
        self.assertEqual(a.fail_if, ['Error loading app', 'x'])
        self.assertFalse(a.ignore_alerts)


if __name__ == '__main__':
    unittest.main()
