"""Shared PNG decoding and visual comparison primitives."""
from _scratch import scratch_dir
import os
import struct
import sys
import unittest
import zlib
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ld-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_lookdiff as LD    # noqa: E402
import frostline_record as REC     # noqa: E402
sys.argv = _argv
W, H = 402, 874


def frame(rects=(), colour=(250, 250, 250)):
    """a W x H RGBA frame, light, with filled (x, y, w, h, (r, g, b)) rectangles"""
    rows = []
    for y in range(H):
        row = bytearray(bytes(colour + (255,)) * W)
        for rx, ry, rw, rh, c in rects:
            if ry <= y < ry + rh:
                row[rx * 4:(rx + rw) * 4] = bytes(c + (255,)) * rw
        rows.append(bytes(row))
    return b''.join(rows)


def png_of(raw):
    return REC.png(raw, W, H, 1)


def label(name, x=200.0, y=400.0):
    return {'label': name, 'x': x, 'y': y}


class Png(unittest.TestCase):
    def test_a_frame_survives_the_writer_and_the_reader(self):
        raw = frame([(10, 200, 50, 30, (255, 0, 0))])
        got = LD.decode_png(png_of(raw))
        self.assertEqual((got[0], got[1], got[2] == raw), (W, H, True))

    def test_png_filters_and_rgb_are_read_and_nonsense_is_refused(self):
        def chunk(kind, body):
            return struct.pack('>I', len(body)) + kind + body + struct.pack('>I', zlib.crc32(kind + body))
        w, h = 4, 4
        rows = []
        prev = bytes(w * 3)
        for y in range(h):
            line = bytes((y * 40 + x * 10 + c) % 256 for x in range(w) for c in range(3))
            f = (y % 5) if (y % 5) <= 4 else 0
            enc = bytearray(line)
            for i in range(len(line)):
                a = line[i - 3] if i >= 3 else 0
                b = prev[i]
                c = prev[i - 3] if i >= 3 else 0
                pred = (0, a, b, (a + b) >> 1, a if abs(b - c) <= abs(a - c) and abs(b - c) <= abs(a + b - 2 * c) else b if abs(a - c) <= abs(a + b - 2 * c) else c)[f]
                enc[i] = (line[i] - pred) & 255
            rows.append(bytes([f]) + bytes(enc))
            prev = line
        data = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(b''.join(rows))) + chunk(b'IEND', b'')
        got = LD.decode_png(data)
        self.assertEqual((got[0], got[1], len(got[2])), (w, h, w * h * 4))
        self.assertEqual(got[2][:4], bytes([0, 1, 2, 255]))
        for bad in (b'', b'not a png', data[:30], b'\x89PNG\r\n\x1a\n' + b'\0' * 40):
            self.assertIsNone(LD.decode_png(bad))


class Labels(unittest.TestCase):
    def test_added_removed_moved_and_the_status_bar_is_left_out_only_when_masked(self):
        old = [label('Home'), label('Search', 50, 300), label('Back', 20, 140), label('3:23 PM', 200, 20)]
        new = [label('Home'), label('Search', 50, 360), label('Details', 200, 500), label('3:24 PM', 200, 20)]
        d = LD.diff_labels(old, new)
        self.assertEqual((d['added'], d['removed']), (['3:24 PM', 'Details'], ['3:23 PM', 'Back']))   # nothing is masked unless asked
        d = LD.diff_labels(old, new, LD.parse_masks(['status-bar']))
        self.assertEqual((d['added'], d['removed'], d['unchanged']), (['Details'], ['Back'], 1))
        self.assertEqual(d['moved'], [{'label': 'Search', 'from': [50, 300], 'to': [50, 360]}])

    def test_duplicates_count_and_a_small_nudge_is_not_a_move(self):
        old = [label('Item', 10, 200), label('Item', 10, 300)]
        d = LD.diff_labels(old, old + [label('Item', 10, 400)])
        self.assertEqual((d['added'], d['removed'], d['moved']), (['Item'], [], []))
        many = LD.diff_labels([], [label('Forward', 10, 200 + i) for i in range(13)] + [label('Back', 20, 150)])
        self.assertEqual(many['added'], ['Back', 'Forward x13'])
        self.assertEqual(LD.diff_labels([label('A', 10, 200)], [label('A', 12, 203)])['moved'], [])
        self.assertEqual(LD.diff_labels([], []), {'added': [], 'removed': [], 'moved': [], 'unchanged': 0})


