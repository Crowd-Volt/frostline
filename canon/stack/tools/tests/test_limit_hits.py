"""tooling lane (CENSUS-fixed-limits, "Make them loud"): `frostline run show`, `status` and `doctor` put a
`frostline-limit-hit` line of the run's logs first.
Run: python3 -m unittest canon/stack/tools/tests/test_limit_hits.py"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.dont_write_bytecode = True
import frostline_runs as FRU   # noqa: E402


def line(name, n=1, pid=41, proc='SampleApp', value=7, limit=6, action='dropped', lane='lab3', real='unbounded', t_us=1000):
    return 'frostline-limit-hit name=%s lane=%s pid=%d proc=%s value=%d limit=%d real=%s action=%s n=%d t_us=%d\n' % (
        name, lane, pid, proc, value, limit, real, action, n, t_us)


class Record(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.run = Path(self.tmp.name, 'runs', 'agent-1')
        self.app = Path(self.tmp.name, 'r', '20261118T000000Z-aaaa')
        (self.run / 'frames-logs').mkdir(parents=True)
        self.app.mkdir(parents=True)
        (self.app / 'stderr.log').write_text(
            'app line\n' + line('metal-drawable-pool', 1, t_us=5000) + 'noise frostline-limit-hi not a line\n' + line('metal-drawable-pool', 2, t_us=6000) +
            line('metal-drawable-pool', 4, t_us=9000) + line('metal-drawable-pool', 1, pid=77, proc='Helper', t_us=7000) +
            'prefix text ' + line('scene-layers', 1, pid=50, proc='DisplayHost', value=65, limit=64, action='refused', lane='lab2', t_us=4000) +
            line('workloop-table', 1, value=768, limit=1024, action='high-water'))
        (self.app / 'server.log').write_text(line('some-new-bound', 3, pid=9, proc='darlingserver', value=513, limit=512, action='refused'))
        (self.run / 'frames-logs' / 'notifyd.stderr').write_text(line('uis-daemon-clients', 1, pid=60, proc='notifyd', value=17, limit=16, action='refused'))
        (self.run / 'run-sh.log').write_text('launcher\n')

    def tearDown(self):
        self.tmp.cleanup()

    def test_one_entry_per_limit_hits_first(self):
        got = FRU.run_limits(self.run, self.app)
        self.assertEqual([e['name'] for e in got], ['metal-drawable-pool', 'some-new-bound', 'scene-layers', 'uis-daemon-clients', 'workloop-table'])
        pool = got[0]
        self.assertEqual((pool['hit'], pool['count'], pool['processes'], pool['first_t_us'], pool['owner'], pool['log']),
                         (True, 5, 2, 5000, 'lab 3', 'stderr.log'))   # n is a running total per process: 4 + 1
        new = got[1]
        self.assertEqual((new['owner'], new['count'], new['proc'], new['means']), ('lab3', 3, 'darlingserver', None))   # not in the registry: still shown
        near = got[-1]
        self.assertEqual((near['hit'], near['count'], near['action']), (False, 0, 'high-water'))
        self.assertIn('LIMIT HIT scene-layers', FRU.limit_text(got[2]))
        self.assertIn('65 of 64', FRU.limit_text(got[2]))
        self.assertIn('near a limit workloop-table', FRU.limit_text(near))

    def test_guest_confinement_refusal_names_the_program_and_error(self):   # lab 3 v160: DisplayHost's linux_child.c line
        with (self.app / 'stderr.log').open('a') as f:
            f.write(line('guest-confinement-setup', 1, pid=90, proc='lsd', value=77, limit=0, action='refused', real='none'))
        got = {e['name']: e for e in FRU.run_limits(self.run, self.app)}['guest-confinement-setup']
        self.assertEqual((got['hit'], got['proc'], got['value'], got['owner']), (True, 'lsd', 77, 'lab 3'))
        text = FRU.limit_text(got)
        self.assertTrue(text.startswith('NOT STARTED lsd: guest-confinement-setup failed (Linux error 77)'), text)
        self.assertIn('no such service', text)

    def test_build_logs_do_not_crowd_out_the_app_log(self):   # MEASURED on the test VM: a record holds over 100 *-compile.stderr
        for i in range(150):
            (self.app / ('a%03d-compile.stderr' % i)).write_text('warning\n')
        files = [p.name for p in FRU.limit_log_files(self.run, self.app)]
        self.assertEqual(files[:2], ['stderr.log', 'server.log'])
        self.assertFalse([f for f in files if f.endswith('-compile.stderr')])
        self.assertEqual(FRU.run_limits(self.run, self.app)[0]['name'], 'metal-drawable-pool')

    def test_bad_lines_are_not_entries(self):
        self.assertIsNone(FRU.parse_limit_line(b'frostline-limit-hit lane=lab3 n=1'))
        self.assertIsNone(FRU.parse_limit_line(b'frostline-limit-hit name=BAD/../x n=1'))
        r = FRU.parse_limit_line(b'frostline-limit-hit name=x value=abc limit=4 n=zz')
        self.assertEqual((r['value'], r['limit'], r['n'], r['action']), (None, 4, 1, 'hit'))

    def test_a_line_across_a_read_block_is_read_once(self):
        with open(self.app / 'big.log', 'wb') as f:
            f.write(b'x' * ((1 << 20) - 30) + b'\n' + line('live-scenes', 1, action='refused').encode() + b'y' * 2000 + b'\n' +
                    line('live-scenes', 2, action='refused').encode())
        rows = [r for r in FRU.limit_rows([self.app / 'big.log']) if r['name'] == 'live-scenes']
        self.assertEqual([r['n'] for r in rows], [1, 2])

    def test_the_status_cache_reads_only_what_is_new(self):
        cache = str(Path(self.tmp.name, 'limit-hits.json'))
        a = FRU.run_limits(self.run, self.app, cache=cache)
        offs = json.loads(Path(cache).read_text())['files']
        size = (self.app / 'stderr.log').stat().st_size   # the last few bytes are read again: a mark may be cut in two
        self.assertTrue(size - len(FRU.LIMIT_MARK) <= offs[str(self.app / 'stderr.log')][1] <= size)
        self.assertEqual(FRU.run_limits(self.run, self.app, cache=cache), a)   # nothing new: the same answer, no row twice
        with open(self.app / 'stderr.log', 'a') as f:
            f.write(line('metal-drawable-pool', 8) + 'frostline-limit-hit name=live-scenes n=1')   # the second line is not whole yet
        b = FRU.run_limits(self.run, self.app, cache=cache)
        self.assertEqual(b[0]['count'], 9)
        self.assertNotIn('live-scenes', [e['name'] for e in b])
        with open(self.app / 'stderr.log', 'a') as f:
            f.write(' action=refused\n')
        self.assertIn('live-scenes', [e['name'] for e in FRU.run_limits(self.run, self.app, cache=cache)])
        (self.app / 'stderr.log').write_text(line('scene-layers', 1))   # replaced by a shorter file: everything is read again
        c = FRU.run_limits(self.run, self.app, cache=cache)
        self.assertNotIn('metal-drawable-pool', [e['name'] for e in c])
        other = Path(self.tmp.name, 'runs', 'agent-2')   # another run never shows this run's rows
        other.mkdir()
        self.assertEqual(FRU.run_limits(other, None, cache=cache), [])

    def test_run_show_says_it_first(self):
        s = {'state': 'ended', 'app_run': str(self.app), 't_up': 1.0, 'ended': 9.0}
        o = FRU.show(self.run, s, 'named', {}, 'installed', '/x/frostline')
        self.assertEqual(list(o)[:3], ['ok', 'limits_hit', 'limits_note'])
        self.assertIn('LIMIT HIT metal-drawable-pool', o['limits_note'])
        self.assertTrue(o['next'].startswith('frostline logs --run agent-1 --native --grep frostline-limit-hit'))
        (self.app / 'stderr.log').write_text('quiet\n')
        (self.app / 'server.log').unlink()
        (self.run / 'frames-logs' / 'notifyd.stderr').unlink()
        o = FRU.show(self.run, s, 'named', {}, 'installed', '/x/frostline')
        self.assertNotIn('limits_hit', o)
        self.assertTrue(o['next'].startswith('frostline logs --run agent-1 --native --tail 40'))

    def test_doctor_reports_it_first(self):
        out = Path(self.tmp.name, 'out')
        root = Path(self.tmp.name, 'rec')
        (root / 'app').mkdir(parents=True)
        (root / 'app' / 'stderr.log').write_text((self.app / 'stderr.log').read_text())
        p = subprocess.run([sys.executable, '-B', str(HERE / 'frostline_doctor.py'), str(root), '-o', str(out)], capture_output=True, text=True,
                           timeout=120, env={'OS_ACTIVITY_MODE': 'disable', 'PATH': '/usr/bin:/bin'})
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        top = json.loads(p.stdout.strip().splitlines()[-1])['runs'][0]
        self.assertTrue(any('metal-drawable-pool' in x for x in top['limits_hit']), top)
        self.assertTrue(top['top'][0].startswith('Frostline limit hit:'), top)
        r = json.loads(next(out.rglob('doctor.json')).read_text())
        r = r['runs'][0] if 'runs' in r else r
        self.assertEqual(list(r)[0], 'limits_hit')
        f = {x['key']: x for x in r['findings']}
        self.assertEqual((f['limit:scene-layers']['severity'], f['limit:scene-layers']['owner']), ('hang', 'lab 2'))
        self.assertEqual(f['limit:metal-drawable-pool']['count'], 5)
        self.assertNotIn('limit:workloop-table', f)   # a high-water mark is not a finding
        md = next(out.rglob('doctor.md')).read_text()
        self.assertLess(md.index('Frostline limits this run hit'), md.index('**Perf'))

    def test_every_registry_row_renders(self):
        for name in FRU.LIMITS:
            e = FRU.limits_hit([FRU.parse_limit_line(line(name).encode())])[0]
            self.assertIn(name, FRU.limit_text(e))
            self.assertTrue(e['means'])


if __name__ == '__main__':
    unittest.main()
