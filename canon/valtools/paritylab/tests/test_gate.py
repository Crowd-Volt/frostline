"""gate.py's rules: a match is equality, noise is never compared, an old gap does not fail, a new one does."""
import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from paritylab import gate
from paritylab.schema import SchemaError


def mac(**fields):
    return {'p': {'pass': True, 'fields': {'p-1': fields}}}


def ran(ok=True, seconds=5, **receipt):
    row = {'ok': ok, 'receipt': receipt}
    if not ok:
        row['why'] = 'broke'
    return {'p': {'steps': {'p-1': row}, 'seconds': seconds}}


def floor(oracle, *runs):
    return gate.make_floor(oracle, [(run, {}) for run in runs], 'kit', 30)


class Floor(unittest.TestCase):
    def test_equal_runs_gate_every_field(self):
        got = floor(mac(a=1, b='x'), ran(a=1, b='x'), ran(a=1, b='x'))
        self.assertEqual(got['gated'], {'p': {'fields': 2}})

    def test_a_probe_that_fails_once_is_not_gated(self):
        got = floor(mac(a=1), ran(a=1), ran(ok=False, a=1))
        self.assertEqual(got['gated'], {})
        self.assertIn('differs between runs', got['ungated']['p'])

    def test_a_probe_that_always_fails_is_a_known_failure(self):
        got = floor(mac(a=1), ran(ok=False), ran(ok=False))
        self.assertIn('known failure: p-1: broke', got['ungated']['p'])

    def test_a_steady_gap_and_a_noisy_field_are_both_listed(self):
        got = floor(mac(a=1, b=1, c=1), ran(a=2, b=1, c=1), ran(a=2, b=3, c=1))['gated']['p']
        self.assertEqual(got, {'fields': 1, 'gaps': {'p-1': ['a', 'b']}, 'noisy': ['p-1: b']})

    def test_a_probe_left_out_by_hand_says_why(self):
        got = gate.make_floor(mac(a=1), [(ran(a=1), {})] * 2, 'kit', 30, {'p': 'breaks the next one'})
        self.assertEqual((got['gated'], got['ungated']), ({}, {'p': 'breaks the next one'}))

    def test_one_run_is_refused(self):
        with self.assertRaises(SchemaError):
            floor(mac(a=1), ran(a=1))

    def test_undriven_mac_failing_and_over_budget_probes_stay_out(self):
        slow = ran(a=1, seconds=31)
        self.assertEqual(floor(mac(a=1), slow, slow)['ungated']['p'], 'holds, left out for time: 31 s')
        self.assertIn('p', floor(mac(a=1), slow, ran(a=1), ran(a=1))['gated'])   # one slow run is the machine's, not the probe's
        undriven = gate.make_floor(mac(a=1), [({}, {'p': 'tap_any'})] * 2, 'kit', 30)
        self.assertIn('tap_any', undriven['ungated']['p'])
        oracle = mac(a=1)
        oracle['p']['pass'] = False
        self.assertIn('the Mac itself', floor(oracle, ran(a=1), ran(a=1))['ungated']['p'])


class Judge(unittest.TestCase):
    def setUp(self):
        self.mac = mac(a=1, b=1)
        self.floor = floor(self.mac, ran(a=1, b=2), ran(a=1, b=2))

    def judge(self, run):
        return gate.judge(self.floor, self.mac, run)['p']

    def test_the_known_gap_does_not_fail(self):
        self.assertEqual(self.judge(ran(a=1, b=2))['regressions'], [])

    def test_a_field_that_moves_by_a_hair_fails(self):
        bad = self.judge(ran(a=1.01, b=2))['regressions']
        self.assertEqual(bad, ['p-1: a is 1.01, the Mac has 1'])

    def test_a_missing_field_a_failed_step_and_a_probe_that_did_not_run_fail(self):
        self.assertTrue(self.judge(ran(b=2))['regressions'])
        self.assertIn('p-1: broke', self.judge(ran(ok=False, a=1, b=2))['regressions'])
        self.assertEqual(self.judge({})['regressions'], ['did not run'])

    def test_a_closed_gap_is_reported_and_passes(self):
        got = self.judge(ran(a=1, b=1))
        self.assertEqual((got['regressions'], got['closed']), ([], ['p-1: b']))

    def test_a_noisy_field_that_matches_this_time_closes_nothing(self):
        noisy = floor(self.mac, ran(a=1, b=2), ran(a=1, b=1))
        self.assertEqual(gate.judge(noisy, self.mac, ran(a=1, b=1))['p']['closed'], [])

    def test_a_rerun_that_passes_is_named_and_one_that_fails_fails(self):
        bad, good = {'p': self.judge(ran(a=9, b=2))}, {'p': self.judge(ran(a=1, b=2))}
        passed, lines = gate.report(self.floor, bad, good)
        self.assertTrue(passed)
        self.assertTrue(any(line.startswith('RERUN-PASSED p') for line in lines))
        passed, lines = gate.report(self.floor, bad, bad)
        self.assertFalse(passed)
        self.assertTrue(lines[-1].startswith('PARITYLAB FAIL 0 of 1'))


