"""Offline flow quiet detector tests (waitForAnimationToEnd, the flow tap settle). No device or runtime commands.

active-density r7: the detector reads the activity record (display.present + 192: prepared CA updates that damaged the
screen, drawn or not) and never pixels; the pixel reader flow_frame (assertions, OCR) is tested in Reader."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import run_folder_tmp, scratch_dir

run_folder_tmp()   # fixtures in a device run folder: its frames files are opened beneath it, as in production
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='quiet-test-'))
import frostline_core as F  # noqa: E402
from _activity import CARET, CONTENT, STATUS, Timeline, record, write_present  # noqa: E402


class Clock:
    def __init__(self, jump=0):
        self.t = 0
        self.jump = jump
    def monotonic(self):
        return self.t
    def time(self):
        return 100 + self.t + (self.jump if self.t >= .2 else 0)
    def sleep(self, seconds):
        self.t = round(self.t + seconds, 8)


class Regression(unittest.TestCase):
    def test_missing_never_settles(self):
        clock, e = Clock(), {}
        with patch.object(F, 'frames', return_value=Path('/nonexistent-quiet-test')):
            self.assertIs(F.flow_settle({}, 1000, 5, clock=clock, evidence=e), False)
        self.assertEqual(e['reason'], 'capture-unavailable')

    def test_forward_wall_jump(self):
        clock = Clock(10)
        with tempfile.TemporaryDirectory() as d:
            write_present(d, count=3, ns=1)
            with patch.object(F, 'frames', return_value=Path(d)), \
                    patch.object(F, 'frame_bytes', side_effect=AssertionError('the quiet wait read pixels')):
                self.assertIs(F.flow_settle({}, 1000, 5, clock=clock), True)
                self.assertEqual(clock.t, 1)


class Detector(unittest.TestCase):
    def run_case(self, at, timeout=5, jump=0, trace=False):
        """at(t) -> (state, box) or None (no record): a new state is one prepared CA update that damaged box"""
        clock, evidence = Clock(jump), {}
        screen = Timeline(clock, lambda t: (None, None) if (got := at(t)) is None else (got[0], None, got[1]))
        read = screen.read
        result = F.flow_settle({}, 1000, timeout, evidence=evidence, trace=trace, clock=clock, read=read)
        return result, clock.t, evidence

    def test_injected_clock_never_touches_the_module_clock(self):
        """a loaded box failed these tests when another thread slept through the patched module clock: the detector reads only what it is given"""
        class Boom:
            def __getattr__(self, name):
                raise AssertionError('flow_settle read the module clock: %s' % name)
        with patch.object(F, 'time', Boom()):
            ok, elapsed, e = self.run_case(lambda t: ('still', CONTENT))
        self.assertIs(ok, True)
        self.assertEqual(elapsed, 1)

    def test_held_and_wall_jumps(self):
        for jump in (-100, 0, 100):
            ok, elapsed, e = self.run_case(lambda t: ('still', CONTENT), jump=jump)
            self.assertIs(ok, True)
            self.assertEqual(elapsed, 1)
            self.assertEqual(e['signal'], 'activity')

    def test_no_record_and_gaps(self):
        """no record (missing page, torn past its retries, foreign magic/version) never counts as quiet"""
        ok, elapsed, e = self.run_case(lambda t: None)
        self.assertIs(ok, False)
        self.assertEqual(elapsed, 5)
        self.assertEqual(e['reason'], 'capture-unavailable')
        ok, elapsed, e = self.run_case(lambda t: None if .5 <= t < .75 else ('still', CONTENT))
        self.assertTrue(ok)
        self.assertEqual(elapsed, 1.75)
        self.assertGreater(e['counts']['missing'], 0)

    def test_restarts_reset(self):
        """the count going back (a new DisplayHost) restarts the window"""
        clock, e = Clock(), {}
        ok = F.flow_settle({}, 1000, 5, evidence=e, clock=clock,
                           read=lambda: record(9 if clock.t < .5 else 2, 0, CONTENT))
        self.assertTrue(ok)
        self.assertEqual(clock.t, 1.5)
        self.assertEqual(e['counts']['restart'], 1)

    def test_status_bar_changes_never_hold(self):
        ok, elapsed, e = self.run_case(lambda t: (int(t * 1000) // 500 % 2, STATUS))
        self.assertTrue(ok)
        self.assertEqual(elapsed, 1)
        self.assertEqual(e['counts']['changes'], 0)

    def test_caret_blink_is_masked(self):
        # iOS fades the caret: several updates per second, all inside 2x24 px.
        boxes = [CARET, (85, 497, 1, 24), (86, 497, 1, 24)]
        ok, elapsed, e = self.run_case(lambda t: (int(t * 1000) // 150 % 3, boxes[int(t * 1000) // 150 % 3]), trace=True)
        self.assertTrue(ok)
        self.assertEqual(elapsed, 1)
        self.assertEqual(e['reason'], 'quiet')
        self.assertEqual(e['masked']['bounds'], [85, 497, 2, 24])
        self.assertGreater(e['masked']['changes'], 3)
        self.assertEqual(e['counts']['changes'], 0)
        self.assertIn('caret', e['masked']['why'])

    def test_change_outside_caret_still_resets(self):
        def at(t):
            phase = int(t * 1000) // 150
            if .6 <= t < .65:   # one real content update at 0.6 s
                return ('content', (10, 200, 190, 100))
            return (phase % 2 + (10 if t >= .65 else 0), CARET)
        ok, elapsed, e = self.run_case(at)
        self.assertTrue(ok)
        self.assertAlmostEqual(elapsed, 1.6, places=6)
        self.assertEqual(e['counts']['changes'], 1)

    def test_moving_or_wide_change_is_not_masked(self):
        cases = {
            'moving-line': lambda t: (int(t * 20), (20 + int(t * 20) * 5, 497, 2, 24)),
            'wide-box': lambda t: (int(t * 1000) // 150 % 2, (85, 497, 8 if int(t * 1000) // 150 % 2 else 2, 24)),
            'tall-line': lambda t: (int(t * 1000) // 150 % 2, (85, 200, 2, 100 if int(t * 1000) // 150 % 2 else 10)),
            'spinner': lambda t: (int(t * 1000) // 100 % 4, (180, 400, 40, 40)),   # a repeating small box: still an animation
        }
        for name, make in cases.items():
            with self.subTest(name):
                ok, elapsed, e = self.run_case(make, timeout=3)
                self.assertFalse(ok)
                self.assertEqual(e['reason'], 'content-changed')

    def test_trace_caps_and_disabled(self):
        import json
        ok, elapsed, e = self.run_case(lambda t: None, timeout=10, trace=True)
        self.assertEqual(len(e['trace']['records']), 128)
        self.assertTrue(e['trace']['truncated'])
        self.assertGreater(e['trace']['dropped'], 0)
        self.assertLess(len(json.dumps(e).encode()), 64 * 1024)
        _, _, e = self.run_case(lambda t: ('still', CONTENT))
        self.assertNotIn('trace', e)

    def test_deadline_and_slow_read(self):
        ok, elapsed, e = self.run_case(lambda t: ('still', CONTENT), timeout=.75)
        self.assertFalse(ok)
        self.assertEqual(e['reason'], 'deadline')
        clock = Clock()

        def slow():
            clock.sleep(2)
            return record(1, 0, CONTENT)
        self.assertIs(F.flow_settle({}, 0, 1, clock=clock, read=slow), False)


class Reader(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fr = Path(self.tmp.name)
        self.raw = bytes(F.FB_BYTES)
        (self.fr/'display.rgba').write_bytes(self.raw)
        self.header()
        p = patch.object(F, 'frames', return_value=self.fr)
        p.start()
        self.addCleanup(p.stop)
        # the reader's own checks are under test, not the request for a fresh frame (no DisplayHost answers here)
        env = patch.dict(os.environ, {'FROSTLINE_DEMAND': '0'})
        env.start()
        self.addCleanup(env.stop)

    def header(self, seq=2, count=1, w=402):
        (self.fr/'display.present').write_bytes(F._FLOW_PRESENT.pack(0x52504c46,1,seq,count,1,0,0,w,874,1,0))

    def test_special_files_and_open_replacement_cannot_block(self):
        """the frames directory is guest-writable: a FIFO, directory, device link or a swap at open time in place of the
        present record, the framebuffer or the demand page never blocks a reader, leaks an fd, or reads as quiet"""
        import ast
        import subprocess
        names = {'_flow_read_file', 'flow_frame', 'flow_settle', 'status_rows', 'content_sha', '_flow_change', '_flow_settle_pixels',
                 '_flow_settle_activity', '_settle_flow_frame', 'settle_pixels_on'}
        nodes = [n for n in ast.parse(Path(F.__file__).read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name in names]
        source = ast.unparse(ast.Module(body=nodes, type_ignores=[]))
        code = '''import os,struct,time,hashlib,json,sys,builtins
from pathlib import Path
sys.path.insert(0, sys.argv[4])
import frostline_demand as DEMAND
SCREEN_W,SCREEN_H,FB_BYTES,ROW,STATUS_ROWS=402,874,402*874*4,1608,100
_FLOW_PRESENT=struct.Struct('<IIQQQddIIII')
root=Path(sys.argv[1]); target=root/sys.argv[2]; mode=sys.argv[3]
frames=lambda s:root
screen_activity=lambda s:DEMAND.activity(root)
animation_pending=lambda s:False
SETTLE_PIXEL_HZ,SETTLE_FRAME_TIMEOUT_S,_FLOW_FRAME_GIVE_UP,_FRAME_WAIT_S=15,.5,2,None
''' + source + '''
original_open=os.open
if mode=='race':
    original_builtin_open=builtins.open
    def replace_target(path):
        if os.path.realpath(path)==os.path.realpath(target) and target.is_file():
            target.unlink(); os.mkfifo(target)
    def replaced_open(path, flags, *args, **kwargs):
        if kwargs.get('dir_fd') is not None and not os.path.isabs(path):   # an open by the folder's descriptor (SEC-2525)
            replace_target(os.path.join(os.readlink('/proc/self/fd/%d' % kwargs['dir_fd']), path))
        else:
            replace_target(path)
        return original_open(path,flags,*args,**kwargs)
    def replaced_builtin_open(path, *args, **kwargs):
        replace_target(path)
        return original_builtin_open(path,*args,**kwargs)
    os.open=replaced_open
    builtins.open=replaced_builtin_open
else:
    target.unlink()
    if mode=='fifo': os.mkfifo(target)
    elif mode=='directory': target.mkdir()
    else: target.symlink_to('/dev/null')
before=len(os.listdir('/proc/self/fd'))
if target.name!='display.demand':
    try: _flow_read_file(target,64)
    except OSError: pass
    else: raise AssertionError('special file accepted')
assert DEMAND.fresh_frame(root, timeout=.05)['requested'] is False
assert DEMAND._bump(root, 2) is None or target.name!='display.demand'
for _ in range(32):
    raw,meta=flow_frame({})
    if target.name!='display.demand': assert raw is None,meta
e={}
ok=flow_settle({},1000,.01,evidence=e)
assert ok is False,e
if target.name=='display.present': assert e['reason']=='capture-unavailable',e
assert len(os.listdir('/proc/self/fd'))==before
'''
        tools = str(Path(F.__file__).resolve().parent)
        page = __import__('frostline_demand').page_bytes()
        for name in ('display.present', 'display.rgba', 'display.demand'):
            for mode in ('fifo', 'race', 'directory', 'device'):
                with self.subTest(file=name, mode=mode), tempfile.TemporaryDirectory() as d:
                    root = Path(d)
                    write_present(root, count=1, ns=1)
                    (root/'display.rgba').write_bytes(self.raw)
                    if name == 'display.demand':
                        (root/'display.demand').write_bytes(page + bytes(4096 - len(page)))
                    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, d, name, mode, tools],
                                            capture_output=True, text=True, timeout=5)
                    self.assertEqual(result.returncode, 0, result.stderr)

    def test_torn_or_foreign_activity_record_is_no_record(self):
        import frostline_demand as DEMAND
        write_present(self.fr, count=4, ns=7)
        self.assertEqual((DEMAND.activity(self.fr) or {}).get('count'), 4)
        write_present(self.fr, count=4, ns=7, seq=3)        # odd: being written
        self.assertIsNone(DEMAND.activity(self.fr))
        write_present(self.fr, count=4, ns=7, magic=0x52504c46)
        self.assertIsNone(DEMAND.activity(self.fr))
        write_present(self.fr, count=4, ns=7, version=2)
        self.assertIsNone(DEMAND.activity(self.fr))
        write_present(self.fr, activity=False)             # an older DisplayHost: no record at +192
        self.assertIsNone(DEMAND.activity(self.fr))

    def test_valid_missing_wrong_size_metadata(self):
        self.assertEqual(F.flow_frame({})[0], self.raw)
        (self.fr/'display.rgba').write_bytes(b'x')
        self.assertEqual(F.flow_frame({})[1]['quality'], 'wrong-size')
        (self.fr/'display.rgba').unlink()
        self.assertEqual(F.flow_frame({})[1]['quality'], 'missing')
        self.header(w=400)
        self.assertEqual(F.flow_frame({})[1]['quality'], 'wrong-size')
        self.header(count=0)
        self.assertEqual(F.flow_frame({})[1]['quality'], 'metadata-unavailable')
        (self.fr/'display.present').write_bytes(b'bad')
        self.assertEqual(F.flow_frame({})[1]['quality'], 'metadata-unavailable')

    def test_odd_changing_and_retry(self):
        self.header(seq=3)
        raw, meta = F.flow_frame({})
        self.assertIsNone(raw)
        self.assertEqual((meta['quality'], meta['attempts']), ('torn', 3))
        original = F._flow_read_file
        for continuous in (True, False):
            self.header()
            writes = []
            def read(path, limit, **kw: bool):
                data = original(path, limit, **kw)
                if path.name == 'display.rgba' and (continuous or not writes):
                    writes.append(1)
                    self.header(seq=2+2*len(writes))
                return data
            with patch.object(F, '_flow_read_file', side_effect=read):
                raw, meta = F.flow_frame({})
            self.assertEqual(meta['quality'], 'torn' if continuous else 'valid')
            self.assertEqual(meta['attempts'], 3 if continuous else 2)


class GoWindows(unittest.TestCase):
    """density-5 R3: a flow tap settles 134 ms quiet after its first change (no change in 0.7 s = no visible effect), the Go core's
    windows; FROSTLINE_FLOW_SETTLE=legacy keeps the fixed 500 ms tap and 1000 ms waitForAnimationToEnd for one release"""
    W, H = 402, 874   # a phone screen: the status rows are left out of the comparison

    def pixels(self, change_at: "float | None" = None, min_s: float = 0.0, *, flips: "tuple[float, ...]" = (),
               pending_until: float = 0.0, ms: "int | None" = None) -> "tuple[bool, float]":
        clock, size = Clock(), self.W * self.H * 4
        meta = {'quality': 'valid', 'source': {'present': [1, 2], 'rgba': [3, 4]}, 'count': 1, 'present_ns': 1, 'seq_before': 2,
                'torn_attempts': 0}
        flips = flips or ((change_at,) if change_at is not None else ())

        def sample(s: object) -> "tuple[bytes, dict[str, object]]":
            moved = sum(clock.t >= t for t in flips) % 2   # the whole screen changes at each flip
            return (bytes([255]) * size if moved else bytes(size)), dict(meta)
        with patch.object(F, 'screen_size', lambda s=None, raw=None: (self.W, self.H)), \
                patch.object(F, 'animation_pending', lambda s: clock.t < pending_until):
            ok = F.flow_settle({}, ms or F.FLOW_TAP_QUIET_MS, 3, clock=clock, frame=sample, min_s=min_s)
        return ok, clock.t

    def test_a_still_screen_waits_out_the_first_change_window(self) -> None:
        ok, t = self.pixels(min_s=F.FLOW_FIRST_CHANGE_S)
        self.assertIs(ok, True)
        self.assertGreaterEqual(t, 0.7)
        self.assertLess(t, 0.8)
        ok, t = self.pixels()
        self.assertIs(ok, True)
        self.assertLess(t, 0.3)   # without min_s a still screen is quiet at once

    def test_a_change_settles_on_the_short_quiet_after_it(self) -> None:
        ok, t = self.pixels(change_at=0.1, min_s=F.FLOW_FIRST_CHANGE_S)
        self.assertIs(ok, True)
        self.assertGreaterEqual(t, 0.1 + 0.134)
        self.assertLess(t, 0.4)

    def test_a_running_animation_with_no_pixel_change_holds_the_settle(self) -> None:
        # REV-2518 finding 2: as in Go's settle, QuartzCore's running animation is motion even while the pixels stay put
        ok, t = self.pixels(change_at=0.1, min_s=F.FLOW_FIRST_CHANGE_S, pending_until=0.6)
        self.assertIs(ok, True)
        self.assertGreater(t, 0.6)   # held from the last poll that saw the animation (without the guard: 0.1 + 0.134)
        self.assertLess(t, 0.6 + 0.134 + 0.1)
        ok, t = self.pixels(ms=F.FLOW_ANIMATION_QUIET_MS, pending_until=0.5)
        self.assertGreater(t, 0.5 + 0.15)

    def test_a_pause_longer_than_the_tap_window_ends_the_settle(self) -> None:
        # REV-2518: the trade-off of the short tap window, written down. A first change, a 250 ms pause, then the real
        # transition: the tap settle ends in the pause (the legacy 500 ms bridged it); the next tapOn's 250 ms pre-tap quiet
        # and its own target wait are what catch the transition
        ok, t = self.pixels(min_s=F.FLOW_FIRST_CHANGE_S, flips=(0.1, 0.15, 0.4, 0.45))
        self.assertIs(ok, True)
        self.assertLess(t, 0.4)
        with patch.dict(os.environ, {'FROSTLINE_FLOW_SETTLE': 'legacy'}):
            ok, t = self.pixels(flips=(0.1, 0.15, 0.4, 0.45), ms=500)
        self.assertGreaterEqual(t, 0.45 + 0.5)

    def polled(self, cost: float) -> "tuple[bool | None, float, list[float]]":
        clock, size, polls = Clock(), self.W * self.H * 4, []
        meta = {'quality': 'valid', 'source': {'present': [1, 2], 'rgba': [3, 4]}, 'count': 1, 'present_ns': 1, 'seq_before': 2,
                'torn_attempts': 0}

        def sample(s: object) -> "tuple[bytes, dict[str, object]]":
            polls.append(clock.t)
            clock.sleep(cost)   # the frame read's own time
            return (bytes([255]) * size if clock.t >= 0.1 else bytes(size)), dict(meta)
        with patch.object(F, 'screen_size', lambda s=None, raw=None: (self.W, self.H)), \
                patch.object(F, 'animation_pending', lambda s: False):
            ok = F._flow_settle_pixels({}, F.FLOW_TAP_QUIET_MS, 3, clock=clock, frame=sample, poll_s=1.0 / F.SETTLE_PIXEL_HZ,
                                       min_s=F.FLOW_FIRST_CHANGE_S)
        return ok, clock.t, polls

    def test_the_quiet_window_ends_on_a_30_hz_poll(self) -> None:
        # perf r1: the production 15 Hz poll ends a 134 ms window up to 67 ms late (2 polls + 2 frame reads); its next frame is
        # asked for to land at the window's end, at most 30 a second, so the settle ends within 1/30 s of the first frame
        # showing the change + 134 ms (frames read at once), or at it when a frame read takes 15 ms
        for cost, late in ((0.0, 1 / 30), (0.015, 0.0)):
            ok, t, polls = self.polled(cost)
            self.assertIs(ok, True)
            seen = next(p + cost for p in polls if p + cost >= 0.1)
            self.assertGreaterEqual(t, seen + 0.134 - 1e-6)
            self.assertLessEqual(t, seen + 0.134 + late + 1e-6, (cost, polls))   # without: + 0.067 / + 0.029
            gaps = [b - a for a, b in zip(polls, polls[1:], strict=False)]
            self.assertGreaterEqual(min(gaps), 1 / 30 - 1e-6)   # the frame budget: never more than 30 requests a second
            before = [b - a for a, b in zip(polls, polls[1:], strict=False) if b < seen]
            self.assertGreaterEqual(min(before), 1 / F.SETTLE_PIXEL_HZ - 1e-6)   # 15 Hz until the change is seen

    def test_the_activity_record_honours_the_first_change_window(self) -> None:
        clock = Clock()
        screen = Timeline(clock, lambda t: ('still', None, CONTENT))
        ok = F.flow_settle({}, F.FLOW_TAP_QUIET_MS, 3, clock=clock, read=screen.read, min_s=F.FLOW_FIRST_CHANGE_S)
        self.assertIs(ok, True)
        self.assertGreaterEqual(clock.t, 0.7)
        self.assertLess(clock.t, 0.8)

    def windows(self, env: "dict[str, str]") -> "tuple[list[tuple[int, float]], list[tuple[int, float]]]":
        taps: list[tuple[int, float]] = []
        waits: list[tuple[int, float]] = []

        def settle(s: object, ms: int = 500, timeout: float = 3.0, *, min_s: float = 0.0, quiet_floor: object = 'tap',
                   evidence: object = None, trace: bool = False) -> bool:
            (taps if quiet_floor == 'tap' else waits).append((ms, min_s))
            return True
        with patch.dict(os.environ, env), patch.object(F, 'flow_settle', settle), \
                patch.object(F, '_ui_generation', lambda s: ('f', '1')), patch.object(F, 'session_time_scale', lambda s: 1):
            if not env:
                os.environ.pop('FROSTLINE_FLOW_SETTLE', None)
            F._settle_after_flow_tap({}, {})
            F._flow_step({}, {'cmd': 'waitForAnimationToEnd', 'arg': {}}, None, {'session': {'frames': 'f'}})
        return taps, waits

    def test_flow_steps_use_the_go_windows_and_legacy_keeps_the_old_waits(self) -> None:
        self.assertEqual(self.windows({}), ([(134, 0.7)], [(250, 0.0)]))
        self.assertEqual(self.windows({'FROSTLINE_FLOW_SETTLE': 'legacy'}), ([(500, 0.0)], [(1000, 0.0)]))

    def test_a_flow_e_option_selects_the_old_waits(self) -> None:
        """flows run in the long-lived core server, whose environment the caller does not set: `frostline test flow -e
        FROSTLINE_FLOW_SETTLE=legacy` is the flag"""
        import frostline_maestro as M
        for cli, want in (({}, [250]), ({'FROSTLINE_FLOW_SETTLE': 'legacy'}, [1000])):
            got: list[int] = []

            def settle(s: object, ms: int = 500, timeout: float = 3.0, *, got: list[int] = got, **kw: object) -> bool:
                got.append(ms)
                return True
            runner = F._FlowRun(lambda cmd: Path('/unused'), M.Env(cli))
            runner.state['session'] = {'state': 'ready'}
            with patch.dict(os.environ), patch.object(F, 'flow_settle', settle):
                os.environ.pop('FROSTLINE_FLOW_SETTLE', None)
                runner.step(dict(n=1, cmd='waitForAnimationToEnd', arg={'timeout': 5000}), M.Env({}), '')
            self.assertEqual(got, want)


class Public(unittest.TestCase):
    def test_warning_serializes_and_remains_nonfatal(self):
        import json

        import frostline_maestro as M
        clock = Clock()
        runner = F._FlowRun(lambda cmd: Path('/unused'), M.Env({}))
        runner.state['session'] = {'state': 'ready'}
        st = dict(n=1, cmd='waitForAnimationToEnd', arg={'timeout': 5000})
        real = F.flow_settle
        with patch.object(F, 'flow_settle', side_effect=lambda *a, **k: real(*a, clock=clock, read=lambda: None, **k)):
            runner.step(st, M.Env({}), '')
        row = json.loads(json.dumps(runner.rows[0]))
        self.assertEqual(row['status'], 'warned')
        self.assertIs(row['detail']['settled'], False)
        self.assertIn('did not stay quiet', row['detail']['warning'])
        self.assertEqual(row['detail']['pixel_quiet']['reason'], 'capture-unavailable')

    def test_exact_once_step_arming(self):
        import frostline_maestro as M
        env = M.Env({'FROSTLINE_PIXEL_QUIET_TRACE_STEP': '27.2'})
        runner = F._FlowRun(lambda cmd: Path('/unused'), env)
        armed = []
        def step(s, st, out, state):
            armed.append(state.pop('_pixel_trace', False))
            return {}
        with patch.object(F, 'flow_step', side_effect=step):
            for sid in ('27.1', '27.2', '27.2', '44.2'):
                runner.execute(dict(n=2, cmd='waitForAnimationToEnd', arg=None), env, sid)
        self.assertEqual(armed, [False, True, False, False])
