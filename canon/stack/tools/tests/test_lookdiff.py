"""agent-loop lane, item 4: `look --diff last|baseline:NAME` and `look --save-baseline NAME`: what changed between two looks as text
(labels added, removed, moved; screen regions as boxes with a share), and baselines that report and never fail.
Run: python3 -m unittest canon/stack/tools/tests/test_lookdiff.py"""
from _scratch import scratch_dir
import base64
import importlib.util
import io
import json
import os
import struct
import sys
import unittest
import zlib
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

TOOLS_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS_DIR))
os.environ.setdefault('FROSTLINE_HOME', str(TOOLS_DIR.parent))
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-ld-'))
sys.dont_write_bytecode = True
_argv = sys.argv
sys.argv = ['frostline']
import frostline_lookdiff as LD    # noqa: E402
import frostline_mcp as M          # noqa: E402
import frostline_mcp_member as MM  # noqa: E402
import frostline_record as REC     # noqa: E402
sys.argv = _argv
_cspec = importlib.util.spec_from_file_location('frostline_client_ld', TOOLS_DIR / 'frostline_client_main.py')
FCL = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(FCL)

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


def look_result(raw, labels, **kw):
    return dict({'ok': True, 'w': W, 'h': H, 'scale': 1, 'labels': labels, 'labels_total': len(labels)}, **kw)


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
        self.assertTrue(LD.sentence({'labels': many}).startswith('labels: 14 added'))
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


class WholeFrame(unittest.TestCase):
    def cur(self, raw, labels, **meta):
        return {'png': png_of(raw), 'labels': labels, 'meta': dict({'w': W, 'h': H, 'scale': 1, 'kit': 'k', 'app': 'com.x'}, **meta)}

    def test_a_title_change_in_the_top_rows_is_reported_and_says_what_was_compared(self):
        prev = self.cur(frame(), [label('Inbox', 200, 84)])
        cur = self.cur(frame([(150, 75, 100, 20, (0, 0, 0))]), [label('Settings', 200, 84)])
        d = LD.compare(cur, prev, 'last')
        self.assertEqual((d['labels']['added'], d['labels']['removed']), (['Settings'], ['Inbox']))
        self.assertEqual(len(d['regions']), 1)
        self.assertLess(d['regions'][0]['y'], 100)
        self.assertEqual(d['compared'], {'area': 'the whole 402x874 frame', 'step': 2, 'masked': []})
        same = LD.compare(self.cur(frame(), []), self.cur(frame(), []), 'last')
        self.assertTrue(same['sentence'].endswith('no sampled pixel changed'), same['sentence'])

    def test_a_named_mask_and_a_rectangle_leave_their_part_out_and_say_so(self):
        prev, cur = self.cur(frame(), []), self.cur(frame([(0, 10, 402, 20, (9, 9, 9)), (50, 400, 30, 30, (9, 9, 9))]), [])
        d = LD.compare(cur, prev, 'last', LD.parse_masks(['status-bar', '40,390,60,60']))
        self.assertEqual((d['regions'], d['compared']['masked']), ([], ['status-bar', '40,390,60,60']))
        self.assertIn('except status-bar, 40,390,60,60', d['compared']['area'])
        self.assertEqual(len(LD.compare(cur, prev, 'last', LD.parse_masks(['status-bar']))['regions']), 1)
        for bad in ('nope', '1,2,3', '-1,0,5,5', '0,0,0,5'):
            with self.assertRaises(LD.DiffError, msg=bad):
                LD.parse_masks([bad])

    def test_another_app_compares_labels_only(self):
        d = LD.compare(self.cur(frame(), [label('A')], app='com.y'), self.cur(frame(), [label('A')]), 'last')
        self.assertEqual((d['comparable'], d['pixels_skipped']), (False, 'another app: com.x, now com.y'))


