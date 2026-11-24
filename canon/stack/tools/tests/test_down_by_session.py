"""down-by-session (REVIEW-1263 F4/F5; release B8's "stop requested" kill, 2026-11-22 19:25:28Z): a stop that one caller meant for the
session it saw must never reach a NEWER session on the same device.

B8: the session keeper of an MCP connection ran `frostline --device a-t715chk down` 120 s after the connection left; by then the
chain's next `up settings` had published its own session on that device, and the device-addressed down stopped it 3.2 s in.

Each caller that stops a device for a reason of its own now names what it means: the keeper (--started-before its connection's
gone_at), the idle exec-host takeover, the background-recording stop and down --all (--session SID). A down that finds another
session is a no-op that says so (not_current). A person's `down` (no --session) still stops whatever is there, but after its wait it
acts only on the session it read first (F4). Every stop asked is kept, with who asked, in RUN/stop-requests.jsonl.

Each test drives the real `_cmd_down` of frostline.py against a scratch device folder; the callers' subprocess is routed to it.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_down_by_session"""
import argparse
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
os.environ['FROSTLINE_HOME'] = str(TOOLS.parent)
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='down-by-session-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_session as SES  # noqa: E402


class Box:
    """a scratch AGENT_ROOT with devices/<name>/session.json and a run folder per session; `down` runs the real _cmd_down on it"""

    def __init__(self, test):
        td = tempfile.TemporaryDirectory()
        test.addCleanup(td.cleanup)
        self.root = Path(td.name)
        self.killed, self.alive = [], {}   # killrun calls (session id, signal); session id -> supervisor alive
        self.waits = {}   # session id -> callable run at each supervisor_alive poll (to change the world during down's wait)
        self.exec_stops = []   # the sid each stop_execs call was limited to
        self.downs = []   # every `down` argv routed here
        self.others = []   # every other verb routed here
        st = ExitStack()
        test.addCleanup(st.close)
        for name, value in (('AGENT_ROOT', self.root), ('MULTI', False), ('CALLER', None), ('INSTALLED', True),
                            ('supervisor_alive', self.supervisor_alive), ('killrun', self.killrun),
                            ('reap_leftovers', lambda s: (self.killed.append((s['id'], 'reap')), ([], []))[1]),
                            ('shutdown_resources', lambda s, left=None: {'cleanup_verified': True}),
                            ('stop_execs', self.stop_execs), ('app_pid', lambda s: None), ('_keep_audio', lambda s: None),
                            ('_learn_services_at_down', lambda s, alive: None), ('_cache_reorder_kick', lambda: None),
                            ('_bg_release_if_due', lambda: None), ('_bg_hold', lambda: None)):
            st.enter_context(mock.patch.object(F, name, value))
        self.device('default')

    # ---- the world
    def device(self, name):
        F.STATE = self.root / 'devices' / name if name != 'default' else self.root
        F.SESSION = F.STATE / 'session.json'
        F.DEVICE = None if name == 'default' else name
        F.STATE.mkdir(parents=True, exist_ok=True)
        return F.STATE

    def publish(self, device, sid, state='ready', t_up=None, alive=True, **more):
        """the record an `up` publishes on DEVICE (replacing the one there), with a run folder and a launch-secrets file"""
        d = self.device(device)
        run = self.root / 'runs' / sid
        run.mkdir(parents=True, exist_ok=True)
        secrets = run / 'launch-secrets'
        secrets.write_text('x')
        rec = dict({'id': sid, 'device': None if device == 'default' else device, 'state': state, 't_up': t_up or time.time(),
                    'run': str(run), 'prefix': str(self.root / 'pfx' / sid), 'supervisor_pid': 1, 'secrets': {'file': str(secrets)}}, **more)
        (d / 'session.json').write_text(json.dumps(rec))
        self.alive[sid] = alive
        return rec

    def record(self, device):
        return json.loads(((self.root / 'devices' / device) if device != 'default' else self.root).joinpath('session.json').read_text())

    def stop_files(self, device):
        d = (self.root / 'devices' / device) if device != 'default' else self.root
        return sorted(p.name for p in d.glob('stop-*'))

    def requests(self, sid):
        p = self.root / 'runs' / sid / F.STOP_REQUESTS
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def untouched(self, test, device, sid):
        """the session SID on DEVICE: not killed, no stop file, record not ended, launch secrets still there"""
        rec = self.record(device)
        test.assertEqual(rec['id'], sid)
        test.assertNotIn(rec['state'], ('ended', 'failed'))
        test.assertNotIn('stop_by', rec)
        test.assertNotIn('stop-' + sid, self.stop_files(device))
        test.assertNotIn(sid, [k for k, _ in self.killed])
        test.assertTrue(Path(rec['secrets']['file']).exists(), 'its launch secrets were deleted')

    # ---- fakes of the process world
    def supervisor_alive(self, s):
        hook = self.waits.get(s.get('id'))
        if hook:
            hook()
        if self.alive.get(s.get('id')) and (F.STATE / ('stop-' + s['id'])).exists():   # a supervisor that sees its stop file ends
            self.alive[s['id']] = False
            F.supervisor_merge(s['id'], dict(s), {'state': 'ended', 'ended': time.time(), 'reason': 'down'})
        return self.alive.get(s.get('id'), False)

    def stop_execs(self, grace=3.0, sid=None):
        self.exec_stops.append(sid)
        return []

    def killrun(self, s, sig):
        if sig:
            self.killed.append((s['id'], sig))
        return []

    # ---- `frostline [--device D] down ...` as the service runs it
    def down(self, device='default', **opts):
        self.device(device)
        a = argparse.Namespace(timeout=5, all=False, wait=False, purge=False, session=None, started_before=None, why=None, unclaimed=False)
        for k, v in opts.items():
            setattr(a, k, v)
        with mock.patch.object(F.time, 'sleep', lambda _s: None):
            return F.cmd_down(a)

    def run_cli(self, argv, **kw):
        """a subprocess.run of `frostline ... down ...` (the service's, or the member client's): answered by down() above"""
        argv = [str(x) for x in argv]
        if 'down' not in argv:   # another verb (the keeper's `data clear`): noted, answered ok
            self.others.append(argv)
            text = json.dumps({'ok': True}) + '\n'
            return subprocess.CompletedProcess(argv, 0, text.encode() if not kw.get('text') else text, b'' if not kw.get('text') else '')
        i = argv.index('down')
        dev = argv[argv.index('--device') + 1] if '--device' in argv[:i] else 'default'
        p = argparse.ArgumentParser()
        for flag in ('--session', '--why', '--timeout'):
            p.add_argument(flag)
        p.add_argument('--started-before', type=float)
        p.add_argument('--json', action='store_true')
        p.add_argument('--no-refill', action='store_true')
        p.add_argument('--only-unclaimed', dest='unclaimed', action='store_true')
        o = p.parse_args(argv[i + 1:])
        self.downs.append(argv)
        try:
            out = self.down(dev, session=o.session, started_before=o.started_before, why=o.why, unclaimed=o.unclaimed)
            rc = 0
        except F.Fail as e:
            out, rc = {'ok': False, 'error': e.kind, 'message': str(e)}, 1
        text = json.dumps(out) + '\n'
        return subprocess.CompletedProcess(argv, rc, text.encode() if not kw.get('text') else text, b'' if not kw.get('text') else '')


