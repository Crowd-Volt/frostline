"""tooling lane (TOOLING-GAP-AUDIT rows 3 and 11): `frostline wait --for ...` and the background job / cache readiness in status.
Run: python3 -m unittest canon/stack/tools/tests/test_wait.py"""
import hashlib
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
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-wait-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_wait as FW  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1000.0

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += s


class Parse(unittest.TestCase):
    def test_conditions_and_aliases(self):
        self.assertEqual(FW.parse(['first-ui']), ('first-ui', None))
        self.assertEqual(FW.parse(['run-done', 'agent-1']), ('run-done', 'agent-1'))
        self.assertEqual(FW.parse(['job:agent-1']), ('run-done', 'agent-1'))
        self.assertEqual(FW.parse(['file', '/tmp/x']), ('file', '/tmp/x'))
        for alias, cond in (('home', 'ready'), ('up', 'ready'), ('down', 'device-gone'), ('cache', 'cache-ready'), ('idle', 'background-idle')):
            self.assertEqual(FW.parse([alias])[0], cond)

    def test_usage(self):
        for bad, want in (([], 'needs a condition'), (['run-done'], 'needs NAME'), (['file'], 'needs PATH'), (['ready', 'x'], 'takes no argument'),
                          (['frist-ui'], 'did you mean first-ui'), (['file', 'a', 'b'], 'one condition')):
            with self.assertRaises(FW.Usage) as c:
                FW.parse(bad)
            self.assertIn(want, str(c.exception), bad)