class Regions(unittest.TestCase):
    def test_a_changed_block_is_one_region_with_its_share(self):
        a = frame()
        b = frame([(0, 400, 402, 100, (255, 0, 0))])
        d = LD.diff_regions(a, b, W, H)
        self.assertEqual(len(d['regions']), 1)
        g = d['regions'][0]
        self.assertEqual((g['x'], g['w']), (0, W))
        self.assertTrue(400 - LD.CELL < g['y'] <= 400 and 100 <= g['h'] <= 100 + 2 * LD.CELL)
        self.assertGreater(g['pct'], 80)
        self.assertAlmostEqual(d['changed_pct'], 100.0 * 100 / H, delta=1.0)

    def test_two_apart_are_two_the_status_bar_is_ignored_only_when_masked_and_equal_is_nothing(self):
        a = frame()
        b = frame([(10, 200, 40, 40, (0, 0, 0)), (300, 600, 40, 40, (0, 0, 0)), (0, 0, 402, 58, (1, 2, 3))])
        self.assertEqual(len(LD.diff_regions(a, b, W, H)['regions']), 3)   # the top of the screen is part of the screen
        d = LD.diff_regions(a, b, W, H, LD.parse_masks(['status-bar']))
        boxes = sorted((g['x'], g['y'], g['x'] + g['w'], g['y'] + g['h']) for g in d['regions'])
        self.assertEqual(len(boxes), 2)
        for (x0, y0, x1, y1), (rx, ry) in zip(boxes, ((10, 200), (300, 600))):   # each box holds its rectangle, a cell or two of margin at most
            self.assertTrue(x0 <= rx and rx + 40 <= x1 and y0 <= ry and ry + 40 <= y1 and x1 - x0 <= 40 + 2 * LD.CELL and y1 - y0 <= 40 + 2 * LD.CELL, (x0, y0, x1, y1))
        self.assertEqual(LD.diff_regions(a, a, W, H), {'changed_pct': 0.0, 'regions': []})

    def test_many_regions_are_cut_and_counted(self):
        rects = [(x, y, 8, 8, (0, 0, 0)) for x in range(10, 380, 60) for y in range(150, 800, 80)]
        d = LD.diff_regions(frame(), frame(rects), W, H)
        self.assertEqual(len(d['regions']), LD.MAX_REGIONS)
        self.assertEqual(d['regions_more'], len(rects) - LD.MAX_REGIONS)


class Bombs(unittest.TestCase):
    def png_with(self, w, h, body):
        def chunk(kind, b):
            return struct.pack('>I', len(b)) + kind + b + struct.pack('>I', zlib.crc32(kind + b))
        return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + chunk(b'IDAT', body) + chunk(b'IEND', b'')

    def test_a_header_above_the_pixel_limit_is_refused(self) -> None:
        huge = self.png_with(4000, 3000, zlib.compress(b'\0' * 100))
        with self.assertRaises(LD.PngTooBig):
            LD.decode_png(huge)

    def test_a_small_file_that_inflates_far_past_its_header_is_refused_without_the_memory(self):
        bomb = self.png_with(400, 800, zlib.compress(b'\0' * (400 << 20), 9))   # a 400 MB payload under a 400x800 header
        self.assertLess(len(bomb), 2 << 20)
        self.assertIsNone(LD.decode_png(bomb))
        self.assertIsNone(LD.decode_png(self.png_with(400, 800, zlib.compress(b'\0' * (800 * (400 * 4 + 1) - 1)))))   # one byte short of the header's
        short = self.png_with(10, 10, zlib.compress(b'\0' * 10))
        self.assertIsNone(LD.decode_png(short))

if __name__ == '__main__':
    unittest.main()