class AddressedDown(unittest.TestCase):
    def test_partial_teardown_names_the_resources_that_remain(self) -> None:
        box = Box(self)
        box.publish('default', 'partial')
        with mock.patch.object(F, 'reap_leftovers', return_value=([321], [])), \
                mock.patch.object(F, 'shutdown_resources', return_value={
                    'cleanup_verified': False, 'runtime_stopped': False,
                    'private_mounts': 'remaining',
                }):
            result = box.down()
        self.assertFalse(result['ok'])
        self.assertEqual(result['teardown'], 'partial')
        self.assertEqual(result['remaining_resources'], [
            {'kind': 'runtime-processes', 'count': 1},
            {'kind': 'private-mounts'},
        ])

    def setUp(self):
        self.box = Box(self)

    def test_a_stop_named_for_an_older_session_does_not_touch_the_newer_one(self):
        self.box.publish('a-x', 'new')
        out = self.box.down('a-x', session='old', why='test')
        self.assertTrue(out['ok'])
        self.assertTrue(out['not_current'])
        self.assertEqual(out['current'], 'new')
        self.assertIn('nothing was stopped', out['message'])
        self.box.untouched(self, 'a-x', 'new')
        req = self.box.requests('new')
        self.assertEqual([(r['action'], r['addressed']) for r in req], [('refused', {'session': 'old'})])
        self.assertEqual(req[0]['why'], 'test')
        self.assertEqual(req[0]['pid'], os.getpid())

    def test_a_stop_named_for_the_current_session_stops_it_and_says_who_asked(self):
        self.box.publish('a-x', 'cur')
        out = self.box.down('a-x', session='cur', why='the test asks')
        self.assertTrue(out['ok'])
        self.assertNotIn('not_current', out)
        rec = self.box.record('a-x')
        self.assertEqual(rec['state'], 'ended')
        self.assertEqual(rec['stop_by']['why'], 'the test asks')
        self.assertEqual(rec['stop_by']['addressed'], {'session': 'cur'})
        self.assertEqual(rec['stop_by']['pid'], os.getpid())
        self.assertEqual(rec['stop_by']['verb'], 'down')
        self.assertEqual(self.box.exec_stops, ['cur'])   # F6: only this session's execs
        self.assertEqual([r['action'] for r in self.box.requests('cur')], ['stop'])

    def test_a_person_down_by_device_still_stops_whatever_is_there(self):
        self.box.publish('a-x', 'any')
        out = self.box.down('a-x')
        self.assertTrue(out['ok'])
        self.assertEqual(self.box.record('a-x')['state'], 'ended')
        self.assertEqual(self.box.record('a-x')['stop_by']['addressed'], {'device': 'a-x'})

    def test_after_its_wait_down_acts_only_on_the_session_it_read_first(self):
        """REVIEW-1263 F4: down reads A and waits; A ends and an `up` that waited on the device lock publishes B. Before the fix
        `s = read_session() or s` made down delete B's launch secrets, KILL B's run and write B ended."""
        box = self.box
        box.publish('a-x', 'A')
        polls = [0]

        def a_ends_and_b_starts():
            polls[0] += 1
            if polls[0] == 2:
                box.alive['A'] = False
                box.publish('a-x', 'B', state='launching')
                box.device('a-x')
        box.waits['A'] = a_ends_and_b_starts
        out = box.down('a-x')
        self.assertEqual(out['session'], 'A')
        self.assertEqual(out['superseded_by'], 'B')
        box.untouched(self, 'a-x', 'B')
        self.assertIn(('A', 'KILL'), box.killed)


    def test_down_all_refuses_a_session_flag(self):
        with self.assertRaises(F.Fail) as e:
            self.box.down('default', all=True, session='x')
        self.assertEqual(e.exception.kind, 'usage')


