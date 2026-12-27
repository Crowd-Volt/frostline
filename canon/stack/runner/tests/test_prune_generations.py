"""lab 4 t127: a relaunch's archived generations do not fill the device's tmpfs (run.py prune_old_generations)."""
import ast
import contextlib
import os
import shutil
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from _names import GUEST_HELPERS, guest_helper_ns

SRC = (Path(__file__).resolve().parents[4] / 'runtime/app-runner/run.py').read_text()
sys.path.append(str(Path(__file__).resolve().parents[2] / 'tools'))
import frostline_record as REC   # noqa: E402


def load():
    tree = ast.parse(SRC)
    want = {'KEEP_GENERATIONS', 'KEPT_OF_A_START', 'prune_old_generations', '_tree_bytes', '_ARCHIVE_IDS', '_ARCHIVE_LOCK', '_PRUNE_LOCK',
            '_note_archive', 'archive_dir', '_open_archive', '_rm_contents', 'copy_state_from', 'START_ROOM', 'room_for_a_start',
            'prune_once_it_stands'} | GUEST_HELPERS
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in want)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in want for t in n.targets))]
    ns = {**guest_helper_ns(), 'Path': Path, 'contextlib': contextlib, 'os': os, 'shutil': shutil, 'stat': stat, 'threading': threading,
          'time': time}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'run.py', 'exec'), ns)
    return ns


