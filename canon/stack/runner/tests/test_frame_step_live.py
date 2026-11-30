"""Live frame step: `frame freeze` and `take --frame-step` on a running device, with no `--variant framestep` relaunch.

Each device process reads FROSTLINE_TIME_PAGE (libsystem_kernel, darlingserver) and FROSTLINE_FRAME_STEP (DisplayHost) once, at
its start, so the frame-step pieces cannot be added to a running device. They are idle until a take. Unless a box's admin wrote
off in /etc/frostline/frame-step (default, and an absent file: on), launch.py asks for them
(--frame-step-auto) and run.py starts the device with them whenever it can (frame_step_auto_refusal); a device that starts
without them has the reason in CONTROL/frostline-frame-step.off.json. This file checks:

  launch.py   the box setting and the variant tokens -> run.py flags (framestep strict; noframestep neither)
  run.py      frame_step_auto_refusal's reasons, its flags, the wiring, the all-or-nothing setup before any guest, the fall
              back to a plain device (setup errors, darlingserver's exit 70), and what the state file says during a hold
  DisplayHost the REAL cvrate_cap and cvstep_take_running compiled on the host: the adaptive-rate cap no longer turns off for a
              device that merely has FROSTLINE_FRAME_STEP, only while a take runs

Run under pr_check (--suite canon/stack/runner --only test_frame_step_live)."""
import argparse
import mmap
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[3]
RUN = (ROOT / 'runtime/demoapp-launch/run.py').read_text()
LAUNCH = (ROOT / 'canon/stack/runner/launch.py').read_text()
GCA = (ROOT / 'runtime/arm-genuine-ca/genuine_ca_output.m').read_text()


def launch_flags(tokens, time_scale=1, box='auto'):
    """launch.py's own lines, from `frame_step = ...` to the time_scale_live line and the four clock flags"""
    decide = re.search(r"^    frame_step = 'framestep' in tokens\n(?:    .*\n)*?    time_scale_live = .*\n", LAUNCH, re.M)
    flags = re.search(r"^    flags \+= \['--time-scale-live'\].*\n    flags \+= \['--frame-step-ready'\].*\n"
                      r"    flags \+= \['--frame-step-auto'\].*\n    flags \+= \['--frame-step-box-off'\].*\n", LAUNCH, re.M)
    assert decide and flags, 'launch.py lost the frame-step lines'
    ns = {'tokens': set(tokens), 'time_scale': time_scale, 'flags': [], 'frame_step_box_setting': lambda: box}
    exec(re.sub(r'^    ', '', decide.group(0) + flags.group(0), flags=re.M), ns)
    return ns['flags']


class LaunchTokens(unittest.TestCase):
    def test_a_box_that_is_off_starts_plain_devices_that_say_so(self):
        self.assertEqual(launch_flags(set(), box='off'), ['--frame-step-box-off'])
        self.assertEqual(launch_flags({'framestep'}, box='off'), ['--time-scale-live', '--frame-step-ready'])
        self.assertEqual(launch_flags({'noframestep'}, box='off'), [])
        self.assertEqual(launch_flags({'timescalelive'}, box='off'), ['--time-scale-live', '--frame-step-box-off'])

    def test_a_default_box_asks_for_frame_stepping_unless_told_not_to(self):
        self.assertEqual(launch_flags(set()), ['--frame-step-auto'])
        self.assertEqual(launch_flags({'framestep'}), ['--time-scale-live', '--frame-step-ready'])
        self.assertEqual(launch_flags({'noframestep'}), [])
        self.assertEqual(launch_flags({'timescalelive'}), ['--time-scale-live', '--frame-step-auto'])
        self.assertEqual(launch_flags({'timescalelive', 'noframestep'}), ['--time-scale-live'])

    def test_noframestep_is_a_known_token(self):
        allowed = re.search(r"'timescalelive', 'framestep', 'noframestep', ", LAUNCH)
        self.assertIsNotNone(allowed, 'noframestep is not in launch.py\'s variant tokens')


def box_setting_fn():
    m = re.search(r"^FRAME_STEP_SETTING = .*\n\n\ndef frame_step_box_setting\(.*\n(?:(?:    .*|)\n)+", LAUNCH, re.M)
    assert m, 'launch.py has no frame_step_box_setting'
    ns = {'Path': Path, 'os': os, 'stat': stat}
    exec(m.group(0), ns)
    return ns