class Wait(unittest.TestCase):
    def test_done_after_some_polls(self):
        c, n = Clock(), [0]

        def probe(cond, arg):
            n[0] += 1
            return n[0] >= 5, {'state': 'ready' if n[0] >= 5 else 'launching'}
        o = FW.wait('ready', None, probe, 30, clock=c.now, sleep=c.sleep)
        self.assertEqual((o['ok'], o['for'], o['seen'], o['waited_s']), (True, 'ready', {'state': 'ready'}, 1.0))

    def test_timeout_says_what_it_saw_and_what_next(self):
        c = Clock()
        o = FW.wait('run-done', 'agent-1', lambda *_: (False, {'run': 'agent-1', 'state': 'ready'}), 10, clock=c.now, sleep=c.sleep)
        self.assertEqual((o['ok'], o['error'], o['timeout_s']), (False, 'timeout', 10))
        self.assertIn('run-done agent-1 did not happen within 10 s (wall time); last seen: run=agent-1, state=ready', o['message'])
        self.assertIn('frostline run show agent-1', o['next'])
        self.assertLessEqual(o['waited_s'], 10.3)

    def test_stop_ends_at_once(self):
        def probe(cond, arg):
            raise FW.Stop('the launch failed', why='launch-failed', next='frostline doctor --last')
        o = FW.wait('first-ui', None, probe, 100)
        self.assertEqual((o['ok'], o['error'], o['why'], o['next']), (False, 'stopped', 'launch-failed', 'frostline doctor --last'))
        self.assertLess(o['waited_s'], 1)

    def test_file_wait_on_a_shared_box_stays_in_the_callers_own_devices(self) -> None:
        """the service user sees every box path: a member may look only inside a device they own; an admin and a solo box anywhere"""
        with tempfile.TemporaryDirectory() as d:
            root = Path(d) / 'devices'
            (root / 'alice').mkdir(parents=True)
            (root / 'bob').mkdir()
            (root / 'alice' / 'out.txt').write_text('x')
            outside = Path(d) / 'secret'
            outside.write_text('x')
            (root / 'alice' / 'link').symlink_to(outside)
            owners = {'alice': 'alice', 'bob': 'bob'}
            fake = mock.Mock(read_owner=lambda dev: owners[Path(dev).name], is_admin=lambda user: user == 'boss')
            with mock.patch.object(F, 'STATE', Path(d)), mock.patch.object(F, 'USERS', fake), \
                    mock.patch.object(F, 'MULTI', True), mock.patch.object(F, 'GATED', False):
                with mock.patch.object(F, 'CALLER', 'alice'):
                    self.assertIsNone(F.file_wait_refusal(str(root / 'alice' / 'out.txt')))
                    for other in (root / 'bob' / 'x', outside, root / 'alice' / 'link', Path('/etc/passwd'), root / 'alice' / '..' / 'bob' / 'x'):
                        self.assertIn('only inside your own devices', F.file_wait_refusal(str(other)) or '', str(other))
                with mock.patch.object(F, 'CALLER', 'boss'):
                    self.assertIsNone(F.file_wait_refusal('/etc/passwd'))
            with mock.patch.object(F, 'MULTI', False):
                self.assertIsNone(F.file_wait_refusal('/etc/passwd'))

    def test_file(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'done.json'
            self.assertEqual(FW.check_file(str(p)), (False, {'exists': False}))
            p.write_text('')
            self.assertEqual(FW.check_file(str(p)), (False, {'exists': True, 'bytes': 0}))
            p.write_text('{}')
            self.assertEqual(FW.check_file(str(p)), (True, {'exists': True, 'bytes': 2}))

    def test_client_waits_for_a_file_as_the_caller(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / 'late.txt'
            ready = Path(d) / 'ready'
            # the file is written once the child has imported the client, however long that takes on a loaded box (a fixed 0.8 s
            # sleep let the file exist before the wait began: waited_s ~ 0), so what is asserted is that the wait saw the file appear
            code = ('import sys, pathlib; sys.argv = ["frostline", "wait", "--for", "file", %r, "--timeout", "60", "--json"]; sys.path.insert(0, %r)\n'
                    'import frostline_client as C; C.SUDO = "/bin/false"; pathlib.Path(%r).write_text("1"); C.main()' % (str(p), str(HERE), str(ready)))
            proc = subprocess.Popen([sys.executable, '-B', '-c', code], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                    stdin=subprocess.DEVNULL, env=dict(os.environ, FROSTLINE_HOME=str(HERE.parent.parent)))
            end = time.monotonic() + 60
            while not ready.exists() and time.monotonic() < end and proc.poll() is None:
                time.sleep(0.05)
            time.sleep(0.3)
            p.write_text('done')
            out, err = proc.communicate(timeout=90)
            o = json.loads(out.strip().splitlines()[-1])
            self.assertEqual((proc.returncode, o['ok'], o['for'], o['seen']['bytes']), (0, True, 'file', 4), err)
            self.assertGreaterEqual(o['waited_s'], 0)


class Background(unittest.TestCase):
    def test_idle_queued_running(self):
        self.assertEqual(FW.background(None, False, {}, False), {'job': None, 'running': False, 'queued': False})
        self.assertIn('queued', FW.background(None, False, {}, True)['job'])
        o = FW.background({'pid': 1, 'kind': 'reorder', 'at': 900.0}, True, {'reorder': [{'seconds': 26.5}, {'seconds': 30.6}]}, False, now=930.0)
        self.assertEqual((o['job'], o['since_s'], o['typical_s'], o['eta_s']), ('load-order pass', 30.0, 57.1, 27.1))
        o = FW.background({'pid': 1, 'kind': 'build', 'at': 900.0}, True, {}, False, now=1000.0)
        self.assertEqual((o['job'], o['eta_s']), ('shared-cache build', None))
        self.assertIn('5 to 30 min', o['eta_note'])
        o = FW.background({'kind': 'build', 'at': 900.0}, True, {'started': 100.0, 'finished': 700.0}, False, now=1000.0)
        self.assertEqual(o['eta_s'], 500.0)

    def test_an_overdue_pass_says_so_and_names_its_holder(self):   # lab 2 t142: "eta_s 0.0" for 1,200 s
        me = os.getpid()
        o = FW.background({'pid': me, 'kind': 'reorder', 'at': 100.0}, True, {'reorder': [{'seconds': 60.0}]}, False, now=1300.0)
        self.assertEqual((o['eta_s'], o['overdue_s'], o['holder_pid'], o['holder_alive']), (0.0, 1140.0, me, True))
        self.assertIn('longer than the last load-order pass', o['eta_note'])
        self.assertGreaterEqual(o['holder_cpu_s'], 0)
        gone = FW.background({'pid': 2 ** 22 + 12345, 'kind': 'reorder', 'at': 100.0}, True, {}, False, now=200.0)
        self.assertEqual((gone['holder_alive'], 'holder_cpu_s' in gone), (False, False))

    def test_a_stalled_pass_stops_the_wait(self):
        now = [0.0]
        p = FW.Progress(clock=lambda: now[0])
        busy = {'job': 'load-order pass', 'running': True, 'holder_pid': 7, 'holder_alive': True, 'holder_cpu_s': 5.0, 'typical_s': 60.0, 'overdue_s': 10.0}
        self.assertIsNone(p.stalled(busy))
        now[0] = 500.0
        self.assertIsNone(p.stalled(busy))   # quiet, but not overdue enough: a pass may wait on the disk
        late = dict(busy, overdue_s=400.0)
        self.assertIn('has used no CPU for 500 s', p.stalled(late))
        self.assertIsNone(p.stalled(dict(late, holder_cpu_s=6.0)))   # it works again: the clock starts over
        now[0] = 560.0
        self.assertIsNone(p.stalled(dict(late, holder_cpu_s=6.0)))
        dead = dict(busy, holder_alive=False)
        self.assertIsNone(p.stalled(dead))
        now[0] = 700.0
        self.assertIn('pid 7) is gone', p.stalled(dead))
        self.assertIsNone(p.stalled({'job': None, 'running': False}))

    def test_cache_ready_requires_a_current_admission(self):
        self.assertTrue(F._cache_ready({'admitted_key': 'current', 'last_launch': 'not-admitted'}))
        self.assertFalse(F._cache_ready({'last_launch': 'admitted', 'background': 'done'}))
        self.assertIsNone(F._cache_ready({'state': 'lab route'}))


class Cli(unittest.TestCase):
    def wait(self, *argv, session=None, alive=True, **patches):
        a = F.parser().parse_args(['wait'] + list(argv))
        ps = [mock.patch.object(F, 'read_session', lambda: session), mock.patch.object(F, 'supervisor_alive', lambda s: alive),
              mock.patch.object(F, 'app_pid', lambda s: None), mock.patch.object(F, 'WAIT_GRACE_S', 0.3)] + [mock.patch.object(F, k, v) for k, v in patches.items()]
        for p in ps:
            p.start()
        try:
            return F.cmd_wait(a)
        finally:
            for p in ps:
                p.stop()

    def test_ready_and_first_ui(self):
        s = {'id': 's', 'state': 'ready', 'first_ui': 1.0, 't_up': time.time() - 7}
        self.assertEqual(self.wait('--for', 'ready', session=s)['seen']['state'], 'ready')
        self.assertTrue(self.wait('--for', 'first-ui', session=dict(s, state='launching'))['ok'])
        with self.assertRaises(F.Fail) as c:
            self.wait('--for', 'ready', '--timeout', '0.3', session=dict(s, state='launching'))
        self.assertEqual(c.exception.kind, 'timeout')
        self.assertIn('ready did not happen within 0.3 s', c.exception.message)
        self.assertEqual(c.exception.extra['seen']['state'], 'launching')

    def test_ready_on_a_failed_launch_stops_at_once(self):
        clock = Clock()
        wait = FW.wait

        def run_with_clock(*args):
            return wait(*args, clock=clock.now, sleep=clock.sleep)

        with mock.patch.object(time, 'time', clock.now), mock.patch.object(FW, 'wait', run_with_clock):
            with self.assertRaises(F.Fail) as c:
                self.wait('--for', 'ready', '--timeout', '60', session={'id': 's', 'state': 'failed', 'reason': 'no first UI'}, alive=False)
        self.assertEqual(c.exception.kind, 'no-session')
        self.assertIn('failed: no first UI', c.exception.message)
        self.assertEqual(c.exception.extra['waited_s'], 0.5)

    def test_up_started_beside_the_wait_gets_a_grace(self):   # MEASURED on lab-clean1
        states = [{'id': 'old', 'state': 'ended', 'reason': 'down'}] * 3 + [{'id': 'new', 'state': 'launching', 't_up': time.time()}] * 2 + \
            [{'id': 'new', 'state': 'ready', 'first_ui': 1.0, 't_up': time.time()}] * 50
        it = iter(states)
        a = F.parser().parse_args(['wait', '--for', 'ready', '--timeout', '20'])
        with mock.patch.object(F, 'read_session', lambda: next(it)), mock.patch.object(F, 'supervisor_alive', lambda s: s['id'] == 'new'), \
                mock.patch.object(F, 'WAIT_GRACE_S', 5.0):
            self.assertEqual(F.cmd_wait(a)['seen']['state'], 'ready')

    def test_device_gone(self):
        self.assertTrue(self.wait('--for', 'device-gone', session=None)['ok'])
        self.assertTrue(self.wait('--for', 'down', session={'id': 's', 'state': 'ended'}, alive=False)['ok'])
        with self.assertRaises(F.Fail) as c:
            self.wait('--for', 'device-gone', '--timeout', '0.3', session={'id': 's', 'state': 'ready'})
        self.assertIn('frostline down', c.exception.extra['next'])

    def test_cache_and_background(self):
        idle = {'job': None, 'running': False, 'queued': False}
        ok = {'admitted_key': 'current', 'last_launch': 'admitted', 'background': 'done', 'build_queued': False}
        self.assertTrue(self.wait('--for', 'cache-ready', _background_state=lambda: idle, _shared_cache_state=lambda s=None: ok)['ok'])
        self.assertTrue(self.wait('--for', 'background-idle', _background_state=lambda: idle, _shared_cache_state=lambda s=None: ok)['ok'])
        with self.assertRaises(F.Fail) as c:   # uncached and nothing building: waiting cannot help
            self.wait('--for', 'cache-ready', '--timeout', '30', _background_state=lambda: idle,
                      _shared_cache_state=lambda s=None: {'last_launch': 'not-admitted', 'background': 'done', 'uncached': True})
        self.assertIn('frostline setup', c.exception.extra['next'])
        busy = {'job': 'shared-cache build', 'running': True, 'queued': False, 'eta_s': 400.0}
        with self.assertRaises(F.Fail) as c:
            self.wait('--for', 'background-idle', '--timeout', '0.3', _background_state=lambda: busy, _shared_cache_state=lambda s=None: ok)
        self.assertEqual((c.exception.kind, c.exception.extra['seen']['eta_s']), ('timeout', 400.0))

    def test_fresh_install_is_ready_during_background_passes(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            root = home / 'protected/dyld'
            manifest = b'current kit'
            (home / 'KIT-MANIFEST.sha256').write_bytes(manifest)
            recipe = home / 'recipe.json'
            recipe.write_text(json.dumps({'kit': {'recipe_content_sha256': 'recipe'}}))
            runtime_receipt = home / 'receipt.json'
            runtime_receipt.write_text(json.dumps({'manifest_sha256': 'runtime-manifest'}))
            derived = {'path': str(home), 'receipt_sha256': hashlib.sha256(runtime_receipt.read_bytes()).hexdigest()}
            machine = {'kit_recipe_sha256': 'recipe', 'derived': {'runtime': derived},
                       'runtime_base': {'receipt_sha256': 'base'}}
            machine_path = home / 'machine.json'
            machine_path.write_text(json.dumps(machine))
            generation = {'version': 4, 'runtime_manifest': 'runtime-manifest', 'base_receipt': 'base'}
            key = hashlib.sha256(json.dumps(generation, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
            directory = root / key
            directory.mkdir(parents=True)
            cache = directory / 'dyld_sim_shared_cache_arm64'
            cache.write_bytes(b'x')
            (directory / 'receipt.json').write_text(json.dumps({'kind': 'frostline-derived-dyld-cache',
                'generation': generation, 'files': [{'name': cache.name, 'bytes': 1}]}))
            index = root / 'kit-generations.json'
            index.write_text(json.dumps({'manifest:' + hashlib.sha256(manifest).hexdigest(): {'key': key}}))
            cfg = mock.Mock(home=home, protected=home / 'protected')
            bg = {'job': 'load-order pass', 'running': True, 'queued': False}
            with mock.patch.multiple(F, INSTALLED=True, CFG=cfg, R=home, RECIPE=recipe, _cache_tools_problem=lambda: None,
                                     _bg_record=lambda: {'state': 'done'}, stored_sessions=lambda: {},
                                     _launch_caches=lambda r: {'dyld_cache': {'state': 'not-admitted'}},
                                     own_app_run=lambda s: None):
                state = F._shared_cache_state({'t_up': 1})
                self.assertEqual(state['last_launch'], 'not-admitted')
                result = self.wait('--for', 'cache-ready', '--timeout', '0', _background_state=lambda: bg,
                                   _shared_cache_state=lambda: state)
                self.assertEqual(result['seen']['admitted_key'], key)
                self.assertTrue(result['seen']['background_running'])
                (home / 'KIT-MANIFEST.sha256').write_bytes(b'different kit')
                self.assertFalse(F._cache_ready(F._shared_cache_state()))
                (home / 'KIT-MANIFEST.sha256').write_bytes(manifest)
                original = runtime_receipt.read_text()
                runtime_receipt.write_text(json.dumps({'manifest_sha256': 'different manifest'}))
                self.assertFalse(F._cache_ready(F._shared_cache_state()))
                runtime_receipt.write_text(original)
                machine['runtime_base']['receipt_sha256'] = 'different runtime'
                machine_path.write_text(json.dumps(machine))
                self.assertFalse(F._cache_ready(F._shared_cache_state()))

    def test_usage_and_mcp(self):
        with self.assertRaises(F.Fail) as c:
            self.wait('--for', 'nonsense')
        self.assertEqual(c.exception.kind, 'usage')


if __name__ == '__main__':
    unittest.main()
