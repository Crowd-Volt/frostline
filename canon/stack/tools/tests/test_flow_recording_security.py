import json
import os
import tempfile
import time
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch
from test_flow_maestro import F, M
import frostline_record as REC

class Frames:
    def __init__(self, source, out, seconds, **kwargs):
        self.out = out
        self.stop = False
    def run(self):
        (self.out / 'frames').mkdir()
        (self.out / 'frames' / 'synthetic.txt').write_text('synthetic frame')
        deadline = time.monotonic() + 4
        while not (self.out / 'stop').exists() and time.monotonic() < deadline:
            time.sleep(.01)
        return dict(kept=1, frames=1, scale=1, clock='present')

class RecordingSecurity(unittest.TestCase):
    def test_member_child_output_and_session_lifecycle(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            t = Path(td); stage = t / 'stage'; stage.mkdir(); agent = t / 'agent'; agent.mkdir()
            flow = stage / 'f.yaml'; flow.write_text('---\n- assertTrue: true\n')
            session = {'id': 'owned-session', 'session': 'owned-session', 'frames': str(t / 'source'), 'run': str(t / 'run')}
            for obj, attr, val in ((F, 'MULTI', True), (F, 'GATED', False), (F, 'CALLER', 'member'), (F, 'AGENT_ROOT', agent),
                                   (F, 'DEVICE', 'owned-device'), (F, 'OUTS', None)):
                stack.enter_context(patch.object(obj, attr, val))
            stack.enter_context(patch.object(F.USERS, 'is_admin', return_value=False))
            stack.enter_context(patch.object(F.USERS, 'user_uid', return_value=os.getuid()))
            stack.enter_context(patch.object(F.USERS, 'stage_roots', return_value=[stage]))
            stack.enter_context(patch.object(F.USERS, 'grant'))
            stack.enter_context(patch.object(F, '_member_inputs', return_value=[]))
            stack.enter_context(patch.object(F, 'read_session', return_value=session))
            stack.enter_context(patch.object(F, 'live_session', return_value=session))
            stack.enter_context(patch.object(F, 'frames', return_value=t / 'source'))
            stack.enter_context(patch.object(F, 'slowmo_check'))
            stack.enter_context(patch.object(REC, 'Recorder', Frames))
            stack.enter_context(patch.object(REC, 'ffmpeg', return_value=None))
            stack.enter_context(patch.object(REC, 'encode', return_value={'video': None}))
            args = F.parser().parse_args(['flow', str(flow), '--output', str(stage / 'output')])
            F._member_io(args)
            out = Path(args.output)
            self.assertTrue(out.is_relative_to(agent / 'outputs'))
            state = {'session': session}
            F.flow_step(None, {'cmd': 'startRecording', 'arg': 'clip'}, out, state)
            try:
                result = F.flow_step(None, {'cmd': 'stopRecording', 'arg': None}, out, state)
                self.assertEqual(result['frames'], 1)
                ident = json.loads((out / 'recording-clip' / 'session.json').read_text())
                self.assertEqual(ident['session'], 'owned-session')
                self.assertEqual(F.DEVICE, 'owned-device')
                self.assertEqual(F.OUTS.finish(), [])
                self.assertTrue((stage / 'output' / 'recording-clip' / 'frames' / 'synthetic.txt').exists())
                self.assertFalse(out.exists())
            finally:
                if state.get('recording'): state.pop('recording').stop()

    def test_child_error_redacts_full_unicode_and_boundary_values(self):
        for secret in ("SYNTHETIC'\\key\t尾-1234567890",):
            for escaped in (False, True):
                with self.subTest(escaped=escaped), tempfile.TemporaryDirectory() as td:
                    value = json.dumps(secret, ensure_ascii=True) if escaped else secret
                    message = value + 'x' * 480
                    state = {'session': {'id': 'owned'}, '_redact': lambda v: M.redact_values(v, [secret])}
                    with patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                         patch.object(F, 'cmd_record', side_effect=RuntimeError(message)):
                        with self.assertRaises(F.StepFailed) as caught:
                            F.flow_step(None, {'cmd': 'startRecording', 'arg': 'clip'}, Path(td), state)
                    evidence = str(caught.exception) + (Path(td) / 'recording-clip' / 'flow-recorder-result.json').read_text()
                    self.assertNotIn('1234567890', evidence)
                    self.assertNotIn('SYNTHETIC', evidence)
                    self.assertIn('<redacted>', evidence)
                    self.assertNotIn('recording', state)

    def test_session_change_refused_before_recording(self):
        with tempfile.TemporaryDirectory() as td, patch.object(F, 'read_session', return_value={'id': 'other'}):
            recorder = F._FlowRecorder(Path(td) / 'take', {'id': 'owned'}, lambda v: v)
            result = recorder.stop()
            self.assertFalse(result['ok'])
            self.assertIn('session changed', result['error'])
            self.assertIsNone(recorder.pid)

    def test_unsuccessful_completion_is_a_failed_step(self):
        with tempfile.TemporaryDirectory() as td, patch.object(F, 'read_session', return_value={'id': 'owned'}), \
             patch.object(F, 'cmd_record', return_value={'ok': False, 'error': 'synthetic failure'}):
            recorder = F._FlowRecorder(Path(td) / 'take', {'id': 'owned'}, lambda v: v)
            with self.assertRaises(F.StepFailed):
                F.flow_stop_recording({'recording': recorder})
            self.assertIsNone(recorder.pid)

    def test_automatic_stop_failure_fails_flow_report(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); flow = t / 'f.yaml'
            flow.write_text('---\n- startRecording: clip\n- assertTrue: true\n')
            args = F.parser().parse_args(['flow', str(flow), '--output', str(t / 'out')])
            class FailedRecorder:
                status = None
                def __init__(self, out, session, redact):
                    (out / 'frames').mkdir(parents=True)
                def poll(self): return None
                def stop(self): return {'ok': False, 'error': 'synthetic incomplete recording'}
            with patch.object(F, 'live_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'read_session', return_value={'id': 'owned'}), \
                 patch.object(F, 'frame_bytes', return_value=None), patch.object(F, '_FlowRecorder', FailedRecorder):
                with self.assertRaises(F.Fail): F.cmd_flow(args)
            report = json.loads((t / 'out' / 'report.json').read_text())
            self.assertFalse(report['ok'])
            self.assertEqual(report['steps'][-1]['cmd'], 'stopRecording')
            self.assertEqual(report['steps'][-1]['status'], 'failed')

if __name__ == '__main__': unittest.main()
