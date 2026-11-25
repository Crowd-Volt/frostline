"""Synthetic publication collisions and deterministic descriptor race regressions."""
import errno
import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from test_flow_maestro import F
from test_client_outputs import FCL as C

U = F.USERS


class PublicationRaces(unittest.TestCase):
    def test_service_grant_reopen_rejects_changed_verified_inode(self):
        for kind in ('hardlink', 'regular', 'directory'):
            with self.subTest(kind=kind), tempfile.TemporaryDirectory() as td:
                t = Path(td)
                stage = t / 'stage'
                stage.mkdir()
                external = t / 'external'
                external.write_text('evidence')
                with patch.object(U, 'user_uid', return_value=os.getuid()), patch.object(U, 'stage_roots', return_value=[stage]):
                    outputs = U.Outputs('synthetic', t / 'private', strict_acl=True)
                    scratch = Path(outputs.dir(stage))
                    if kind == 'hardlink':
                        os.link(external, scratch / 'movie')
                    elif kind == 'directory':
                        (scratch / 'movie').mkdir()
                        (scratch / 'movie/data').write_text('evidence')
                    else:
                        (scratch / 'movie').write_text('evidence')
                    original_open, original_replace = os.open, os.replace
                    armed = kind != 'hardlink'
                    fired = False
                    def replace(src, dst, *args, **kwargs):
                        nonlocal armed
                        result = original_replace(src, dst, *args, **kwargs)
                        if str(src).startswith('.fl-copy-'):
                            armed = True
                        return result
                    def opening(name, flags, *args, **kwargs):
                        nonlocal fired
                        if name == 'movie' and kwargs.get('dir_fd') is not None and armed and not fired:
                            fired = True
                            (scratch / 'movie').rename(t / 'held')
                            if kind == 'directory':
                                (scratch / 'movie').mkdir()
                                (scratch / 'movie/data').write_text('replacement')
                            else:
                                (scratch / 'movie').write_text('replacement')
                            self.assertNotEqual((t / 'held').stat().st_ino, (scratch / 'movie').stat().st_ino)
                        return original_open(name, flags, *args, **kwargs)
                    with patch.object(U.os, 'replace', side_effect=replace), patch.object(U.os, 'open', side_effect=opening):
                        self.assertTrue(outputs.finish())
                    self.assertTrue(fired)
                    self.assertTrue(scratch.exists())
                    self.assertFalse((stage / 'movie').exists())
                    self.assertEqual(external.read_text(), 'evidence')
                    self.assertEqual((t / 'held/data' if kind == 'directory' else t / 'held').read_text(), 'evidence')
                    self.assertEqual(outputs.recovery[0]['path'], str(scratch))

    def test_successful_copy_temporary_substitution_retains_source(self):
        from contextlib import redirect_stdout, redirect_stderr
        for yaml in (False, True):
            with self.subTest(yaml=yaml), tempfile.TemporaryDirectory() as td:
                t = Path(td)
                stage, target = t / 'stage', t / 'out'
                stage.mkdir()
                (stage / 'movie').write_text('sole evidence')
                flow = t / 'flow.yaml'
                flow.write_text('---')
                class Child:
                    stdout = io.BytesIO(b'{"ok":true}\n')
                    def wait(self): return 0
                    def send_signal(self, n): pass
                real = C.shutil.copyfileobj
                def copy(f, g):
                    real(f, g)
                    g.flush()
                    name = Path(os.readlink('/proc/self/fd/%d' % g.fileno()))
                    name.unlink()
                    name.write_text('replacement')
                out = io.StringIO()
                out.buffer = io.BytesIO()
                raw = ['flow', str(flow), '--output', str(target)] if yaml else ['record', str(target)]
                with patch.object(C, 'private_stage', return_value=stage), patch.object(C, 'must_stage', return_value=False), \
                     patch.object(C, 'dispatch_argv', return_value=['synthetic']), patch.object(C.subprocess, 'Popen', return_value=Child()), \
                     patch.object(C.shutil, 'copyfileobj', side_effect=copy), redirect_stdout(out), redirect_stderr(io.StringIO()):
                    rc = C.yaml_flow_as_caller(raw, raw, True, False) if yaml else C.outputs_as_caller(raw, 'record', True, False)
                self.assertEqual(rc, 125)
                self.assertEqual((stage / 'movie').read_text(), 'sole evidence')
                self.assertFalse((target / 'movie').exists())
                self.assertFalse(json.loads(out.getvalue().splitlines()[-1])['ok'])

    def test_nested_target_substitution_before_open_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            src, dst = t / 'src', t / 'dst'
            (src / 'sub').mkdir(parents=True)
            (dst / 'sub').mkdir(parents=True)
            (src / 'sub/movie').write_text('evidence')
            original = os.open
            fired = False
            def opening(name, flags, *args, **kwargs):
                nonlocal fired
                parent = kwargs.get('dir_fd')
                if name == 'sub' and parent is not None and not fired and os.readlink('/proc/self/fd/%d' % parent) == str(dst):
                    fired = True
                    (dst / 'sub').rename(t / 'old')
                    (dst / 'sub').mkdir()
                    (dst / 'sub/movie').write_text('unrelated')
                return original(name, flags, *args, **kwargs)
            with patch.object(C.os, 'open', side_effect=opening):
                self.assertTrue(C.copy_back(src, dst))
            self.assertTrue(fired)
            self.assertEqual((dst / 'sub/movie').read_text(), 'unrelated')
            self.assertEqual((src / 'sub/movie').read_text(), 'evidence')

    def test_hardlink_names_and_failure(self):
        for reverse in (False, True):
            for fail in (False, True):
                with self.subTest(reverse=reverse, fail=fail), tempfile.TemporaryDirectory() as td:
                    t = Path(td)
                    stage = t / 'stage'
                    stage.mkdir()
                    with patch.object(U, 'user_uid', return_value=os.getuid()), patch.object(U, 'stage_roots', return_value=[stage]):
                        out = U.Outputs('synthetic', t / 'scratch', strict_acl=True)
                        scratch = Path(out.dir(stage))
                        external = t / 'external'
                        external.write_text('movie')
                        os.link(external, scratch / 'movie')
                        (scratch / '.movie.fl-copy').write_text('other evidence')
                        listing = os.listdir
                        def ordered(fd):
                            return sorted(listing(fd), reverse=reverse)
                        copier = out._copy_file
                        def copying(*args, **kwargs):
                            if fail:
                                raise OSError(errno.EIO, 'injected copy failure')
                            return copier(*args, **kwargs)
                        with patch.object(U.os, 'listdir', side_effect=ordered), patch.object(out, '_copy_file', side_effect=copying):
                            problems = out.finish()
                        self.assertEqual(bool(problems), fail)
                        where = scratch if fail else stage
                        self.assertEqual((where / 'movie').read_text(), 'movie')
                        self.assertEqual((where / '.movie.fl-copy').read_text(), 'other evidence')
                        self.assertEqual(external.read_text(), 'movie')
                        self.assertEqual(sorted(p.name for p in where.iterdir()), ['.movie.fl-copy', 'movie'])

    def test_pin_swaps_and_partial_failure(self):
        for component in ('parent', 'out', 'sub'):
            for symlink in (False, True):
                with self.subTest(component=component, symlink=symlink), tempfile.TemporaryDirectory() as td:
                    t = Path(td)
                    src = t / 'src'
                    (src / 'sub').mkdir(parents=True)
                    (src / 'sub/canary').write_text('output')
                    target = t / 'parent/out'
                    (target / 'sub').mkdir(parents=True)
                    outside = t / 'outside'
                    (outside / 'out/sub').mkdir(parents=True)
                    (outside / 'sub').mkdir()
                    for p in (outside / 'canary', outside / 'sub/canary', outside / 'out/sub/canary'):
                        p.write_text('unrelated')
                    destination = C.OutputDirectory(target)
                    original = C.shutil.copyfileobj
                    fired = False
                    def copy(f, g):
                        nonlocal fired
                        original(f, g)
                        if not fired:
                            fired = True
                            victim = {'parent': target.parent, 'out': target, 'sub': target / 'sub'}[component]
                            victim.rename(t / 'old')
                            if symlink:
                                victim.symlink_to(outside, target_is_directory=True)
                            else:
                                victim.mkdir()
                    try:
                        with patch.object(C.shutil, 'copyfileobj', side_effect=copy):
                            self.assertTrue(C.copy_back(src, target, destination))
                    finally:
                        destination.close()
                    self.assertTrue(fired)
                    self.assertEqual((src / 'sub/canary').read_text(), 'output')
                    for p in outside.rglob('canary'):
                        self.assertEqual(p.read_text(), 'unrelated')

    def test_public_client_pins_before_service(self):
        from contextlib import redirect_stdout, redirect_stderr
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            target, stage = t / 'parent/out', t / 'stage'
            target.mkdir(parents=True)
            stage.mkdir()
            (stage / 'movie').write_text('evidence')
            flow = t / 'flow.yaml'
            flow.write_text('---')
            outside = t / 'outside'
            (outside / 'out').mkdir(parents=True)
            (outside / 'out/movie').write_text('unrelated')
            class Child:
                stdout = io.BytesIO(b'{"ok":true}\n')
                def wait(self):
                    target.parent.rename(t / 'old')
                    target.parent.symlink_to(outside, target_is_directory=True)
                    return 0
                def send_signal(self, n):
                    pass
            out = io.StringIO()
            out.buffer = io.BytesIO()
            raw = ['flow', str(flow), '--output', str(target)]
            with patch.object(C, 'private_stage', return_value=stage), patch.object(C, 'must_stage', return_value=False), patch.object(C, 'dispatch_argv', return_value=['synthetic']), patch.object(C.subprocess, 'Popen', return_value=Child()), redirect_stdout(out), redirect_stderr(io.StringIO()):
                rc = C.yaml_flow_as_caller(raw, raw, True, False)
            self.assertEqual(rc, 125)
            self.assertFalse(json.loads(out.getvalue().splitlines()[-1])['ok'])
            self.assertEqual((stage / 'movie').read_text(), 'evidence')
            self.assertEqual((outside / 'out/movie').read_text(), 'unrelated')

    def test_recovery_survives_service_and_client(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            stage = t / 'stage'
            stage.mkdir()
            with patch.object(U, 'user_uid', return_value=os.getuid()), patch.object(U, 'stage_roots', return_value=[stage]):
                outputs = U.Outputs('synthetic', t / 'scratch', strict_acl=True)
                scratch = Path(outputs.dir(stage))
                (scratch / 'video').write_text('evidence')
                with patch.object(U.os, 'setxattr', side_effect=OSError(errno.ENOTSUP, 'ACL unavailable')):
                    problems = outputs.finish()
                buf = io.StringIO()
                with patch.object(F, 'OUTS', outputs), patch.object(F, 'launch_alias', return_value=None), patch.object(F, 'session_time_scale', return_value=1), patch.object(F, 'transcript'):
                    F.emit({'ok': False, 'error': 'publication', 'message': '; '.join(problems)}, stream=buf)
                raw = buf.getvalue().encode()
                for data in (raw, C.translate_output(raw, stage, t / 'requested')):
                    obj = json.loads(data)
                    self.assertEqual(obj['recovery'][0]['path'], str(scratch))
                    self.assertEqual(obj['recovery'][0]['authorization'], 'service-administrator')
                    self.assertFalse(obj['ok'])
                self.assertEqual((scratch / 'video').read_text(), 'evidence')

    def test_partial_copy_retains_all_source(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            src = t / 'src'
            src.mkdir()
            for name in ('a', 'b'):
                (src / name).write_text(name)
            original = C.shutil.copyfileobj
            count = 0
            def copy(f, g):
                nonlocal count
                count += 1
                if count == 2:
                    g.write(b'partial')
                    raise OSError(errno.EIO, 'injected copy failure')
                original(f, g)
            with patch.object(C.shutil, 'copyfileobj', side_effect=copy):
                self.assertTrue(C.copy_back(src, t / 'dst'))
            self.assertEqual(sorted(p.name for p in src.iterdir()), ['a', 'b'])
            self.assertEqual(len(list((t / 'dst').iterdir())), 1)

    def test_exceptional_flow_publication_reports_recovery(self):
        from contextlib import ExitStack, redirect_stdout, redirect_stderr
        for failure in (RuntimeError('synthetic failure'), KeyboardInterrupt(), SystemExit(0)):
            with self.subTest(failure=type(failure).__name__), tempfile.TemporaryDirectory() as td:
                t = Path(td)
                stage = t / 'stage'
                stage.mkdir()
                with ExitStack() as stack:
                    stack.enter_context(patch.object(U, 'user_uid', return_value=os.getuid()))
                    stack.enter_context(patch.object(U, 'stage_roots', return_value=[stage]))
                    outputs = U.Outputs('synthetic', t / 'scratch', strict_acl=True)
                    scratch = Path(outputs.dir(stage))
                    (scratch / 'movie').write_text('evidence')
                    for name, value in {'ARGV': ['flow', 'synthetic.yaml'], '_DEV_ARG': None, 'MULTI': False, 'OUTS': outputs, 'HUMAN': False}.items():
                        stack.enter_context(patch.object(F, name, value))
                    for name in ('_member_child_env', '_owner_gate', '_member_io', 'transcript'):
                        stack.enter_context(patch.object(F, name))
                    stack.enter_context(patch.object(F.H, 'scoreboard_flow', return_value=None))
                    stack.enter_context(patch.object(F, 'cmd_flow', side_effect=failure))
                    stack.enter_context(patch.object(U.os, 'setxattr', side_effect=OSError(errno.EIO, 'injected ACL failure')))
                    out = io.StringIO()
                    stack.enter_context(redirect_stdout(out))
                    stack.enter_context(redirect_stderr(io.StringIO()))
                    with self.assertRaises(SystemExit) as raised:
                        F.main()
                    self.assertNotEqual(raised.exception.code, 0)
                    result = json.loads(out.getvalue().splitlines()[-1])
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['recovery'][0]['path'], str(scratch))
                    self.assertEqual((scratch / 'movie').read_text(), 'evidence')

    def test_hardlink_cleanup_does_not_remove_replacement(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            external = t / 'external'
            external.write_text('movie')
            scratch = t / 'scratch'
            scratch.mkdir()
            os.link(external, scratch / 'movie')
            with patch.object(U, 'user_uid', return_value=os.getuid()):
                outputs = U.Outputs('synthetic', t / 'private', strict_acl=True)
            fd = os.open(scratch, os.O_RDONLY | os.O_DIRECTORY)
            def copy(*args, **kwargs):
                name = args[3]
                os.rename(name, name + '-owned', src_dir_fd=fd, dst_dir_fd=fd)
                (scratch / name).write_text('replacement')
                raise OSError(errno.EIO, 'injected copy failure')
            try:
                with patch.object(outputs, '_copy_file', side_effect=copy), self.assertRaises(OSError):
                    outputs._prepare(fd, 'movie')
            finally:
                os.close(fd)
            self.assertIn('replacement', [p.read_text() for p in scratch.iterdir()])
            self.assertEqual(external.read_text(), 'movie')

    def test_hardlink_successful_copy_substitution_is_refused(self):
        with tempfile.TemporaryDirectory() as td:
            t = Path(td)
            stage = t / 'stage'
            stage.mkdir()
            external = t / 'external'
            external.write_text('sole evidence')
            with patch.object(U, 'user_uid', return_value=os.getuid()), patch.object(U, 'stage_roots', return_value=[stage]):
                outputs = U.Outputs('synthetic', t / 'private', strict_acl=True)
                scratch = Path(outputs.dir(stage))
                os.link(external, scratch / 'movie')
                original = outputs._copy_file
                def copy(*args, **kwargs):
                    original(*args, **kwargs)
                    name = args[3]
                    os.unlink(name, dir_fd=args[2])
                    (scratch / name).write_text('replacement')
                with patch.object(outputs, '_copy_file', side_effect=copy):
                    self.assertTrue(outputs.finish())
                self.assertEqual((scratch / 'movie').read_text(), 'sole evidence')
                self.assertEqual(external.read_text(), 'sole evidence')
                self.assertFalse((stage / 'movie').exists())

    def test_final_raw_and_yaml_client_recovery(self):
        from contextlib import redirect_stdout, redirect_stderr
        for yaml in (False, True):
            for json_out in (False, True):
                for copy_failure in (False, True):
                    with self.subTest(yaml=yaml, json_out=json_out, copy_failure=copy_failure), tempfile.TemporaryDirectory() as td:
                        t = Path(td)
                        stage, scratch = t / 'stage', t / 'private'
                        stage.mkdir()
                        scratch.mkdir(mode=0o700)
                        (scratch / 'movie').write_text('unpublished')
                        (stage / 'partial').write_text('published')
                        if copy_failure:
                            os.mkfifo(stage / 'unsafe')
                        record = {'path': str(scratch), 'role': 'unpublished-service-output',
                                  'authorization': 'service-administrator', 'state': 'publication-failed'}
                        class Child:
                            stdout = io.BytesIO((json.dumps({'ok': False, 'error': 'publication', 'recovery': [record]}) + '\n').encode())
                            def wait(self):
                                return 1
                            def send_signal(self, n):
                                pass
                        flow = t / 'flow.yaml'
                        flow.write_text('---')
                        raw = ['flow', str(flow), '--output', str(t / 'out')] if yaml else ['record', str(t / 'out')]
                        out = io.StringIO()
                        out.buffer = io.BytesIO()
                        err = io.StringIO()
                        with patch.object(C, 'private_stage', return_value=stage), patch.object(C, 'must_stage', return_value=False), patch.object(C, 'dispatch_argv', return_value=['synthetic']), patch.object(C.subprocess, 'Popen', return_value=Child()), redirect_stdout(out), redirect_stderr(err):
                            rc = C.yaml_flow_as_caller(raw, raw, json_out, False) if yaml else C.outputs_as_caller(raw, 'record', json_out, False)
                        self.assertNotEqual(rc, 0)
                        lines = out.buffer.getvalue().decode() + out.getvalue()
                        final = json.loads(lines.splitlines()[-1])
                        self.assertFalse(final['ok'])
                        self.assertIn(record, final['recovery'])
                        if json_out:
                            self.assertTrue(any(r.get('role') == 'client-stage' and r.get('path') == str(stage)
                                                for r in final['recovery']))
                        else:
                            self.assertIn(str(stage), err.getvalue())
                        self.assertEqual((scratch / 'movie').read_text(), 'unpublished')
                        self.assertEqual((stage / 'partial').read_text(), 'published')