class Bombs(unittest.TestCase):
    def png_with(self, w, h, body):
        def chunk(kind, b):
            return struct.pack('>I', len(b)) + kind + b + struct.pack('>I', zlib.crc32(kind + b))
        return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 6, 0, 0, 0)) + chunk(b'IDAT', body) + chunk(b'IEND', b'')

    def test_a_small_file_that_inflates_far_past_its_header_is_refused_without_the_memory(self):
        bomb = self.png_with(400, 800, zlib.compress(b'\0' * (400 << 20), 9))   # a 400 MB payload under a 400x800 header
        self.assertLess(len(bomb), 2 << 20)
        self.assertIsNone(LD.decode_png(bomb))
        self.assertIsNone(LD.decode_png(self.png_with(400, 800, zlib.compress(b'\0' * (800 * (400 * 4 + 1) - 1)))))   # one byte short of the header's
        short = self.png_with(10, 10, zlib.compress(b'\0' * 10))
        self.assertIsNone(LD.decode_png(short))

    def test_a_header_above_the_pixel_limit_is_refused_plainly_and_the_look_goes_on(self):
        huge = self.png_with(4000, 3000, zlib.compress(b'\0' * 100))
        with self.assertRaises(LD.PngTooBig):
            LD.decode_png(huge)
        prev = {'png': huge, 'labels': [label('A')], 'meta': {'w': W, 'h': H, 'scale': 1, 'kit': 'k', 'app': 'a'}}
        cur = {'png': png_of(frame()), 'labels': [label('A'), label('B')], 'meta': {'w': W, 'h': H, 'scale': 1, 'kit': 'k', 'app': 'a'}}
        d = LD.compare(cur, prev, 'baseline:x')
        self.assertFalse(d['comparable'])
        self.assertIn('too large to compare', d['pixels_skipped'])
        self.assertEqual(d['labels']['added'], ['B'])
        self.assertIn('pixels not compared', d['sentence'])

    def test_a_memory_error_in_the_reader_is_a_skip_not_a_crash(self):
        cur = {'png': png_of(frame()), 'labels': [], 'meta': {'w': W, 'h': H, 'scale': 1, 'kit': 'k', 'app': 'a'}}
        with mock.patch.object(LD, 'decode_png', side_effect=MemoryError):
            d = LD.compare(cur, dict(cur), 'last')
        self.assertEqual(d['pixels_skipped'], 'a picture is too large to compare')


class Compare(unittest.TestCase):
    def cur(self, raw, labels, **meta):
        return {'png': png_of(raw), 'labels': labels, 'meta': dict({'w': W, 'h': H, 'scale': 1, 'kit': 'canon 4.37.8.2'}, **meta)}

    def test_the_sentence_says_labels_and_regions(self):
        prev = self.cur(frame(), [label('Home'), label('Back', 20, 140)])
        cur = self.cur(frame([(0, 300, 402, 120, (0, 0, 255))]), [label('Home'), label('Details', 200, 500)])
        d = LD.compare(cur, prev, 'last')
        self.assertTrue(d['comparable'])
        self.assertTrue(d['sentence'].startswith('labels: 1 added, 1 removed; 1 region changed ('), d['sentence'])
        self.assertIn('the largest 402x', d['sentence'])
        self.assertEqual(d['labels']['added'], ['Details'])

    def test_nothing_to_compare_with_is_said_not_failed(self):
        d = LD.compare(self.cur(frame(), []), None, 'baseline:home')
        self.assertEqual((d['comparable'], d['reason']), (False, 'nothing to compare with yet'))

    def test_another_size_scale_or_kit_compares_labels_only_and_says_why(self):
        prev = self.cur(frame(), [label('A')])
        for meta, word in (({'scale': 3}, 'another size or scale'), ({'kit': 'canon 4.37.7'}, 'another kit')):
            d = LD.compare(self.cur(frame(), [label('A'), label('B')], **meta), prev, 'last')
            self.assertEqual((d['comparable'], d['labels']['added']), (False, ['B']))
            self.assertIn(word, d['pixels_skipped'])
            self.assertIn('pixels not compared', d['sentence'])
            self.assertNotIn('regions', d)
        d = LD.compare(self.cur(frame(), [], scale=3), self.cur(frame(), [], scale=3), 'last')
        self.assertEqual(d['pixels_skipped'], 'only 1x looks are compared')

    def test_a_picture_that_cannot_be_read_does_not_raise(self):
        prev = dict(self.cur(frame(), []), png=b'garbage')
        d = LD.compare(self.cur(frame(), []), prev, 'last')
        self.assertEqual((d['comparable'], d['pixels_skipped']), (False, 'a picture could not be read'))

    def test_a_long_list_of_added_labels_is_cut(self):
        d = LD.compare(self.cur(frame(), [label('L%d' % i, 10, 200 + i) for i in range(80)]), self.cur(frame(), []), 'last')
        self.assertEqual((len(d['labels']['added']), d['labels']['added_more']), (LD.MAX_LABELS_SHOWN, 40))
        self.assertTrue(d['sentence'].startswith('labels: 80 added'))