class Keeper(unittest.TestCase):
    """the session keeper tears a device down after its connection has been gone for the grace (frostline_session.keep_loop)"""

    def setUp(self):
        self.box = Box(self)
        td = tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        st = ExitStack()
        self.addCleanup(st.close)
        st.enter_context(mock.patch.dict(os.environ, {'XDG_STATE_HOME': td.name}))
        self.stopped_devices = []
        st.enter_context(mock.patch.object(SES.subprocess, 'run', self.box.run_cli))
        self.stop_kw = []
        st.enter_context(mock.patch('frostline_svc.stop_device', lambda device, live=None, **k: (self.stopped_devices.append(device),
                                                                                                 self.stop_kw.append(k), [])[2]))
        st.enter_context(mock.patch.object(SES, 'connected', lambda rec: False))

    def keep(self, sid, publish_at):
        """the connection of SID is gone from t=1000; at clock PUBLISH_AT (None: never) the device's next `up` publishes a session.
        -> the keeper's answer"""
        SES.start(sid, grace=10, kind='mcp', pid=os.getpid())
        now, said = [1000.0], []

        def sleep(_s):
            now[0] += 1.0
            if publish_at is not None and now[0] == publish_at:
                self.box.publish(SES.device_of(sid), 'next-up', state='launching', t_up=now[0])
            if now[0] > 1100:
                SES.end(sid)
        with mock.patch.object(F.time, 'time', lambda: now[0]):
            why = SES.keep_loop(sid, '/client', poll=0, clock=lambda: now[0], sleep=sleep, say=said.append)
        return why, said

    def test_B8_a_session_started_after_the_connection_left_is_left_alone(self):
        self.box.publish('a-t715chk', 'mcp-own', t_up=900.0)   # the device session the connection used, before it left
        why, said = self.keep('t715chk', publish_at=1005.0)   # the chain's next `up settings`, 5 s after the connection left
        self.assertEqual(why, 'left')
        self.box.untouched(self, 'a-t715chk', 'next-up')
        self.assertEqual(self.stopped_devices, [], 'the keeper stopped the services of a device a newer session runs on')
        self.assertIn('left alone', said[-1])
        refused = self.box.requests('next-up')
        self.assertEqual(refused[0]['action'], 'refused')
        self.assertIn('session keeper', refused[0]['why'])
        self.assertIsNone(SES.read('t715chk'))

    def test_the_connections_own_session_is_still_torn_down(self):
        self.box.publish('a-k2', 'mine', t_up=990.0)
        why, said = self.keep('k2', publish_at=None)
        self.assertEqual(why, 'left')
        rec = self.box.record('a-k2')
        self.assertEqual(rec['state'], 'ended')
        self.assertIn('session keeper: agent session k2 left', rec['stop_by']['why'])
        self.assertEqual(rec['stop_by']['addressed'], {'started_before': 1000.0})
        self.assertEqual(self.stopped_devices, ['a-k2'])


    def test_F1_an_up_inside_the_keepers_poll_second_is_left_alone(self):
        """REVIEW-1286 F1: the connection said it left at 1000.2 (mark_left, its input ended); a script's next `up` began at 1000.3;
        the keeper, on a 1 s poll, first saw the process gone at 1001.0. Before the fix gone_at was 1001.0 and the up was stopped"""
        box = self.box
        box.publish('a-f1', 'mcp-own', t_up=900.0)
        SES.start('f1', grace=10, kind='mcp', pid=os.getpid())
        self.assertIsNone(SES.mark_left('f1', os.getpid() + 1, clock=lambda: 999.0), 'another process may not say this one left')
        SES.mark_left('f1', os.getpid(), clock=lambda: 1000.2)
        box.publish('a-f1', 'next-up', state='launching', t_up=1000.3)
        now, said = [1001.0], []

        def sleep(_s):
            now[0] += 1.0
            if now[0] > 1100:
                SES.end('f1')
        with mock.patch.object(F.time, 'time', lambda: now[0]):
            why = SES.keep_loop('f1', '/client', poll=1.0, clock=lambda: now[0], sleep=sleep, say=said.append)
        self.assertEqual(why, 'left')
        box.untouched(self, 'a-f1', 'next-up')
        self.assertEqual(self.stopped_devices, [])

    def test_F1_the_keeper_wakes_when_the_connection_ends_not_on_its_next_poll(self):
        """real time, real pidfd: the connection is killed at +0.3 s and the next `up` begins at +0.8 s; a keeper polling every
        1 s would stamp the leaving at about +1.0 s, after that up began"""
        import threading
        box = self.box
        box.publish('a-f1b', 'mcp-own', t_up=time.time() - 60)
        child = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        SES.start('f1b', grace=5, kind='mcp', pid=child.pid)
        stamps = {}

        def leave_then_up():
            stamps['killed'] = time.time()
            child.kill()
            time.sleep(0.5)
            stamps['next_up'] = time.time()
            box.publish('a-f1b', 'next-up', state='launching', t_up=stamps['next_up'])
        timer = threading.Timer(0.3, leave_then_up)
        timer.start()
        self.addCleanup(timer.cancel)
        real_connected = SES.__dict__['connected'] if not isinstance(SES.connected, mock.Mock) else None
        with mock.patch.object(SES, 'connected', REAL_CONNECTED):
            why = SES.keep_loop('f1b', '/client', poll=1.0)
        self.assertIsNotNone(real_connected)
        self.assertEqual(why, 'left')
        box.untouched(self, 'a-f1b', 'next-up')
        refused = box.requests('next-up')
        self.assertLess(refused[0]['addressed']['started_before'], stamps['next_up'])

    def test_F3_session_end_stops_what_runs_on_the_sessions_device_even_with_a_stale_gone_at(self):
        """REVIEW-1286 F3: gone_at from a disconnect earlier in the grace; the agent came back as a CLI caller and started a session
        on its device; `frostline session end` reported success, deleted the record and left that device up"""
        from test_dev import FCL
        box = self.box
        SES.start('s1', kind='mcp', pid=os.getpid())
        SES.update('s1', gone_at=1000.0)
        box.publish('a-s1', 'live', t_up=1010.0)
        with redirect_stdout(io.StringIO()) as out:
            rc = FCL.session_as_caller(['session', 'end', 's1'], True)
        self.assertEqual(rc, 0, out.getvalue())
        self.assertEqual(box.record('a-s1')['state'], 'ended')
        self.assertEqual(self.stopped_devices, ['a-s1'])
        self.assertIsNone(SES.read('s1'))
        self.assertTrue(box.record('a-s1')['stop_by']['why'].startswith('session end'))

    def test_F3_session_end_whose_down_failed_keeps_the_session_and_says_so(self):
        from test_dev import FCL
        SES.start('s2', kind='cli')
        failed = subprocess.CompletedProcess([], 1, (json.dumps({'ok': False, 'error': 'timeout', 'message': 'still tearing down'}) + '\n').encode(), b'')
        with mock.patch.object(SES.subprocess, 'run', lambda argv, **kw: failed), redirect_stdout(io.StringIO()) as out, \
                mock.patch.object(sys, 'stderr', io.StringIO()):
            rc = FCL.session_as_caller(['session', 'end', 's2'], True)
        self.assertEqual(rc, 1)
        self.assertFalse(json.loads(out.getvalue())['ok'])
        self.assertIsNotNone(SES.read('s2'), 'the session record went while its device is still up')

    def test_F5a_the_keeper_leaves_the_services_and_data_of_a_session_that_superseded_its_own(self):
        """REVIEW-1286 F5a: the keeper's down reads A (began before the connection left) and waits; A ends and B publishes; down
        answers superseded_by B. Before the fix the keeper then stopped every service of the device and cleared its saved data"""
        box = self.box
        box.publish('a-s5', 'A', t_up=900.0)
        polls = [0]

        def a_ends_b_starts():
            polls[0] += 1
            if polls[0] == 2:
                box.alive['A'] = False
                box.publish('a-s5', 'B', state='launching', t_up=1120.1)
                box.device('a-s5')
        box.waits['A'] = a_ends_b_starts
        SES.start('s5', grace=10, kind='mcp', pid=os.getpid())
        SES.update('s5', anon=True)
        why, said = self.keep('s5', publish_at=None)
        self.assertEqual(why, 'left')
        box.untouched(self, 'a-s5', 'B')
        self.assertEqual(self.stopped_devices, [])
        self.assertEqual(box.others, [], 'the keeper cleared the saved data of the newer session')

    def test_F5b_with_only_its_ended_session_left_the_keeper_stops_only_what_began_before_it_left(self):
        box = self.box
        box.publish('a-s6', 'A', state='ended', t_up=900.0, alive=False)
        SES.start('s6', grace=10, kind='mcp', pid=os.getpid())
        SES.update('s6', anon=True)
        why, said = self.keep('s6', publish_at=None)
        self.assertEqual(why, 'left')
        self.assertEqual(self.stopped_devices, ['a-s6'])
        self.assertEqual(self.stop_kw, [{'before': 1000.0}])
        self.assertEqual(box.others, [], 'saved data a newer up may be staging for was cleared')