class BoxSetting(unittest.TestCase):
    def setUp(self):
        self.ns = box_setting_fn()
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)

    def read(self, text='auto\n', mode=0o644, uid=None):
        p = self.t / 'frame-step'
        p.write_text(text)
        p.chmod(mode)
        return self.ns['frame_step_box_setting'](p, os.getuid() if uid is None else uid)

    def test_only_the_admins_auto_or_no_file_leaves_it_on(self):
        self.assertEqual(str(self.ns['FRAME_STEP_SETTING']), '/etc/frostline/frame-step')
        self.assertEqual(self.read(), 'auto')
        for text in ('off\n', '', 'on\n', 'autox\n', 'auto off\n'):
            self.assertEqual(self.read(text), 'off', text)
        self.assertEqual(self.read(mode=0o664), 'off')
        self.assertEqual(self.read(mode=0o646), 'off')
        self.assertEqual(self.read(uid=os.getuid() + 1), 'off')

    def test_absent_is_on_and_a_link_or_not_a_file_is_off(self):
        f = self.ns['frame_step_box_setting']
        self.assertEqual(f(self.t / 'missing', os.getuid()), 'auto')
        self.assertEqual(f(self.t, os.getuid()), 'off')
        self.read()
        os.symlink(self.t / 'frame-step', self.t / 'link')
        self.assertEqual(f(self.t / 'link', os.getuid()), 'off')
        os.mkfifo(self.t / 'fifo')
        self.assertEqual(f(self.t / 'fifo', os.getuid()), 'off')


def runner_ns(*names):
    """run.py's own frame-step constants, functions and classes, executed alone"""
    start = RUN.index("FRAME_STEP_OFF = '")
    block = RUN[start:RUN.index('class TimePage:', start)]
    import json, subprocess as sp, sys   # noqa: E401 (run.py's own names)
    import time
    ns = {'Path': Path, 'os': os, 'json': json, 'subprocess': sp, 'sys': sys, 'time': time, 'shutil': shutil, 'TIME_PAGE': {}}
    reset = re.search(r'^def reset_device_time_env\(.*\n(?:(?:    .*|)\n)+', RUN, re.M)
    exec(block + reset.group(0), ns)
    return ns


def refusal_fn():
    return runner_ns()['frame_step_auto_refusal']


class AutoDecision(unittest.TestCase):
    def setUp(self):
        self.f = refusal_fn()
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)
        self.guard = self.t / 'source_guard.py'
        self.guard.write_text('')
        self.core = {'capabilities': ['live-time-page', 'workloop-gate-handoff']}
        self.page = self.t / 'protected/time-pages/r.page'

    def args(self, **kw):
        return argparse.Namespace(**dict({'time_scale': 1, 'xct': None}, **kw))

    def code(self, args=None, core=None, guard=True, guard_file=None, page=None):
        out = self.f(args or self.args(), self.core if core is None else core, guard, guard_file or self.guard, page or self.page)
        return None if out is None else out[1]

    def test_a_plain_device_gets_it(self):
        self.assertIsNone(self.code())

    def test_each_reason_it_cannot(self):
        self.assertEqual(self.code(self.args(xct=Path('x.json'))), 'xct')
        self.assertEqual(self.code(self.args(time_scale=6)), 'time-scale')
        self.assertEqual(self.code(guard=False), 'no-guard')
        self.assertEqual(self.code(guard_file=self.t / 'missing.py'), 'no-guard')
        self.assertEqual(self.code(core={'capabilities': ['workloop-gate-handoff']}), 'core-lacks-d251')
        self.assertEqual(self.code(core={}), 'core-lacks-d251')
        self.assertEqual(self.code(page=self.t / ('p' * 300)), 'path')

    def test_every_reason_is_a_sentence(self):
        why, code = self.f(self.args(time_scale=6), self.core, True, self.guard, self.page)
        self.assertIn('started at time scale 6', why)
        self.assertNotIn('fixed', why)   # a timescalelive device can change it while it runs
        self.assertEqual(code, 'time-scale')
        for args, guard in ((self.args(time_scale=6), True), (self.args(xct=1), True), (self.args(), False)):
            self.assertNotIn('--variant', self.f(args, self.core, guard, self.guard, self.page)[0])

    def test_the_core_comes_first(self):
        old = {'capabilities': []}
        for args, guard in ((self.args(time_scale=6), True), (self.args(xct=1), True), (self.args(), False)):
            self.assertEqual(self.code(args, core=old, guard=guard), 'core-lacks-d251')


