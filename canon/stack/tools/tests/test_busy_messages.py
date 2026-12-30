"""lab 4 L4-0247: busy refusals say what is running, whose it is, since when and what to do, with `holders` and `next` in the
JSON; error "busy" and exit code 4 are unchanged. Before: "a solo launch holds LAUNCH.lock (devices wait for it to end)" and
"another launch is live (mldr pid N)" (the build stream met both on the team box and could not tell what to do).
Run: python3 -m unittest canon/stack/tools/tests/test_busy_messages.py"""
import fcntl
import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import IO, cast
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-busy-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402
import frostline_exec as FX  # noqa: E402
import frostline_human as H  # noqa: E402
import session_store_fake as SSF  # noqa: E402
from frostline_commands.host import Host  # noqa: E402
from frostline_commands.up_effects import OWN_FIRST_START_S, share_the_box, whole_box  # noqa: E402


def clock(t: float, now: float) -> str:
    """how a refusal shows time t when read at now: #3073, a time on another day names the day"""
    same_day = time.localtime(t)[:3] == time.localtime(now)[:3]
    return time.strftime('%H:%M' if same_day else '%a %H:%M', time.localtime(t))


class _Box(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.p = [mock.patch.object(F, 'AGENT_ROOT', self.root), mock.patch.object(F, 'supervisor_alive', lambda s: s.get('alive', True)),
                  mock.patch.dict(os.environ, {'SUDO_USER': 'bob'}),
                  mock.patch.object(F.sys, 'argv', ['frostline', 'up', 'Settings', '--minutes', '23'])]
        for x in self.p:
            x.start()
        self.t0 = time.time() - 12 * 60

    def tearDown(self):
        for x in self.p:
            x.stop()
        self.tmp.cleanup()

    def session(self, device=None, app='Settings.app', owner=None, **kw):
        d = self.root if device is None else self.root / 'devices' / device
        d.mkdir(parents=True, exist_ok=True)
        s = dict({'id': 'S-%s' % (device or 'solo'), 'state': 'ready', 't_up': self.t0, 'app_seconds': 1380,
                  'bound_end': self.t0 + 1400, 'app': {'app_name': app}, 'prefix': str(d / 'dn-0000abcd' / 'p')}, **kw)
        SSF.put(d, s)
        return s

    def refusal(self, fn, *a):
        with self.assertRaises(F.Fail) as c:
            fn(*a)
        f = c.exception
        self.assertEqual(f.kind, 'busy')
        self.assertEqual(F.EXIT[f.kind], 4)   # exit code unchanged
        return f


class SoloHoldsTheBox(_Box):
    def test_names_the_session_time_and_what_to_do(self):
        self.session()
        a = time.time()
        f = self.refusal(F.busy_solo_holds_box)
        b = time.time()   # 00:00-00:12 the start was yesterday: the message names its day, by now read before or after
        self.assertTrue(any('A solo session of Settings (started %s, 12 min ago, ends by' % clock(self.t0, now) in f.message
                            for now in (a, b)), f.message)
        self.assertIn('is using the whole box; devices can start once it ends', f.message)
        self.assertNotIn('LAUNCH.lock', f.message)
        self.assertEqual(f.extra['next'], 'frostline up Settings --minutes 23 --queue 780')   # it ends within 12 minutes
        self.assertIsNone(f.extra['holders'][0]['device'])

    def test_nobody_is_told_to_end_it(self) -> None:
        """agent-dx 11: whoever read it ended the phone of another agent, or wrote a waiting loop of their own"""
        self.session()
        for device in (None, 'd4'):
            with mock.patch.object(F, 'DEVICE', device):
                f = self.refusal(F.busy_solo_holds_box)
            self.assertNotIn(' down', json.dumps([f.message, f.extra]))
            self.assertEqual(f.extra['waits_for'], 'machine')

    def test_the_line_is_the_same_command_again(self) -> None:
        def line(typed: list[str], device: str | None = None, ends: float = 0) -> str | None:
            with mock.patch.object(F, 'TYPED_UP', typed), mock.patch.object(F, 'DEVICE', device):
                return F._same_up_in_line([{'bound_end': time.time() + ends}]).said(device).get('next')
        self.assertEqual(line(['up', './My App.app'], 'd4', 60), "frostline --device d4 up './My App.app' --queue 600")
        self.assertEqual(line(['up', 'Maps'], ends=1500), 'frostline up Maps --queue 1560')   # until it ends, and a minute
        self.assertEqual(line(['up', 'Maps'], ends=90000), 'frostline up Maps --queue 1800')
        self.assertEqual(line(['up', '--queue', '30', 'Maps']), 'frostline up Maps --queue 600')
        self.assertEqual(line(['up', '--queue', 'Maps']), 'frostline up Maps --queue 600')
        self.assertEqual(line(['up', '--queue=30', 'Maps', '--', '-x']), 'frostline up Maps --queue 600 -- -x')
        self.assertIsNone(line(['up', 'Maps', '--app-arg', 'secret']))

    def test_no_live_session_yet(self):
        f = self.refusal(F.busy_solo_holds_box)
        self.assertIn('A solo launch is starting or stopping', f.message)
        self.assertEqual((f.extra['next'], f.extra['waits_for']), ('frostline up Settings --minutes 23 --queue 600', 'machine'))


class SoloRefusedWhileOthersRun(_Box):
    def test_devices_listed_and_device_auto_offered(self):
        self.session('d1')
        self.session('d2', app='Maps.app')
        self.session('bgcache', app='bg.app')   # the background build is never listed
        self.session('bgls', app='bgquiet.app')   # nor a quiet start of the kit's own
        f = self.refusal(F.busy_another_launch, 'mldr', '4242')
        self.assertIn('2 device sessions are running on this box: on d1 Settings', f.message)
        self.assertIn('on d2 Maps', f.message)
        self.assertNotIn('bg', f.message)
        self.assertIn('A solo launch needs the whole box', f.message)
        self.assertNotIn(' down', json.dumps([f.message, f.extra]))
        self.assertEqual(f.extra['next'], 'frostline --device auto up Settings --minutes 23')
        self.assertEqual(f.extra['or'], ['frostline up Settings --minutes 23 --queue 780'])
        self.assertEqual([h['device'] for h in f.extra['holders']], ['d1', 'd2'])
        self.assertNotIn('pid', f.message)

    def test_a_device_kept_ready_is_not_counted_beside_somebodys(self) -> None:
        self.session('d1', state='booting', standby={'pool': True})
        self.session('d2', app='Maps.app')
        f = self.refusal(F.busy_if_devices)
        self.assertIn('1 device session is running on this box: on d2 Maps', f.message)
        self.assertEqual([h['device'] for h in f.extra['holders']], ['d2'])

    def test_a_device_kept_ready_that_alone_holds_the_machine_is_named(self) -> None:
        self.session('d1', state='booting', standby={'pool': True})
        self.assertIn('1 device session is running on this box: on d1', self.refusal(F.busy_if_devices).message)

    def test_the_kits_own_quiet_start_refuses_nobody(self) -> None:
        """12-23: setup starts a second iOS once on `bgls`; a plain `up` beside it waited 21 s, and past 30 s it was refused"""
        self.session('bgls')
        F.busy_if_devices(evict=True)
        F.busy_if_devices()

    def test_leftover_process_of_an_ended_session(self):
        s = self.session('d3', alive=False, state='failed')
        env = dict(os.environ, __mldr_vchroot=s['prefix'])
        p = subprocess.Popen(['sleep', '30'], env=env)
        try:
            # A just-started process can show an empty /proc/PID/environ for a moment (seen on GitHub's runner, kernel 7.0:
            # 0 bytes on the first read, the full environment 0.2 s later). A real stray mldr has been running for a while.
            named = b'__mldr_vchroot=' + s['prefix'].encode()

            def environ() -> list[bytes]:
                return Path('/proc/%d/environ' % p.pid).read_bytes().split(b'\0')
            t_end = time.time() + 5
            while time.time() < t_end and named not in environ():
                time.sleep(0.05)
            f = self.refusal(F.busy_another_launch, 'mldr', str(p.pid))
            now = environ()   # red once in 400 runs of the check (12-23), never in 4900 repeats: this says what was there
            self.assertIn('A launch that did not shut down cleanly is still running (device d3 S-d3, its mldr process is pid %d)'
                          % p.pid, f.message, f'{len(now)} names in its environ, the prefix among them: {named in now}')
            self.assertIn('run `frostline --device d3 down`', f.message)
            self.assertEqual(f.extra['next'], 'frostline --device d3 down')
        finally:
            p.kill()
            p.wait()

    def test_unknown_process(self):
        a = time.time()   # the process starts in this minute or, when the clock turns here, in the next
        # ... or, by the product's reckoning, in the one before: it derives the start from the boot time in whole seconds
        # plus clock ticks, which can land a second or two early (failed once, started just after a minute turned)
        p = subprocess.Popen(['sleep', '30'])
        try:
            f = self.refusal(F.busy_another_launch, 'mldr', str(p.pid))
            b = time.time()
            since = {clock(t, now) for t in (a - 5, a, b) for now in (a, b)}   # a start before midnight names its day
            self.assertIn('Another launch is running on this box that this Frostline does not know about (mldr pid %d, user'
                          % p.pid, f.message)
            self.assertTrue(any(', since %s' % t in f.message for t in since), f.message)
            self.assertEqual(f.extra['next'], 'ps -o pid,user,lstart,args -p %d' % p.pid)
        finally:
            p.kill()
            p.wait()


class APrivateDevice(_Box):
    """a phone started with `up --private` is counted like any other and says until when it runs; no message or record of another
    device names it or its app"""

    def setUp(self) -> None:
        super().setUp()
        words = self.root / 'private' / 'devices'
        words.mkdir(parents=True)
        (words / 'hush-1.json').write_text('{}')   # the word itself is the core's (canon/go/private)
        self.patch = mock.patch.object(F, 'R', self.root)
        self.patch.start()
        self.addCleanup(self.patch.stop)

    def silent(self, said: object) -> str:
        text = json.dumps(said, default=str)
        self.assertNotIn('hush', text)
        self.assertNotIn('Whisper', text)
        return text

    def test_a_refusal_counts_it_and_does_not_name_it(self) -> None:
        self.session('hush-1', app='Whisper.app')
        self.session('d2', app='Maps.app')
        f = self.refusal(F.busy_if_devices)
        self.silent([f.message, f.extra])
        self.assertIn('2 device sessions are running on this box', f.message)
        self.assertIn('on a private device an app (started', f.message)
        self.assertIn('on d2 Maps', f.message)

    def test_a_full_box_does_not_name_it(self) -> None:
        self.session('hush-1', app='Whisper.app')
        rows = [('hush-1', dict(F.stored_sessions()['hush-1'], device='hush-1'))]
        with mock.patch.object(F, 'DEVICE', 'd2'), mock.patch.object(F, '_sessions_reserving', lambda: rows), \
                mock.patch.object(F, 'device_budget', lambda *_a: {'max_devices': 1, 'device_ram_gb': 1.0, 'ram_needed_gb': 2.0}), \
                mock.patch.object(F, '_capacity_why', lambda *_a, **_k: 'no memory'), self.assertRaises(F.Fail) as c:
            F.capacity_check()
        f = c.exception
        self.silent([f.message, f.extra])
        self.assertEqual((f.kind, len(f.extra['holders']), f.extra['next']), ('full', 1, 'frostline device list --private'))

    def test_a_stray_process_of_it_does_not_name_it(self) -> None:
        s = self.session('hush-1', app='Whisper.app', alive=False, state='failed')
        with mock.patch.object(F, '_proc_launch', lambda _pid: ('hush-1', s)):
            f = self.refusal(F.busy_another_launch, 'mldr', str(os.getpid()))
        self.silent([f.message, f.extra])
        self.assertIn('(a private device whose name is not said, its mldr process is pid', f.message)

    def test_the_cpus_another_start_moves_do_not_name_it(self) -> None:
        def rows(mode: str) -> list:
            return [('hush-1', {'device': 'hush-1', 'cpus': [0, 1, 2, 3], 'cpu_budget': {'mode': mode}, 't_up': 1.0})]
        for want, mode in (('2', 'auto'), ('2', 'share'), ('auto', 'auto')):
            with mock.patch.object(F, 'DEVICE', 'd2'), mock.patch.object(F, 'host_cpus', lambda: [0, 1, 2, 3]), \
                    mock.patch.object(F, '_sessions_reserving', lambda mode=mode: rows(mode)), \
                    mock.patch.object(F, 'repin_device', lambda *_a: {'cpus': '0-1'}):
                _, budget = F.allocate_cpus(want, None)
            self.assertIn(F.PRIVATE_DEVICE, self.silent(budget), (want, mode))

    def test_no_command_is_handed_it_by_itself(self) -> None:
        """a command that names no device was let through to no private one: neither `up --device auto` nor a tool without --device gets one"""
        words = self.root / 'private' / 'devices'
        self.assertIn('d1', F._auto_names())
        (words / 'd1.json').write_text('{}')
        self.assertEqual(F._auto_names()[0], 'd2')
        tools = [(name, {'exec_host': {'idle_s': 600}, 'state': 'ready', 'device': name}) for name in ('hush-1', 'd2')]
        with mock.patch.object(F, 'live_sessions', lambda: tools):
            self.assertEqual(FX.tool_device(F), 'd2')
            tools.pop()
            self.assertIsNone(FX.tool_device(F))

    def test_a_name_nobody_can_look_up_counts_as_private(self) -> None:
        words = self.root / 'private' / 'devices'
        words.rename(words.with_name('away'))
        words.write_text('')   # no folder: every look fails, for root too
        self.assertEqual(F._auto_names(), [])
        self.assertEqual(F._said('d2'), F.PRIVATE_DEVICE)

    def test_its_own_command_names_it(self) -> None:
        with mock.patch.object(F, 'DEVICE', 'hush-1'):
            self.assertEqual(F._said('hush-1'), 'hush-1')
        self.assertEqual([F._said(d) for d in (None, 'd2', 'hush-1')], [None, 'd2', F.PRIVATE_DEVICE])


class BackgroundBuildStarting(_Box):
    """canary 12-02, the first `up` after an update: the pass the installer had just restarted was starting, and one of its
    processes, forked after preflight read the build's processes, was refused as a launch nobody knows about"""

    def preflight(self, *reads: bool, uid: int | None = None) -> None:
        p = subprocess.Popen(['sleep', '30'])
        self.addCleanup(p.wait)
        self.addCleanup(p.kill)
        listdir, real_open, comm = os.listdir, open, f'/proc/{p.pid}/comm'
        sets = [{p.pid} if r else set() for r in reads]

        def opened(path: str, mode: str = 'r') -> IO[bytes]:
            return io.BytesIO(b'mldr\n') if path == comm else real_open(path, mode)

        with mock.patch.object(F, 'DEVICE', None), mock.patch.object(F, 'INSTALLED', True), \
                mock.patch.object(F.FC, 'min_free_gb', lambda cfg: 0), \
                mock.patch.object(F.os, 'listdir', lambda path: [str(p.pid)] if path == '/proc' else listdir(path)), \
                mock.patch.object(F, 'open', opened, create=True), \
                mock.patch.object(F.os, 'getuid', return_value=os.getuid() if uid is None else uid), \
                mock.patch.object(F, '_bg_processes', side_effect=lambda: sets.pop(0) if len(sets) > 1 else sets[0]):
            F.preflight()

    def test_a_process_the_build_forked_after_the_first_read_is_not_a_strange_launch(self) -> None:
        self.preflight(False, True)

    def test_another_accounts_launch_does_not_refuse_this_one(self) -> None:
        """a team box: another member's device, or the administrator's background pass, is its own core's"""
        self.preflight(False, uid=os.getuid() + 1)

    def test_a_process_that_is_not_the_builds_is_still_refused(self) -> None:
        with self.assertRaises(F.Fail) as refused:
            self.preflight(False)
        self.assertEqual(refused.exception.kind, 'busy')


class SupervisionStart(_Box):
    def test_the_stop_marker_folder_is_there_before_the_launch(self) -> None:
        """`add`'s launch on a new account came before anything made the account's agent folder: `down` could not write into it"""
        with tempfile.TemporaryDirectory() as d:
            state = Path(d) / 'frostline-agent'
            with mock.patch.object(F, 'STATE', state), mock.patch.object(F.SS, 'hold'), \
                    mock.patch.object(F.SS, 'drain'), mock.patch('atexit.register'), \
                    mock.patch.object(F, 'read_session', return_value={'id': 's1', 'run': d}), \
                    mock.patch.object(F, 'SUPERVISED', [None, None]):   # the process this test runs in supervises no session
                with self.assertRaises(KeyError):   # the record of this test stops at the first launch field
                    F.cmd_supervise('s1')
            self.assertEqual(state.stat().st_mode & 0o777, 0o700)


class Rendering(_Box):
    def test_human_output_shows_the_message_and_next(self):
        self.session()
        f = self.refusal(F.busy_solo_holds_box)
        ui = mock.Mock(mark=lambda k: 'x', c=lambda code, t: t)
        lines = H.failure(ui, 'up', f.kind, f.message, f.extra)
        self.assertTrue(lines[0].startswith('x A solo session'))
        self.assertIn('  Next:  frostline up Settings --minutes 23 --queue 780', lines)
        self.assertNotIn('One app runs at a time', '\n'.join(lines))

    def test_old_wordings_gone(self):
        src = (HERE / 'frostline_core.py').read_text()
        for old in ("'a solo launch holds LAUNCH.lock (devices wait for it to end)')", "'another launch is live (%s pid %s)'",
                    "'LAUNCH.lock is held by another launch'", "'another relaunch is in progress')"):
            self.assertNotIn('raise Fail(\'busy\', ' + old, src)
        busy = [l for l in src.splitlines() if "raise Fail('busy'" in l]
        self.assertTrue(busy)


class ASoloLaunchAfterADown(_Box):
    """`down NAME` starts a pool standby on NAME ~2 s after it returned. A solo launch started in between had asked the free
    standbys to yield before this one existed, waited 30 s for the host lock it held, and was refused busy."""

    def setUp(self) -> None:
        super().setUp()
        lock = self.root / 'host.lock'
        self.standby = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.fd = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, self.standby)
        self.addCleanup(os.close, self.fd)
        fcntl.flock(self.standby, fcntl.LOCK_SH)
        self.asked: list[bool] = []
        p = mock.patch.object(F, 'busy_if_devices', self.yields)
        p.start()
        self.addCleanup(p.stop)

    def yields(self, evict: bool = False) -> None:
        self.asked.append(evict)
        fcntl.flock(self.standby, fcntl.LOCK_UN)

    def test_a_standby_that_started_after_it_looked_yields(self) -> None:
        F._launch_lock(self.fd, fcntl.LOCK_EX, timeout=2, solo=True)
        self.assertEqual(self.asked, [True])

    def test_a_launch_on_a_device_asks_no_standby(self) -> None:
        with self.assertRaises(BlockingIOError):
            F._launch_lock(self.fd, fcntl.LOCK_EX, timeout=0.2)
        self.assertEqual(self.asked, [])