class Oracle(unittest.TestCase):
    def test_a_field_the_mac_varies_is_never_counted(self):
        with tempfile.TemporaryDirectory() as folder:
            built = Path(folder) / 'as-built'
            built.mkdir()
            runs = [{'pass': True, 'steps': [{'step': 'p-1', 'receipt': {'same': 1, 'moves': n}}]} for n in (1, 2, 3)]
            (built / 'p.json').write_text(json.dumps({'probe': 'p', 'runs': runs}))
            self.assertEqual(gate.load_mac([Path(folder)])['p']['fields'], {'p-1': {'same': 1}})

    def test_the_committed_floor_fits_the_committed_recordings(self):
        committed = json.loads(gate.FLOOR.read_text())
        oracle = gate.load_mac()
        self.assertFalse(committed['gated'].keys() - oracle.keys())
        self.assertFalse(set(committed['gated']) & set(committed['ungated']))
        self.assertGreaterEqual(committed['runs'], 2)
        for name, entry in committed['gated'].items():
            counted = {(step, key) for step, fields in oracle[name]['fields'].items() for key in fields}
            gaps = {(step, key) for step, keys in entry.get('gaps', {}).items() for key in keys}
            self.assertLessEqual(gaps, counted, name)
            self.assertEqual(entry['fields'], len(counted - gaps), name)

    def test_the_mac_s_own_runs_pass_the_floor_and_one_changed_value_fails_it(self):
        """The whole path on recorded data: a perfect device passes, and any single wrong field of any gated probe fails."""
        committed, oracle = json.loads(gate.FLOOR.read_text()), gate.load_mac()
        run = {name: {'seconds': 1, 'steps': {step: {'ok': True, 'receipt': dict(fields)} for step, fields in item['fields'].items()}}
               for name, item in oracle.items()}
        self.assertFalse([v for v in gate.judge(committed, oracle, run).values() if v['regressions']])
        for name, entry in committed['gated'].items():
            step, key = next((s, k) for s, fields in oracle[name]['fields'].items() for k in fields if k not in entry.get('gaps', {}).get(s, []))
            receipt = run[name]['steps'][step]['receipt']
            kept, receipt[key] = receipt[key], 'broken'
            self.assertTrue(gate.judge(committed, oracle, run)[name]['regressions'], name)
            receipt[key] = kept


class Command(unittest.TestCase):
    def test_a_device_that_cannot_run_is_never_a_pass(self):
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(gate, 'drive', side_effect=SchemaError('no device')), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(gate.main(['check', '--app', 'x', '--device', 'd', '--out', folder + '/out']), 2)
        self.assertIn('CANNOT RUN', err.getvalue())


    def test_a_few_regressions_run_again_and_many_do_not(self):
        for count, drives in ((1, 2), (gate.RERUN_MAX + 1, 1)):
            names = [f'p{n}' for n in range(count)]
            oracle = {name: {'pass': True, 'fields': {'s': {'a': 1}}} for name in names}
            wrong = {name: {'seconds': 1, 'steps': {'s': {'ok': True, 'receipt': {'a': 2}}}} for name in names}
            held = {'gated': {name: {'fields': 1} for name in names}, 'ungated': {}, 'label': 'kit'}
            with tempfile.TemporaryDirectory() as folder, mock.patch.object(gate, 'load_mac', return_value=oracle), \
                    mock.patch.object(gate, 'drive', return_value=wrong) as drive, contextlib.redirect_stdout(io.StringIO()), \
                    mock.patch.dict(gate.os.environ, {'GITHUB_STEP_SUMMARY': ''}):
                (Path(folder) / 'floor.json').write_text(json.dumps(held))
                code = gate.main(['check', '--app', 'x', '--device', 'd', '--out', folder + '/out', '--floor', folder + '/floor.json'])
            self.assertEqual((code, drive.call_count), (1, drives))


if __name__ == '__main__':
    unittest.main()
