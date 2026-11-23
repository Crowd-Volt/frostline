"""#897 second read, finding 1: the check of a folder a caller names ran BEFORE the read, and the readers then reopened every file by name as the service
account, so the folder's owner could swap a frame for a link to another member's frame after the check passed. The folder is now copied into a private
folder of the service account (every entry opened without following links, relative to its parent's descriptor, checked on the open descriptor) and the
verb reads only the copy. Run: python3 -m unittest canon/stack/tools/tests/test_read_copy.py"""
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-readcopy-'))
sys.argv = ['frostline']
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402


class ReadCopy(unittest.TestCase):
    def setUp(self):
        self.t = Path(scratch_dir(self.addCleanup, prefix='fl-readcopy-t-'))
        self.take = self.t / 'take'
        (self.take / 'frames').mkdir(parents=True)
        (self.take / 'frames.json').write_text('{"frames": []}')
        (self.take / 'frames' / '000000.png').write_bytes(b'FRAME-OF-THE-CALLER')
        self.secret = self.t / 'other-members-frame.png'
        self.secret.write_bytes(b'ANOTHER-MEMBERS-FRAME')
        self.uid = os.getuid()
        self.patches = [mock.patch.object(F.USERS, 'multi_user', return_value=True), mock.patch.object(F.USERS, 'read_actor', return_value=('flalice', False)),
                        mock.patch.object(F.USERS, 'user_uid', side_effect=lambda who: self.uid), mock.patch.object(F, 'R', self.t)]
        for p in self.patches:
            p.start()
            self.addCleanup(p.stop)

    def copies(self):
        return list((self.t / 'tmp').glob('fl-read-*')) if (self.t / 'tmp').exists() else []

    def test_the_verb_reads_a_private_copy_that_is_removed_afterwards(self):
        with F._read_copy(self.take) as copy:
            self.assertNotEqual(copy, str(self.take))
            self.assertEqual((Path(copy) / 'frames' / '000000.png').read_bytes(), b'FRAME-OF-THE-CALLER')
            self.assertEqual(oct(Path(copy).stat().st_mode & 0o777), '0o700')
            self.assertEqual(len(self.copies()), 1)
        self.assertEqual(self.copies(), [])

    def test_a_swap_after_the_check_does_not_reach_the_reader(self):
        with F._read_copy(self.take) as copy:
            frame = self.take / 'frames' / '000000.png'
            frame.unlink()
            frame.symlink_to(self.secret)   # the folder's owner swaps the frame for a link to another member's frame
            self.assertEqual((Path(copy) / 'frames' / '000000.png').read_bytes(), b'FRAME-OF-THE-CALLER')
            self.assertNotIn(b'ANOTHER', (Path(copy) / 'frames' / '000000.png').read_bytes())

    def test_a_swap_during_the_copy_is_refused(self):
        real = os.open
        swapped = []

        def racing_open(path, flags, mode=0o777, *, dir_fd=None):
            if path == '000000.png' and not swapped:   # between the listing and the open of this entry
                swapped.append(1)
                (self.take / 'frames' / '000000.png').unlink()
                (self.take / 'frames' / '000000.png').symlink_to(self.secret)
            return real(path, flags, mode, dir_fd=dir_fd) if dir_fd is not None else real(path, flags, mode)

        with mock.patch.object(F.os, 'open', racing_open):
            with self.assertRaises(F.Fail) as e:
                with F._read_copy(self.take):
                    self.fail('a swapped entry must not be copied')
        self.assertEqual(e.exception.kind, 'permission')
        self.assertEqual(self.copies(), [])

    def test_a_link_in_the_folder_and_a_file_that_is_not_the_callers_are_refused(self):
        (self.take / 'frames' / '000001.png').symlink_to(self.secret)
        with self.assertRaises(F.Fail):
            with F._read_copy(self.take):
                pass
        (self.take / 'frames' / '000001.png').unlink()
        self.uid = os.getuid() + 1   # the files are somebody else's
        with self.assertRaises(F.Fail):
            with F._read_copy(self.take):
                pass
        self.assertEqual(self.copies(), [])

    def test_a_folder_that_is_itself_a_link_is_refused(self):
        link = self.t / 'link-to-take'
        link.symlink_to(self.take)
        with self.assertRaises(F.Fail):
            with F._read_copy(link):
                pass

    def test_a_large_file_is_pinned_by_its_descriptor_not_copied_and_a_swap_does_not_reach_it(self):
        (self.take / 'frames.raw').write_bytes(b'RAW-FRAMES-OF-THE-CALLER')
        with mock.patch.object(F, 'READ_COPY_PIN_BYTES', 4):
            with F._read_copy(self.take) as copy:
                raw = self.take / 'frames.raw'
                raw.unlink()
                raw.symlink_to(self.secret)
                self.assertTrue((Path(copy) / 'frames.raw').is_symlink())
                self.assertEqual((Path(copy) / 'frames.raw').read_bytes(), b'RAW-FRAMES-OF-THE-CALLER')
        self.assertEqual(self.copies(), [])

    def test_the_service_account_and_a_single_user_box_read_in_place(self):
        with mock.patch.object(F.USERS, 'read_actor', return_value=('', True)):
            with F._read_copy(self.take) as p:
                self.assertEqual(p, str(self.take))
        with mock.patch.object(F.USERS, 'multi_user', return_value=False):
            with F._read_copy(self.take) as p:
                self.assertEqual(p, str(self.take))

    def test_a_result_names_the_folder_the_caller_gave_not_the_copy(self):
        self.assertEqual(F._unmask({'dir': '/s/fl-read-x/frames', 'n': [1, '/s/fl-read-x']}, '/s/fl-read-x', '/home/a/take'),
                         {'dir': '/home/a/take/frames', 'n': [1, '/home/a/take']})


    def test_a_copy_over_the_cap_is_refused_with_the_numbers_and_leaves_nothing(self):
        (self.take / 'frames' / '000001.png').write_bytes(b'X' * 4096)
        with mock.patch.object(F, 'READ_COPY_MAX_BYTES', 4000):
            with self.assertRaises(F.Fail) as e:
                with F._read_copy(self.take):
                    self.fail('a folder over the cap must not be copied')
        self.assertEqual(e.exception.kind, 'usage')
        self.assertIn('MB', e.exception.message)
        self.assertIn('private copy may hold', e.exception.message)
        self.assertEqual(self.copies(), [])

    def test_a_copy_that_would_take_the_box_under_its_floor_is_refused(self):
        floor_gb = F.FC.min_free_gb(F.CFG) if F.INSTALLED else 2.0
        vfs = mock.Mock(f_bavail=int((floor_gb + 0.0001) * 1e9 / 4096), f_frsize=4096)   # 100 KB of room above the box's floor
        (self.take / 'frames' / '000001.png').write_bytes(b'X' * (256 * 1024))
        with mock.patch.object(F.os, 'statvfs', return_value=vfs):
            with self.assertRaises(F.Fail) as e:
                with F._read_copy(self.take):
                    self.fail('under the floor')
        self.assertEqual(e.exception.kind, 'disk')
        self.assertIn('GB floor', e.exception.message)
        self.assertIn('room', e.exception.message)
        self.assertEqual(self.copies(), [])

    def test_a_pinned_file_does_not_count_against_the_cap(self):
        (self.take / 'frames.raw').write_bytes(b'R' * 10000)
        with mock.patch.object(F, 'READ_COPY_PIN_BYTES', 4), mock.patch.object(F, 'READ_COPY_MAX_BYTES', 4000):
            with F._read_copy(self.take) as copy:   # frames.json and one small frame fit under 4000; the big file is pinned, not copied
                self.assertTrue((Path(copy) / 'frames.raw').is_symlink())

    def test_old_copies_a_killed_call_left_are_swept_and_young_ones_are_not(self):
        import time
        tmp = self.t / 'tmp'
        tmp.mkdir(exist_ok=True)
        old, young, other = tmp / 'fl-read-old', tmp / 'fl-read-young', tmp / 'something-else'
        for d in (old, young, other):
            d.mkdir()
            (d / 'f').write_bytes(b'x' * 100)
        past = time.time() - 7200
        os.utime(old, (past, past))
        os.utime(other, (past, past))
        import frostline_gc as GC
        listed = GC.read_copies(tmp, older_than_s=3600)
        self.assertEqual([x['path'] for x in listed], [str(old)])
        self.assertTrue(old.exists())   # listing removes nothing
        with F._read_copy(self.take):   # the next call sweeps the old one before it copies
            pass
        self.assertFalse(old.exists())
        self.assertTrue(young.exists() and other.exists())


if __name__ == '__main__':
    unittest.main()
