"""tooling lane (TOOLING-GAP-AUDIT row 7): `frostline ps` and `frostline down --all --wait`.
Run: python3 -m unittest canon/stack/tools/tests/test_ps.py"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ps-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_ps as PS  # noqa: E402

P1, P2, P3 = '/var/lib/frostline/dn-aaaaaa11/p', '/var/lib/frostline/dn-bbbbbb22/p', '/var/lib/frostline/dn-cccccc33/p'


def sess(device, owner, prefix, **k):
    return dict({'device': device, 'owner': owner, 'session': 'agent-' + (device or 'solo'), 'app': 'Hello.app', 'state': 'ready',
                 'prefix': prefix, 't_up': 1000.0, 'bound_end': 1600.0, 'supervisor_pid': 11, 'internal': False}, **k)


from frostline_commands import lifecycle  # noqa: E402


class Scan(unittest.TestCase):
    def test_finds_own_device_processes_by_prefix(self):
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / 'fl-dn-0123abcd' / 'dn-0123abcd' / 'p'
            fake.mkdir(parents=True)
            child = subprocess.Popen([sys.executable, '-c', 'import time,sys; time.sleep(30)', str(fake) + '/bin/DisplayHost'])
            try:
                time.sleep(0.2)
                rows = [r for r in PS.scan() if r['pid'] == child.pid]
                self.assertEqual(len(rows), 1)
                self.assertEqual(rows[0]['prefix'], str(fake))
                self.assertLess(rows[0]['age_s'], 30)
                self.assertEqual([r for r in PS.scan(uid=os.geteuid() + 12345) if r['pid'] == child.pid], [])   # another user's: never
            finally:
                child.kill()
                child.wait()

    def test_a_helper_inherits_its_parents_device(self):   # MEASURED on lab-clean1: live helpers were listed as leftover
        with tempfile.TemporaryDirectory() as d:
            fake = Path(d) / 'dn-0123abcd' / 'p'
            fake.mkdir(parents=True)
            code = 'import subprocess,sys,time; c=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"]); print(c.pid, flush=True); time.sleep(30)'
            parent = subprocess.Popen([sys.executable, '-c', code, str(fake) + '/bin/DisplayHost'], stdout=subprocess.PIPE, text=True)
            try:
                kid = int(parent.stdout.readline())
                rows = {r['pid']: r for r in PS.scan()}
                self.assertEqual(rows[kid]['prefix'], str(fake))
            finally:
                subprocess.run(['kill', str(kid)])
                parent.kill()
                parent.wait()

    def test_prefix_pattern(self):
        self.assertEqual(PS.PREFIX_RX.search('/opt/x/darlingserver\0--unprivileged-prefix\0%s\0' % P1).group(1), P1)
        self.assertEqual(PS.PREFIX_RX.search('%s/bin/DisplayHost /opt/x/mldr' % P2).group(1), P2)
        self.assertIsNone(PS.PREFIX_RX.search('/usr/bin/python3 /home/me/dn-notes/p.txt'))


class Table(unittest.TestCase):
    def test_devices_and_leftover(self):
        procs = [{'pid': 1, 'comm': 'mldr', 'prefix': P1, 'age_s': 5.0}, {'pid': 2, 'comm': 'darlingserver', 'prefix': P1, 'age_s': 6.0},
                 {'pid': 7, 'comm': 'mldr', 'prefix': P3, 'age_s': 900.0}, {'pid': 8, 'comm': 'mldr', 'prefix': P3, 'age_s': 880.0}]
        o = PS.table([sess('d1', 'al', P1), sess('d2', 'bob', P2)], procs, me='al', now=1100.0)
        self.assertEqual([(d['device'], d['owner'], d['age_s'], d['remaining_s'], d['processes'], d['mine']) for d in o['devices']],
                         [('d1', 'al', 100.0, 500.0, 2, True), ('d2', 'bob', 100.0, 500.0, 0, False)])
        self.assertEqual(o['leftover'], [{'prefix': P3, 'pids': [7, 8], 'count': 2, 'names': {'mldr': 2}, 'oldest_s': 900.0}])
        self.assertIn('kill 7 8', PS.leftover_next(o['leftover']))
        self.assertIsNone(PS.leftover_next([]))
        self.assertEqual(PS.table([], [], now=1.0), {'devices': [], 'leftover': []})

    def test_wait_gone(self):
        t = [0.0]
        seq = iter([[{'pid': 1, 'prefix': P1}], [{'pid': 1, 'prefix': P1}], [{'pid': 9, 'prefix': P3}]] + [[]] * 50)
        ok, waited, left, live = PS.wait_gone({P1}, lambda: next(seq), lambda: [], 10, clock=lambda: t[0],
                                              sleep=lambda s: t.__setitem__(0, t[0] + s))
        self.assertEqual((ok, waited, left, live), (True, 0.5, [], []))   # another prefix's process does not count
        t[0] = 0.0
        ok, waited, left, live = PS.wait_gone({P1}, lambda: [{'pid': 1, 'prefix': P1}], lambda: ['d1'], 2, clock=lambda: t[0],
                                              sleep=lambda s: t.__setitem__(0, t[0] + s))
        self.assertEqual((ok, left, live), (False, [{'pid': 1, 'prefix': P1}], ['d1']))


class Cli(unittest.TestCase):
    def run_down_all(self, sessions, member=None, scans=None, downs=None, argv=('down', '--all', '--wait', '--timeout', '3')):
        a = F.parser().parse_args(list(argv))
        calls = []
        state = {'live': list(sessions)}

        def fake_run(cmd, **k):
            calls.append(cmd)
            dev = cmd[cmd.index('--device') + 1] if '--device' in cmd else None
            state['live'] = [s for s in state['live'] if s['device'] != dev]
            res = (downs or {}).get(dev, {'ok': True, 'down_s': 1.5, 'leftover': [], 'reaped': []})
            return mock.Mock(stdout=json.dumps(res) + '\n', stderr='', returncode=0)
        ps = [mock.patch.object(F, '_ps_sessions', lambda include_internal=True, readable=False: [s for s in state['live'] if include_internal or not s['internal']]),
              mock.patch.object(F.subprocess, 'run', fake_run), mock.patch.object(F, 'MULTI', bool(member)),
              mock.patch.object(F, 'GATED', False), mock.patch.object(F, 'CALLER', member),
              mock.patch.object(F.USERS, 'is_admin', lambda u: False),
              mock.patch('frostline_ps.scan', lambda *a, **k: list(scans or []))]
        for p in ps:
            p.start()
        try:
            return F.cmd_down(a), calls
        finally:
            for p in ps:
                p.stop()

    def test_stops_every_device_and_verifies(self):
        out, calls = self.run_down_all([sess('d1', None, P1), sess('d2', None, P2), sess('bgcache', None, P3, internal=True)])
        self.assertEqual([c[c.index('--device') + 1] for c in calls], ['d1', 'd2'])   # never the runtime's device
        self.assertEqual((out['ok'], out['count'], out['cleanup_verified'], out['left_processes'], out['still_live']), (True, 2, True, [], []))
        self.assertEqual(out['stopped'][0], {'device': 'd1', 'session': 'agent-d1', 'app': 'Hello.app', 'ok': True, 'down_s': 1.5,
                                             'leftover': [], 'reaped': []})

    def test_member_stops_only_own_devices(self):
        out, calls = self.run_down_all([sess('al', 'al', P1), sess('bob', 'bob', P2)], member='al')
        self.assertEqual([c[c.index('--device') + 1] for c in calls], ['al'])
        self.assertEqual(out['not_yours'], ['bob'])

    def test_leftover_is_an_error_with_pids(self):
        with self.assertRaises(F.Fail) as c:
            self.run_down_all([sess('d1', None, P1)], scans=[{'pid': 4242, 'comm': 'mldr', 'prefix': P1, 'age_s': 40.0}])
        e = c.exception
        self.assertEqual(e.kind, 'cleanup-failed')
        self.assertIn('1 process(es) are left after', e.message)
        self.assertEqual(e.extra['left_processes'], [{'pid': 4242, 'comm': 'mldr', 'prefix': P1, 'age_s': 40.0}])
        from frostline_run import teardown_reply

        remaining = {'kind': 'runtime-processes', 'count': 1}
        single = lifecycle._teardown_result({'ok': False, 'leftover': [4242]})
        self.assertEqual(e.extra['remaining_resources'], [remaining])
        self.assertEqual(single['remaining_resources'], [remaining])
        self.assertEqual(teardown_reply(e.extra), teardown_reply(single))
        self.assertIn('kill 4242', e.extra['next'])
        self.assertFalse(e.extra['cleanup_verified'])

    def test_nothing_up(self):
        out, calls = self.run_down_all([])
        self.assertEqual((out['ok'], out['count'], calls, out['note']), (True, 0, [], 'nothing of yours was up'))

    def test_ps_distinguishes_empty_launch_failure_and_inspection_timeout(self) -> None:
        args = F.parser().parse_args(['ps'])
        with mock.patch.object(F, '_ps_sessions', return_value=[]), \
                mock.patch.object(F.USERS, 'read_denial', return_value=None), \
                mock.patch('frostline_ps.scan', return_value=[]) as scan, \
                mock.patch.object(F, 'read_session', return_value=None) as session:
            self.assertEqual(F.cmd_ps(args)['status'], 'empty')
            session.return_value = {'id': 'failed-launch', 'state': 'failed', 'orphaned': False, 'app_exited_before_ui': False}
            result = F.cmd_ps(args)
            self.assertEqual(result['status'], 'launch-failed')
            self.assertEqual(result['launch_failure']['session'], 'failed-launch')
            session.return_value.update(state='ended', app_exited_before_ui=True)
            self.assertEqual(F.cmd_ps(args)['status'], 'empty')
            session.return_value.update(state='failed', orphaned=True)
            self.assertEqual(F.cmd_ps(args)['status'], 'empty')
            session.return_value['orphaned'] = False
            with mock.patch.object(F, '_ps_sessions', return_value=[sess('d1', None, P1)]):
                self.assertEqual(F.cmd_ps(args)['status'], 'running')
            scan.side_effect = TimeoutError
            with self.assertRaises(F.Fail) as failure:
                F.cmd_ps(args)
            self.assertEqual(failure.exception.kind, 'timeout')
            self.assertEqual(failure.exception.extra['phase'], 'process-inspection')

    def test_ps_and_mcp(self):
        with mock.patch.object(F, '_ps_sessions', lambda include_internal=True, readable=False: [sess('d1', None, P1)]), \
                mock.patch('frostline_ps.scan', lambda *a, **k: [{'pid': 7, 'comm': 'mldr', 'prefix': P3, 'age_s': 99.0}]), \
                mock.patch.object(F, 'MULTI', False):
            o = F.cmd_ps(F.parser().parse_args(['ps']))
        self.assertEqual((o['live'], o['clean'], o['leftover'][0]['pids']), (1, False, [7]))
        self.assertIn('kill 7', o['next'])


if __name__ == '__main__':
    unittest.main()