class Files(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(prefix='fl-ld-f-')).resolve()
        self.repo = self.d / 'repo'
        (self.repo / '.frostline').mkdir(parents=True)
        self.home = self.d / 'home'
        self.home.mkdir()
        env = mock.patch.dict(os.environ, {'HOME': str(self.home), 'XDG_STATE_HOME': str(self.d / 'state')})
        env.start()
        self.addCleanup(env.stop)

    def test_last_look_compares_with_the_one_before_and_a_first_look_has_nothing(self):
        r1 = look_result(None, [label('Home'), label('Back', 20, 140)])
        LD.apply(r1, png_of(frame()), {'diff': 'last'}, 'd1', start=self.repo)
        self.assertEqual(r1['diff']['reason'], 'nothing to compare with yet')
        r2 = look_result(None, [label('Home'), label('Next', 300, 700)])
        LD.apply(r2, png_of(frame([(0, 600, 402, 150, (9, 9, 9))])), {'diff': 'last'}, 'd1', start=self.repo)
        self.assertEqual((r2['diff']['labels']['added'], r2['diff']['labels']['removed']), (['Next'], ['Back']))
        r3 = look_result(None, [label('Home')])
        LD.apply(r3, png_of(frame()), {'diff': 'last'}, 'd2', start=self.repo)   # another device: its own last look
        self.assertEqual(r3['diff']['reason'], 'nothing to compare with yet')
        self.assertEqual(os.stat(LD.state_dir('d1')).st_mode & 0o777, 0o700)

    def test_a_baseline_is_saved_in_the_project_and_compared_later(self):
        r = look_result(None, [label('Home'), label('Profile', 100, 600)])
        LD.apply(r, png_of(frame()), {'save_baseline': 'home'}, 'default', start=self.repo, kit='canon 4.37.8.2')
        self.assertEqual(r['baseline']['png'], str(self.repo / '.frostline' / 'baselines' / 'home.png'))
        self.assertIn('account data', r['baseline']['warning'])
        self.assertTrue((self.repo / '.frostline' / 'baselines' / 'home.json').is_file())
        meta = json.loads((self.repo / '.frostline' / 'baselines' / 'home.json').read_text())
        self.assertEqual((meta['meta']['kit'], meta['meta']['w'], len(meta['labels'])), ('canon 4.37.8.2', W, 2))
        later = look_result(None, [label('Home'), label('Profile', 100, 560)])
        LD.apply(later, png_of(frame([(0, 500, 402, 80, (1, 1, 1))])), {'diff': 'baseline:home'}, 'default', start=self.repo, kit='canon 4.37.8.2')
        d = later['diff']
        self.assertEqual((d['comparable'], d['labels']['moved'][0]['label']), (True, 'Profile'))
        self.assertEqual(len(d['regions']), 1)

    def test_baseline_modes_follow_where_they_live(self):
        r = look_result(None, [label('Home')])
        LD.apply(r, png_of(frame()), {'save_baseline': 'p'}, 'default', start=self.repo)
        mode = lambda p: os.stat(p).st_mode & 0o777   # noqa: E731
        base = self.repo / '.frostline' / 'baselines'
        self.assertEqual((mode(base), mode(base / 'p.png'), mode(base / 'p.json')), (0o755, 0o644, 0o644))   # the repository's, read like it
        r = look_result(None, [label('Home')])
        LD.apply(r, png_of(frame()), {'save_baseline': 'h'}, 'default', start=self.home / 'nowhere')
        base = self.home / '.frostline' / 'baselines'
        self.assertEqual((mode(base), mode(base / 'h.png'), mode(base / 'h.json'), mode(self.home / '.frostline')), (0o700, 0o600, 0o600, 0o700))

    def test_a_baseline_of_another_app_is_not_compared_pixel_by_pixel(self):
        r = look_result(None, [label('Home')])
        LD.apply(r, png_of(frame()), {'save_baseline': 'a'}, 'default', start=self.repo, kit='k', app='com.one')
        r2 = look_result(None, [label('Home')])
        LD.apply(r2, png_of(frame([(0, 400, 402, 100, (1, 1, 1))])), {'diff': 'baseline:a'}, 'default', start=self.repo, kit='k', app='com.two')
        self.assertEqual(r2['diff']['pixels_skipped'], 'another app: com.one, now com.two')

    def test_outside_a_project_baselines_live_in_your_home(self):
        r = look_result(None, [label('Home')])
        LD.apply(r, png_of(frame()), {'save_baseline': 'x'}, 'default', start=self.home / 'nowhere')
        self.assertEqual(r['baseline']['png'], str(self.home / '.frostline' / 'baselines' / 'x.png'))
        self.assertFalse(r['baseline']['in_project'])

    def test_a_missing_baseline_and_bad_names_report_and_never_raise(self):
        r = look_result(None, [label('Home')])
        LD.apply(r, png_of(frame()), {'diff': 'baseline:nope'}, 'default', start=self.repo)
        self.assertIn('no baseline nope', r['diff']['sentence'])
        self.assertEqual(r['diff']['next'], 'frostline look --save-baseline nope')
        self.assertTrue(r['ok'])
        r = look_result(None, [])
        LD.apply(r, png_of(frame()), {'diff': 'baseline:../x'}, 'default', start=self.repo)
        self.assertFalse(r['diff']['comparable'])
        r = look_result(None, [])
        LD.apply(r, png_of(frame()), {'diff': 'sideways'}, 'default', start=self.repo)
        self.assertIn('last or baseline:NAME', r['diff']['sentence'])
        with self.assertRaises(LD.DiffError):
            LD.apply(look_result(None, []), png_of(frame()), {'save_baseline': '../x'}, 'default', start=self.repo)

    def test_text_lists_the_changes_and_the_warning(self):
        r = look_result(None, [label('Home'), label('Search', 50, 360), label('New', 5, 500)])
        LD.apply(r, png_of(frame()), {'save_baseline': 'b'}, 'default', start=self.repo)
        later = look_result(None, [label('Home'), label('Search', 50, 300), label('Other', 5, 500)])
        LD.apply(later, png_of(frame([(0, 480, 402, 40, (0, 0, 0))])), {'diff': 'baseline:b', 'save_baseline': 'b2'}, 'default', start=self.repo)
        text = '\n'.join(LD.lines(later))
        for part in ('diff vs baseline:b: labels: 1 added, 1 removed, 1 moved; 1 region changed', '  + Other', '  - New', '  ~ Search', '  region 0,', 'saved baseline b2:', 'account data'):
            self.assertIn(part, text)


