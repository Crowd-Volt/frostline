import io
import os
import pwd
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock
import frostline_users as U

ME = pwd.getpwuid(os.getuid()).pw_name


class InputSnapshot(unittest.TestCase):
    def test_staged_nested_link_is_checked(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / 'app'
            app.mkdir()
            (app / 'late').symlink_to(Path(d) / 'secret')
            with mock.patch.object(U, 'stage_open', side_effect=lambda user, path, flags: os.open(path, flags)):
                with self.assertRaises(U.StageError):
                    U.member_may_read(ME, app)

    def test_private_snapshot_ignores_late_links_and_rejects_archive_links(self):
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            app = base / 'app'
            app.mkdir()
            (app / 'file').write_text('member bytes')
            archive = Path(str(app) + '.fl-input.tar')
            with tarfile.open(archive, 'w', dereference=True) as tf:
                tf.add(app, arcname='app')
            (app / 'late').symlink_to(base / 'secret')
            scratch = base / 'private'
            scratch.mkdir(mode=0o700)
            with mock.patch.object(U, 'stage_open', side_effect=lambda user, path, flags: os.open(path, flags)):
                snap = U.snapshot_input(ME, app, scratch)
                self.assertEqual((snap / 'file').read_text(), 'member bytes')
                self.assertFalse((snap / 'late').exists())
                with tarfile.open(archive, 'w') as tf:
                    link = tarfile.TarInfo('app/leak')
                    link.type = tarfile.SYMTYPE
                    link.linkname = '/etc/passwd'
                    tf.addfile(link)
                with self.assertRaises(U.StageError):
                    U.snapshot_input(ME, app, scratch)

    def test_client_archives_dereferenced_member_bytes(self):
        import frostline_client as C
        with tempfile.TemporaryDirectory() as d:
            base = Path(d)
            source = base / 'source'
            source.mkdir()
            (source / 'file').write_text('member bytes')
            (source / 'alias').symlink_to('file')
            stage = base / 'stage'
            stage.mkdir()
            with mock.patch.object(C, 'team_member', return_value=True), \
                    mock.patch.object(C, 'stage_root', return_value=stage), \
                    mock.patch.object(C, 'share'), mock.patch.object(C, 'share_tree'):
                staged, _ = C.stage_copy(source)
            with tarfile.open(str(staged) + '.fl-input.tar') as archive:
                entries = archive.getmembers()
                self.assertFalse(any(e.issym() or e.islnk() for e in entries))
                self.assertEqual(archive.extractfile('source/alias').read(), b'member bytes')

    def test_trust_path_is_staged_before_handover(self):
        import frostline_client as C
        with mock.patch.object(C, 'team_member', return_value=True), \
                mock.patch.object(C, 'stage_copy', return_value=(Path('/stage/cert'), Path('/stage'))), \
                mock.patch('atexit.register'):
            argv = ['trust', 'add-root', '/member/cert']
            self.assertEqual(C.stage_member_input_args(argv, list(argv)), ['trust', 'add-root', '/stage/cert'])

    def test_single_user_stages_inputs_the_service_user_cannot_read(self):
        """lab 4 t100: trust add-root of a CA in ~/.cache (0700) and push-file with an app path under a 0700 folder"""
        import frostline_client as C
        stage = (Path('/stage/x'), Path('/stage'))
        with mock.patch.object(C, 'team_member', return_value=False), mock.patch.object(C, 'caller_can_see', return_value=True), \
                mock.patch.object(C, 'stage_copy', return_value=stage), mock.patch('atexit.register'):
            with mock.patch.object(C, 'must_stage', return_value=True):
                argv = ['trust', 'add-root', '/home/me/.cache/ca.pem']
                self.assertEqual(C.stage_member_input_args(argv, list(argv)), ['trust', 'add-root', '/stage/x'])
                argv = ['push-file', '/run/lab/Delta.app', '/home/me/f.nes', '--to', 'files']
                self.assertEqual(C.stage_member_input_args(argv, list(argv))[:2], ['push-file', '/stage/x'])
                argv = ['data', 'clear', '/run/lab/Delta.app']
                self.assertEqual(C.stage_member_input_args(argv, list(argv)), ['data', 'clear', '/stage/x'])
            with mock.patch.object(C, 'must_stage', return_value=False):   # the service user reads it in place
                argv = ['trust', 'add-root', '/var/tmp/ca.pem']
                self.assertEqual(C.stage_member_input_args(argv, list(argv)), argv)
        with mock.patch.object(C, 'team_member', return_value=False), mock.patch.object(C, 'caller_can_see', return_value=False):
            argv = ['push-file', 'Wikipedia', '/home/me/f.txt']   # an added app's name
            self.assertEqual(C.stage_member_input_args(argv, list(argv)), argv)
