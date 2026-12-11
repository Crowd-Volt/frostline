"""lab 4 t127: a relaunch's archived generations do not fill the device's tmpfs (run.py prune_old_generations)."""
import ast
import os
import shutil
import stat
import tempfile
import threading
import time
import unittest
from pathlib import Path

from _names import GUEST_HELPERS, guest_helper_ns

SRC = (Path(__file__).resolve().parents[4] / 'runtime/demoapp-launch/run.py').read_text()


def load():
    tree = ast.parse(SRC)
    want = {'KEEP_GENERATIONS', 'prune_old_generations', '_tree_bytes', '_ARCHIVE_IDS', '_ARCHIVE_LOCK', '_PRUNE_LOCK', '_note_archive',
            'archive_dir', '_open_archive', '_rm_contents', 'copy_state_from'} | GUEST_HELPERS
    body = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in want)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in want for t in n.targets))]
    ns = {**guest_helper_ns(), 'Path': Path, 'os': os, 'shutil': shutil, 'stat': stat, 'threading': threading}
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
        self.ns['archive_dir'](self.p, self.p / 'frames', 'frames.g%d' % k)

    def test_the_last_two_generations_stay_whole_and_older_ones_lose_home_and_captures(self):
        for k in range(1, 6):
            self.archive(k)
        (self.p / 'Users/runner').mkdir()   # the live home is never touched
        (self.p / 'Users/runner/keep').write_text('live')
        freed = self.ns['prune_old_generations'](self.p, 5)
        self.assertEqual(freed, 6000)   # g1..g3: a home and a capture of 1000 bytes each
        for k in (1, 2, 3):
            self.assertFalse((self.p / ('Users/runner.g%d' % k)).exists())
            self.assertFalse((self.p / ('frames.g%d/ui-1-0.rgba' % k)).exists())
            self.assertTrue((self.p / ('frames.g%d/lsregister.ready' % k)).is_file())   # the folder is still counted and read
            self.assertTrue((self.p / ('frames.g%d/bootstrap-0.msg' % k)).is_file())
        for k in (4, 5):
            self.assertTrue((self.p / ('Users/runner.g%d/Library/Caches/blob' % k)).is_file())
            self.assertTrue((self.p / ('frames.g%d/ui-1-0.rgba' % k)).is_file())
        self.assertEqual((self.p / 'Users/runner/keep').read_text(), 'live')

    def test_a_reset_aside_goes_with_its_generation_and_a_second_pass_frees_nothing(self):
        for k in range(1, 4):
            self.archive(k)
        (self.p / 'Users/runner.g1.reset/Library').mkdir(parents=True)
        (self.p / 'Users/runner.g1.reset/Library/a').write_bytes(b'z' * 500)
        self.ns['_note_archive'](self.p, 'Users/runner.g1.reset')
        self.assertEqual(self.ns['prune_old_generations'](self.p, 3), 2500)
        self.assertFalse((self.p / 'Users/runner.g1.reset').exists())
        self.assertEqual(self.ns['prune_old_generations'](self.p, 3), 0)

    def test_the_first_relaunches_prune_nothing(self):
        for k in (1, 2):
            self.archive(k)
        self.assertEqual(self.ns['prune_old_generations'](self.p, 2), 0)
        self.assertEqual(self.ns['prune_old_generations'](self.p, 1), 0)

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