class Client(unittest.TestCase):
    def test_the_options_are_taken_out_before_the_service_sees_them(self):
        p, a, o = FCL.take_look_options(['look', '/tmp/x.png', '--diff', 'baseline:home', '--labels', '20'], ['look', '/tmp/x.png', '--diff', 'baseline:home', '--labels', '20'])
        self.assertEqual((p, a, o), (['look', '/tmp/x.png', '--labels', '20'], ['look', '/tmp/x.png', '--labels', '20'], {'diff': 'baseline:home'}))
        self.assertEqual(FCL.take_look_options(['look', '--diff'], ['look', '--diff'])[2], {'diff': 'last'})
        self.assertEqual(FCL.take_look_options(['look', '--diff', '--mask', 'status-bar', '--mask=0,10,5,5'], ['look', '--diff', '--mask', 'status-bar', '--mask=0,10,5,5'])[2],
                         {'diff': 'last', 'mask': ['status-bar', '0,10,5,5']})
        self.assertEqual(FCL.take_look_options(['look', '--diff=last', '--save-baseline=h'], ['look', '--diff=last', '--save-baseline=h'])[2],
                         {'diff': 'last', 'save_baseline': 'h'})
        self.assertEqual(FCL.take_look_options(['look', '--diff', '--json'], ['look', '--diff', '--json'])[:2], (['look', '--json'], ['look', '--json']))

    def test_the_answer_keeps_the_label_limit_that_was_asked_for(self):
        d = Path(scratch_dir(prefix='fl-ld-c-'))
        with mock.patch.dict(os.environ, {'HOME': str(d), 'XDG_STATE_HOME': str(d / 's')}):
            o = look_result(None, [label('L%d' % i, 10, 200 + i) for i in range(60)], png_b64=base64.b64encode(png_of(frame())).decode(), labels_total=60)
            got = FCL.look_diff_as_caller(o, {'diff': 'last'}, 50)
        self.assertEqual((len(got['labels']), got['diff']['against']), (50, 'last'))
        self.assertIn('50 of 60 labels shown', got['labels_note'])

    def test_a_broken_comparison_never_turns_the_look_into_a_failure(self):
        o = look_result(None, [], png_b64='!!!not base64!!!')
        got = FCL.look_diff_as_caller(o, {'diff': 'last'}, None)
        self.assertTrue(got['ok'])
        self.assertFalse(got['diff']['comparable'])


