"""runtime/arm-genuine-ca/fold_motion.h: what is seen while a phone with two screens folds. The header is plain C, so it is compiled on the
host and asked for the pictures of a whole fold, with one picture for each screen. The times and looks in it were fitted to films of Apple's
simulator; what is held here is what such a fold is: where it blurs and where not, when the screens change, that it ends in the app's own
picture, bytes and all, and that an app that is late leaves the phone dark and not with an old picture."""

from __future__ import annotations

import json
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HEADER = ROOT / "runtime/arm-genuine-ca/fold_motion.h"

# argv: fold, the second at which the other screen's picture is there, times. For each time a line: over, w, h, is it the picture itself, then the
# mean brightness and the sharpness (mean step between neighbours along the hinge) of four bands from the spine to the far edge.
PROGRAM = r"""
#include <stdio.h>
#include "fold_motion.h"
enum { OW = 466, OH = 678, IW = 669, IH = 951 };
static uint8_t *board(int w, int h) {
    uint8_t *p = malloc((size_t)w * h * 4);
    for (int y = 0; y < h; y++) for (int x = 0; x < w; x++) { uint8_t v = ((x / 6 + y / 6) & 1) ? 240 : 80, *q = p + ((size_t)y * w + x) * 4; q[0] = q[1] = q[2] = v; q[3] = 255; }
    return p;
}
int main(int argc, char **argv) {
    uint8_t *outer = board(OW, OH), *inner = board(IW, IH);
    fm_play p = {0}; p.fold = (fm_fold)atoi(argv[1]); p.begun = 100;
    const double there = atof(argv[2]); const fm_fold fold = p.fold;
    for (int i = 3; i < argc; i++) {
        const double t = atof(argv[i]); int lit = fold == FM_OPENS ? 0 : 1;   /* 1: the inner screen */
        if (fold != FM_HALF && t >= there) { if (!p.kept) fm_keep(&p, lit ? inner : outer, lit ? IW : OW, lit ? IH : OH); lit = !lit; }
        const uint8_t *now = lit ? inner : outer; int w = lit ? IW : OW, h = lit ? IH : OH, over;
        const uint8_t *seen = fm_show(&p, 100 + t, 8, now, &w, &h, !lit, &over);
        printf("%d %d %d %d", over, w, h, seen == now);
        const int down = w == IW, W = down ? w : h, H = down ? h : w;
        for (int b = 0; b < 4; b++) {
            double sum = 0, step = 0; long n = 0;
            for (int along = H * b / 4; along < H * (b + 1) / 4; along++) for (int across = W / 4; across < W * 3 / 4; across++) {
                const size_t at = down ? (size_t)along * w + across : (size_t)across * w + along, next = down ? at + 1 : at + w;
                sum += seen[at * 4]; step += abs(seen[at * 4] - seen[next * 4]); n++;
            }
            printf(" %.2f %.2f", sum / n, step / n);
        }
        puts("");
        if (over) fm_end(&p);
    }
    fm_end(&p); free(outer); free(inner);
    return 0;
}
"""

OPENS, CLOSES, HALF = 1, 2, 3
OUTER, INNER = (466, 678), (669, 951)


