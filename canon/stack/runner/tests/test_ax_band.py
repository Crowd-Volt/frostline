"""perf(ax): a default tree read of a long table reads the elements of the rows that are on screen, not every element. A fast read must
never drop an element that is on screen, so the rows come from the table itself (indexPathsForRowsInRect:) and not from the elements'
frames, and anything that cannot be proven gives the whole list back (review of #1193: the first version binary-searched the frames and
dropped a displaced or tall element, and a pinned header of a long section). MEASURED on a 3000-row UITableView: the first read built
318 cells and kept the app's main thread busy for 967 ms, the banded read 10 cells and 82 ms.

The observer's Objective-C cannot run on the host, but the selection is plain C between the markers `BEGIN ax_band_pure` and `END
ax_band_pure` in text_input.m: this file compiles exactly that region and runs it (ctypes). The Objective-C around it is pinned as text.
Run: python3 canon/ci/pr_check.py --suite canon/stack/runner --only test_ax_band"""
import ctypes
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SRC = (Path(__file__).resolve().parents[4] / 'runtime/app-runner/text_input.m').read_text()


def body(signature):
    i = SRC.index(signature)
    j = SRC.index('\nstatic ', i + 10)
    return SRC[i:j]


def pure_region():
    m = re.search(r'/\* BEGIN ax_band_pure.*?\*/\n(.*?)/\* END ax_band_pure \*/', SRC, re.S)
    assert m, 'the ax_band_pure region is missing from text_input.m'
    return m.group(1)


_tmp = None
LIB = None


def setUpModule():
    global _tmp, LIB
    cc = shutil.which('cc') or shutil.which('gcc') or shutil.which('clang')
    if not cc:
        raise unittest.SkipTest('no C compiler on this host: the pure selection region is not compiled (the source pins still run)')
    _tmp = tempfile.TemporaryDirectory(prefix='fl-axband-')
    c = Path(_tmp.name) / 'band.c'
    c.write_text('#include <math.h>\n#include <stdlib.h>\n#include <string.h>\n' + pure_region() +
                 '\nint run_rows(const unsigned char *r, long n, const long *ri, long ns, const long *vs, const long *vr, long nv, unsigned char *keep, long *kept, long *elem)'
                 ' { return ax_band_rows(r, n, ri, ns, vs, vr, nv, keep, kept, elem); }\n'
                 'long run_verify(const double *efr, const double *rfr, long nv) { return ax_band_verify(efr, rfr, nv); }\n'
                 'int run_extra(double x, double y, double w, double h, double cx, double cy, double cw, double ch, double m)'
                 ' { return ax_band_extra_kept(x, y, w, h, cx, cy, cw, ch, m); }\n'
                 'int run_agree(double ax, double ay, double aw, double ah, double bx, double by, double bw, double bh)'
                 ' { return ax_band_frames_agree(ax, ay, aw, ah, bx, by, bw, bh); }\n')
    so = Path(_tmp.name) / 'band.so'
    subprocess.run([cc, '-shared', '-fPIC', '-O1', '-Wall', '-Werror', '-Wno-unused-function', '-o', str(so), str(c), '-lm'], check=True)
    LIB = ctypes.CDLL(str(so))
    P = ctypes.c_void_p
    LIB.run_rows.argtypes = [P, ctypes.c_long, P, ctypes.c_long, P, P, ctypes.c_long, P, P, P]
    LIB.run_verify.argtypes = [P, P, ctypes.c_long]
    LIB.run_verify.restype = ctypes.c_long
    LIB.run_extra.argtypes = [ctypes.c_double] * 9
    LIB.run_agree.argtypes = [ctypes.c_double] * 8


def tearDownModule():
    if _tmp:
        _tmp.cleanup()


def select(row_like, rows_in, visible):
    n = len(row_like)
    r = (ctypes.c_ubyte * n)(*row_like)
    ri = (ctypes.c_long * max(1, len(rows_in)))(*rows_in)
    vs = (ctypes.c_long * max(1, len(visible)))(*[v[0] for v in visible])
    vr = (ctypes.c_long * max(1, len(visible)))(*[v[1] for v in visible])
    keep = (ctypes.c_ubyte * n)()
    kept = ctypes.c_long()
    elem = (ctypes.c_long * max(1, len(visible)))()
    rc = LIB.run_rows(r, n, ri, len(rows_in), vs, vr, len(visible), keep, ctypes.byref(kept), elem)
    select.elem = [elem[j] for j in range(len(visible))]   # the element chosen for each visible row
    return rc, [k for k in range(n) if keep[k]], kept.value


