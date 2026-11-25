"""Synthetic publication boundaries, including an opt-in root cross-UID test.

Run the cross-UID case with existing root permissions only. It uses unallocated
numeric UIDs solely in bounded reader subprocesses, never real accounts.
"""
import io
import json
import os
import pwd
import subprocess
import struct
import sys
import tempfile
import time
import unittest
from contextlib import ExitStack, redirect_stdout, redirect_stderr
from pathlib import Path
from unittest.mock import patch
from test_flow_maestro import F
from test_client_outputs import FCL as C


class CopyBoundary(unittest.TestCase):
    def test_receipt_publication_acl_failure_retains_evidence(self):
        import frostline_record as R
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            stage = Path(td)
            receipt = stage / 'recorder-identity.json'; receipt.write_text('{"evidence":true}')
            receipt.chmod(0o600)
            for obj, key, value in ((F, 'MULTI', True), (F, 'GATED', False), (F, 'CALLER', 'synthetic'),
                                    (F, 'OUTS', None)):
                stack.enter_context(patch.object(obj, key, value))
            stack.enter_context(patch.object(F.USERS, 'is_admin', return_value=True))
            stack.enter_context(patch.object(F.USERS, 'user_uid', return_value=os.getuid()))
            stack.enter_context(patch.object(F.USERS, 'stage_roots', return_value=[stage]))
            stack.enter_context(patch.object(R, 'stop', return_value={'kept': 1}))
            stack.enter_context(patch.object(F.USERS.os, 'setxattr', side_effect=OSError('ACL unavailable')))
            chmod = stack.enter_context(patch.object(F.USERS.os, 'fchmod', side_effect=AssertionError('mode fallback')))
            with self.assertRaises(F.Fail) as raised:
                F.cmd_record(F.parser().parse_args(['record', '--stop', str(stage)]))
            self.assertEqual(raised.exception.kind, 'publication')
            self.assertEqual(raised.exception.extra['recovery'][0]['path'], str(stage))
            self.assertEqual(receipt.read_text(), '{"evidence":true}')
            self.assertEqual(receipt.stat().st_mode & 0o777, 0o600)
            chmod.assert_not_called()

    def test_receipt_publication_requires_direct_authenticated_admin_stage(self):
        with tempfile.TemporaryDirectory() as td, ExitStack() as stack:
            stage = Path(td); (stage / 'recorder-identity.json').write_text('{}')
            for obj, key, value in ((F, 'MULTI', True), (F, 'GATED', False), (F, 'CALLER', 'synthetic'),
                                    (F, 'OUTS', None)):
                stack.enter_context(patch.object(obj, key, value))
            admin = stack.enter_context(patch.object(F.USERS, 'is_admin', return_value=True))
            opening = stack.enter_context(patch.object(F.USERS, 'stage_open',
                side_effect=F.USERS.StageError(13, 'outside caller stage', str(stage))))
            prepare = stack.enter_context(patch.object(F.USERS.Outputs, '_prepare'))
            for key, value in (('MULTI', False), ('GATED', True), ('CALLER', None), ('OUTS', object())):
                with patch.object(F, key, value):
                    F._record_publish_receipt(stage)
            admin.return_value = False
            F._record_publish_receipt(stage)
            opening.assert_not_called()
            admin.return_value = True
            F._record_publish_receipt(stage)
            opening.assert_called_once()
            prepare.assert_not_called()

    @unittest.skipIf(os.geteuid() == 0, 'permission denial requires an unprivileged reader')
    def test_unreadable_nested_output_is_failure_and_retained(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); s = t / 'stage'; r = s / 'recording'
            r.mkdir(parents=True); (r / 'video.mkv').write_bytes(b'synthetic')
            r.chmod(0)
            try:
                self.assertTrue(C.copy_back(s, t / 'out'))
            finally:
                r.chmod(0o700)
            self.assertEqual((r / 'video.mkv').read_bytes(), b'synthetic')

    @unittest.skipIf(os.geteuid() == 0, 'permission denial requires an unprivileged reader')
    def test_flow_public_result_fails_and_keeps_incomplete_output(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); stage = t / 'stage'; stage.mkdir(); flow = t / 'flow.yaml'; flow.write_text('---')
            fake = t / 'cli.py'
            fake.write_text("import sys, json; from pathlib import Path; "
                            "p=Path(sys.argv[sys.argv.index('--output')+1])/'recording'; p.mkdir(); "
                            "(p/'video.mkv').write_bytes(b'synthetic'); p.chmod(0); "
                            "print(json.dumps({'ok':True}))")
            out, err = io.StringIO(), io.StringIO(); out.buffer = io.BytesIO()
            raw = ['flow', str(flow), '--output', str(t / 'out')]
            try:
                with patch.object(C, 'private_stage', return_value=stage), \
                     patch.object(C, 'must_stage', return_value=False), \
                     patch.object(C, 'dispatch_argv', side_effect=lambda a, _: [sys.executable, str(fake)] + a), \
                     redirect_stdout(out), redirect_stderr(err):
                    rc = C.yaml_flow_as_caller(raw, raw, True, False)
                self.assertEqual(rc, 125)
                self.assertFalse(json.loads(out.getvalue().splitlines()[-1])['ok'])
                self.assertIn(str(stage), err.getvalue())
                self.assertTrue(stage.exists())
            finally:
                (stage / 'recording').chmod(0o700)
            self.assertEqual((stage / 'recording/video.mkv').read_bytes(), b'synthetic')

    def test_links_and_destination_directory_replacement_fail_closed(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); s = t / 'stage'; s.mkdir(); out = t / 'out'; out.mkdir()
            outside = t / 'outside'; outside.mkdir(); (outside / 'canary').write_text('unchanged')
            (s / 'nested').mkdir(); (s / 'nested' / 'canary').write_text('replacement')
            (out / 'nested').symlink_to(outside, target_is_directory=True)
            (s / 'link').symlink_to(outside / 'canary')
            self.assertEqual(len(C.copy_back(s, out)), 2)
            self.assertEqual((outside / 'canary').read_text(), 'unchanged')

    def test_cleanup_identity_and_errors_are_reported(self):
        with tempfile.TemporaryDirectory() as td:
            s = Path(td) / 'stage'; s.mkdir(); st = s.stat(); identity = (st.st_dev, st.st_ino)
            original = s.with_name('original'); s.rename(original); s.mkdir()
            (s / 'canary').write_text('keep')
            self.assertTrue(C.cleanup_output_stage(s, identity))
            self.assertTrue((s / 'canary').exists())
            st = s.stat()
            with patch.object(C.os, 'unlink', side_effect=PermissionError('synthetic cleanup denial')):
                self.assertTrue(C.cleanup_output_stage(s, (st.st_dev, st.st_ino)))

    def test_private_publication_failure_retains_only_owned_scratch(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); stage = t / 'stage'; stage.mkdir()
            with patch.object(F.USERS, 'user_uid', return_value=os.getuid()), \
                 patch.object(F.USERS, 'stage_roots', return_value=[stage]):
                outputs = F.USERS.Outputs('synthetic', t / 'scratch', strict_acl=True)
                scratch = Path(outputs.dir(stage)); (scratch / 'video.mkv').write_bytes(b'synthetic')
                with patch.object(F.USERS.os, 'setxattr', side_effect=OSError('synthetic ACL failure')):
                    problems = outputs.finish()
                self.assertTrue(problems)
                self.assertIn(str(scratch), problems[0])
                self.assertTrue((scratch / 'video.mkv').exists())
                self.assertEqual(scratch.stat().st_mode & 0o777, 0o700)