class Prune(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.p = Path(tmp.name)
        self.ns = load()

    def archive(self, k, size=1000):
        # as the runner makes them: a live home and frames/ renamed aside at a relaunch (archive_dir notes which directory it is)
        (self.p / 'Users/runner/Library/Caches').mkdir(parents=True, exist_ok=True)
        (self.p / 'Users/runner/Library/Caches/blob').write_bytes(b'x' * size)
        self.ns['archive_dir'](self.p, self.p / 'Users/runner', 'Users/runner.g%d' % k)
        (self.p / 'frames').mkdir(exist_ok=True)
        (self.p / 'frames/ui-1-0.rgba').write_bytes(b'y' * size)
        (self.p / 'frames/lsregister.ready').write_text('failed=0')
        (self.p / 'frames/bootstrap-0.msg').write_text('m')
        (self.p / 'frames/scene.fls1').write_bytes(b's' * size)   # the feed of a browser view: up to 32 MB
        (self.p / 'frames/bootstrap').mkdir(exist_ok=True)
        (self.p / 'frames/bootstrap/part').write_bytes(b'b' * 10)
        self.ns['archive_dir'](self.p, self.p / 'frames', 'frames.g%d' % k)

    def left(self, k):
        folder = self.p / ('frames.g%d' % k)
        return sorted(str(f.relative_to(folder)) for f in folder.rglob('*'))

    WHOLE = ['bootstrap', 'bootstrap-0.msg', 'bootstrap/part', 'lsregister.ready', 'scene.fls1', 'ui-1-0.rgba']

    def test_the_last_two_homes_stay_and_of_the_pictures_the_start_before_this_one(self):
        for k in range(1, 6):
            self.archive(k)
        (self.p / 'Users/runner').mkdir()   # the live home is never touched
        (self.p / 'Users/runner/keep').write_text('live')
        freed = self.ns['prune_old_generations'](self.p, 5)
        self.assertEqual(freed, 3 * 1000 + 4 * 2011)   # g1..g3: a home of 1000 bytes; g1..g4: what a frames folder holds
        for k in (1, 2, 3, 4):
            self.assertEqual(self.left(k), ['lsregister.ready'])   # the folder is still counted and read
        self.assertEqual(self.left(5), self.WHOLE)
        self.assertEqual([k for k in range(1, 6) if (self.p / ('Users/runner.g%d/Library/Caches/blob' % k)).is_file()], [4, 5])
        self.assertEqual((self.p / 'Users/runner/keep').read_text(), 'live')

    def test_a_hundred_relaunches_leave_the_pictures_of_one(self):
        for k in range(1, 101):
            self.archive(k)
            self.ns['prune_old_generations'](self.p, k)
        self.assertEqual([k for k in range(1, 101) if self.left(k) != ['lsregister.ready']], [100])
        self.assertEqual(self.left(100), self.WHOLE)

    def test_a_recording_over_two_relaunches_still_knows_when_the_screen_was_paced(self):
        for k in (1, 2):
            (self.p / 'frames').mkdir()
            (self.p / 'frames/frame-budget.events').write_text('1 %d00000000 B\n1 %d50000000 P\n1 %d00000000 E\n' % (k, k, k + 1))
            self.archive(k)
        (self.p / 'frames').mkdir()
        paced = {'throttled_samples': 2, 'throttled_ms': 200.0, 'active': False}
        with mock.patch.object(REC.FRU, 'read_guest_file', lambda at, *_a, **_kw: at.read_bytes() if at.exists() else b''):
            self.assertEqual(REC.frame_budget(self.p / 'frames', 0, 10**9), paced)
            self.ns['prune_old_generations'](self.p, 2)
            self.assertEqual(REC.frame_budget(self.p / 'frames', 0, 10**9), paced)
        self.assertEqual(self.left(1), ['frame-budget.events', 'lsregister.ready'])

    def test_nothing_goes_before_the_new_app_stands(self):
        for k in (1, 2):
            self.archive(k)
        (self.p / 'frames').mkdir()
        looks, behind = [], set()

        def pause(_s):
            looks.append(self.left(1))
            behind.add(os.getpriority(os.PRIO_PROCESS, threading.get_native_id()))
            if len(looks) == 3:
                (self.p / 'frames/frostline-ui-ready').touch()

        with mock.patch.dict(self.ns, time=SimpleNamespace(monotonic=time.monotonic, sleep=pause)):
            clear = threading.Thread(target=self.ns['prune_once_it_stands'], args=(self.p, 2))
            nice = os.getpriority(os.PRIO_PROCESS, 0)
            clear.start()
            clear.join(10)
        self.assertEqual(looks, [self.WHOLE] * 3)
        self.assertEqual(self.left(1), ['lsregister.ready'])
        self.assertEqual(self.left(2), self.WHOLE)
        self.assertEqual(behind, {19}, 'it takes its turn before the app')
        self.assertEqual(os.getpriority(os.PRIO_PROCESS, 0), nice, 'the runner itself was put behind the others')

    def test_an_app_that_never_says_it_stands_is_not_waited_for_for_ever(self):
        for k in (1, 2):
            self.archive(k)
        clear = threading.Thread(target=self.ns['prune_once_it_stands'], args=(self.p, 2, 0.0))
        clear.start()
        clear.join(10)
        self.assertEqual(self.left(1), ['lsregister.ready'])

    def test_a_full_device_gets_its_room_back_before_the_next_start(self):
        for k in range(1, 5):
            self.archive(k)
        page, record = 4096, {'launch': {}}
        for free, gone in ((300 << 20, []), (0, [1, 2, 3])):
            disk = SimpleNamespace(f_bavail=free // page, f_frsize=page)
            with self.subTest(free=free), mock.patch.object(os, 'statvfs', return_value=disk):
                self.ns['room_for_a_start'](self.p, 4, record)
                self.assertEqual([k for k in range(1, 5) if self.left(k) == ['lsregister.ready']], gone)
        self.assertEqual(self.left(4), self.WHOLE)
        self.assertEqual(record['launch']['room_cleared'], {'generation': 4, 'free_bytes': 0, 'freed_bytes': 2 * 1000 + 3 * 2011})

    def test_the_runner_makes_room_before_it_writes_for_the_next_start(self):
        taken = SRC.index('relaunch = relaunch_take(control)\n                    asked_at')
        first = SRC.index('room_for_a_start(prefix, generation - 1, record)', taken)
        self.assertLess(first, SRC.index('app_only_start(prefix, relaunch,', taken))
        aside = SRC.index("archive_dir(prefix, frames_dir, 'frames.g%d' % generation)")
        again = SRC.index('room_for_a_start(prefix, generation, record)', aside)
        self.assertLess(again, SRC.index('guest_mkdir(groot, frames_dir)', aside))
        self.assertIn('threading.Thread(target=prune_once_it_stands, args=(prefix, generation), daemon=True).start()', SRC[again:])

    def test_what_cannot_be_removed_is_no_error(self):
        for k in (1, 2):
            self.archive(k)
        for why in (PermissionError, RecursionError):   # RecursionError: folders in folders, deeper than Python follows
            with self.subTest(why=why.__name__), mock.patch.object(os, 'unlink', side_effect=why):
                self.assertEqual(self.ns['prune_old_generations'](self.p, 2), 0)
            self.assertEqual(self.left(1), self.WHOLE)

    def test_a_reset_aside_goes_with_its_generation_and_a_second_pass_frees_nothing(self):
        for k in range(1, 4):
            self.archive(k)
        (self.p / 'Users/runner.g1.reset/Library').mkdir(parents=True)
        (self.p / 'Users/runner.g1.reset/Library/a').write_bytes(b'z' * 500)
        self.ns['_note_archive'](self.p, 'Users/runner.g1.reset')
        self.assertEqual(self.ns['prune_old_generations'](self.p, 3), 1500 + 2 * 2011)
        self.assertFalse((self.p / 'Users/runner.g1.reset').exists())
        self.assertEqual(self.ns['prune_old_generations'](self.p, 3), 0)

    def test_the_first_relaunch_prunes_nothing(self):
        self.archive(1)
        self.assertEqual(self.ns['prune_old_generations'](self.p, 1), 0)
        self.assertEqual(self.left(1), self.WHOLE)

    def test_a_directory_the_runner_did_not_archive_is_never_touched(self):
        (self.p / 'Users/runner.g1/Library').mkdir(parents=True)
        (self.p / 'Users/runner.g1/Library/blob').write_bytes(b'x' * 100)
        (self.p / 'frames.g1').mkdir()
        (self.p / 'frames.g1/ui-1-0.rgba').write_bytes(b'y' * 100)
        self.assertEqual(self.ns['prune_old_generations'](self.p, 9), 0)   # no note, no deletion
        self.assertTrue((self.p / 'Users/runner.g1/Library/blob').is_file())
        self.assertTrue((self.p / 'frames.g1/ui-1-0.rgba').is_file())

    def test_a_link_put_in_place_of_an_archive_is_not_followed(self):
        # the prefix is guest-writable: frames.g1 swapped for a link to the live frames folder
        for k in (1, 2, 3, 4):
            self.archive(k)
        live = self.p / 'frames'
        live.mkdir()
        (live / 'ui-9-0.rgba').write_bytes(b'live frame')
        (live / 'keep').write_text('k')
        shutil.rmtree(self.p / 'frames.g1')
        os.symlink(live, self.p / 'frames.g1')
        precious = self.p / 'precious'
        (precious / 'Library').mkdir(parents=True)
        (precious / 'Library/doc').write_bytes(b'p' * 300)
        shutil.rmtree(self.p / 'Users/runner.g2')
        os.symlink(precious, self.p / 'Users/runner.g2')
        self.ns['prune_old_generations'](self.p, 4)
        self.assertTrue((live / 'ui-9-0.rgba').is_file())
        self.assertTrue((precious / 'Library/doc').is_file())
        self.assertTrue((self.p / 'frames.g1').is_symlink() and (self.p / 'Users/runner.g2').is_symlink())

    def test_a_parent_replaced_by_a_link_is_not_followed(self):
        # the leaf is a real directory with the right name, but Users itself leads somewhere else
        for k in (1, 2, 3, 4):
            self.archive(k)
        elsewhere = self.p / 'elsewhere'
        shutil.move(self.p / 'Users', elsewhere)
        os.symlink(elsewhere, self.p / 'Users')
        self.ns['prune_old_generations'](self.p, 4)
        for k in (1, 2):
            self.assertTrue((elsewhere / ('runner.g%d/Library/Caches/blob' % k)).is_file(), k)

    def test_another_folder_swapped_in_under_the_same_name_is_left_alone(self):
        for k in (1, 2, 3, 4):
            self.archive(k)
        shutil.move(self.p / 'frames.g1', self.p / 'moved-away')
        (self.p / 'frames.g1').mkdir()
        (self.p / 'frames.g1/ui-1-0.rgba').write_bytes(b'new owner')
        (self.p / 'Users/runner.g2').rename(self.p / 'Users/moved-home')
        (self.p / 'Users/runner.g2').mkdir()
        (self.p / 'Users/runner.g2/mine').write_text('m')
        self.ns['prune_old_generations'](self.p, 4)
        self.assertEqual((self.p / 'frames.g1/ui-1-0.rgba').read_bytes(), b'new owner')
        self.assertTrue((self.p / 'moved-away/ui-1-0.rgba').is_file())
        self.assertEqual((self.p / 'Users/runner.g2/mine').read_text(), 'm')
        self.assertTrue((self.p / 'Users/moved-home/Library/Caches/blob').is_file())

    def test_a_link_inside_an_archive_is_removed_not_followed(self):
        for k in (1, 2, 3):
            self.archive(k)
        outside = self.p / 'outside'
        outside.mkdir()
        (outside / 'file').write_text('o')
        os.symlink(outside, self.p / 'Users/runner.g1/Library/link')
        self.ns['prune_old_generations'](self.p, 3)
        self.assertEqual((outside / 'file').read_text(), 'o')
        self.assertFalse((self.p / 'Users/runner.g1').exists())

    def test_a_state_from_copy_waits_for_a_running_prune_pass_and_is_whole(self):
        for k in (1, 2, 3, 4):
            self.archive(k)
        users = self.p / 'Users/runner'
        users.mkdir()
        (users / 'old').write_text('home being left')
        src = self.p / 'Users/runner.g4'   # an archived home under RUN (the prefix is under it), as a state_from source
        done = threading.Event()
        errors = []

        def copy():
            try:
                self.ns['copy_state_from'](self.p, self.p, str(src), users, 5)
            except BaseException as e:   # noqa: BLE001
                errors.append(e)
            done.set()

        with self.ns['_PRUNE_LOCK']:   # a prune pass is running
            t = threading.Thread(target=copy, daemon=True)
            t.start()
            time.sleep(0.3)
            self.assertFalse(done.is_set(), 'the copy did not wait for the prune pass')
        t.join(10)
        self.assertTrue(done.is_set())
        self.assertEqual(errors, [])
        self.assertTrue((users / 'Library/Caches/blob').is_file())
        self.assertEqual((self.p / 'Users/runner.g5/old').read_text(), 'home being left')

    def test_a_state_from_source_that_a_prune_pass_already_removed_is_refused_whole(self):
        for k in (1, 2, 3, 4):
            self.archive(k)
        users = self.p / 'Users/runner'
        users.mkdir()
        self.ns['prune_old_generations'](self.p, 4)   # g1 and g2 homes are gone
        with self.assertRaises(AssertionError):
            self.ns['copy_state_from'](self.p, self.p, str(self.p / 'Users/runner.g1'), users, 5)
        self.assertTrue(users.is_dir())   # nothing was archived or half copied


if __name__ == '__main__':
    unittest.main()
