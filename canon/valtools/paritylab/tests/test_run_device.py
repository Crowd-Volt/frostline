"""run_device.py against a scripted device: what it sends, what it reads, and what it refuses to call a pass."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from paritylab import run_device as rd


def node(ident, label='', frame=(10, 100, 100, 40), **more):
    x, y, w, h = frame
    return {'id': ident, 'label': label, 'f': list(frame), 'c': [x + w / 2, y + h / 2], 'ax': True, 'vis': True, **more}


class FakeDevice:
    def __init__(self, nodes):
        self.screen, self.calls = nodes, []

    def nodes(self):
        return self.screen

    def call(self, *args, timeout=90):
        self.calls.append(args)
        return {'ok': True}


class Clock:
    now = 0.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def runner(nodes):
    clock = Clock()
    return rd.Runner(FakeDevice(nodes), 'App', [], clock=clock, sleep=clock.sleep)


class Receipts(unittest.TestCase):
    def test_pieces_are_joined_in_order_and_win_over_the_cut_label(self):
        text = json.dumps({'a': 'x' * 300})
        nodes = [node('r', text[:240])] + [node(f'r.c{i}', text[i * 30:(i + 1) * 30]) for i in range(11)]
        self.assertEqual(rd.receipt_text(nodes, 'r'), text)

    def test_every_kind_of_check(self):
        spec = {'id': 'r', 'equals': {'n': 1, 'on': True}, 'gt': {'n': 0}, 'lt': {'n': 2}, 'has': ['n']}
        self.assertEqual(rd.check_receipt(spec, [node('r', '{"n":1,"on":true}')])[1], [])
        self.assertEqual(len(rd.check_receipt(spec, [node('r', '{"n":5,"on":1}')])[1]), 3)
        self.assertEqual(rd.check_receipt(spec, [])[1], ['receipt element missing'])
        self.assertEqual(rd.check_receipt(spec, [node('r', 'loading')])[1], ['receipt label is not JSON'])

    def test_the_mac_s_tree_and_the_device_s_reduce_to_the_same_fields(self):
        mac = [{'id': 'parity.x', 'label': 'L', 'frame': [26, 263.3333333333333, 193.33333333333331, 18]}, {'id': 'other', 'frame': [0, 0, 1, 1]}]
        device = [node('parity.x', 'L', (26, 263.3, 193.3, 18))]
        self.assertEqual(rd.tree_receipt(mac), rd.tree_receipt(device))


    def test_the_route_counter_is_not_part_of_a_screen(self):
        self.assertEqual(rd.tree_receipt([node('parity.route.current', 'route=tabs#2')]), {'parity.route.current.label': 'route=tabs'})


class Command(unittest.TestCase):
    def main(self, folder, refuse):
        calls = []

        def call(_self, *args, timeout=90):
            calls.append(args[0])
            if args[0] == refuse:
                raise rd.StepError(refuse + ': busy')
            return {'ok': True, 'nodes': [node(rd.CATALOG_ID)]}

        steps = Path(folder) / 'steps.json'
        steps.write_text('{"steps": [{"name": "s", "probe": "p", "do": "tap_any"}]}')
        with mock.patch.object(rd.Device, 'call', call), contextlib.redirect_stderr(io.StringIO()), contextlib.redirect_stdout(io.StringIO()):
            code = rd.main(['--app', 'A', '--device', 'd', '--out', folder + '/out', '--steps', str(steps)])
        return code, calls

    def test_a_refused_start_stops_no_device(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertEqual(self.main(folder, 'up'), (2, ['up']))

    def test_a_device_it_started_is_stopped_whatever_happens(self):
        for refuse, code in (('look', 2), (None, 0)):
            with tempfile.TemporaryDirectory() as folder:
                got, calls = self.main(folder, refuse)
                self.assertEqual((got, calls[-1]), (code, 'down'))


class Steps(unittest.TestCase):
    def test_an_unmet_expectation_fails_the_step(self):
        row = runner([node('a')]).step({'name': 's', 'do': 'tap', 'id': 'a', 'expect': ['b'], 'probe': 'p'})
        self.assertFalse(row['ok'])
        self.assertIn('expect missing: b', row['why'])

    def test_a_tap_goes_to_the_middle_and_a_missing_target_fails(self):
        run = runner([node('a')])
        self.assertTrue(run.step({'name': 's', 'do': 'tap', 'id': 'a', 'probe': 'p'})['ok'])
        self.assertIn(('tap', '60.0', '120.0'), run.device.calls)
        self.assertIn('does not exist', run.step({'name': 's', 'do': 'tap', 'id': 'gone', 'probe': 'p'})['why'])

    def test_an_element_scrolled_away_has_no_centre_and_is_scrolled_to(self):
        away = node('parity.route.p', frame=(10, 1200, 100, 40), vis=False)
        del away['c']
        run = runner([away])
        self.assertIn('not reachable', run.step({'name': 's', 'do': 'route', 'route_id': 'parity.route.p', 'probe': 'p'})['why'])
        self.assertEqual({call[0] for call in run.device.calls}, {'swipe'})

    def test_a_probe_with_a_step_it_cannot_drive_is_left_out_and_runs_nothing(self):
        steps = [{'name': 's', 'do': 'tap_any', 'probe': 'p'}]
        self.assertEqual(rd.undrivable(steps), 'tap_any')
        self.assertEqual(rd.undrivable([{'name': 's', 'do': 'tap', 'in': 'springboard'}]), 'tap in springboard')
        run = runner([])
        with tempfile.TemporaryDirectory() as folder:
            got = rd.run_flow(run, {'p': steps}, Path(folder), log=lambda line: None)
        self.assertEqual((got['p']['outcome'], run.device.calls), ('not_driven', []))


if __name__ == '__main__':
    unittest.main()
