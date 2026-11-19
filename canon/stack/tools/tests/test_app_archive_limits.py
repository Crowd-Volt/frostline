import io
import os
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import zipfile
from pathlib import Path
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

    def test_owner_only_archive_is_not_streamed(self):
        with tempfile.TemporaryDirectory() as directory:
            archive = Path(directory) / 'App.tar'
            archive.write_bytes(b'private build fixture')
            archive.chmod(0o600)
            output = io.BytesIO()
            with self.assertRaisesRegex(H.AddError, 'only by its owner'):
                C.write_app_source(archive, output)
            self.assertEqual(output.getvalue(), b'')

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

    def test_stage_budget_reaps_only_old_owned_temporary_app_stages(self):
        import time
        from types import SimpleNamespace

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
