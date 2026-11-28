"""Real stop decisions, bounded owned workers, no native runtime or unrelated signals."""
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import unittest
from contextlib import contextmanager, redirect_stdout, redirect_stderr
from unittest.mock import patch
from test_flow_maestro import F
from test_client_outputs import FCL as C
import frostline_record as R


class Identity(unittest.TestCase):
    def setUp(self) -> None:
        # the recorder child processes run against the shared fake session store
        self.enterContext(patch.dict(os.environ, {'FL_FAKE_SESSIONS': os.path.join(self.enterContext(tempfile.TemporaryDirectory()), 'fake-sessions.json'),
                                                  'PYTHONPATH': str(Path(__file__).resolve().parent / 'fake_core')}))

    @contextmanager
    def worker(self, out, marker=False):
        code = '''import json,os,sys,time
from pathlib import Path
sys.path.insert(0,sys.argv[2])
import frostline_record as R
out=Path(sys.argv[1]); ident={'session':'original','run':'/original/run','frames':'/original/frames'}
(out/'session.json').write_text(json.dumps(ident))
(out/'recorder.pid').write_text(str(os.getpid()))
R.publish_identity(out,ident)
(out/'ready').touch()
end=time.monotonic()+15
while time.monotonic()<end:
 if sys.argv[3]=='True' and (out/'stop').exists():
  (out/'summary.json').write_text(json.dumps({'kept':1,'session':'original'}))
  R.complete_identity(out)
  break
 time.sleep(.01)
'''
        p = subprocess.Popen([sys.executable, '-c', code, str(out), str(Path(R.__file__).parent), str(marker)])
        try:
            import time
            end = time.monotonic() + 5
            while not (out / 'ready').exists() and time.monotonic() < end:
                time.sleep(.01)
            self.assertTrue((out / 'ready').exists())
            yield p
        finally:
            if p.poll() is None:
                p.terminate()
            p.wait(timeout=5)

    def test_normal_original_with_replacement_active(self):
        with tempfile.TemporaryDirectory() as d:
            a, b = Path(d)/'a', Path(d)/'b'; a.mkdir(); b.mkdir()
            with self.worker(a, True) as original, self.worker(b) as replacement:
                identity = R.process_identity(replacement.pid)
                with patch.object(F, 'live_session', side_effect=AssertionError('must not consult replacement')):
                    result = F.cmd_record(type('Args', (), {'stop': True, 'out': str(a)})())
                self.assertTrue(result['ok'])
                self.assertEqual(result['session'], 'original')
                original.wait(timeout=5)
                self.assertEqual(identity, R.process_identity(replacement.pid))

    def test_timeout_valid_uses_pidfd(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)
            with self.worker(out) as p, patch.object(R.os, 'kill', side_effect=AssertionError('numeric kill')):
                with self.assertRaisesRegex(R.OwnershipError, 'verified pidfd'):
                    R.stop(out, wait=0)
                self.assertEqual(p.wait(timeout=5), -signal.SIGTERM)
                self.assertTrue((out/'recorder-identity.json').exists())

    def test_timeout_refuses_stale_missing_corrupt_legacy_owner_stage(self):
        for kind in ('start', 'owner', 'uid', 'missing', 'corrupt', 'stage', 'session', 'unsupported'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as d:
                out=Path(d)
                with self.worker(out) as p:
                    receipt=out/'recorder-identity.json'; r=json.loads(receipt.read_text())
                    if kind=='start': r['start_ticks']=str(int(r['start_ticks'])+1)
                    if kind=='owner': r['owner']+=1
                    if kind=='uid': r['uids']=[999999]*4
                    if kind=='stage': r['directory'][1]+=1
                    if kind=='session': r['session']['session']='replacement'
                    receipt.write_text(json.dumps(r))
                    if kind=='missing': receipt.unlink()
                    if kind=='corrupt': receipt.write_text('{')
                    (out/'partial').write_bytes(b'evidence')
                    with patch.object(R.os, 'kill', side_effect=AssertionError('numeric kill')):
                        if kind=='unsupported':
                            with patch.object(R.os, 'pidfd_open', side_effect=OSError('unsupported')):
                                with self.assertRaisesRegex(R.OwnershipError, 'refused'): R.stop(out, wait=0)
                        else:
                            with self.assertRaisesRegex(R.OwnershipError, 'refused'): R.stop(out, wait=0)
                    self.assertIsNone(p.poll())
                    self.assertEqual((out/'partial').read_bytes(), b'evidence')

    def test_exited_partial_refused_complete_retrieved(self):
        with tempfile.TemporaryDirectory() as d:
            out=Path(d)
            with self.worker(out) as p:
                p.terminate(); p.wait(timeout=5)
            (out/'summary.json').write_text('{"kept": 1}')
            with self.assertRaises(R.OwnershipError): R.stop(out, wait=0)
            R.complete_identity(out)
            self.assertEqual(R.stop(out, wait=0), {'kept':1, 'already_ended':True})   # lab 5 r11: it ended before the stop
            (out/'recorder-identity.json').unlink()
            with self.assertRaises(R.OwnershipError):
                R.stop(out, wait=0)

    def test_completed_summary_without_identity_refuses_immediately(self) -> None:
        import time
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            (out / 'summary.json').write_text('{"kept": 1}')
            (out / 'session.json').write_text('{"session": "s1"}')
            start = time.monotonic()
            with self.assertRaisesRegex(R.OwnershipError, 'no recorder-identity.json'):
                R.stop(out, wait=5)
            self.assertLess(time.monotonic() - start, 1)

    def test_exit_between_pidfd_open_and_validation_never_signals(self):
        with tempfile.TemporaryDirectory() as d:
            out = Path(d)
            with self.worker(out) as p:
                receipt = R._receipt(out)
                read = R.process_identity
                open_fd = R.os.pidfd_open
                held = []
                def pin_then_exit(pid):
                    fd = open_fd(pid)
                    held.append(read(pid))
                    p.terminate()
                    p.wait(timeout=5)
                    return fd
                # Even a matching proc observation cannot override a dead pinned process.
                with patch.object(R.os, 'pidfd_open', side_effect=pin_then_exit), \
                     patch.object(R, 'process_identity', side_effect=lambda pid: held[0] if held else read(pid)), \
                     patch.object(R.signal, 'pidfd_send_signal') as send:
                    with self.assertRaisesRegex(R.OwnershipError, 'refused'):
                        R.stop(out, wait=0)
                    send.assert_not_called()
                self.assertEqual(receipt['pid'], p.pid)

    def test_capture_and_encoding_publication_failures(self):
        from types import SimpleNamespace
        import struct
        for failure in ('identity', 'encode', 'complete', None):
            with self.subTest(failure=failure), tempfile.TemporaryDirectory() as d:
                root = Path(d); frames = root/'frames'; frames.mkdir(); out = root/'take'
                (frames/'display.rgba').write_bytes(b'\0' * (40*30*4))
                present = bytearray(4096)
                struct.pack_into('<IIQQQddIIII', present, 0, R.MAGIC, 1, 0, 1, 0, 0., 0., 40, 30, 1, 0)
                (frames/'display.present').write_bytes(present)
                args = SimpleNamespace(stop=False, region=None, seconds=.02, scale='native', out=str(out),
                                       max_mb=1, background=False, raw=False, video=True, no_audio=True,
                                       motion=False, slowmo=None, strip=False)
                state = {'id':'actual', 'run':str(root/'run'), 'frames':str(frames)}
                from contextlib import ExitStack
                with ExitStack() as stack:
                    stack.enter_context(patch.object(R, 'ffmpeg', return_value='synthetic'))
                    stack.enter_context(patch.object(R, 'encode', side_effect=OSError('encode failed') if failure=='encode' else None,
                                                     return_value={'encode_status':'complete'}))
                    if failure in ('identity','complete'):
                        stack.enter_context(patch.object(R, 'publish_identity' if failure=='identity' else 'complete_identity',
                                                         side_effect=OSError('publication failed')))
                    if failure:
                        with self.assertRaises(OSError): F.cmd_record(args, session=state)
                    else:
                        F.cmd_record(args, session=state)
                if failure=='identity':
                    self.assertFalse((out/'summary.json').exists())
                    self.assertTrue((out/'session.json').exists())
                    before = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()}
                    with self.assertRaises(F.Fail):
                        F.cmd_record(args, session=dict(state, id='replacement'))
                    self.assertEqual(before, {p.name: p.read_bytes() for p in out.iterdir() if p.is_file()})
                else:
                    self.assertTrue((out/'summary.json').exists())
                    self.assertEqual(R._completed(out), failure is None)
                    self.assertEqual(json.loads((out/'recorder-identity.json').read_text())['session']['session'], 'actual')

    def test_foreground_refuses_partial_and_legacy_evidence(self):
        from types import SimpleNamespace
        for name in ('recorder.pid', 'session.json', 'frames.raw', 'recording-complete.json'):
            with self.subTest(name=name), tempfile.TemporaryDirectory() as d:
                out = Path(d)
                (out/name).write_bytes(b'original evidence')
                args = SimpleNamespace(stop=False, region=None, seconds=.02, scale='native', out=str(out),
                    max_mb=1, background=False, raw=False, video=False, motion=False, slowmo=None, strip=False)
                with self.assertRaises(F.Fail):
                    F.cmd_record(args, session={'id':'replacement', 'run':'/new', 'frames':'/new/frames'})
                self.assertEqual((out/name).read_bytes(), b'original evidence')
                self.assertEqual({p.name for p in out.iterdir()}, {name})

    def test_background_worker_publishes_own_identity(self):
        from types import SimpleNamespace
        import struct
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); frames = root/'fb'; frames.mkdir(); out = root/'take'
            (frames/'display.rgba').write_bytes(bytes(40*30*4))
            present = bytearray(4096)
            struct.pack_into('<IIQQQddIIII', present, 0, R.MAGIC, 1, 0, 1, 0, 0., 0., 40, 30, 1, 0)
            (frames/'display.present').write_bytes(present)
            args = SimpleNamespace(stop=False, region=None, seconds=5, scale='native', out=str(out), max_mb=1,
                background=True, raw=False, video=False, no_audio=True, motion=False, slowmo=None, strip=False)
            state = {'id':'original', 'run':str(root/'run'), 'frames':str(frames)}
            code = '''import sys,json,time
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
import frostline_core as F,frostline_record as R
mapping=R.mmap.mmap
def delayed_mapping(*a,**kw):
 time.sleep(.15)
 return mapping(*a,**kw)
R.mmap.mmap=delayed_mapping
F.cmd_record(SimpleNamespace(**json.loads(sys.argv[2])),session=json.loads(sys.argv[3]))
'''
            popen = subprocess.Popen
            children = []
            def launch(argv, **kw):
                child_args = dict(vars(args), background=False)
                child = popen([sys.executable, '-B', '-c', code, str(Path(R.__file__).parent),
                    json.dumps(child_args), json.dumps(state)], **kw)
                children.append(child)
                return child
            try:
                with patch.object(F.subprocess, 'Popen', side_effect=launch):
                    result = F.cmd_record(args, session=state)
                self.assertTrue(result['ok'], result)
                self.assertEqual(int((out/'recorder.pid').read_text()), children[0].pid)
                self.assertEqual(R._receipt(out)['pid'], children[0].pid)
                # A frames directory is created before capture. This case tests
                # normal capture, so wait for an actual frame before stopping.
                import time
                deadline = time.monotonic() + 3
                while not list((out/'frames').glob('*.png')) and time.monotonic() < deadline:
                    self.assertIsNone(children[0].poll())
                    time.sleep(.01)
                self.assertTrue(list((out/'frames').glob('*.png')))
                # Retrieve after child exit: a parent is responsible for reaping
                # its own test child, unlike the orphaned production worker.
                (out/'stop').touch()
                self.assertEqual(children[0].wait(timeout=8), 0)
                self.assertGreater(R.stop(out, wait=0)['kept'], 0)
            finally:
                for child in children:
                    if child.poll() is None:
                        child.kill()
                    child.wait(timeout=5)

    def test_stop_before_capture_is_preserved_and_prevents_frames(self):
        from types import SimpleNamespace
        import struct
        for timing in ('before-start', 'during-identity'):
            with self.subTest(timing=timing), tempfile.TemporaryDirectory() as d:
                root = Path(d); frames = root/'fb'; frames.mkdir(); out = root/'take'; out.mkdir()
                (frames/'display.rgba').write_bytes(bytes(40*30*4))
                present = bytearray(4096)
                struct.pack_into('<IIQQQddIIII', present, 0, R.MAGIC, 1, 0, 1, 0, 0., 0., 40, 30, 1, 0)
                (frames/'display.present').write_bytes(present)
                args = SimpleNamespace(stop=False, region=None, seconds=.2, scale='native', out=str(out), max_mb=1,
                    background=False, raw=False, video=False, no_audio=True, motion=False, slowmo=None, strip=False)
                marker = out/'stop'
                publish = R.publish_identity
                def stopped(*a):
                    marker.write_text('requested before capture')
                    return publish(*a)
                if timing == 'before-start':
                    marker.write_text('requested before capture')
                with patch.object(R, 'publish_identity', side_effect=stopped if timing=='during-identity' else publish):
                    result = F.cmd_record(args, session={'id':'original','run':str(root/'run'),'frames':str(frames)})
                self.assertEqual(result['kept'], 0)
                self.assertFalse(result['ok'])
                self.assertEqual(marker.read_text(), 'requested before capture')
                self.assertEqual(json.loads((out/'frames.json').read_text())['frames'], [])
                self.assertTrue(R._completed(out))

    def test_exited_empty_take_public_stop_remains_unsuccessful(self):
        from types import SimpleNamespace
        import struct
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); frames = root/'fb'; frames.mkdir(); out = root/'take'; out.mkdir()
            (frames/'display.rgba').write_bytes(bytes(40*30*4))
            present = bytearray(4096)
            struct.pack_into('<IIQQQddIIII', present, 0, R.MAGIC, 1, 0, 1, 0, 0., 0., 40, 30, 1, 0)
            (frames/'display.present').write_bytes(present)
            (out/'stop').touch()
            args = dict(stop=False, region=None, seconds=.2, scale='native', out=str(out), max_mb=1,
                background=False, raw=False, video=False, no_audio=True, motion=False, slowmo=None, strip=False)
            state = dict(id='original', run=str(root/'run'), frames=str(frames))
            code = '''import sys,json
from types import SimpleNamespace
sys.path.insert(0,sys.argv[1])
import frostline_core as F
print(json.dumps(F.cmd_record(SimpleNamespace(**json.loads(sys.argv[2])),session=json.loads(sys.argv[3]))))
'''
            child = subprocess.run([sys.executable, '-B', '-c', code, str(Path(R.__file__).parent),
                json.dumps(args), json.dumps(state)], capture_output=True, text=True, timeout=5)
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertFalse(json.loads(child.stdout)['ok'])
            self.assertTrue(R._completed(out))
            before = {p.name: p.read_bytes() for p in out.iterdir() if p.is_file() and p.name!='stop'}
            with patch.object(F, 'live_session', side_effect=AssertionError('must use original take')):
                result = F.cmd_record(SimpleNamespace(stop=True, out=str(out)))
            self.assertFalse(result['ok'])
            self.assertEqual(result['kept'], 0)
            self.assertEqual(before, {p.name: p.read_bytes() for p in out.iterdir() if p.is_file() and p.name!='stop'})

    def test_service_refusal_forgets_publication_without_deleting_scratch(self):
        import frostline_users as U
        import pwd
        with tempfile.TemporaryDirectory() as d:
            root = Path(d); scratch = root/'scratch'; scratch.mkdir()
            outputs = U.Outputs(pwd.getpwuid(os.getuid()).pw_name, root/'outputs')
            outputs.items.append(('dir', str(root/'stage'), scratch, False))
            with self.worker(scratch) as p:
                (scratch/'recorder-identity.json').write_text('{')
                stop = R.stop
                with patch.object(F, 'OUTS', outputs), patch.object(R, 'stop', side_effect=lambda out, wait: stop(out, wait=0)):
                    with self.assertRaises(F.Fail):
                        F.cmd_record(type('Args', (), {'stop':True, 'out':str(scratch)})())
                self.assertEqual(outputs.finish(), [])
                self.assertTrue(scratch.exists())
                self.assertIsNone(p.poll())

    def test_session_schema(self):
        import frostline_audio as A
        with tempfile.TemporaryDirectory() as d, patch.object(A, 'find', return_value=None):
            for state, expected in (({'id':'actual','session':'old'},'actual'), ({'session':'legacy'},'legacy'), ({},None)):
                self.assertEqual(F._record_identity(state,d)['session'], expected)

    def test_public_old_output_refusal_retains_stage(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d); stage=root/'stage'; stage.mkdir(); target=root/'target'; target.mkdir()
            (target/C.STAGE_MARK).write_text(str(stage))
            with self.worker(stage) as p:
                r=json.loads((stage/'recorder-identity.json').read_text()); r['start_ticks']='0'
                (stage/'recorder-identity.json').write_text(json.dumps(r))
                script=root/'service.py'
                script.write_text('''import sys,json
sys.path[:0]=[sys.argv[1]]
import frostline_core as F, frostline_record as R
real=R.stop
R.stop=lambda out,wait: real(out,wait=0)
try:
 result=F.cmd_record(type('Args',(),{'stop':True,'out':sys.argv[-1]})())
 print(json.dumps(result))
except F.Fail as e:
 print(json.dumps({'ok':False,'error':str(e)})); sys.exit(1)
''')
                output=io.StringIO(); output.buffer=io.BytesIO()
                with patch.object(C,'stage_root',return_value=root), patch.object(C,'dispatch_argv',side_effect=lambda args,_: [sys.executable,str(script),str(Path(R.__file__).parent)]+args), redirect_stdout(output), redirect_stderr(io.StringIO()):
                    rc=C.outputs_as_caller(['record','--stop',str(target)],'record',True,False)
                self.assertNotEqual(rc,0)
                self.assertIsNone(p.poll())
                self.assertTrue(stage.exists())
                self.assertTrue((target/C.STAGE_MARK).exists())
                self.assertIn('refused',output.buffer.getvalue().decode())

if __name__=='__main__': unittest.main()
