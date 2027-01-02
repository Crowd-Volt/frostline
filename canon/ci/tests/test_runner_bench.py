"""canon/ci/examples/runner-bench: a tap counts only when its text is on screen, the ladder stops where the tool refuses or
taps fail, and the workflow that runs it is one a stranger can rerun: pinned, without secrets, never on an ordinary pull request.

The bench runs against made-up tools (test/fake.py): no device, no network, a few seconds."""
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
BENCH = ROOT / 'canon/ci/examples/runner-bench'
WORKFLOW = ROOT / '.github/workflows/runner-bench.yml'
spec = importlib.util.spec_from_file_location('runner_bench', BENCH / 'bench.py')
B = importlib.util.module_from_spec(spec)
sys.modules['runner_bench'] = B
spec.loader.exec_module(B)


class Fake(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        (self.tmp / 'bin').mkdir()
        (self.tmp / 'state').mkdir()
        for name in ('frostline', 'x86sim'):
            (self.tmp / 'bin' / name).symlink_to(BENCH / 'test/fake.py')

    def bench(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        e = {**os.environ, 'PATH': f"{self.tmp / 'bin'}:{os.environ['PATH']}", 'BENCH_OUT': str(self.tmp / 'out'),
             'FAKE_STATE': str(self.tmp / 'state'), 'BENCH_STEP_S': '0.05', 'BENCH_STEADY_S': '0.2', 'BENCH_TAP_LIMIT_S': '0.3', 'BENCH_PACE_S': '0.1',
             'BENCH_APP': '/nowhere/App.app', **env}
        r = subprocess.run([sys.executable, str(BENCH / 'bench.py'), *args], capture_output=True, text=True, timeout=120, env=e)
        self.assertEqual(r.returncode, 0, r.stderr[-3000:])
        return r

    def run_side(self, side: str, rungs: str = '1,2,4', **env: str) -> dict:
        self.bench('facts', **env)
        self.bench('ladder', side, '--rungs', rungs, '--idle-seconds', '0.1', '--busy-seconds', '0.4', '--paced-seconds', '0.3', **env)
        self.bench('result', side, '--to', str(self.tmp / 'r.json'), BENCH_LABEL=side, BENCH_REPEAT='1', **env)
        return json.loads((self.tmp / 'r.json').read_text())


class Ladder(Fake):
    def check_full(self, side: str) -> None:
        r = self.run_side(side)
        # three fit: the count that came up when four were asked for is measured too
        self.assertEqual([g['devices'] for g in r['ladder']['rungs']], [1, 2, 3])
        self.assertEqual({k: r['ladder']['stop'][k] for k in ('at', 'up', 'reason')}, {'at': 4, 'up': 3, 'reason': 'refused'})
        for b in r['ladder']['rungs'][0]['paced']:
            self.assertIn(b['n'], (2, 3))   # one each 0.1 s for 0.3 s
        for g in r['ladder']['rungs']:
            for b in g['busy']:
                self.assertGreater(b['n'], 0)
                self.assertEqual((b['failed'], len(b['taps'])), (0, b['n']))
                self.assertEqual({t[0] for t in b['taps']}, set(range(g['devices'])))
        f = B.figures(r)
        self.assertEqual(f['devices_no_failed_tap'], 3)

    def test_frostline_stops_where_it_refuses(self) -> None:
        self.check_full('frostline')

    def test_x86sim_stops_where_it_refuses(self) -> None:
        self.check_full('x86sim')

    def test_a_tap_that_did_nothing_is_a_failed_tap(self) -> None:
        for side in B.SIDES:
            with self.subTest(side):
                r = self.run_side(side, '1', FAKE_DROP='4')
                self.assertEqual(r['ladder']['stop']['reason'], 'taps failed')
                self.assertEqual(len(r['ladder']['rungs']), 1)
                for b in r['ladder']['rungs'][0]['busy']:
                    self.assertGreater(b['failed'], 0)
                    self.assertEqual(b['failed'], sum(1 for t in b['taps'] if not t[3]))
                self.assertEqual(B.figures(r)['devices_no_failed_tap'], 0)
            for p in (self.tmp / 'state').iterdir():
                p.unlink()

    def test_a_staging_refusal_is_a_workaround_never_the_device_limit(self) -> None:
        r = self.run_side('frostline', FAKE_STAGING='1')
        self.assertEqual([g['devices'] for g in r['ladder']['rungs']], [1, 2, 3])
        self.assertEqual([n['said'] for n in r['ladder']['workarounds']], ['no room to unpack the archive: 200000 files'])
        self.assertIn('was refused for unpacking room, not for devices', B.report([r])[1])

    def test_a_device_that_stops_answering_is_out_until_it_is_back(self) -> None:
        for side in B.SIDES:
            with self.subTest(side):
                r = self.run_side(side, '1', FAKE_GONE='0.3', BENCH_TAP_LIMIT_S='0.1')
                g = r['ladder']['rungs'][0]
                b = next(b for b in g['paced'] + g['busy'] if b['out'])
                self.assertEqual((b['failed'], len(b['out'])), (1, 1))
                self.assertIn('Something Else', b['out'][0]['look'])
                self.assertIn('1 (', B.outs(b))
            for p in (self.tmp / 'state').iterdir():
                p.unlink()

    def test_x86sims_running_devices_are_put_back_when_the_pool_grows(self) -> None:
        r = self.run_side('x86sim', '1,2', FAKE_RELAUNCH='1')
        self.assertEqual([g['devices'] for g in r['ladder']['rungs']], [1, 2])
        self.assertIsNone(r['ladder']['stop'])
        self.assertEqual(r['ladder']['rungs'][1]['busy'][0]['failed'], 0)

    def test_x86sims_device_that_does_not_boot_is_started_once_more(self) -> None:
        r = self.run_side('x86sim', '1,2', FAKE_NO_BOOT='1')
        self.assertEqual([g['devices'] for g in r['ladder']['rungs']], [1, 2])
        self.assertEqual([(n['device'], n['what']) for n in r['ladder']['workarounds']], [('bench-2', 'did not boot, and was started again')])
        for p in (self.tmp / 'state').iterdir():
            p.unlink()
        r = self.run_side('x86sim', '1,2', FAKE_NO_BOOT='2')
        self.assertEqual((r['ladder']['stop']['reason'], r['ladder']['stop']['up']), ('a device did not boot, twice', 1))

    def test_x86sims_app_is_asked_for_again_while_ios_is_busy_installing_it(self) -> None:
        r = self.run_side('x86sim', '1,2', FAKE_BUSY='3')
        self.assertEqual([g['devices'] for g in r['ladder']['rungs']], [1, 2])
        self.assertIsNone(r['ladder']['stop'])

    def test_a_way_of_tapping_that_fails_is_reported_and_dropped(self) -> None:
        r = self.run_side('frostline', FAKE_MCP_MAX='1')
        self.assertEqual([[b['how'] for b in g['busy']] for g in r['ladder']['rungs']], [['cli', 'mcp'], ['cli', 'mcp'], ['cli']])
        self.assertEqual([(d['how'], d['at']) for d in r['ladder']['dropped']], [('mcp', 2)])
        self.assertIn('run limit: 2 concurrent runs', B.report([r])[1])

    def test_a_staging_refusal_that_stays_is_named_as_one(self) -> None:
        r = self.run_side('frostline', FAKE_STAGING='9')
        self.assertEqual(r['ladder']['stop']['reason'], 'staging limit, not a device limit')

    def test_the_first_tap(self) -> None:
        for side in B.SIDES:
            with self.subTest(side):
                self.bench('first', side, '--app', '/nowhere/App.app')
                f = json.loads((self.tmp / 'out/first.json').read_text())
                self.assertEqual((f['steps'][-1]['step'], f['steps'][-1]['ok']), ('first verified tap', True))


class Report(unittest.TestCase):
    @staticmethod
    def run_of(repeat: str, failed_at: int) -> dict:
        def rung(n: int) -> dict:
            b = {'how': 'cli', 'every_s': 0, 'out': [], 'n': 100, 'failed': 3 if n >= failed_at else 0, 'p50_ms': 100.0 * n, 'p95_ms': 900.0 * n,
                 'verified_per_s': 5.0 + n, 'runner': {'cores': 1.0 + n, 'used_mib': 3000 + 500 * n}}
            return {'devices': n, 'idle': {'cores': 0.5 + 0.1 * n, 'used_mib': 1000 + 1000 * n}, 'busy': [{**b, 'how': 'mcp', 'failed': 9}, b]}
        return {'side': 'frostline', 'label': 'A', 'repeat': repeat, 'run': {'sha': 'x'}, 'first': {'job_start_to_first_verified_tap_s': 300.0},
                'runner': {'nproc': 4, 'used_mib_before_install': 1000}, 'versions': {},
                'ladder': {'no_devices': {'cores': 0.5}, 'rungs': [rung(n) for n in (1, 2, 4)], 'stop': {'at': 5, 'reason': 'refused', 'why': 'full | `x`'}}}

    def test_the_last_count_before_any_failed_tap_and_the_spread(self) -> None:
        data, text = B.report([self.run_of('1', 99), self.run_of('2', 4), self.run_of('3', 4)])
        self.assertEqual([f['devices_no_failed_tap'] for f in data['figures']['A']], [4, 2, 2])
        self.assertEqual([f['devices_p95_under_bound'] for f in data['figures']['A']], [2, 2, 2])
        one = data['figures']['A'][1]
        self.assertAlmostEqual(one['idle_mib_each'], 1000)
        self.assertAlmostEqual(one['busy_mib_each'], 1500)
        self.assertAlmostEqual(one['idle_cores_each'], 0.1)
        self.assertAlmostEqual(one['one_busy_cores'], 1.5)
        self.assertAlmostEqual(one['cpu_s_per_tap'], 5 / 9)
        self.assertIn('| Busy devices with no failed tap | 2 (2 to 4) |', text)
        self.assertIn('| 4 | 6 of 300 failed, 0 out; 9.0/s, p50 400 ms (3 runs) |', text)
        self.assertIn('3 of 100', text)
        self.assertNotIn('`x`', text)

    def test_a_side_with_no_ladder_is_shown_not_dropped(self) -> None:
        r = {**self.run_of('1', 99), 'ladder': None, 'first': None, 'label': 'B'}
        data, text = B.report([self.run_of('1', 99), r])
        self.assertIsNone(data['figures']['B'][0]['devices_no_failed_tap'])   # not measured is not zero
        self.assertIn('### B', text)
        self.assertIn('set-up failed after', text)

    def test_a_quantile_is_a_measured_value(self) -> None:
        self.assertEqual(B.quantile([float(x) for x in range(1, 101)], 0.95), 95)
        self.assertEqual(B.quantile([1.0, 2.0], 0.5), 1.0)
        self.assertIsNone(B.quantile([], 0.5))


class Workflow(unittest.TestCase):
    text = WORKFLOW.read_text()

    def test_every_action_is_this_checkout_or_a_commit(self) -> None:
        uses = re.findall(r'uses:\s*(\S+)', self.text)
        self.assertTrue(uses)
        for u in uses:
            self.assertRegex(u, r'^(\./|[\w.-]+/[\w./-]+@[0-9a-f]{40}$)')

    def test_no_secrets_and_only_its_own_files_start_it(self) -> None:
        self.assertIsNone(re.search(r'\bsecrets(\.\w|\[)', self.text))
        self.assertIsNone(re.search('pull_request_target', self.text))
        paths = re.search(r'pull_request:\n\s+paths:\n((?:\s+- .+\n)+)', self.text).group(1)
        self.assertEqual({p.strip(" -'\n") for p in paths.splitlines()},
                         {'.github/workflows/runner-bench.yml', 'canon/ci/examples/runner-bench/bench.py'})

    def test_downloads_are_pinned_by_digest(self) -> None:
        for name in re.findall(r'^\s+(\w+)_URL:', self.text, re.M):
            self.assertRegex(self.text, rf'{name}_SHA256: [0-9a-f]{{64}}\n')


if __name__ == '__main__':
    unittest.main()
