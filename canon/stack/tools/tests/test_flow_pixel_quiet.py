"""Offline production detector tests. No device or runtime commands."""
from _scratch import scratch_dir
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.setdefault('FROSTLINE_HOME', str(Path(__file__).resolve().parents[2]))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='quiet-test-'))
import frostline as F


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
        clock = Clock()
        with patch.object(F, 'frame_bytes', return_value=None), patch.object(F, 'frames', return_value=Path('/nonexistent-quiet-test')):
            self.assertIs(F.flow_settle({}, 1000, 5, clock=clock), False)

    def test_forward_wall_jump(self):
        clock = Clock(10)
        raw = bytes(F.FB_BYTES)
        with tempfile.TemporaryDirectory() as d:
            fr = Path(d)
            (fr / 'display.rgba').write_bytes(raw)
            (fr / 'display.present').write_bytes(F.struct.pack('<IIQQQddIIII', 0x52504c46, 1, 2, 1, 1, 0, 0, 402, 874, 1, 0))
            with patch.object(F, 'frame_bytes', return_value=raw), patch.object(F, 'frames', return_value=fr):
                self.assertIs(F.flow_settle({}, 1000, 5, clock=clock), True)
                self.assertEqual(clock.t, 1)


class Detector(unittest.TestCase):
    def run_case(self, sample, timeout=5, jump=0, trace=False):
        clock, evidence = Clock(jump), {}
        # the clock and the sampler are handed in: patching the module's `time` let any other thread that slept through it move this clock
        result = F.flow_settle({}, 1000, timeout, evidence=evidence, trace=trace, clock=clock, frame=lambda s: sample(clock.t))
        return result, clock.t, evidence

    def sample(self, raw=None, count=1, identity=1, quality='valid'):
        return (bytes(F.FB_BYTES) if raw is None and quality == 'valid' else raw,
                dict(quality=quality, source={'present': [1, identity], 'rgba': [1, identity]},
                     count=count, present_ns=count, seq_before=count*2, producer_health='unknown'))

    def test_injected_clock_never_touches_the_module_clock(self):
        """a loaded box failed these tests when another thread slept through the patched module clock: the detector reads only what it is given"""
        class Boom:
            def __getattr__(self, name):
                raise AssertionError('flow_settle read the module clock: %s' % name)
        with patch.object(F, 'time', Boom()):
            ok, elapsed, e = self.run_case(lambda t: self.sample())
        self.assertIs(ok, True)
        self.assertEqual(elapsed, 1)

    def test_held_and_wall_jumps(self):
        for jump in (-100, 0, 100):
            ok, elapsed, e = self.run_case(lambda t: self.sample(), jump=jump)
            self.assertIs(ok, True)
            self.assertEqual(elapsed, 1)
            self.assertEqual(e['source']['producer_health'], 'unknown')

    def test_invalid_and_gaps(self):
        for quality in ('missing', 'torn', 'wrong-size', 'metadata-unavailable'):
            with self.subTest(quality=quality):
                bad = self.sample(quality=quality)
                ok, elapsed, e = self.run_case(lambda t: bad)
                self.assertIs(ok, False)
                self.assertEqual(elapsed, 5)
                self.assertEqual(e['reason'], 'capture-unavailable')
                ok, elapsed, e = self.run_case(lambda t: bad if .5 <= t < .75 else self.sample())
                self.assertTrue(ok)
                self.assertEqual(elapsed, 1.75)

    def test_retry_torn_then_valid_resets_streak(self):
        def sample(t):
            raw, meta = self.sample()
            meta['torn_attempts'] = 1 if t == .5 else 0
            return raw, meta
        ok, elapsed, e = self.run_case(sample)
        self.assertTrue(ok)
        self.assertEqual(elapsed, 1.5)
        self.assertEqual(e['counts']['torn'], 1)

    def test_restarts_reset(self):
        for mode in ('count', 'identity'):
            ok, elapsed, e = self.run_case(lambda t: self.sample(
                count=2 if t < .5 or mode == 'identity' else 1,
                identity=2 if t >= .5 and mode == 'identity' else 1))
            self.assertTrue(ok)
            self.assertEqual(elapsed, 1.5)
            self.assertEqual(e['counts']['restart'], 1)

    def test_original_blink_matrix(self):
        for mode in ('caret', 'status', 'alpha'):
            def sample(t):
                raw = bytearray(F.FB_BYTES)
                if int(t*1000)//500 % 2:
                    y = 20 if mode == 'status' else 497
                    if mode == 'alpha':
                        raw[(y*402+85)*4+3] = 255
                    else:
                        for dy in range(24):
                            for dx in range(2):
                                raw[((y+dy)*402+85+dx)*4] = 255
                return self.sample(bytes(raw))
            with patch.dict(os.environ, FROSTLINE_PIXEL_QUIET_MASK='0'):
                ok, elapsed, e = self.run_case(sample, trace=True)
            self.assertEqual(ok, mode == 'status')
            if mode != 'status':
                self.assertEqual(e['reason'], 'content-changed')
                self.assertNotIn('masked', e)
                changed = [r for r in e['trace']['records'] if r['change'] and r['change']['pixels']]
                self.assertEqual(changed[0]['change']['pixels'], 1 if mode == 'alpha' else 48)
                self.assertEqual(changed[0]['change']['bounds'], [85,497,86,498] if mode == 'alpha' else [85,497,87,521])
                a, b = e['trace']['records'][0], changed[0]
                self.assertEqual(a['rgb_sha256'] == b['rgb_sha256'], mode == 'alpha')

    @staticmethod
    def frame(*boxes):
        raw = bytearray(F.FB_BYTES)
        for x0, y0, x1, y1 in boxes:
            for y in range(y0, y1):
                for x in range(x0, x1):
                    raw[(y*402+x)*4] = 255
        return bytes(raw)

    def test_caret_blink_is_masked(self):
        # iOS fades the caret: several distinct states per second, all inside 2x24 px.
        caret = [self.frame((85, 497, 87, 521)), self.frame(), self.frame((85, 497, 86, 521))]
        ok, elapsed, e = self.run_case(lambda t: self.sample(caret[int(t*1000)//150 % 3]))
        self.assertTrue(ok)
        self.assertEqual(elapsed, 1)
        self.assertEqual(e['reason'], 'quiet')
        self.assertEqual(e['masked']['bounds'], [85, 497, 87, 521])
        self.assertGreater(e['masked']['changes'], 3)
        self.assertEqual(e['counts']['changes'], 0)

    def test_change_outside_caret_still_resets(self):
        def sample(t):
            boxes = [(85, 497, 87, 521)] if int(t*1000)//150 % 2 else []
            if t >= .6:
                boxes.append((10, 200, 200, 300))   # real content change at 0.6 s
            return self.sample(self.frame(*boxes))
        ok, elapsed, e = self.run_case(sample)
        self.assertTrue(ok)
        self.assertAlmostEqual(elapsed, 1.6, places=6)
        self.assertEqual(e['counts']['changes'], 1)

    def test_moving_or_wide_change_is_not_masked(self):
        cases = {
            'moving-line': lambda t: self.frame((20 + int(t*20)*5, 497, 22 + int(t*20)*5, 521)),
            'wide-box': lambda t: self.frame((85, 497, 85 + (8 if int(t*1000)//150 % 2 else 2), 521)),
            'tall-line': lambda t: self.frame((85, 200, 87, 200 + (100 if int(t*1000)//150 % 2 else 10))),
        }
        for name, make in cases.items():
            with self.subTest(name):
                ok, elapsed, e = self.run_case(lambda t: self.sample(make(t)), timeout=3)
                self.assertFalse(ok)
                self.assertEqual(e['reason'], 'content-changed')

    def test_trace_caps_and_disabled(self):
        import json
        ok, elapsed, e = self.run_case(lambda t: self.sample(quality='missing'), timeout=10, trace=True)
        self.assertEqual(len(e['trace']['records']), 128)
        self.assertTrue(e['trace']['truncated'])
        self.assertEqual(e['trace']['dropped'], 72)
        self.assertLess(len(json.dumps(e).encode()), 8*1024*1024)
        with patch.object(F, '_flow_change', side_effect=AssertionError('unarmed')):
            _, _, e = self.run_case(lambda t: self.sample())
        self.assertNotIn('trace', e)

    def test_deadline_and_slow_read(self):
        ok, elapsed, e = self.run_case(lambda t: self.sample(), timeout=.75)
        self.assertFalse(ok)
        self.assertEqual(e['reason'], 'deadline')
        clock = Clock()
        def slow(s):
            clock.sleep(2)
            return self.sample()
        self.assertIs(F.flow_settle({}, 0, 1, clock=clock, frame=slow), False)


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

    def header(self, seq=2, count=1, w=402):
        (self.fr/'display.present').write_bytes(F._FLOW_PRESENT.pack(0x52504c46,1,seq,count,1,0,0,w,874,1,0))

    def test_special_files_and_open_replacement_cannot_block(self):
        import ast
        import subprocess
        names = {'_flow_read_file', 'flow_frame', 'flow_settle', 'content_sha', '_flow_change'}
        nodes = [n for n in ast.parse(Path(F.__file__).read_text()).body
                 if isinstance(n, ast.FunctionDef) and n.name in names]
        source = ast.unparse(ast.Module(body=nodes, type_ignores=[]))
        code = '''import os,struct,time,hashlib,json,sys,builtins
from pathlib import Path
SCREEN_W,SCREEN_H,FB_BYTES,ROW,STATUS_ROWS=402,874,402*874*4,1608,100
_FLOW_PRESENT=struct.Struct('<IIQQQddIIII')
root=Path(sys.argv[1]); target=root/sys.argv[2]; mode=sys.argv[3]
frames=lambda s:root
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
try: _flow_read_file(target,64)
except OSError: pass
else: raise AssertionError('special file accepted')
for _ in range(32):
    raw,meta=flow_frame({})
    assert raw is None,meta
e={}
assert flow_settle({},1000,.01,evidence=e) is False
assert e['reason']=='capture-unavailable',e
assert len(os.listdir('/proc/self/fd'))==before
'''
        for name in ('display.present', 'display.rgba'):
            for mode in ('fifo', 'race', 'directory', 'device'):
                with self.subTest(file=name, mode=mode), tempfile.TemporaryDirectory() as d:
                    root = Path(d)
                    (root/'display.present').write_bytes((self.fr/'display.present').read_bytes())
                    (root/'display.rgba').write_bytes(self.raw)
                    result = subprocess.run([sys.executable, '-I', '-B', '-c', code, d, name, mode],
                                            capture_output=True, text=True, timeout=.5)
                    self.assertEqual(result.returncode, 0, result.stderr)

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
        with patch.object(F, 'flow_settle', side_effect=lambda *a, **k: real(*a, clock=clock, frame=lambda s: (None, {'quality': 'missing'}), **k)):
            runner.step(st, M.Env({}), '')
        row = json.loads(json.dumps(runner.rows[0]))
        self.assertEqual(row['status'], 'warned')
        self.assertIs(row['detail']['settled'], False)
        self.assertIn('sampled pixels', row['detail']['warning'])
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