@unittest.skipUnless(shutil.which("cc"), "no host cc")
class Fold(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        src, cls.exe = Path(cls.tmp.name) / "f.c", Path(cls.tmp.name) / "f"
        src.write_text(PROGRAM)
        subprocess.run(
            ["cc", "-O2", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined", "-I", str(HEADER.parent)]
            + ["-o", str(cls.exe), str(src), "-lm"],
            check=True,
        )

    def seen(self, fold: int, there: float, times: list[float]) -> list[dict]:
        out = subprocess.run([str(self.exe), str(fold), str(there), *map(str, times)], check=True, capture_output=True, text=True)
        rows = []
        for t, line in zip(times, out.stdout.splitlines(), strict=True):
            f = line.split()
            bands = [float(v) for v in f[4:]]
            rows.append({"t": t, "over": f[0] == "1", "size": (int(f[1]), int(f[2])), "itself": f[3] == "1", "light": bands[::2], "sharp": bands[1::2]})
        return rows

    def test_it_ends_in_the_apps_own_picture_and_costs_nothing_then(self) -> None:
        for fold, end, size in ((OPENS, 1.42, INNER), (CLOSES, 0.74, OUTER), (HALF, 1.93, INNER)):
            before, after, later = self.seen(fold, 0.1, [end - 0.05, end, end + 1])
            self.assertFalse(before["over"] or before["itself"], fold)
            self.assertTrue(after["over"] and after["itself"] and later["itself"], fold)
            self.assertEqual({before["size"], after["size"], later["size"]}, {size}, fold)

    def test_opening_the_outer_screen_goes_soft_and_dark_from_the_far_edge(self) -> None:
        rows = self.seen(OPENS, 0.06, [0, 0.1, 0.28, 0.5])
        for r in rows:
            self.assertEqual(r["size"], OUTER)  # though the app has drawn the other one long ago
        self.assertGreater(rows[0]["sharp"][3], 0.99 * rows[0]["sharp"][0])
        for early, late in zip(rows, rows[1:], strict=False):
            self.assertGreater(early["light"][3], late["light"][3])
        late = rows[3]
        self.assertGreater(late["light"][0], late["light"][1])
        self.assertGreater(late["light"][1], late["light"][2])
        self.assertGreater(late["light"][2], late["light"][3])
        self.assertGreater(late["sharp"][0], 5 * late["sharp"][3])

    def test_the_screens_change_where_both_are_equally_bright(self) -> None:
        out, into = self.seen(OPENS, 0.06, [0.535, 0.545])
        self.assertEqual((out["size"], into["size"]), (OUTER, INNER))
        self.assertLess(abs(sum(out["light"]) - sum(into["light"])) / 4, 16)

    def test_opened_the_half_with_the_clock_is_sharp_first(self) -> None:
        lit, clears = self.seen(OPENS, 0.06, [0.80, 1.3])
        flat = self.seen(HALF, 9, [0.0])[0]
        self.assertAlmostEqual(lit["sharp"][0], flat["sharp"][0], delta=0.06 * flat["sharp"][0])
        self.assertLess(lit["sharp"][3], 0.1 * flat["sharp"][3])
        self.assertGreater(clears["light"][3], 2 * lit["light"][3])

    def test_closing_the_inner_screen_only_dims(self) -> None:
        start, half, dark, comes = self.seen(CLOSES, 0.3, [0, 0.2, 0.415, 0.6])
        for r in (start, half, dark):
            self.assertEqual(r["size"], INNER)
        for b in range(4):
            self.assertAlmostEqual(half["light"][b] / start["light"][b], half["sharp"][b] / start["sharp"][b], delta=0.02)
        self.assertLess(max(dark["light"]), 5)
        self.assertEqual(comes["size"], OUTER)
        self.assertGreater(min(comes["light"]), 60)

    def test_half_open_and_back_moves_only_the_half_that_swings(self) -> None:
        start, moving = self.seen(HALF, 9, [0, 1.5])
        self.assertEqual((moving["light"][0], moving["sharp"][0]), (start["light"][0], start["sharp"][0]))
        self.assertLess(moving["sharp"][3], 0.2 * start["sharp"][3])

    def test_an_app_that_is_late_leaves_the_phone_dark(self) -> None:
        rows = self.seen(OPENS, 3.0, [0.5, 0.9, 1.2, 2.9, 3.0])
        self.assertEqual({r["size"] for r in rows[:4]}, {OUTER})
        self.assertLess(max(rows[2]["light"] + rows[3]["light"]), 1)
        self.assertTrue(rows[4]["over"] and rows[4]["itself"])  # it is over: the picture as it is
        self.assertEqual(rows[4]["size"], INNER)
        never = self.seen(CLOSES, 99, [5.0, 8.8])
        self.assertFalse(never[0]["over"])
        self.assertTrue(never[1]["over"] and never[1]["itself"])  # an app that hangs: not dark for ever


class Films(unittest.TestCase):
    """The way out of DisplayHost: one place writes the framebuffer, and the posture line carries the word."""

    def test_the_header_and_the_catalogue_know_the_same_word(self) -> None:
        verb = json.loads((ROOT / "canon/stack/tools/verbs.json").read_text())["operations"]["device posture"]
        self.assertIn("--motion", [f for a in verb["args"] for f in a["flags"]])
        out = (ROOT / "runtime/arm-genuine-ca/genuine_ca_output.m").read_text()
        self.assertEqual(out.count("cvsw_memcpy(live->framebuffer_address"), 1)


if __name__ == "__main__":
    unittest.main()
