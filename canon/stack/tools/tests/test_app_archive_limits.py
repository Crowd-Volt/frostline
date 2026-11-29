import os
import sys
import tempfile
import unittest
from unittest import mock
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_human as H
import frostline_client as C


class Archives(unittest.TestCase):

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