class ADeviceBesideASoloSession(_Box):
    """dogfood 12-14: a device `up` beside a live solo session waited 30 s with nothing said, then was refused busy. The solo
    session holds the host lock until its down, so the refusal comes at once; only a solo launch that is starting or stopping
    (no live session yet) gets the bounded wait."""

    def setUp(self):
        super().setUp()
        self.calls: list[float] = []
        real = F._launch_lock

        def spy(fd: int, mode: int, timeout: float = 30, **_solo: bool) -> None:
            self.calls.append(timeout)
            real(fd, mode, timeout=min(timeout, 0.2))

        lock = self.root / 'host.lock'
        self.held = os.open(lock, os.O_RDWR | os.O_CREAT, 0o600)
        self.fd = os.open(lock, os.O_RDWR)
        self.addCleanup(os.close, self.held)
        self.addCleanup(os.close, self.fd)
        p = mock.patch.object(F, '_launch_lock', spy)
        p.start()
        self.addCleanup(p.stop)

    def test_a_live_solo_session_is_refused_at_once(self):
        self.session()
        fcntl.flock(self.held, fcntl.LOCK_EX)
        f = self.refusal(share_the_box, Host(vars(F)), self.fd)
        self.assertEqual(self.calls, [0])
        self.assertIn('A solo session of Settings', f.message)

    def test_a_solo_launch_starting_or_stopping_is_waited_for(self):
        fcntl.flock(self.held, fcntl.LOCK_EX)
        f = self.refusal(share_the_box, Host(vars(F)), self.fd)
        self.assertEqual(self.calls, [0, 30])
        self.assertIn('A solo launch is starting or stopping', f.message)

    def test_the_kits_own_first_start_is_waited_for_and_said(self) -> None:
        """12-23: a person's `up` 6 s into an update's first start read "A solo session of Settings ... run `frostline down`": the
        advice ended the update's own first start"""
        self.session(id='prewarm-20261223T040041-0a1b2c')
        fcntl.flock(self.held, fcntl.LOCK_EX)
        real = F._launch_lock

        def ends(fd: int, mode: int, timeout: float = 30) -> None:
            if timeout:
                fcntl.flock(self.held, fcntl.LOCK_UN)
            real(fd, mode, timeout)

        with mock.patch.object(F, '_launch_lock', ends), mock.patch('sys.stderr', io.StringIO()) as said:
            waited = share_the_box(Host(vars(F)), self.fd)
        self.assertEqual(self.calls, [0, OWN_FIRST_START_S])
        self.assertGreater(waited, 0)
        self.assertIn('Frostline is updating', said.getvalue())
        self.assertIn('goes on by itself', said.getvalue())

    def test_a_new_members_own_first_start_gives_way(self) -> None:
        """MEASURED 12-30: an `up` 30 s after `team add` was refused, and the line it was sent to took 590 s"""
        name, ended = 'prewarm-20261223T040041-0a1b2c', []
        for yields, device in ((True, 'd1'), (True, ''), (False, 'd1'), (True, F.BG_DEVICE)):
            ended.clear()
            self.session(id=name, yields=yields)
            with mock.patch.object(F, 'down_own', side_effect=lambda _me, sid, why: ['end', sid, why]), \
                    mock.patch.object(F, 'supervisor_alive', side_effect=lambda _s: not ended), mock.patch.object(F, 'DEVICE', device), \
                    mock.patch.object(F.subprocess, 'run', side_effect=lambda argv, **_: ended.append(argv)), mock.patch('sys.stderr', io.StringIO()) as said:
                gave = F.first_start_yields()
            wanted = yields and device != F.BG_DEVICE
            self.assertEqual((gave, ended), (wanted, [['end', name, F.FIRST_START_YIELDED]] if wanted else []))
            self.assertEqual('yours goes first' in said.getvalue(), wanted)

    def test_every_second_waited_is_answered(self) -> None:
        """the first start outlasts its wait and ends a moment later: the seconds of both waits, not 0"""
        clock, asked = [1000.0], []

        def lock(_fd: int, _mode: int, timeout: float = 30) -> None:
            asked.append(timeout)
            clock[0] += 5 if len(asked) == 3 else timeout
            if len(asked) < 3:
                raise BlockingIOError

        host = SimpleNamespace(_launch_lock=lock, own_first_start=lambda: {'id': 'prewarm-20261223T040041-0a1b2c'}, live_sessions=list,
                               first_start_yields=lambda: False)
        with mock.patch('time.monotonic', lambda: clock[0]), mock.patch('sys.stderr', io.StringIO()):
            self.assertEqual(share_the_box(cast(Host, host), 0), OWN_FIRST_START_S + 5)
        self.assertEqual(asked, [0, OWN_FIRST_START_S, 30])

    def test_a_first_start_that_does_not_end_is_named_and_never_ended_by_a_person(self) -> None:
        for name in ('prewarm-20261223T040041-0a1b2c', 'prewarm-order-cde0fb0d-1797278938', 'prewarm-order-again-cde0fb0d-1797278938'):
            self.session(id=name)
            fcntl.flock(self.held, fcntl.LOCK_EX)
            with mock.patch('sys.stderr', io.StringIO()):
                f = self.refusal(share_the_box, Host(vars(F)), self.fd)
            self.assertIn('Frostline is updating', f.message)
            self.assertNotIn('down', f.message + str(f.extra))
            self.assertEqual(f.extra['next'], 'frostline up Settings --minutes 23 --queue 780')   # the same line, which waits until that start is over
            with mock.patch.object(F, 'TYPED_UP', ['up', 'My App']):   # an up from the core, whose argv is `_runtime up`
                self.assertEqual(self.refusal(F.busy_solo_holds_box).extra['next'], "frostline up 'My App' --queue 780")

    def test_a_persons_session_that_only_starts_like_it_is_refused_at_once(self) -> None:
        self.session(id='prewarm-mine')
        fcntl.flock(self.held, fcntl.LOCK_EX)
        f = self.refusal(share_the_box, Host(vars(F)), self.fd)
        self.assertEqual(self.calls, [0])
        self.assertEqual(f.extra['waits_for'], 'machine')

    def test_a_phone_without_a_name_is_refused_at_once_beside_one_that_runs(self) -> None:
        """MEASURED 2026-12-24: `frostline up settings` beside a running phone said nothing for 30 s, then busy"""
        for spare in ({}, {'standby': {}}):  # one that a person started ahead yields to nobody
            self.calls.clear()
            self.session('d1', **spare)
            fcntl.flock(self.held, fcntl.LOCK_SH)
            with self.assertRaises(BlockingIOError):
                whole_box(Host(vars(F)), self.fd)
            self.assertEqual(self.calls, [0])

    def test_a_phone_that_ends_by_itself_soon_is_waited_for(self) -> None:
        for what in ({'state': 'stopping'}, {'id': 'add-warm-1'}, {'standby': {'pool': True}}):
            with self.subTest(what):
                self.calls.clear()
                self.session('d1', **what)
                fcntl.flock(self.held, fcntl.LOCK_SH)
                with self.assertRaises(BlockingIOError):
                    whole_box(Host(vars(F)), self.fd)
                self.assertEqual(self.calls, [0, 30])

    def test_a_box_devices_share_is_shared_at_the_first_try(self):
        self.session('d1')
        fcntl.flock(self.held, fcntl.LOCK_SH)
        share_the_box(Host(vars(F)), self.fd)
        self.assertEqual(self.calls, [0])


if __name__ == '__main__':
    unittest.main()



class NextContract(unittest.TestCase):
    def test_busy_and_full_without_a_specific_holder_have_a_safe_next_command(self):
        for kind in ('busy', 'full'):
            refusal = F.Fail(kind, 'try later')
            self.assertIsInstance(refusal.extra['next'], str)
            self.assertEqual(refusal.extra['next'], 'frostline device list')