class InternalCallers(unittest.TestCase):
    def setUp(self):
        self.box = Box(self)

    def test_exec_host_takeover_never_stops_a_newer_session_on_the_helpers_device(self):
        box = self.box
        helper = box.publish('flb-u1', 'helper', exec_host={'idle_s': 600}, app_data={'store': '/s'}, ready_at=1.0)
        d = box.root / 'devices' / 'flb-u1'

        def run(argv, **kw):   # the helper ended by itself; a newer session took the device before the takeover's down ran
            box.publish('flb-u1', 'newer')
            return box.run_cli(argv, **kw)
        with mock.patch.object(F.subprocess, 'run', run):
            took = F.take_over_exec_host(d / 'session.json', helper)
        self.assertNotIn('ended', took)
        self.assertIn('newer', took['error'])
        box.untouched(self, 'flb-u1', 'newer')

    def test_background_recording_stop_never_stops_a_newer_background_session(self):
        box = self.box
        box.publish(F.BG_DEVICE, 'rec-1')

        def run(argv, **kw):
            box.publish(F.BG_DEVICE, 'bgcache-build')   # the cache build started on the device after the recording was read
            return box.run_cli(argv, **kw)
        with mock.patch.object(F, '_bg_generating', lambda: False), mock.patch.object(F.subprocess, 'run', run):
            got = F._bg_stop_recording()
        self.assertEqual(got['session'], 'rec-1')
        box.untouched(self, F.BG_DEVICE, 'bgcache-build')

    def down_all(self, devices, before_down=None):
        """down --all over DEVICES as the box has them now; BEFORE_DOWN(device) runs just before that device's own down.
        `ps` (the listing and the still-live check) reports what each device runs at that moment, newer sessions included"""
        box = self.box
        import frostline_ps as PS

        def listing(include_internal=True, **k):
            rows = []
            for d in devices:
                rec = box.record(d)
                if rec['state'] not in ('ended', 'failed'):
                    rows.append({'device': d, 'session': rec['id'], 'app': None, 'prefix': None, 'owner': None, 'state': rec['state']})
            return rows

        def run(argv, **kw):
            dev = argv[argv.index('--device') + 1]
            if before_down:
                before_down(dev)
            return box.run_cli(argv, text=True)
        with mock.patch.object(F, '_ps_sessions', listing), mock.patch.object(F.subprocess, 'run', run), \
                mock.patch.object(PS, 'scan', lambda: []), mock.patch.object(PS, 'table', lambda a, b: {'leftover': []}):
            return box.down('default', all=True)

    def test_down_all_never_stops_a_session_that_started_after_its_listing(self):
        """the still-live check sees the newer session on a-2: it must not count as one this down --all failed to stop
        (REVIEW-1286 test gap: the old mock filtered it out, so reverting live_fn's filter stayed green)"""
        box = self.box
        box.publish('a-1', 'one')
        box.publish('a-2', 'two')

        def later(dev):
            if dev == 'a-2':
                box.alive['two'] = False
                box.publish('a-2', 'later')   # 'two' ended; another `up` published on a-2 before down --all reached it
        out = self.down_all(['a-1', 'a-2'], later)
        self.assertTrue(out['ok'])
        self.assertEqual(out['started_meanwhile'], ['a-2'])
        self.assertEqual(out['still_live'], [])
        self.assertEqual(box.record('a-1')['state'], 'ended')
        box.untouched(self, 'a-2', 'later')

    def test_F2a_down_all_never_stops_a_standby_claimed_after_its_listing(self):
        """REVIEW-1286 F2a: a warm claim keeps the standby's session id; down --all listed the unclaimed standby, an `up --warm`
        claimed it before down --all reached the device, and `--session sb-1` alone matched the claimed app"""
        box = self.box
        box.publish('a-sb', 'sb-1', state='standby', t_up=900.0, standby={'cpus': 2})

        def claim(dev):
            rec = box.record('a-sb')
            rec.update(state='ready', standby=dict(rec['standby'], claimed_at=1050.0, claim_bundle_id='com.example.app'))
            (box.root / 'devices' / 'a-sb' / 'session.json').write_text(json.dumps(rec))
        out = self.down_all(['a-sb'], claim)
        self.assertTrue(out['ok'])
        self.assertEqual(out['started_meanwhile'], ['a-sb'])
        box.untouched(self, 'a-sb', 'sb-1')
        self.assertIn('--only-unclaimed', box.downs[0])

    def test_F2b_a_down_waits_for_a_warm_claim_in_progress_and_leaves_the_claimed_app(self):
        """REVIEW-1286 F2b: `up --warm` holds standby-claim.lock while it stages (seconds) and writes claimed_at only at the end.
        The keeper's `down --started-before` came in during the staging: it must see the claim whole, not stop the standby"""
        import fcntl
        box = self.box
        box.publish('a-w', 'sb-2', state='standby', t_up=900.0, standby={'cpus': 2})
        d = box.device('a-w')
        held = os.open(d / 'standby-claim.lock', os.O_RDWR | os.O_CREAT, 0o600)   # _up_warm, inside stage_app()
        fcntl.flock(held, fcntl.LOCK_EX)
        self.addCleanup(lambda: os.path.exists('/proc/self/fd/%d' % held) and os.close(held))
        claimed = []

        def claim_finishes(_s):   # down waits on the lock; the claim finishes and lets go of it
            if not claimed:
                rec = box.record('a-w')
                rec.update(state='launching', standby=dict(rec['standby'], claimed_at=1005.0, claim_bundle_id='com.example.app'))
                (d / 'session.json').write_text(json.dumps(rec))
                os.close(held)
                claimed.append(1)
        box.device('a-w')
        a = argparse.Namespace(timeout=5, all=False, wait=False, purge=False, session=None, started_before=1000.0, why='keeper', unclaimed=False)
        with mock.patch.object(F.time, 'sleep', claim_finishes):
            out = F.cmd_down(a)
        self.assertTrue(claimed, 'down did not wait for the claim in progress')
        self.assertTrue(out.get('not_current'), out)
        box.untouched(self, 'a-w', 'sb-2')

    def test_F2_a_warm_claim_is_refused_once_a_down_asked_for_the_standby(self):
        box = self.box
        box.publish('a-v', 'sb-3', state='standby', t_up=900.0, standby={'cpus': 2})
        d = box.device('a-v')
        (d / 'stop-sb-3').write_text('{}')
        app = box.root / 'Some.app'
        app.mkdir()
        (app / 'Info.plist').write_text('<plist/>')
        a = argparse.Namespace(target=None, app=str(app), timeout=5)
        with mock.patch.object(F, '_checked_member_app_path', lambda a, p: p), \
                mock.patch.object(F, 'stage_app', lambda p: self.fail('the claim staged the app of a standby being stopped')):
            with self.assertRaises(F.Fail) as e:
                F._up_warm(a)
        self.assertIn('being stopped', str(e.exception))


