import errno
import hashlib
import io
import os
import stat
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H
import frostline_client as C


class Archives(unittest.TestCase):
    def test_zip_expanded_size_is_checked_before_writing_the_entry(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / 'App.zip'
            with zipfile.ZipFile(src, 'w', compression=zipfile.ZIP_DEFLATED) as z:
                z.writestr('App.app/Info.plist', b'fixture' * 64)
            with patch.object(H, 'APP_ARCHIVE_BYTES', 128, create=True):
                with self.assertRaisesRegex(H.AddError, 'expanded byte limit'):
                    H.unpack_source(src, root / 'work')
            self.assertFalse((root / 'work/App.app/Info.plist').exists())

    def test_tar_entry_count_includes_empty_directories(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / 'App.tar'
            with tarfile.open(src, 'w') as tar:
                for name in ('a', 'b'):
                    entry = tarfile.TarInfo(name)
                    entry.type = tarfile.DIRTYPE
                    tar.addfile(entry)
            with patch.object(H, 'APP_ARCHIVE_ENTRIES', 1, create=True):
                with self.assertRaisesRegex(H.AddError, 'entry limit'):
                    H.unpack_source(src, root / 'work')

    def test_bundle_link_must_stay_inside_the_selected_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            src = root / 'App.tar'
            with tarfile.open(src, 'w') as tar:
                for name in ('App.app/Info.plist', 'fixture'):
                    entry = tarfile.TarInfo(name)
                    entry.size = 1
                    tar.addfile(entry, io.BytesIO(b'a'))
                link = tarfile.TarInfo('App.app/resources')
                link.type = tarfile.SYMTYPE
                link.linkname = '../fixture'
                tar.addfile(link)
            with self.assertRaisesRegex(H.AddError, 'inside the app'):
                H.unpack_source(src, root / 'work')

    def test_caller_stream_preserves_internal_bundle_links(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / 'App.app'
            app.mkdir()
            (app / 'Info.plist').write_bytes(b'fixture')
            (app / 'Metadata').symlink_to('Info.plist')
            data = io.BytesIO()
            C.write_app_source(app, data)
            with tarfile.open(fileobj=io.BytesIO(data.getvalue())) as tar:
                self.assertEqual(tar.getmember('App.app/Metadata').linkname, 'Info.plist')
                self.assertEqual(tar.extractfile('App.app/Info.plist').read(), b'fixture')

    def test_caller_snapshot_keeps_only_files_from_the_app_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / 'App.app'
            app.mkdir()
            (app / 'Metadata').write_bytes(b'fixture')
            (app / 'Alias').symlink_to('Metadata')
            with patch.object(C, 'stage_root', return_value=root), patch.object(C, 'share', return_value=True):
                staged, _ = C.stage_copy(app, app_snapshot=True)
                self.assertEqual((staged / 'Alias').read_bytes(), b'fixture')
                self.assertFalse((staged / 'Alias').is_symlink())
                (app / 'Alias').unlink()
                (app / 'Alias').symlink_to('../unrelated')
                with self.assertRaises(OSError):
                    C.stage_copy(app, app_snapshot=True)

    def test_caller_can_stream_their_own_selected_private_archive(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'App.zip'
            with zipfile.ZipFile(archive, 'w') as z:
                z.writestr('App.app/Info.plist', b'fixture')
            archive.chmod(0o600)
            output = io.BytesIO()
            C.write_app_source(archive, output)
            self.assertEqual(output.getvalue(), archive.read_bytes())
            self.assertEqual(archive.stat().st_mode & 0o777, 0o600)

            output = io.BytesIO()
            with patch.object(C.os, 'geteuid', return_value=archive.stat().st_uid + 1):
                with self.assertRaisesRegex(H.AddError, 'belongs to another user'):
                    C.write_app_source(archive, output)
            self.assertEqual(output.getvalue(), b'')

            link = archive.with_name('Alias.zip')
            link.symlink_to(archive.name)
            with self.assertRaisesRegex(H.AddError, 'physical app or archive'):
                C.write_app_source(link, io.BytesIO())

    def test_readable_archives_accept_other_owners_and_hard_links(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'App.zip'
            archive.write_bytes(b'fixture')
            link = archive.with_name('Hardlink.zip')
            os.link(archive, link)
            self.assertEqual(link.stat().st_nlink, 2)
            with patch.object(C.os, 'geteuid', return_value=archive.stat().st_uid + 1):
                for mode in (0o640, 0o644):
                    with self.subTest(mode=oct(mode)):
                        archive.chmod(mode)
                        output = io.BytesIO()
                        C.write_app_source(link, output)
                        self.assertEqual(output.getvalue(), b'fixture')

    def test_archive_replacement_cannot_change_the_bytes_behind_its_signature(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'App.zip'
            archive.write_bytes(b'first build')
            replacement = archive.with_name('Rebuilt.zip')
            replacement.write_bytes(b'second build')
            open_source = C.open_source

            def replace_after_open(path):
                fd = open_source(path)
                replacement.replace(archive)
                return fd

            output = io.BytesIO()
            with patch.object(C, 'open_source', side_effect=replace_after_open) as opener:
                signature = C.write_app_source(archive, output)
            opener.assert_called_once_with(archive)
            self.assertEqual(output.getvalue(), b'first build')
            self.assertEqual(signature, 'archive:' + hashlib.sha256(output.getvalue()).hexdigest()[:32])
            self.assertNotEqual(signature, C.write_app_source(archive, io.BytesIO()))

    def test_archive_has_no_signature_when_force_is_used(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'App.zip'
            archive.write_bytes(b'fixture')
            output = io.BytesIO()
            self.assertIsNone(C.write_app_source(archive, output, sign=False))
            self.assertEqual(output.getvalue(), b'fixture')

    def test_archive_rejects_symlinked_ancestor(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            real = root / 'real'
            real.mkdir()
            (real / 'App.zip').write_bytes(b'fixture')
            link = root / 'link'
            link.symlink_to(real, target_is_directory=True)
            output = io.BytesIO()
            with self.assertRaisesRegex(H.AddError, 'physical app or archive'):
                C.write_app_source(link / 'App.zip', output)
            self.assertEqual(output.getvalue(), b'')

    def test_archive_rejects_fifo_and_device_descriptors(self):
        with tempfile.TemporaryDirectory() as directory:
            fifo = Path(directory) / 'fifo'
            os.mkfifo(fifo)
            output = io.BytesIO()
            with self.assertRaisesRegex(H.AddError, 'regular file or directory'):
                C.write_app_source(fifo, output)
            with patch.object(C.os, 'fstat', return_value=SimpleNamespace(st_mode=stat.S_IFCHR | 0o644)):
                with self.assertRaisesRegex(H.AddError, 'regular file or directory'):
                    C.write_app_source(fifo, output)
            self.assertEqual(output.getvalue(), b'')

    def test_unreadable_archive_names_the_remedy_without_disclosing_the_path(self):
        path = '/private-fixture/AnotherMember.zip'
        with patch.object(C, 'open_source', side_effect=PermissionError(errno.EACCES, 'Permission denied', path)):
            with self.assertRaisesRegex(H.AddError, 'Ask the owner for a copy your account can read') as error:
                C.write_app_source(Path(path), io.BytesIO())
        self.assertNotIn(path, str(error.exception))

    def test_directory_input_still_refuses_nested_owner_only_files(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            app.mkdir()
            private = app / 'private'
            private.write_bytes(b'private fixture')
            private.chmod(0o600)
            with self.assertRaisesRegex(H.AddError, 'owner-only file'):
                C.write_app_source(app, io.BytesIO())

    def test_internal_framework_links_survive_a_rename(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            versions = app / 'Frameworks' / 'Example.framework' / 'Versions'
            (versions / 'A').mkdir(parents=True)
            (versions / 'A' / 'Example').write_bytes(b'framework fixture')
            (versions / 'Current').symlink_to('A', target_is_directory=True)
            framework = versions.parent
            (framework / 'Example').symlink_to('Versions/Current/Example')
            H.check_bundle_links(app)
            renamed = app.rename(app.with_name('Other.app'))
            H.check_bundle_links(renamed)
            binary = renamed / framework.relative_to(app) / 'Example'
            self.assertEqual(binary.read_bytes(), b'framework fixture')

    def test_snapshot_budget_includes_serialized_headers(self):
        with tempfile.TemporaryDirectory() as directory:
            app = Path(directory) / 'App.app'
            app.mkdir()
            (app / 'Info.plist').write_bytes(b'fixture')
            with patch.object(H, 'APP_ARCHIVE_BYTES', 512):
                with self.assertRaisesRegex(OSError, 'serialized app input'):
                    C.snapshot_archive(app)

    def test_parallel_app_staging_reserves_one_slot_per_member(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = C.claim_app_input_slot(root)
            try:
                with self.assertRaisesRegex(OSError, 'another app input'):
                    C.claim_app_input_slot(root)
            finally:
                os.close(first)
            os.close(C.claim_app_input_slot(root))

    def test_second_device_waits_for_the_copy_not_for_the_whole_launch(self):
        import threading
        import time

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            first = C.claim_app_input_slot(root)   # another process (device one) is copying its app
            with mock.patch.dict(C._APP_INPUT_SLOTS), mock.patch('atexit.register'):
                with self.assertRaisesRegex(OSError, 'another app input'):
                    C.reserve_app_input(root, wait=0)   # no queue asked: the old answer
                got = []
                waiter = threading.Thread(target=lambda: (C.reserve_app_input(root, wait=20), got.append(time.monotonic())))
                started = time.monotonic()
                waiter.start()
                time.sleep(0.4)
                self.assertEqual(got, [])   # still queued behind the copy
                os.close(first)   # device one's copy is on disk: it stops blocking device two
                waiter.join(20)
                self.assertTrue(got and got[0] - started < 10)
                C.release_app_input(root)
                self.assertNotIn(root, C._APP_INPUT_SLOTS)
                os.close(C.claim_app_input_slot(root))   # and the slot is free again

    def test_two_devices_of_one_account_stage_at_once_and_the_second_never_waits_for_the_first_launch(self):
        """Two real CLI processes of one account: device one stages its app and then keeps launching (it holds the process
        open); device two stages its own app meanwhile and finishes while device one is still running."""
        import subprocess
        import sys
        import textwrap

        tools = Path(C.__file__).resolve().parent
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'stage'
            root.mkdir()
            apps = []
            for name in ('One', 'Two'):
                app = Path(directory) / ('%s.app' % name)
                app.mkdir()
                (app / 'Info.plist').write_bytes(b'fixture ' + name.encode())
                apps.append(app)
            code = textwrap.dedent("""
                import sys
                from pathlib import Path
                sys.path.insert(0, %r)
                import frostline_client as C
                C.stage_root = lambda: Path(%r)
                C.share = C.share_tree = lambda *a, **k: None
                staged, _ = C.stage_copy(Path(sys.argv[1]), app_snapshot=True)
                print('staged', staged, flush=True)
                if len(sys.argv) > 2:
                    sys.stdin.readline()   # the launch: this process lives on until told to finish
                print('launched', flush=True)
            """) % (str(tools), str(root))
            first = subprocess.Popen([sys.executable, '-B', '-c', code, str(apps[0]), 'hold'], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, text=True)
            try:
                self.assertTrue(first.stdout.readline().startswith('staged'))
                self.assertIsNone(first.poll())   # device one is still "launching"
                second = subprocess.run([sys.executable, '-B', '-c', code, str(apps[1])], stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, timeout=30)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertIn('staged', second.stdout)
                self.assertIsNone(first.poll(), 'device two finished only after device one ended')
                os.close(C.claim_app_input_slot(root))   # the slot is free while device one is still running
            finally:
                first.stdin.write('go\n')
                first.stdin.flush()
                first.wait(30)

    def test_stage_copy_gives_the_slot_back_once_the_app_is_staged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'stage'
            root.mkdir()
            app = Path(directory) / 'Demo.app'
            app.mkdir()
            (app / 'Info.plist').write_bytes(b'fixture')
            with mock.patch.dict(C._APP_INPUT_SLOTS), mock.patch('atexit.register'), \
                    mock.patch.object(C, 'stage_root', return_value=root), mock.patch.object(C, 'share'), \
                    mock.patch.object(C, 'share_tree'):
                staged, _ = C.stage_copy(app, app_snapshot=True)
                self.assertTrue(staged.exists())
                self.assertNotIn(root, C._APP_INPUT_SLOTS)
                os.close(C.claim_app_input_slot(root))   # a second device can stage while this launch continues

    def test_stage_budget_reaps_only_old_owned_temporary_app_stages(self):
        import time

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stale, fresh, retained, foreign, unrelated = [root / name for name in
                ('app-stale', 'app-fresh', 'keep-old', 'app-foreign', 'out-old')]
            old = time.time() - 7 * 3600
            for path in (stale, fresh, retained, foreign, unrelated):
                path.mkdir()
                (path / 'payload').write_text('fixture')
                if path != fresh:
                    os.utime(path, (old, old))
            link = root / 'app-link'
            link.symlink_to(unrelated)
            lstat = Path.lstat

            def ownership(path):
                result = lstat(path)
                if path == foreign:
                    return SimpleNamespace(st_uid=os.getuid() + 1, st_mode=result.st_mode, st_mtime=result.st_mtime)
                return result

            with mock.patch.object(Path, 'lstat', ownership), mock.patch.dict(C._APP_INPUT_SLOTS), \
                    mock.patch('atexit.register'):
                C.reserve_app_input(root)
                saved_lock = C._APP_INPUT_SLOTS.pop(root)
                os.close(saved_lock)
            self.assertFalse(stale.exists())
            for retained_path in (fresh, retained, foreign, unrelated, link):
                self.assertTrue(retained_path.exists(), retained_path)

    def test_gc_skips_a_locked_stage_root_and_reaps_it_after_release(self):
        import time

        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            stale = root / 'app-interrupted'
            stale.mkdir()
            old = time.time() - 7 * 3600
            os.utime(stale, (old, old))
            lock = C.claim_app_input_slot(root)
            with mock.patch.object(C, 'caller_stage_path', return_value=root):
                try:
                    self.assertEqual(C.gc_caller_app_stages(), 0)
                    self.assertTrue(stale.exists())
                finally:
                    os.close(lock)
                self.assertEqual(C.gc_caller_app_stages(), 1)
                self.assertFalse(stale.exists())

    def test_a_retained_snapshot_and_sidecar_share_the_next_stage_budget(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / 'App.app'
            app.mkdir()
            (app / 'Info.plist').write_bytes(b'x' * (10 << 10))
            stage = root / 'stage'
            stage.mkdir()
            with patch.object(C, 'stage_root', return_value=stage), patch.object(C, 'share'), \
                    patch.object(H, 'APP_ARCHIVE_BYTES', 24 << 10):
                first, _ = C.stage_copy(app, keep=True, app_snapshot=True)
                sidecar = first.with_name('App.app.fl-input.tar')
                used = (first / 'Info.plist').stat().st_size + sidecar.stat().st_size
                self.assertEqual(C.app_stage_remaining(stage), (48 << 10) - used)
                with self.assertRaisesRegex(OSError, 'serialized app input'):
                    C.stage_copy(app, app_snapshot=True)
                self.assertEqual(list(stage.iterdir()), [first.parent])

    def test_bundle_root_must_be_physical(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            physical = root / 'Physical.app'
            physical.mkdir()
            alias = root / 'Alias.app'
            alias.symlink_to(physical, target_is_directory=True)
            with self.assertRaisesRegex(H.AddError, 'physical directory'):
                H.check_bundle_links(alias)


class PlistIngestionLimits(unittest.TestCase):
    def test_app_metadata_rejects_large_and_untyped_plists(self) -> None:
        import plistlib

        with tempfile.TemporaryDirectory() as tmp:
            bundle = Path(tmp) / "Input.app"
            bundle.mkdir()
            plist = bundle / "Info.plist"
            for value in (["array"], {"CFBundleExecutable": 42}, {"CFBundleSupportedPlatforms": [False]}):
                plist.write_bytes(plistlib.dumps(value))
                self.assertIsNone(H.app_info(bundle))
            plist.write_bytes(plistlib.dumps({"CFBundleName": "a" * H.APP_PLIST_BYTES}))
            self.assertGreater(plist.stat().st_size, H.APP_PLIST_BYTES)
            with patch.object(plistlib, "loads", side_effect=AssertionError("parser reached for oversize plist")):
                self.assertIsNone(H.app_info(bundle))

    def test_delta_and_resident_reject_the_same_path_collision(self) -> None:
        from frostline_app_blobs import manifest_files

        entries = {"Info.plist": ["a" * 64, 0, 0o644], "info.plist": ["b" * 64, 0, 0o644]}
        with self.assertRaisesRegex(ValueError, "case-colliding"):
            manifest_files(entries)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            app_archive = root / "assembled.tar"
            with tarfile.open(app_archive, "w") as archive:
                for name in entries:
                    archive.addfile(tarfile.TarInfo(f"Input.app/{name}"))
            stage = root / "stage"
            stage.mkdir()
            with self.assertRaisesRegex(H.AddError, "case-colliding"):
                H.unpack_source(app_archive, stage)
