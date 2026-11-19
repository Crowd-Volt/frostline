"""lab 4 t3-laptop (2026-11-17): `frostline relaunch` archives FRAMES/display.rgba + display.present and the new DisplayHost
writes new files under the same names. frostline view's FrameSource kept its mmap of the old files, so every viewer (T3
Code's Device panel, the view page) froze on the old process's last picture after a rebuild. It now reopens when the files
under its names are new ones, and sends the new process's first frame even when its present count equals the old one.
"""
from _scratch import scratch_dir
import os
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
os.environ['FROSTLINE_HOME'] = str(HERE.parent)
os.environ['FROSTLINE_STATE'] = scratch_dir(prefix='lab-l4-view-relaunch-')
import frostline_view as V   # noqa: E402

W, H = 4, 2


def write_frames(d, fill, count, w=W, h=H):
    """the DisplayHost side: a new display.rgba and display.present (new inodes, as after a relaunch)"""
    (d / 'display.rgba').write_bytes(bytes([fill]) * (w * h * 4))
    (d / 'display.present').write_bytes(V.HDR.pack(V.MAGIC, 1, 2, count, 0, 0.0, 0.0, w, h, 0, 0))


def archive(d, gen):
    for name in ('display.rgba', 'display.present'):
        os.rename(d / name, d / ('%s.gen%d' % (name, gen)))


class RelaunchFrames(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup, prefix='frames-'))
        write_frames(self.d, 0x11, 5)
        self.src = V.FrameSource(self.d)
        self.addCleanup(self.src.close)

    def test_first_frame(self):
        c, data, w, h = self.src.next(None, time.monotonic() + 1)
        self.assertEqual((c, data[:1], w, h), (5, b'\x11', W, H))

    def test_relaunch_with_same_count_is_seen(self):
        c, _, _, _ = self.src.next(None, time.monotonic() + 1)
        archive(self.d, 1)
        write_frames(self.d, 0x22, 5)   # the new process presented as many frames as the old one had: count alone hides it
        got = self.src.next(c, time.monotonic() + 2)
        self.assertIsNotNone(got)
        self.assertEqual(got[1][:1], b'\x22')

    def test_relaunch_new_size(self):
        self.src.next(None, time.monotonic() + 1)
        archive(self.d, 1)
        write_frames(self.d, 0x33, 1, w=8, h=4)
        got = self.src.next(5, time.monotonic() + 2)
        self.assertEqual((got[1][:1], got[2], got[3], len(got[1])), (b'\x33', 8, 4, 8 * 4 * 4))

    def test_gap_between_archive_and_new_displayhost_keeps_old(self):
        c, _, _, _ = self.src.next(None, time.monotonic() + 1)
        archive(self.d, 1)   # no new files yet: nothing new, no error
        self.assertIsNone(self.src.next(c, time.monotonic() + 0.6))
        write_frames(self.d, 0x44, 1)
        got = self.src.next(c, time.monotonic() + 2)
        self.assertEqual(got[1][:1], b'\x44')

    def test_incomplete_new_file_is_retried(self):
        c, _, _, _ = self.src.next(None, time.monotonic() + 1)
        archive(self.d, 1)
        (self.d / 'display.rgba').write_bytes(b'')   # created, not sized yet
        (self.d / 'display.present').write_bytes(V.HDR.pack(V.MAGIC, 1, 2, 1, 0, 0.0, 0.0, W, H, 0, 0))
        self.assertIsNone(self.src.next(c, time.monotonic() + 0.6))
        os.unlink(self.d / 'display.rgba')
        write_frames(self.d, 0x55, 1)
        got = self.src.next(c, time.monotonic() + 2)
        self.assertEqual(got[1][:1], b'\x55')

    def test_unchanged_files_are_not_reopened(self):
        c, _, _, _ = self.src.next(None, time.monotonic() + 1)
        ident = self.src._ident
        self.assertIsNone(self.src.next(c, time.monotonic() + 0.6))
        self.assertEqual(self.src._ident, ident)


if __name__ == '__main__':
    unittest.main()