def synthetic_record(args, **kwargs):
    out = Path(args.out); (out / 'nested').mkdir()
    (out / 'nested' / 'video.mkv').write_bytes(b'synthetic movie, not encoded media')
    (out / 'summary.json').write_text('{}')
    descendant = os.fork()
    if descendant == 0:
        time.sleep(5)
        os._exit(0)
    (out / 'descendant.pid').write_text(str(descendant))
    (out / 'worker.pid').write_text(str(os.getpid()))
    deadline = time.monotonic() + 5
    while not (out / 'stop').exists() and time.monotonic() < deadline:
        time.sleep(.01)
    return {'ok': True, 'frames': 1}


@unittest.skipUnless(os.geteuid() == 0 and os.environ.get('FROSTLINE_SYNTHETIC_UID_TEST') == '1',
                     'explicit existing root permission required for synthetic UID readers')
class CrossUidPublication(unittest.TestCase):
    def test_direct_admin_record_publishes_private_receipt_only_after_completion(self):
        import frostline_record as R
        caller, stranger = 900001, 900002
        for uid in (caller, stranger):
            try:
                pwd.getpwuid(uid)
            except KeyError:
                continue
            self.skipTest('synthetic UID already belongs to an account')
        for stopped in (False, True):
            with self.subTest(stopped=stopped), tempfile.TemporaryDirectory() as td, ExitStack() as stack:
                t = Path(td); t.chmod(0o711)
                stage = t / 'stage'; stage.mkdir(mode=0o700); os.chown(stage, caller, caller)
                fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY)
                try:
                    F.USERS.grant(fd, 0, True, strict=True)
                finally:
                    os.close(fd)
                # The installed client creates defaults for both its own UID
                # and the service UID; file owner is the service when it writes.
                undef = 0xffffffff
                os.setxattr(stage, 'system.posix_acl_default', F.USERS._acl([
                    (1, 7, undef), (2, 7, caller), (2, 7, 0), (4, 0, undef),
                    (16, 7, undef), (32, 0, undef)]))
                for obj, key, value in ((F, 'MULTI', True), (F, 'GATED', False), (F, 'CALLER', 'synthetic'),
                                        (F, 'OUTS', None)):
                    stack.enter_context(patch.object(obj, key, value))
                stack.enter_context(patch.object(F.USERS, 'is_admin', return_value=True))
                stack.enter_context(patch.object(F.USERS, 'user_uid', return_value=caller))
                stack.enter_context(patch.object(F.USERS, 'stage_roots', return_value=[stage]))
                def read_as(uid):
                    return subprocess.run([sys.executable, '-I', '-S', '-c',
                        'import sys\ntry: open(sys.argv[1], "rb").read()\nexcept OSError: sys.exit(1)',
                        str(stage / 'recorder-identity.json')], user=uid, group=uid, extra_groups=[],
                        cwd='/tmp', timeout=5).returncode
                if stopped:
                    code = ('import sys,json,os; from pathlib import Path; sys.path.insert(0,sys.argv[2]); '
                            'import frostline_record as R; p=Path(sys.argv[1]); '
                            's={"session":"original","run":"/synthetic/run","frames":"/synthetic/frames"}; '
                            '(p/"session.json").write_text(json.dumps(s)); '
                            '(p/"recorder.pid").write_text(str(os.getpid())); R.publish_identity(p,s); '
                            '(p/"summary.json").write_text(json.dumps({"kept":1})); R.complete_identity(p)')
                    subprocess.run([sys.executable, '-I', '-S', '-c', code, str(stage),
                                    str(Path(R.__file__).parent)], check=True, timeout=5)
                    self.assertNotEqual(read_as(caller), 0)
                    args = F.parser().parse_args(['record', '--stop', str(stage)])
                    state = None
                else:
                    frames = t / 'frames'; frames.mkdir()
                    (frames / 'display.rgba').write_bytes(b'\0' * (40 * 30 * 4))
                    present = bytearray(4096)
                    struct.pack_into('<IIQQQddIIII', present, 0, R.MAGIC, 1, 0, 1, 0, 0., 0., 40, 30, 1, 0)
                    (frames / 'display.present').write_bytes(present)
                    args = F.parser().parse_args(['record', str(stage), '--seconds', '.02', '--max-mb', '1'])
                    state = {'id': 'original', 'run': str(t / 'run'), 'frames': str(frames)}
                    run = R.Recorder.run
                    def capture(rec):
                        self.assertNotEqual(read_as(caller), 0)
                        self.assertEqual((stage / 'recorder-identity.json').stat().st_mode & 0o777, 0o600)
                        return run(rec)
                    stack.enter_context(patch.object(R.Recorder, 'run', capture))
                F._member_io(args)
                old_umask = os.umask(0o022)
                try:
                    result = F.cmd_record(args, session=state)
                finally:
                    os.umask(old_umask)
                self.assertTrue(result['ok'])
                self.assertEqual(read_as(caller), 0)
                self.assertNotEqual(read_as(stranger), 0)
                writable = subprocess.run([sys.executable, '-I', '-S', '-c',
                    'import os,sys; sys.exit(0 if os.access(sys.argv[1],os.W_OK) else 1)',
                    str(stage / 'recorder-identity.json')], user=caller, group=caller, extra_groups=[],
                    cwd='/tmp', timeout=5)
                self.assertEqual(writable.returncode, 1)
                self.assertEqual(R._receipt(stage)['session']['session'], 'original')
                self.assertTrue(R._completed(stage))
                dest = t / 'caller'; dest.mkdir(mode=0o700); os.chown(dest, caller, caller)
                code = ('import sys; from pathlib import Path; sys.path.insert(0,sys.argv[1]); '
                        'import frostline_client as C; errors=C.copy_back(Path(sys.argv[2]),Path(sys.argv[3])); '
                        'print(errors); sys.exit(bool(errors))')
                copied = subprocess.run([sys.executable, '-I', '-S', '-c', code, str(Path(C.__file__).parent),
                                         str(stage), str(dest)], user=caller, group=caller, extra_groups=[],
                                        cwd='/tmp', timeout=5)
                self.assertEqual(copied.returncode, 0)
                self.assertEqual((dest / 'recorder-identity.json').read_bytes(),
                                 (stage / 'recorder-identity.json').read_bytes())

    def test_mkdir_masks_inherited_caller_acl(self):
        caller = 900001
        try:
            pwd.getpwuid(caller)
        except KeyError:
            pass
        else:
            self.skipTest('synthetic UID belongs to an account')
        with tempfile.TemporaryDirectory() as td:
            t = Path(td); t.chmod(0o711); stage = t / 'stage'; stage.mkdir()
            fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY)
            try:
                F.USERS.grant(fd, caller, True, strict=True)
            finally:
                os.close(fd)
            recording = stage / 'recording'; recording.mkdir(mode=0o700)
            (recording / 'video.mkv').write_bytes(b'synthetic')
            acl = list(struct.iter_unpack('<HHI', os.getxattr(recording, 'system.posix_acl_access')[4:]))
            self.assertIn((2, 7, caller), acl)
            self.assertIn((16, 0, 0xffffffff), acl)
            result = subprocess.run([sys.executable, '-I', '-S', '-c',
                                     'import os,sys; sys.exit(0 if os.access(sys.argv[1],os.R_OK|os.X_OK) else 1)', str(recording)],
                                    user=caller, group=caller, extra_groups=[], cwd='/tmp', timeout=5)
            self.assertEqual(result.returncode, 1)

    def test_admin_and_member_private_until_reap_then_complete_for_caller_only(self):
        caller, stranger = 900001, 900002
        for uid in (caller, stranger):
            try:
                pwd.getpwuid(uid)
            except KeyError:
                continue
            self.skipTest('synthetic UID already belongs to an account')
        for admin in (True, False):
            for completion in ('success', 'capture-failure', 'encode-failure', 'cancel'):
                with self.subTest(admin=admin, completion=completion), tempfile.TemporaryDirectory() as td, ExitStack() as stack:
                    t = Path(td); t.chmod(0o711)
                    stage = t / 'stage'; stage.mkdir(mode=0o700); os.chown(stage, caller, caller)
                    fd = os.open(stage, os.O_RDONLY | os.O_DIRECTORY)
                    try:
                        F.USERS.grant(fd, 0, True, strict=True)
                    finally:
                        os.close(fd)
                    agent = t / 'agent'; agent.mkdir(mode=0o700)
                    flow = stage / 'flow.yaml'; flow.write_text('---\n- assertTrue: true\n'); os.chown(flow, caller, caller)
                    for obj, key, val in ((F, 'MULTI', True), (F, 'GATED', False), (F, 'CALLER', 'synthetic'),
                                          (F, 'AGENT_ROOT', agent), (F, 'OUTS', None)):
                        stack.enter_context(patch.object(obj, key, val))
                    stack.enter_context(patch.object(F.USERS, 'is_admin', return_value=admin))
                    stack.enter_context(patch.object(F.USERS, 'user_uid', return_value=caller))
                    stack.enter_context(patch.object(F.USERS, 'stage_roots', return_value=[stage]))
                    stack.enter_context(patch.object(F, '_member_inputs', return_value=[]))
                    stack.enter_context(patch.object(F, 'read_session', return_value={'id': 'synthetic'}))
                    def record(args, **kw):
                        result = synthetic_record(args, **kw)
                        if completion in ('capture-failure', 'encode-failure'):
                            result.update(ok=False, error='synthetic ' + completion)
                        return result
                    stack.enter_context(patch.object(F, 'cmd_record', side_effect=record))
                    args = F.parser().parse_args(['flow', str(flow), '--output', str(stage)])
                    F._member_io(args)
                    scratch = Path(args.output)
                    self.assertNotEqual(scratch, stage)
                    rec = F._FlowRecorder(scratch / 'recording', {'id': 'synthetic'}, lambda v: v)
                    def read_as(uid, path):
                        return subprocess.run([sys.executable, '-I', '-S', '-c', 'import sys\ntry: open(sys.argv[1], "rb").read()\nexcept OSError: sys.exit(1)', str(path)],
                                              user=uid, group=uid, extra_groups=[], cwd='/tmp',
                                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5).returncode
                    try:
                        deadline = time.monotonic() + 4
                        while not (rec.out / 'worker.pid').exists() and time.monotonic() < deadline:
                            time.sleep(.01)
                        worker = int((rec.out / 'worker.pid').read_text())
                        descendant = int((rec.out / 'descendant.pid').read_text())
                        self.assertNotEqual(read_as(caller, rec.out / 'summary.json'), 0)
                        self.assertNotEqual(read_as(stranger, rec.out / 'summary.json'), 0)
                        if completion == 'cancel':
                            with patch.object(rec, 'wait', return_value=None):
                                self.assertFalse(rec.stop()['ok'])
                        else:
                            self.assertEqual(rec.stop()['ok'], completion == 'success')
                        self.assertIsNone(rec.pid)
                        with self.assertRaises(ProcessLookupError): os.kill(worker, 0)
                        with self.assertRaises(ProcessLookupError): os.kill(descendant, 0)
                        real_grant = F.USERS.grant
                        def publish(*args, **kw):
                            self.assertFalse(F._FLOW_RECORDERS)
                            with self.assertRaises(ProcessLookupError): os.kill(worker, 0)
                            return real_grant(*args, **kw)
                        with patch.object(F.USERS, 'grant', side_effect=publish):
                            self.assertFalse(F._member_io_finish())
                        movie = stage / 'recording/nested/video.mkv'
                        self.assertEqual(read_as(caller, movie), 0)
                        self.assertEqual(read_as(caller, stage / 'recording/summary.json'), 0)
                        self.assertNotEqual(read_as(stranger, movie), 0)
                        dest = t / 'client'; dest.mkdir(mode=0o700); os.chown(dest, caller, caller)
                        code = ('import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); '
                                'import frostline_client as C; '
                                'sys.exit(bool(C.copy_back(Path(sys.argv[2]), Path(sys.argv[3]))))')
                        copied = subprocess.run([sys.executable, '-I', '-S', '-c', code,
                                                 str(Path(C.__file__).parent), str(stage), str(dest)],
                                                user=caller, group=caller, extra_groups=[], cwd='/tmp', timeout=10)
                        self.assertEqual(copied.returncode, 0, (copied.stdout, copied.stderr))
                        self.assertEqual((dest / 'recording/nested/video.mkv').read_bytes(), movie.read_bytes())
                        self.assertEqual((dest / 'recording/summary.json').read_text(), '{}')
                        self.assertFalse(scratch.exists())
                    finally:
                        rec.stop()


if __name__ == '__main__':
    unittest.main()
