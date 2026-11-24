"""Offline flow quiet detector tests (waitForAnimationToEnd, the flow tap settle). No device or runtime commands.

active-density r7: the detector reads the activity record (display.present + 192: prepared CA updates that damaged the
screen, drawn or not) and never pixels; the pixel reader flow_frame (assertions, OCR) is tested in Reader."""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from _scratch import scratch_dir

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
        names = {'_flow_read_file', 'flow_frame', 'flow_settle', 'content_sha', '_flow_change', '_flow_settle_pixels',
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
        if Path(path)==target and target.is_file():
            target.unlink(); os.mkfifo(target)
    def replaced_open(path, flags, *args, **kwargs):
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
            def read(path, limit):
                data = original(path, limit)
                if path.name == 'display.rgba' and (continuous or not writes):
                    writes.append(1)
                    self.header(seq=2+2*len(writes))
                return data
            with patch.object(F, '_flow_read_file', side_effect=read):
                raw, meta = F.flow_frame({})
            self.assertEqual(meta['quality'], 'torn' if continuous else 'valid')
            self.assertEqual(meta['attempts'], 3 if continuous else 2)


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
