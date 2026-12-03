"""Bounded real processes, synthetic frames and diagnostics; no device or ffmpeg."""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from test_flow_maestro import F, M
import frostline_record as REC
import frostline_audio as FA


def ready(path):
    # 20 s, not 4: the worker is a fresh Python that imports the CLI; on a box that runs other test runs it took longer
    end = time.monotonic() + 20
    # canon4.37.7.1: the file must also have its content: write_text creates it empty first, and a reader that came in
    # between got '' (json: "Expecting value", the one failure of the local check on a box at load 40)
    while not (path.exists() and path.stat().st_size) and time.monotonic() < end:
        time.sleep(.01)
    if not (path.exists() and path.stat().st_size):
        raise AssertionError('worker did not start')


def publish(path, value):
    pending = path.with_suffix('.tmp')
    pending.write_text(value)
    pending.replace(path)


def worker(a, **kw):
    child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(6)'])
    publish(Path(a.out) / 'pids', json.dumps([os.getpid(), child.pid]))
    child.wait()
    return {'ok': True}


class Lifetime(unittest.TestCase):
    def gone(self, pids):
        for pid in pids:
            with self.assertRaises(ProcessLookupError):
                os.kill(pid, 0)

    def test_stop_io_failure_timeout_and_interrupt_reap_tree(self):
        for kind in ('io', 'timeout', 'interrupt'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as td, \
                 patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'cmd_record', side_effect=worker):
                r = F._FlowRecorder(Path(td) / 'take', {'id': 'owned'}, lambda v: v)
                try:
                    ready(r.out / 'pids')
                    pids = json.loads((r.out / 'pids').read_text())
                    if kind == 'io':
                        with patch.object(Path, 'touch', side_effect=OSError('synthetic')):
                            self.assertFalse(r.stop()['ok'])
                    elif kind == 'timeout':
                        with patch.object(r, 'wait', return_value=None):
                            self.assertFalse(r.stop()['ok'])
                    else:
                        with patch.object(r, 'wait', side_effect=KeyboardInterrupt):
                            with self.assertRaises(KeyboardInterrupt):
                                r.stop()
                    self.assertIsNone(r.pid)
                    self.gone(pids)
                finally:
                    r.stop()

    def test_parent_death_reaps_worker_and_grandchild(self):
        # Become the adopter of the supervisor solely inside a bounded subprocess.
        code = '''
import ctypes, os, signal, tempfile, time, json
from pathlib import Path
from unittest.mock import patch
from test_flow_recording_lifetime import F, worker, ready, publish
ctypes.CDLL(None).prctl(36,1,0,0,0)
with tempfile.TemporaryDirectory() as td:
    t=Path(td)
    parent=os.fork()
    if parent==0:
        with patch.object(F,'read_session',return_value={'id':'owned'}), patch.object(F,'cmd_record',side_effect=worker):
            r=F._FlowRecorder(t/'take',{'id':'owned'},lambda v:v)
            publish(t/'guardian',str(r.pid))
            time.sleep(8)
        os._exit(0)
    ready(t/'guardian'); ready(t/'take'/'pids')
    pids=json.loads((t/'take'/'pids').read_text())
    os.kill(parent, signal.SIGTERM); os.waitpid(parent,0)
    guardian=int((t/'guardian').read_text())
    os.waitpid(guardian,0)
    # this process adopts what the guardian leaves (prctl above): a descendant that was killed is a zombie of ours until
    # it is reaped, and kill(pid, 0) still finds a zombie. Reap, then give each a bounded time to be gone: what is held
    # is "killed", not "killed and already reaped by someone within a millisecond" (failed once on a loaded box)
    end=time.monotonic()+10
    left=list(pids)
    while left and time.monotonic()<end:
        try:
            while os.waitpid(-1, os.WNOHANG)[0]: pass
        except ChildProcessError: pass
        alive=[]
        for pid in left:
            try: os.kill(pid,0)
            except ProcessLookupError: continue
            alive.append(pid)
        left=alive
        if left: time.sleep(.02)
    if left: raise AssertionError('surviving descendant %s' % left)
'''
        r = subprocess.run([sys.executable, '-c', code], cwd=Path(__file__).parent, timeout=60, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])

    def test_completion_hook_exception_still_stops(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); flow = t / 'f.yaml'
            flow.write_text('onFlowComplete:\n  - assertTrue: true\n---\n- assertTrue: true\n')
            args = F.parser().parse_args(['test', 'flow', str(flow), '--output', str(t / 'out')])
            rec = None
            def run(runner, steps, env, prefix=''):
                nonlocal rec
                if prefix == 'complete.':
                    raise RuntimeError('synthetic completion failure')
                rec = F._FlowRecorder(t / 'take', {'id': 'owned'}, lambda v: v)
                runner.state['recording'] = rec
                ready(rec.out / 'pids')
            with patch.object(F, 'live_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'cmd_record', side_effect=worker), \
                 patch.object(F._FlowRun, 'run', run), \
                 patch.object(F._FlowRecorder, 'wait', return_value=None):
                with self.assertRaises(F.Fail): F.cmd_flow(args)
            self.assertIsNotNone(rec)
            self.assertIsNone(rec.pid)
            self.gone(json.loads((rec.out / 'pids').read_text()))

    def test_flow_sigterm_reaps_before_unwinding(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); flow = t / 'f.yaml'
            flow.write_text('---\n- assertTrue: true\n')
            args = F.parser().parse_args(['test', 'flow', str(flow), '--output', str(t / 'out')])
            rec = None
            def run(runner, steps, env, prefix=''):
                nonlocal rec
                rec = F._FlowRecorder(t / 'take', {'id': 'owned'}, lambda v: v)
                # Deliberately signal before state registration. The outer
                # ownership registry must still reap before member publication.
                ready(rec.out / 'pids')
                os.kill(os.getpid(), signal.SIGTERM)
            with patch.object(F, 'live_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'cmd_record', side_effect=worker), \
                 patch.object(F._FlowRun, 'run', run), \
                 patch.object(F._FlowRecorder, 'wait', return_value=None):
                with self.assertRaises(SystemExit): F.cmd_flow(args)
            self.assertIsNone(rec.pid)
            self.gone(json.loads((rec.out / 'pids').read_text()))

    def test_encoder_summary_redacted_and_failure_propagated(self):
        class Frames:
            def __init__(self, *a, **kw): pass
            def run(self): return dict(kept=1, frames=1, scale=1, clock='present')
        secret = 'SYNTHETIC-ENCODER-SECRET-1234567890'
        for stderr in (secret, secret + 'x' * 290):
            with tempfile.TemporaryDirectory() as td, \
                 patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'slowmo_check'), patch.object(F, 'frames', return_value=Path(td)), \
                 patch.object(FA, 'find', return_value=None), patch.object(REC, 'Recorder', Frames), \
                 patch.object(REC, 'ffmpeg', return_value='/synthetic/ffmpeg'), \
                 patch.object(REC.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', stderr)):
                r = F._FlowRecorder(Path(td) / 'take', {'id': 'owned'}, lambda v: M.redact_values(v, [secret]))
                result = r.stop()
                self.assertFalse(result['ok'])
                self.assertEqual(result['encode_status'], 'failed')
                for name in ('summary.json', 'flow-recorder-result.json'):
                    evidence = (r.out / name).read_text()
                    self.assertNotIn('1234567890', evidence)
                    self.assertNotIn(secret, evidence)

    def test_optional_encoder_unavailable(self):
        with patch.object(REC, 'ffmpeg', return_value=None):
            self.assertEqual(REC.encode('/unused', 1, 1)['encode_status'], 'unavailable')