class RunWiring(unittest.TestCase):
    def test_the_flag_exists(self):
        self.assertRegex(RUN, r"ap\.add_argument\('--frame-step-auto', action='store_true'")

    def test_the_decision_turns_on_the_variants_two_switches_before_the_time_page(self):
        auto = RUN.index("if getattr(args, 'frame_step_auto', False) and not getattr(args, 'frame_step_ready', False):")
        page = RUN.index("        if args.time_scale != 1 or getattr(args, 'time_scale_live', False):")
        ready = RUN.index("        if getattr(args, 'frame_step_ready', False):   # lab 3 v180")
        self.assertLess(auto, page)
        self.assertLess(page, ready)
        block = RUN[auto:page]
        self.assertIn('args.time_scale_live = args.frame_step_ready = True', block)
        self.assertIn('frame_step_auto_refusal(args, core, guard_guest_launch, guest_guard, page_path)', block)
        self.assertIn('frame_step_off(record, control, off)', block)
        self.assertIn('frame_step_off(record, control, frame_step_core_refusal(core) or FRAME_STEP_BOX_OFF)', RUN[auto - 300:auto])
        self.assertIn("page_path = workspace.output_root() / 'protected' / 'time-pages' / (run.name + '.page')",
                      RUN[auto - 600:auto])   # one path for the decision and the page

    def test_everything_is_set_up_before_the_first_guest(self):
        prepare = RUN.index('                page = frame_step_prepare(args, record, control, make_page,')
        self.assertLess(prepare, RUN.index('        _generations(_gen_state)'))
        self.assertEqual(RUN.count('.open_step_control('), 1)   # only frame_step_open
        self.assertEqual(RUN.count('.start_warden('), 1)
        self.assertEqual(RUN.count('frame_step_fallback(S) if generation == 1 else None'), 2)   # both server starts

    def test_the_tools_read_the_same_file(self):
        tools = (ROOT / 'canon/stack/tools/frostline_frame.py').read_text()
        name = re.search(r"^FRAME_STEP_OFF = '([^']+)'", RUN, re.M).group(1)
        self.assertIn('FRAME_STEP_OFF = "%s"' % name, tools)


def time_page_class():
    import ctypes, fcntl, hashlib, io, json, platform, resource, stat, struct, threading, time   # noqa: E401 (run.py's own names)
    ns = {'fcntl': fcntl, 'stat': stat, 'os': os, 're': re, 'json': json, 'struct': struct, 'time': time, 'Path': Path,
          'threading': threading, 'ctypes': ctypes, 'platform': platform, 'resource': resource, 'hashlib': hashlib, 'io': io,
          'shutil': shutil, 'descendants': lambda pid: []}
    m = re.search(r'^class TimePage\b.*\n(?:(?:    .*|)\n)+', RUN, re.M)
    assert m, 'run.py has no TimePage'
    exec(m.group(0), ns)
    return ns['TimePage']