class Selection(unittest.TestCase):
    def test_plain_table_keeps_exactly_the_visible_rows(self):
        rc, keep, kept = select([1] * 3000, [3000], [(0, r) for r in range(1500, 1514)])
        self.assertEqual((rc, keep, kept), (0, list(range(1500, 1514)), 14))

    def test_a_list_of_fifty_reads_only_what_is_on_screen_wherever_it_stands(self):
        for first in (0, 18, 37):
            seen = list(range(first, first + 13))
            self.assertEqual(select([1] * 50, [50], [(0, r) for r in seen]), (0, seen, 13))

    def test_a_table_that_fits_on_the_screen_keeps_every_row(self):
        self.assertEqual(select([1] * 6, [6], [(0, r) for r in range(6)]), (0, list(range(6)), 6))

    def test_a_row_that_the_frames_would_displace_is_still_found_by_its_index_path(self):
        # review P1: 256 elements, viewport rows 0..9, but AX element 240 is a visible row (the table says so): index paths decide, not frames
        rc, keep, _ = select([1] * 256, [256], [(0, r) for r in list(range(0, 10)) + [240]])
        self.assertEqual((rc, keep), (0, list(range(0, 10)) + [240]))

    def test_a_tall_row_that_is_the_only_visible_one_is_kept(self):
        rc, keep, _ = select([1] * 300, [300], [(0, 17)])
        self.assertEqual((rc, keep), (0, [17]))

    def test_long_section_with_pinned_header_and_footer_maps_rows_past_the_header_element(self):
        # review P2: one 1200-row section: header = element 0, rows 1..1200, footer = 1201; the visible rows are 598..613
        like = [0] + [1] * 1200 + [0]
        rc, keep, _ = select(like, [1200], [(0, r) for r in range(598, 614)])
        self.assertEqual((rc, keep), (0, list(range(599, 615))))   # header (0) and footer (1201) are for the frame rule below

    def test_several_sections_with_headers_and_footers(self):
        like, rows_in = [], [3, 0, 4]
        like += [0, 1, 1, 1, 0]            # header, rows 0..2, footer
        like += [0, 0]                     # an empty section: header and footer
        like += [0, 1, 1, 1, 1]            # header, rows 0..3
        rc, keep, _ = select(like, rows_in, [(0, 2), (2, 0), (2, 3)])
        self.assertEqual((rc, keep), (0, [3, 8, 11]))

    def test_the_element_count_must_match_the_data_source(self):
        rc, keep, _ = select([1] * 100 + [0], [101], [(0, 5)])
        self.assertEqual((rc, keep), (1, []))   # 100 row elements for 101 rows: read everything
        rc, _, _ = select([1] * 100, [60, 41], [(0, 5)])
        self.assertEqual(rc, 1)

    def test_a_bad_index_path_or_no_visible_row_gives_the_whole_list_back(self):
        self.assertEqual(select([1] * 10, [10], [(0, 10)])[0], 2)
        self.assertEqual(select([1] * 10, [10], [(1, 0)])[0], 2)
        self.assertEqual(select([1] * 10, [10], [])[0], 3)