class OwnChildren(unittest.TestCase):
    """REVIEW-1286 F8: a command that starts a session of its own stops only that one, by id, and never after its `up` failed"""

    def setUp(self):
        self.box = Box(self)

    def test_own_launch_session(self):
        self.assertEqual(F.own_launch_session({'ok': True, 'session': 'mine'}), 'mine')
        self.assertEqual(F.own_launch_session({'ok': False, 'error': 'launch-failed', 'session': 'mine'}), 'mine')
        self.assertIsNone(F.own_launch_session({'ok': False, 'error': 'busy', 'session': 'theirs'}))
        self.assertIsNone(F.own_launch_session({'ok': False, 'message': 'no json'}))
        self.assertIsNone(F.down_own(None, 'x'))

    def test_the_services_prep_never_stops_the_session_that_made_its_up_busy(self):
        box = self.box
        box.publish(F.BG_DEVICE, 'someone')

        def run(argv, **kw):
            if 'up' in argv:
                return subprocess.CompletedProcess(argv, 1, json.dumps({'ok': False, 'error': 'busy', 'session': 'someone'}) + '\n', '')
            return box.run_cli(argv, text=True)
        with mock.patch.object(F.subprocess, 'run', run), mock.patch.object(F, '_ls_kept', lambda app, t=0: None), \
                mock.patch.object(F, '_bg_cpus', lambda: '2'), mock.patch.object(F.time, 'sleep', lambda s: None), \
                mock.patch.object(F.time, 'time', lambda c=iter(range(0, 10 ** 6, 10)): float(next(c))):
            F._ls_prep_once('/apps/X.app', ['frostline', '--device', F.BG_DEVICE], {})
        box.untouched(self, F.BG_DEVICE, 'someone')

    def test_a_bench_launch_that_failed_busy_stops_nothing_of_the_busy_device(self):
        import frostline_bench as B
        box = self.box
        box.publish('lab', 'someone')

        def run(cmd, **kw):
            if 'up' in cmd:
                return subprocess.CompletedProcess(cmd, 1, json.dumps({'ok': False, 'error': 'busy'}).encode(), b'')
            return box.run_cli(cmd)
        bench = B.Bench(['frostline'], device='lab', run=run)
        got = bench.launch('settings', None, {})
        self.assertEqual(got['error'], 'busy')
        box.untouched(self, 'lab', 'someone')

    def test_the_agent_device_reopen_stops_the_session_status_named(self):
        src = (TOOLS / 'frostline_agent_device.py').read_text()
        self.assertIn("run('down', *(['--session', status['session']] if status.get('session') else []))", src)
        self.assertIn("run('down', *(['--session', session.run] if session else []))", src)

    def test_no_own_child_caller_runs_a_bare_device_down(self):
        """every place frostline.py downs a device it started names the session (down_own); a bare `['down']` is how B8's kill and
        the F8 busy kills happened"""
        src = (TOOLS / 'frostline_core.py').read_text()
        for bare in ("+ ['down']", "_capture_child(['down']", "+ ['down'],"):
            self.assertNotIn(bare, src)