class FreezeFrames(unittest.TestCase):
    """with frame stepping on every device, a member's `frame step` saves PNGs into CONTROL, which gc never measures: one
    freeze's frames at most stay, and none after the launch"""

    def test_the_next_freeze_and_the_end_of_the_launch_delete_them(self):
        import time
        TimePage = time_page_class()
        with tempfile.TemporaryDirectory() as d:
            page = TimePage(Path(d) / 'p/page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
            self.addCleanup(page.close)
            kept = Path(d) / 'control/frame-step-take1'
            first = Path(d) / 'control/frame-step-frz1'
            for folder in (kept, first):
                folder.mkdir(parents=True)
                (folder / 'f00000.png').write_bytes(b'x' * 100)
            page.saved_bytes = 300   # 200 a take's, 100 the freeze's
            page.freeze_frames.append((first, Args(saved_take=100)))
            page.freeze_frames.append((Path(d) / 'control/frame-step-frz2', Args(saved_take=0)))   # saved nothing, no folder
            page.drop_freeze_frames()
            self.assertEqual((first.exists(), kept.exists(), page.saved_bytes, page.freeze_frames), (False, True, 200, []))

    def test_a_freeze_lists_its_folder_after_dropping_the_earlier_ones(self):
        self.assertIn("""            if self.interactive:
                self.page.drop_freeze_frames()
                self.page.freeze_frames.append((out_dir, self))
            if self.save or self.interactive:
                out_dir.mkdir(exist_ok=True)
""", RUN)

    def test_the_next_launch_deletes_what_a_dead_launch_left(self):
        """`down` of a frozen device ends the runner before it deletes anything: the launch whose sweep removes that page does"""
        ns = runner_ns()
        with tempfile.TemporaryDirectory() as d:
            base = Path(d) / 'control'
            dead, live = base / '20261130T000000Z-dead', base / '20261130T000000Z-live'
            for folder in (dead / 'frame-step-frz1', dead / 'frame-step-take2', live / 'frame-step-frz3'):
                folder.mkdir(parents=True)
                (folder / 'f00000.png').write_bytes(b'x')
            (dead / 'frostline-frame-step-frz1.jsonl').write_text('{}')
            ns['frame_step_drop_dead_frames'](base, [dead.name + '.page', dead.name + '.page.step'])
            self.assertEqual(sorted(p.name for p in dead.iterdir()), ['frostline-frame-step-frz1.jsonl'])
            self.assertTrue((live / 'frame-step-frz3/f00000.png').is_file())
        self.assertIn("    frame_step_drop_dead_frames(control.parent, getattr(page, 'swept', ()))\n",
                      RUN[RUN.index('def frame_step_prepare('):RUN.index('def frame_step_drop(')])

    def test_the_end_of_a_generation_deletes_them(self):
        import time
        TimePage = time_page_class()
        with tempfile.TemporaryDirectory() as d:
            ctl = Path(d) / 'control'
            frames = ctl / 'frame-step-frz1'
            frames.mkdir(parents=True)
            page = TimePage(Path(d) / 'p/page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
            self.addCleanup(page.close)
            page.take = None
            page.freeze_frames.append((frames, Args(saved_take=0)))
            page.finish(ctl, {}, None, lambda: None)
            self.assertFalse(frames.exists())


class ClockDuringAHold(unittest.TestCase):
    def test_a_hold_is_published_once_with_where_the_clock_stands(self):
        import json
        import time
        TimePage = time_page_class()
        with tempfile.TemporaryDirectory() as d:
            ctl = Path(d) / 'control'
            ctl.mkdir()
            page = TimePage(Path(d) / 'p/page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
            self.addCleanup(page.close)
            page.note_dir = ctl
            state = ctl / 'frostline-time-page.state.json'
            b = page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
            held = json.loads(state.read_text())
            self.assertEqual((held['clock'], held['app_mono_ns']), ('held', b))
            page.hold(b + 16666667)   # a step: no write (one per freeze or take, never one per frame)
            self.assertEqual(json.loads(state.read_text()), held)
            page.switch(1)
            self.assertEqual(json.loads(state.read_text())['clock'], 'live')


class ClockAfterResume(unittest.TestCase):
    """resume continues from the held time (no jump the app sees), and the runner publishes the segment in force on every live
    commit, so host tools map their readings onto the device clock (frostline_frame.device_segment)"""

    def test_resume_continues_from_the_hold_and_says_so(self):
        import json
        import time
        TimePage = time_page_class()
        with tempfile.TemporaryDirectory() as d:
            ctl = Path(d) / 'control'
            ctl.mkdir()
            t0 = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
            page = TimePage(Path(d) / 'p/page', 1, t0, time.clock_gettime_ns(time.CLOCK_REALTIME))
            self.addCleanup(page.close)
            page.note_dir = ctl
            b = page.hold(page.app(time.clock_gettime_ns(time.CLOCK_MONOTONIC)))
            time.sleep(0.05)   # the freeze
            seg = page.switch(1)
            self.assertEqual(seg['app_mono_ns'], b)   # the device clock continues from where it stood
            doc = json.loads((ctl / 'frostline-time-page.state.json').read_text())
            self.assertEqual((doc['clock'], doc['n'], doc['host_mono_ns'], doc['app_mono_ns']),
                             ('live', 1, seg['host_mono_ns'], b))
            self.assertGreaterEqual(doc['host_mono_ns'] - doc['app_mono_ns'], 50_000_000)   # behind by the hold
            page.switch(1)   # a later live commit (no state change) still publishes the segment in force
            again = json.loads((ctl / 'frostline-time-page.state.json').read_text())
            self.assertEqual(again['seq'], page.seq)
            self.assertGreater(again['host_mono_ns'], doc['host_mono_ns'])


class Args(argparse.Namespace):
    pass


class FallsBackToAPlainDevice(unittest.TestCase):
    def setUp(self):
        self.ns = runner_ns()
        self.t = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.t)
        self.ctl = self.t / 'control'
        self.ctl.mkdir()
        self.made = []

    def page_factory(self, fail_at=None, error=None):
        made, log = self.made, []

        class Page:
            ctl_path, warden, screens, closed = None, None, None, False

            def open_step_control(self, grid_off=False):
                if fail_at == 'control':
                    raise error
                self.ctl_path = 'ctl'

            def start_warden(self, note_dir=None):
                if fail_at == 'warden':
                    raise error
                self.warden = 'w'

            def close(self):
                self.closed = True

        def make():
            if fail_at == 'page':
                raise error
            made.append(Page())
            return made[-1]

        return make

    def prepare(self, make, auto=True, asked_live=False):
        args = Args(frame_step_ready=True, time_scale_live=True)
        record = {'frame_step_auto': {'on': True}} if auto else {}
        out = self.ns['frame_step_prepare'](args, record, self.ctl, make, False, [(402, 874)], asked_live)
        return out, args, record

    def off(self):
        import json
        return json.loads((self.ctl / 'frostline-frame-step.off.json').read_text())

    def test_success_has_all_three_and_says_so(self):
        page, args, _ = self.prepare(self.page_factory())
        self.assertEqual((page.ctl_path, page.warden, page.screens), ('ctl', 'w', [(402, 874)]))
        self.assertTrue((self.ctl / 'frostline-frame-step.on.json').is_file())
        self.assertTrue(args.frame_step_ready)

    def test_each_step_failing_leaves_a_plain_device_with_the_reason(self):
        for fail_at, error in (('page', OSError(28, 'No space left on device', '/var/lib/x/p.page')),
                               ('control', RuntimeError('the time-page directory must be owned by the runner: /var/x')),
                               ('warden', OSError(11, 'Resource temporarily unavailable'))):
            with self.subTest(fail_at=fail_at):
                self.made.clear()
                page, args, record = self.prepare(self.page_factory(fail_at, error))
                self.assertIsNone(page)
                self.assertTrue(all(p.closed for p in self.made))
                self.assertEqual((args.frame_step_ready, args.time_scale_live), (False, False))
                self.assertEqual(self.off()['code'], 'setup')
                self.assertNotIn('/var', self.off()['why'])   # members read it: no host path
                self.assertEqual(record['frame_step_auto']['on'], False)
                self.assertFalse((self.ctl / 'frostline-frame-step.on.json').exists())

    def test_the_strict_variant_still_fails(self):
        with self.assertRaises(OSError):
            self.prepare(self.page_factory('warden', OSError(11, 'no')), auto=False)
        self.assertTrue(self.made[-1].closed)

    def test_a_launch_that_asked_for_a_live_clock_keeps_it(self):
        page, args, _ = self.prepare(self.page_factory('control', OSError(5, 'io')), asked_live=True)
        self.assertIs(page, self.made[-1])
        self.assertEqual((page.closed, page.ctl_path, args.time_scale_live, args.frame_step_ready), (False, None, True, False))

    def test_a_real_page_is_removed_when_the_warden_cannot_start(self):
        import time
        TimePage = time_page_class()
        TimePage.start_warden = lambda self, note_dir=None: (_ for _ in ()).throw(OSError(11, 'no'))
        path = self.t / 'protected/p.page'
        make = lambda: TimePage(path, 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
        page, _, _ = self.prepare(make)
        self.assertIsNone(page)
        self.assertFalse(path.exists())
        self.assertFalse(path.with_name('p.page.step').exists())

    def test_dropping_clears_every_variable_and_record(self):
        names = ('FROSTLINE_TIME_SCALE', 'FROSTLINE_TIME_EPOCH_NS', 'FROSTLINE_TIME_EPOCH_REAL_NS', 'FROSTLINE_TIME_PAGE')
        saved = dict(os.environ)
        self.addCleanup(lambda: (os.environ.clear(), os.environ.update(saved)))
        env = {k: 'x' for k in names + ('FROSTLINE_FRAME_STEP', 'FROSTLINE_FRAME_STEP_SYNC_BOUND')}
        os.environ.update(env)
        make = self.page_factory()
        self.ns['TIME_PAGE']['page'] = page = make()
        args = Args(frame_step_ready=True, time_scale_live=True)
        record = {'time_scale': {}, 'frame_step_ready': True, 'frame_step_control': {}, 'frame_step_auto': {'on': True}}
        (self.ctl / 'frostline-frame-step.on.json').write_text('{}')
        self.ns['frame_step_drop'](args, env, record, self.ctl, 'darlingserver could not map the live time page (exit 70)')
        self.assertTrue(page.closed)
        self.assertEqual(self.ns['TIME_PAGE'], {})
        self.assertEqual(env, {k: '' for k in names})   # empty, as an unscaled launch has them
        self.assertEqual({k: os.environ.get(k) for k in env}, env)
        self.assertNotIn('FROSTLINE_FRAME_STEP', os.environ)
        self.assertEqual(sorted(record), ['frame_step_auto'])
        self.assertEqual(self.off()['code'], 'setup')
        self.assertFalse((self.ctl / 'frostline-frame-step.on.json').exists())

    # -- darlingserver: exit 70 when it cannot map the page
    def servers(self, outcomes):
        """real children. Each outcome: ('enter', code) fails inside __enter__; ('late', code) exits after it; ('up', None)"""
        log_dir, started = self.t / 'run', []
        log_dir.mkdir(exist_ok=True)

        def child(kind, code):
            body = 'import time; time.sleep(60)' if kind == 'up' else 'raise SystemExit(%d)' % code
            proc = subprocess.Popen([sys.executable, '-I', '-S', '-c', body])
            self.addCleanup(lambda: (proc.poll() is None and proc.kill(), proc.wait()))
            return proc

        class Server:
            stopped = False

            def __enter__(self):
                open(log_dir / 'server.log', 'xb').close()   # as hello.Server: exclusive
                kind, code = outcomes[len(started)]
                self.proc = child(kind, code)
                started.append(self)
                if kind == 'enter':
                    self.proc.wait()
                    raise RuntimeError('darlingserver did not create its socket')
                return self

            def stop(self):
                self.stopped = True
                self.proc.wait()

        return Server, started, log_dir

    def start(self, outcomes):
        Server, started, log_dir = self.servers(outcomes)
        dropped = []
        sock = self.t / 'sock'
        sock.write_text('stale')
        out = self.ns['frame_step_start_server'](Server, log_dir, sock, lambda: dropped.append(1), 1.0)
        return out, started, dropped, log_dir, sock

    def test_exit_70_drops_frame_stepping_and_starts_again(self):
        for kind in ('enter', 'late'):
            with self.subTest(kind=kind):
                out, started, dropped, log_dir, sock = self.start([(kind, 70), ('up', None)])
                self.assertIs(out, started[1])
                self.assertEqual(dropped, [1])
                self.assertFalse(sock.exists())
                self.assertTrue((log_dir / 'server.log.frame-step-setup').is_file())
                shutil.rmtree(log_dir)

    def test_a_server_that_maps_the_page_is_not_waited_for(self):
        """waiting the whole settle time made every `up` 0.25 s slower"""
        import time
        Server, started, log_dir = self.servers([('up', None)])
        asked = []
        self.ns['TIME_PAGE']['page'] = Args(mapped_by=lambda pid: asked.append(pid) or True)
        self.addCleanup(self.ns['TIME_PAGE'].clear)
        t0 = time.monotonic()
        out = self.ns['frame_step_start_server'](Server, log_dir, self.t / 'sock', lambda: self.fail('dropped'), 30.0)
        self.assertLess(time.monotonic() - t0, 10)
        self.assertEqual((out, asked), (started[0], [started[0].proc.pid]))

    def test_a_server_that_exits_70_right_after_mapping_still_drops(self):
        Server, started, log_dir = self.servers([('late', 70), ('up', None)])
        dropped = []

        def mapped(pid):
            os.waitid(os.P_PID, pid, os.WEXITED | os.WNOWAIT)   # only the first server is asked: it has exited by the next look
            return True

        self.ns['TIME_PAGE']['page'] = Args(mapped_by=mapped)
        self.addCleanup(self.ns['TIME_PAGE'].clear)
        out = self.ns['frame_step_start_server'](Server, log_dir, self.t / 'sock', lambda: dropped.append(1), 30.0)
        self.assertEqual((out, dropped), (started[1], [1]))

    def test_mapped_by_reads_the_page_from_the_processes_mappings(self):
        import time
        TimePage = time_page_class()
        with tempfile.TemporaryDirectory() as d:
            page = TimePage(Path(d) / 'p/page', 1, time.clock_gettime_ns(time.CLOCK_MONOTONIC), time.clock_gettime_ns(time.CLOCK_REALTIME))
            self.addCleanup(page.close)
            with open(page.path, 'rb') as f, mmap.mmap(f.fileno(), 4096, mmap.MAP_SHARED, mmap.PROT_READ):
                self.assertTrue(page.mapped_by(os.getpid()))
            self.assertFalse(page.mapped_by(2 ** 22 + 1))   # no such process

    def test_a_launch_that_cannot_drop_gets_the_plain_server(self):
        made = []
        make = lambda: made.append(object()) or made[-1]
        out = self.ns['frame_step_server'](make, self.t, str(self.t), object(), None)   # h is not read: no .SOCKET needed
        self.assertIs(out, made[0])

    def test_other_failures_are_left_alone(self):
        with self.assertRaises(RuntimeError):
            self.start([('enter', 1)])
        shutil.rmtree(self.t / 'run')
        out, started, dropped, log_dir, _ = self.start([('up', None)])
        self.assertEqual((out, dropped), (started[0], []))
        shutil.rmtree(log_dir)

    def test_another_death_stays_for_server_watch_to_report(self):
        out, started, dropped, _, _ = self.start([('late', 1)])
        self.assertEqual((out, dropped), (started[0], []))
        info = os.waitid(os.P_PID, out.proc.pid, os.WEXITED | os.WNOWAIT)   # not reaped
        self.assertEqual(info.si_status, 1)

    def test_only_a_page_auto_added_may_be_dropped(self):
        m = re.search(r'^def frame_step_fallback\(S\):\n(?:(?:    .*|)\n)+', RUN, re.M)
        ns = dict(self.ns)
        exec(m.group(0), ns)
        S = lambda on, asked: {'args': None, 'record': {'frame_step_auto': {'on': on}}, 'asked_live': asked, 'env': {}, 'control': self.ctl}
        self.assertIsNotNone(ns['frame_step_fallback'](S(True, False)))
        self.assertIsNone(ns['frame_step_fallback'](S(True, True)))
        self.assertIsNone(ns['frame_step_fallback'](S(False, False)))


PRELUDE = r'''
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <fcntl.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>
struct cvrate {int unused;};
struct cvratebeat {int unused;};
static uint32_t cvrate_decide(struct cvratebeat *st, const struct cvrate *pg, uint64_t now) {(void)st;(void)pg;(void)now;return 30;}
static const struct cvrate *cvRatePage;static struct cvratebeat cvRateBeat;static int cvRateOn=-1;static uint64_t cvRateNextOpenNS;
static uint64_t cvstep_host_ns(void) {return 1;}
'''

# the REAL page decoder and cvrate_cap, with a device clock that runs behind the host clock the beat is on
LAG_PRELUDE = PRELUDE[:PRELUDE.index('struct cvrate {')]
LAG_STATE = r'''
static const struct cvrate *cvRatePage;static struct cvratebeat cvRateBeat;static int cvRateOn=-1;static uint64_t cvRateNextOpenNS;
static uint64_t hostNow;
static uint64_t cvstep_host_ns(void) {return hostNow;}
'''
LAG_MAIN = r'''
static void beat(struct cvrate *p, uint64_t at) {
    p->magic=CV_FOURCC("FLRT");p->version=1;p->capHz=30;p->reason=0;p->seq++;p->changedNS=at;p->beatNS=at;
    p->check=cvrate_check((const uint64_t *)p);
}
int main(void) {
    static struct cvrate page;
    cvRatePage=&page;
    const uint64_t s=1000000000ull;
    const uint64_t lag[4]={0,s/2,3*s/2,70*s};   /* the time the device was held */
    for(int i=0;i<4;i++){memset(&cvRateBeat,0,sizeof cvRateBeat);hostNow=100*s;beat(&page,hostNow-s/10);printf("%u ",cvrate_cap(hostNow-lag[i]));}
    /* a publisher that stopped still gives 60 on a lagging device */
    hostNow+=11*s;printf("%u\n",cvrate_cap(hostNow-70*s));
    return 0;
}
'''


def lag_program(cap_source):
    region = re.search(r'/\* flrate-page-begin\n.*?/\* flrate-page-end \*/\n', GCA, re.S)
    assert region, 'genuine_ca_output.m lost the flrate-page region'
    return LAG_PRELUDE + region.group(0) + LAG_STATE + cap_source + LAG_MAIN

MAIN = r'''
int main(void) {
    static struct cvrate page; static struct cvstepctl ctl;
    cvRatePage=&page;   /* the supervisor's page is open; cvrate_decide says 30 Hz */
    setenv("FROSTLINE_FRAME_STEP","/frames/display.step",1);
    unsetenv("FROSTLINE_ADAPTIVE_RATE");
    printf("%u", cvrate_cap(1));                            /* the env alone: the cap still applies */
    cvStepCtl=&ctl; atomic_store(&ctl.take,0); printf(" %u", cvrate_cap(2));   /* control page, no take */
    atomic_store(&ctl.take,1); printf(" %u", cvrate_cap(3));                   /* a take: 60, the take owns pacing */
    atomic_store(&ctl.take,0); printf(" %u", cvrate_cap(4));                   /* after it: the cap again */
    cvRateOn=-1; setenv("FROSTLINE_ADAPTIVE_RATE","0",1); printf(" %u\n", cvrate_cap(5));   /* the off switch */
    return 0;
}
'''


def real_c():
    ctl = re.search(r'^struct cvstepctl \{.*\};\n', GCA, re.M)
    cap = re.search(r'^static int cvstep_take_running\(void\);\nstatic uint32_t cvrate_cap\(uint64_t now\) \{\n(?:.*\n)*?\}\n', GCA, re.M)
    run = re.search(r'^static int cvstep_take_running\(void\) \{.*\n(?:.*\n)*?\}\n', GCA, re.M)
    assert ctl and cap and run, 'genuine_ca_output.m lost cvstepctl, cvrate_cap or cvstep_take_running'
    return ctl.group(0) + 'static const struct cvstepctl *cvStepCtl;\n' + cap.group(0) + run.group(0)


@unittest.skipUnless(shutil.which('cc'), 'needs a host C compiler')
class DisplayHostRateCap(unittest.TestCase):
    def build_and_run(self, body, program=None):
        with tempfile.TemporaryDirectory() as d:
            src, exe = Path(d) / 't.c', Path(d) / 't'
            src.write_text(program or PRELUDE + body + MAIN)
            subprocess.run(['cc', '-std=c11', '-D_GNU_SOURCE', '-Wall', '-Werror', '-Wno-unused-function',
                            '-Wno-unused-variable', '-o', str(exe), str(src)], check=True, capture_output=True, text=True)
            return subprocess.run([str(exe)], check=True, capture_output=True, text=True).stdout.split()

    def test_the_cap_yields_only_during_a_take(self):
        self.assertEqual(self.build_and_run(real_c()), ['30', '30', '60', '30', '60'])

    def test_the_cap_survives_a_device_clock_behind_the_host(self):
        want = ['30', '30', '30', '30', '60']
        self.assertEqual(self.build_and_run(None, lag_program(real_c())), want)
        old = real_c().replace('cvrate_decide(&cvRateBeat,cvRatePage,cvstep_host_ns())', 'cvrate_decide(&cvRateBeat,cvRatePage,now)')
        self.assertNotEqual(old, real_c())
        self.assertEqual(self.build_and_run(None, lag_program(old))[:4], ['30', '30', '60', '60'])   # the review's repro

    def test_the_old_env_gate_would_fail(self):
        """mutation: the pre-live gate (FROSTLINE_FRAME_STEP in the environment turns the cap off for the device's life)"""
        old = real_c().replace('cvRateOn=!(e && !strcmp(e,"0"));', 'cvRateOn=!(e && !strcmp(e,"0")) && !getenv("FROSTLINE_FRAME_STEP");')
        self.assertNotEqual(old, real_c())
        self.assertNotEqual(self.build_and_run(old), ['30', '30', '60', '30', '60'])


if __name__ == '__main__':
    unittest.main()