class MappingIsVerified(unittest.TestCase):
    """review 2 of #1193 (P1): the ordinal mapping holds only if the provider lists its row proxies in index-path order. Every kept row is
    checked against the table's own frame, not three of them."""
    ROW_H = 44.0

    def rows_frame(self, row):
        return (0.0, 100.0 + self.ROW_H * (row - 100), 402.0, self.ROW_H)

    def verify(self, proxy_of_element, visible_rows):
        """proxy_of_element[k] = the row whose frame element k reports (a provider that reorders its proxies is not the identity)"""
        rc, _, _ = select([1] * len(proxy_of_element), [len(proxy_of_element)], [(0, r) for r in visible_rows])
        self.assertEqual(rc, 0)
        efr, rfr = [], []
        for j, row in enumerate(visible_rows):
            efr += self.rows_frame(proxy_of_element[select.elem[j]])
            rfr += self.rows_frame(row)
        n = len(visible_rows)
        got = LIB.run_verify((ctypes.c_double * len(efr))(*efr), (ctypes.c_double * len(rfr))(*rfr), n)
        probes = [0, n // 2, n - 1]   # the old check: the first, the middle and the last row read
        three = all(self.rows_frame(proxy_of_element[select.elem[j]]) == self.rows_frame(visible_rows[j]) for j in probes)
        return got, three

    def test_the_provider_in_index_path_order_is_accepted(self):
        got, three = self.verify(list(range(256)), range(100, 110))
        self.assertEqual((got, three), (-1, True))

    def test_two_swapped_proxies_one_visible_one_far_away_are_found_though_three_probes_pass(self):
        proxies = list(range(256))
        proxies[103], proxies[200] = 200, 103   # row 103 is on screen, its proxy sits at ordinal 200 and the one at 103 is row 200's
        got, three = self.verify(proxies, range(100, 110))
        self.assertTrue(three, 'the old three-probe check cannot see this swap')
        self.assertEqual(got, 3)   # visible row 103 (j = 3): its chosen element has another row's frame

    def test_a_swap_between_two_visible_rows_is_found(self):
        proxies = list(range(256))
        proxies[101], proxies[102] = 102, 101
        self.assertEqual(self.verify(proxies, range(100, 110))[0], 1)

    def test_a_missing_frame_does_not_agree(self):
        nan = float('nan')
        got = LIB.run_verify((ctypes.c_double * 4)(nan, 0, 10, 10), (ctypes.c_double * 4)(0, 0, 10, 10), 1)
        self.assertEqual(got, 0)


class BuffersAreFreedOnAThrow(unittest.TestCase):
    """review 2 of #1193 (P2): a throwing frame or proxy getter in the middle of the walk is caught by tree_ax_band (which reads the whole list)
    and used to skip the straight-line frees."""

    def test_every_buffer_is_freed_in_a_finally(self):
        fn = body('static NSIndexSet *tree_ax_band_read(')
        self.assertIn('@try {', fn)
        self.assertIn('} @finally {', fn)
        finally_block = fn[fn.index('} @finally {'):]
        allocated = re.findall(r'^\s+(\w+)\s*=\s*\((?:long|unsigned char|double) \*\)calloc', fn, re.M)
        self.assertGreaterEqual(len(allocated), 8)
        for name in set(allocated):
            self.assertRegex(finally_block, r'free\(%s\)' % name, name + ' is not freed in the @finally')
        before = fn[:fn.index('} @finally {')]
        self.assertNotRegex(before, r'\bfree\(', 'a free outside the @finally is skipped by an exception')

    def test_nothing_is_allocated_before_the_try(self):
        fn = body('static NSIndexSet *tree_ax_band_read(')
        self.assertLess(fn.index('@try {'), fn.index('calloc'))


class Frames(unittest.TestCase):
    clip = (0, 100, 402, 700)

    def kept(self, x, y, w, h, margin=64):
        return bool(LIB.run_extra(x, y, w, h, *self.clip, margin))

    def test_a_pinned_header_on_screen_is_kept(self):
        self.assertTrue(self.kept(0, 100, 402, 40))     # pinned to the top of the clip
        self.assertTrue(self.kept(0, 760, 402, 40))     # a footer pinned to the bottom

    def test_an_off_screen_header_is_not_read(self):
        self.assertFalse(self.kept(0, -5000, 402, 40))
        self.assertFalse(self.kept(0, 5000, 402, 40))

    def test_inside_the_margin_counts(self):
        self.assertTrue(self.kept(0, 40, 402, 50))      # ends 10 pt above the clip, inside the 64 pt margin
        self.assertFalse(self.kept(0, 0, 402, 30))      # ends 70 pt above it

    def test_an_unusable_frame_is_kept_not_dropped(self):
        for f in ((0, 0, 0, 0), (0, 0, 402, 0), (float('nan'), 0, 402, 40), (0, float('inf'), 402, 40)):
            self.assertTrue(self.kept(*f), f)

    def test_the_element_frame_must_agree_with_the_rows_own_frame(self):
        agree = lambda a, b: bool(LIB.run_agree(*a, *b))
        self.assertTrue(agree((0, 100, 402, 44), (0, 100, 402, 44)))
        self.assertTrue(agree((10, 102, 380, 40), (0, 100, 402, 44)))   # a content-inset element inside the row
        self.assertFalse(agree((0, 400, 402, 44), (0, 100, 402, 44)))   # another row's place
        self.assertFalse(agree((0, 100, 0, 0), (0, 100, 402, 44)))


class SourcePins(unittest.TestCase):
    def test_every_default_read_of_a_table_is_banded(self):
        elements = body('static NSArray *tree_ax_elements(id container, CGRect clip, tree_state_t *s, BOOL *automation, BOOL *declared) {')
        gate = re.search(r'NSIndexSet \*band = \((.*)\) \? tree_ax_band\(', elements).group(1)
        self.assertIn('!s->all', gate)                       # ui-tree --all reads every element
        self.assertIn('count >= TREE_AX_BAND_MIN', gate)
        self.assertIn('tree_ax_band_on()', gate)             # FROSTLINE_TREE_AX_BAND=0 is the old behaviour
        self.assertIn('count <= 4000', elements)             # the old cap is unchanged

    def test_the_walk_hands_its_clip_and_state_to_the_element_reader(self):
        self.assertIn('tree_ax_elements(container, clip, s, &automation, &declared)', body('static void tree_ax_walk('))

    def test_only_a_table_that_matches_its_data_source_is_banded_and_nothing_uses_frames_to_find_rows(self):
        read = body('static NSIndexSet *tree_ax_band_read(')
        self.assertIn('[container isKindOfClass:[UITableView class]]', read)
        self.assertIn('indexPathsForRowsInRect:', read)
        self.assertIn('ax_band_rows(', read)
        self.assertIn('numberOfRowsInSection', read)
        for gone in ('contentSize', 'binary', 'tree_ax_probe'):   # the frame search of the first version
            self.assertNotIn(gone, read)
        self.assertNotIn('tree_ax_probe', SRC)
        self.assertIn('UITableViewCellAccessibilityElement', body('static BOOL tree_ax_rowlike('))

    def test_the_mapping_is_checked_against_the_table_and_extras_are_kept_by_frame(self):
        read = body('static NSIndexSet *tree_ax_band_read(')
        self.assertIn('rectForRowAtIndexPath', read)
        self.assertIn('ax_band_verify(', read)                # every kept row, not three probes
        self.assertIn('ax_band_extra_kept(', read)           # headers, footers, anything that is not a row
        self.assertIn('TREE_AX_BAND_EXTRAS', read)           # a table of many sections is read whole
        for reason in ('row-count', 'row-frame', 'extras', 'index-path'):
            self.assertIn('"%s"' % reason, read)

    def test_a_throwing_probe_gives_the_whole_list_back_inside_its_own_try(self):
        band = body('static NSIndexSet *tree_ax_band(')
        self.assertRegex(band, r'@try \{\s*keep = tree_ax_band_read\(')
        self.assertIn('@catch (NSException *exception)', band)
        self.assertIn('++s->ax_band_fallback', band)

    def test_an_unbanded_all_read_does_not_mark_a_container_slow(self):
        walk = body('static void tree_ax_walk(')
        self.assertEqual(len(re.findall(r'if \(!s->all\) tree_ax_slow_mark\(container\);', walk)), 2)
        self.assertNotIn('tree_ax_slow setObject', walk)
        self.assertIn('[tree_ax_slow setObject:', body('static void tree_ax_slow_mark('))

    def test_the_margin_and_the_floor_are_bounded(self):
        self.assertRegex(SRC, r'#define TREE_AX_BAND_MARGIN 64\.0')
        self.assertRegex(SRC, r'#define TREE_AX_BAND_MIN 2\n')   # a list of 60 rows is not read whole: looking builds its cells
        self.assertIn('FROSTLINE_TREE_AX_MARGIN', body('static double tree_ax_band_margin('))

    def test_the_result_reports_the_band_and_the_scrollers(self):
        self.assertIn('result[@"ax_banded"] = @(state.ax_banded); result[@"ax_band_skipped"] = @(state.ax_band_skipped);', SRC)
        self.assertIn('result[@"ax_band_fallback"] = @(state.ax_band_fallback);', SRC)
        self.assertIn('result[@"scrollers"] = state.scrollers;', SRC)
        note = body('static void tree_note_scroller(')
        for key in ('adjustedContentInset', 'contentOffset', '@"d"', '@"min"', '@"max"', 'UIAccessibilityConvertFrameToScreenCoordinates'):
            self.assertIn(key, note)


if __name__ == '__main__':
    unittest.main()