class Leftovers(unittest.TestCase):
    """REVIEW-1286 F5 (member side), F6, F7, F9, and the untested paths of round 1"""

    def setUp(self):
        self.box = Box(self)

    # ---- F6
    def test_F6_a_down_never_ends_another_sessions_exec(self):
        import fcntl
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        (d / 'exec-slots').mkdir()
        child = subprocess.Popen(['sleep', '30'])
        self.addCleanup(lambda: (child.kill(), child.wait()))
        lock = os.open(d / 'exec-slots' / '0.lock', os.O_RDWR | os.O_CREAT, 0o600)
        self.addCleanup(os.close, lock)
        fcntl.flock(lock, fcntl.LOCK_EX)   # B's exec holds the slot
        start = int(Path('/proc/%d/stat' % child.pid).read_text().rsplit(')', 1)[1].split()[19])
        (d / 'exec-slots' / '0.json').write_text(json.dumps({'pid': child.pid, 'start': start, 'session': 'B'}))
        with mock.patch.object(F, 'STATE', d), mock.patch.object(F, 'read_session', lambda: {'id': 'B'}):
            rows = REAL_STOP_EXECS(grace=0.1, sid='A')
        self.assertIsNone(child.poll(), "down for session A killed session B's exec")
        self.assertTrue(rows[0]['left_alone'])

    # ---- F7
    def test_F7_the_stop_log_is_private_never_followed_and_capped(self):
        run = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(run, ignore_errors=True))
        old = os.umask(0o002)
        try:
            F.note_stop({'run': str(run)}, {'action': 'refused'})
        finally:
            os.umask(old)
        log = run / F.STOP_REQUESTS
        self.assertEqual(log.stat().st_mode & 0o777, 0o600)
        target = run / 'elsewhere'
        log.unlink()
        log.symlink_to(target)
        F.note_stop({'run': str(run)}, {'action': 'refused'})
        self.assertFalse(target.exists(), 'note_stop wrote through a symlink')
        log.unlink()
        for _ in range(5000):
            F.note_stop({'run': str(run)}, {'action': 'refused', 'message': 'x' * 200})
        self.assertLessEqual(log.stat().st_size, F.STOP_REQUESTS_MAX_BYTES)

    # ---- F4
    def test_F4_a_stop_record_holds_no_command_line(self):
        self.box.publish('a-x', 'cur')
        secret = 'ghp_' + 'A' * 36
        with mock.patch.object(F.sys, 'argv', ['/usr/bin/frostline', '--token', secret, 'https://h/x?sig=S1GSECRET', 'down']):
            self.box.down('a-x', why='a script with --password hunter2 and %s in its words' % secret)
        rec = self.box.record('a-x')
        text = json.dumps(rec['stop_by']) + json.dumps(self.box.requests('cur'))
        for leak in (secret, 'S1GSECRET', 'sig='):
            self.assertNotIn(leak, text)
        self.assertNotIn('chain', rec['stop_by'])
        self.assertEqual(set(rec['stop_by']) - {'t', 'why', 'caller', 'pid', 'uid', 'command', 'verb', 'parent', 'addressed'}, set())
        self.assertEqual(rec['stop_by']['command'], 'frostline')
        self.assertLessEqual(len(rec['stop_by']['why']), 160)

    # ---- F9
    def test_F9_started_before_must_be_a_time(self):
        self.box.publish('a-x', 'cur')
        for bad in (float('nan'), float('-inf'), -1e20, float('inf')):
            with self.assertRaises(F.Fail) as e:
                self.box.down('a-x', started_before=bad)
            self.assertEqual(e.exception.kind, 'usage')
        self.box.untouched(self, 'a-x', 'cur')

    def test_F9_the_first_stop_asked_keeps_its_name(self):
        box = self.box
        box.publish('a-x', 'cur', stop_by={'why': 'the first one', 'pid': 1})
        box.down('a-x', why='the second one')
        self.assertEqual(box.record('a-x')['stop_by']['why'], 'the first one')

    def test_F9_a_failed_launch_names_who_stopped_it(self):
        """up's launch-failed answer (normal, warm claim and standby paths) carries stopped_by from the record"""
        by = {'why': 'session keeper: agent session k left', 'pid': 7, 'uid': 999, 'command': 'frostline', 'verb': 'down',
              'parent': 'sudo', 'caller': None, 't': 1.0, 'addressed': {'started_before': 1.0}}
        brief = F.stop_by_brief(by)
        self.assertEqual(brief['why'], by['why'])
        self.assertEqual(brief['addressed'], by['addressed'])
        src = (TOOLS / 'frostline_commands/up_effects.py').read_text()
        self.assertIn('out["stopped_by"] = host.stop_by_brief(s["stop_by"])', src)
        self.assertIn('{"stopped_by": host.stop_by_brief(s["stop_by"])}', src)
        self.assertIn('out["stopped_by"] = fl.stop_by_brief', Path(F.WP.__file__).read_text())

    def test_stop_saved_data_holder_records_who_asked(self):
        box = self.box
        rec = box.publish('flb-h', 'holder', app_data={'store': '/store/x'})
        (Path(rec['run']) / 'run').mkdir(parents=True, exist_ok=True)
        (Path(rec['run']) / 'run' / 'appdata-save.json').write_text(json.dumps({'saved': True}))
        path = box.root / 'devices' / 'flb-h' / 'session.json'
        with mock.patch.object(F.time, 'sleep', lambda s: None):
            self.assertTrue(F.stop_saved_data_holder(path, {'session': 'holder', 'device': 'flb-h', 'owner': None}, '/store/x', timeout=5))
        self.assertIn('take over the saved app data', box.record('flb-h')['stop_by']['why'])
        self.assertEqual(box.record('flb-h')['stop_by']['verb'], 'up')
        self.assertEqual([r['action'] for r in box.requests('holder')], ['stop'])

    def test_r_down_says_what_it_left_alone(self):
        import frostline_human as H
        ui = mock.Mock(mark=lambda k: '!', color=False)
        with mock.patch.object(H, '_ok', lambda ui, text: text), mock.patch.object(H, '_dim', lambda ui, text: text):
            nc = H.r_down(ui, {'ok': True, 'already': True, 'not_current': True, 'message': 'session old is not on device a-x now: nothing was stopped'}, {})
            sup = H.r_down(ui, {'ok': True, 'session': 'A', 'superseded_by': 'B', 'down_s': 1}, {})
            allx = H.r_down(ui, {'ok': True, 'all': True, 'stopped': [], 'started_meanwhile': ['a-2'], 'down_s': 1}, {})
        self.assertIn('nothing was stopped', nc[0])
        self.assertTrue(any('runs a newer session B' in x for x in sup))
        self.assertTrue(any('started meanwhile on a-2' in x for x in allx))