class Mcp(unittest.TestCase):
    def test_look_takes_diff_and_save_baseline_and_a_member_answers_them(self):
        props = {n: s for n, _, s in M.TOOLS}['look']['properties']
        self.assertIn('diff', props)
        self.assertIn('save_baseline', props)
        self.assertEqual(M.argv_for('look', {'labels': 20, 'diff': 'baseline:home', 'mask': ['status-bar', '0,0,5,5'], 'save_baseline': 'h2'}),
                         ['look', '--labels=20', '--diff=baseline:home', '--mask=status-bar', '--mask=0,0,5,5', '--save-baseline=h2'])
        self.assertTrue(MM.member_tool('look', {'diff': 'last'}))
        self.assertTrue(MM.member_tool('look', {'save_baseline': 'x'}))
        self.assertFalse(MM.member_tool('look', {'labels': 5}))
        d = Path(scratch_dir(prefix='fl-ld-m-'))
        seen = []

        def invoke(argv):
            seen.append(argv)
            return mock.Mock(stdout=json.dumps({'ok': True, 'diff': {'sentence': 'no label changed'}, 'labels': []}), returncode=0)
        with mock.patch.dict(os.environ, {'HOME': str(d), 'XDG_STATE_HOME': str(d / 's')}):
            out = MM.member_call('look', {'diff': 'last'}, None, invoke)
        self.assertEqual(seen[0][:2], ['look', '--diff=last'])
        self.assertTrue(seen[0][2].endswith('/looks/default/look.png'))
        self.assertEqual(out['diff']['sentence'], 'no label changed')


if __name__ == '__main__':
    unittest.main()