class MemberDown(unittest.TestCase):
    """REVIEW-1286 F5c/F5d and the test gap: the member client's down (run_down_with_jobs) keeps what belongs to a newer session"""

    def setUp(self):
        from test_dev import FCL
        self.C = FCL
        d = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__('shutil').rmtree(d, ignore_errors=True))
        env = mock.patch.dict(os.environ, {'HOME': str(d / 'home'), 'XDG_STATE_HOME': str(d / 'state')})
        env.start()
        self.addCleanup(env.stop)

    def down(self, argv, answer, json_out=True, text=None):
        jobs = {'web': {'name': 'web', 'state': 'running', 'session': 'a-2', 'created': 1, 'token': 't1'},
                'db': {'name': 'db', 'state': 'running', 'scope': 'shared', 'created': 1, 'token': 't2'}}
        seen = {'stopped': [], 'released': [], 'removed': []}
        stdout = (text if text is not None else json.dumps(answer) + '\n').encode()
        fake = mock.Mock(return_value=subprocess.CompletedProcess([], 0, stdout=stdout, stderr=b''))
        C = self.C
        with mock.patch.object(C, 'subprocess', mock.Mock(run=fake)), mock.patch.object(C, 'DEVICE_ARG', 'a-2'), \
                mock.patch.object(C, 'dev_source_device', return_value='a-2'), mock.patch.object(C, 'live_device_names', lambda: []), \
                mock.patch('frostline_svc.names', return_value=list(jobs)), mock.patch('frostline_svc.current', side_effect=lambda n: jobs.get(n)), \
                mock.patch('frostline_svc.read_users', return_value=[{'device': 'a-2', 'since': 1}]), \
                mock.patch('frostline_svc.stop', side_effect=lambda n, why: seen['stopped'].append(n) or jobs[n]), \
                mock.patch('frostline_svc.release_shared', side_effect=lambda n, d, live: (seen['released'].append((n, d)), (jobs[n], True))[1]), \
                mock.patch('frostline_svc.public', side_effect=lambda j: j), \
                mock.patch('frostline_devsource.snapshot', return_value={}), \
                mock.patch('frostline_devsource.remove', side_effect=lambda dev, **k: seen['removed'].append(dev) or []):
            with redirect_stdout(io.StringIO()):
                C.run_down_with_jobs(list(argv), list(argv), json_out, False)
        return seen

    def test_a_person_down_still_takes_the_devices_jobs(self):
        seen = self.down(['down'], {'ok': True, 'session': 's', 'state': 'ended'})
        self.assertEqual((seen['stopped'], seen['released'], seen['removed']), (['web'], [('db', 'a-2')], ['a-2']))

    def test_not_current_keeps_everything(self):
        seen = self.down(['down', '--session', 'old'], {'ok': True, 'already': True, 'not_current': True, 'current': 'new'})
        self.assertEqual(seen, {'stopped': [], 'released': [], 'removed': []})

    def test_F5a_superseded_keeps_everything(self):
        seen = self.down(['down'], {'ok': True, 'session': 'A', 'superseded_by': 'B'})
        self.assertEqual(seen, {'stopped': [], 'released': [], 'removed': []})

    def test_F5c_human_down_session_equals_form_keeps_everything(self):
        seen = self.down(['down', '--session=old'], None, json_out=False,
                         text='+ session old is not on device a-2 now (it runs session new): nothing was stopped\n')
        self.assertEqual(seen, {'stopped': [], 'released': [], 'removed': []})

    def test_F5d_down_all_keeps_what_a_device_that_started_meanwhile_has(self):
        answer = {'ok': True, 'all': True, 'stopped': [{'device': 'a-1', 'ok': True}, {'device': 'a-2', 'ok': True, 'not_current': True}],
                  'started_meanwhile': ['a-2']}
        seen = self.down(['down', '--all'], answer)
        self.assertEqual(seen['stopped'], [])
        self.assertNotIn(('db', 'a-2'), seen['released'])
        self.assertEqual(seen['removed'], ['a-1'])


REAL_STOP_EXECS = F.stop_execs
REAL_CONNECTED = SES.connected


if __name__ == '__main__':
    unittest.main()
