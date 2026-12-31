"""The app hears how bright the page behind its bars is, also of a page that nobody looks at (runtime/arm-genuine-ca/sw_backdrop_luma.h).

A picture that nobody asks for is prepared and not drawn, and brightness is measured only in what is drawn. An app that turned its page black while
nobody looked never heard of it, so its status bar stayed as the page before wanted it, and the next picture showed black writing on black. Now a change
behind a measured place is owed one drawn picture, at most four a second; nothing else is drawn for it.
The header is compiled on the host with the stand-ins of test_sharp_picture_brightness, and asked with a made-up update that has the layout of iOS 26.5.
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_sharp_picture_brightness import DISPATCH, FIXTURE, HEADER, OUTPUT

CC = shutil.which("cc")
HEAD = FIXTURE[: FIXTURE.index("static int told")]

DRIVER = r"""
/* an update with N backdrops: entry -> node -> layer -> subclass data, and the state with the bounds */
static struct { uint64_t bytes[0x300 / 8]; } update, nodes[40], layers[40], states[40];
static uint64_t entries[40][2], data[40][1]; static struct { uint32_t w[8]; } backdrops[40];
static void put(void *o, size_t at, const void *p) { memcpy((char *)o + at, &p, sizeof p); }
static void place(int i, uint32_t flags, int x, int y, int w, int h) {
    int32_t r[4] = {x, y, w, h};
    put(&update, 0x230, entries[0]); if (i) put(entries[i - 1], 0, entries[i]);
    put(entries[i], 0, 0); put(entries[i], 8, &nodes[i]);
    put(&nodes[i], 0x20, &layers[i]); put(&nodes[i], 0x100, &states[i]); put(&layers[i], 0x88, data[i]); put(data[i], 0, &backdrops[i]);
    backdrops[i].w[3] = flags; memcpy((char *)&states[i] + 0x50, r, sizeof r);
}
static void none(void) { put(&update, 0x230, 0); }
/* SECONDS of a page on a clock of 60 ticks a second: each tick changes BOX (or an animation runs) and nobody looks. How many pictures are drawn */
static int run(int seconds, const int32_t box[4], int animation) {
    static uint64_t now = 100000000000ull; int drawn = 0;
    now += 5000000000ull;   /* it rested before */
    for (int i = 0; i < 60 * seconds; i++, now += 16666667) {
        if (cvbl_due(now)) { drawn++; cvbl_drawn = now; cvbl_owed = 0; continue; }   /* as renderReservedRoot does */
        cvbl_look_at(&update); cvbl_undrawn(box, animation);
    }
    int32_t rest[4] = {0};
    for (int i = 0; i < 600; i++, now += 16666667) { if (cvbl_due(now)) { drawn++; cvbl_drawn = now; cvbl_owed = 0; continue; } cvbl_look_at(&update); cvbl_undrawn(rest, 0); }
    return drawn;
}
int main(void) {
    static const int32_t page[4] = {0, 0, 402, 874}, middle[4] = {180, 400, 40, 40}, beside[4] = {60, 0, 200, 60}, row[4] = {0, 0, 402, 1}, nothing[4] = {0};
    cvbl_waits = 1;   /* a build whose layout was read */
    none(); printf("no place: %d\n", run(10, page, 1));
    place(0, 0x3, 37, 14, 37, 37); printf("a backdrop that does not ask: %d\n", run(10, page, 1));
    place(0, 0x403, 37, 14, 37, 37); place(1, 0x40403, 308, 14, 37, 37);
    printf("the page moves: %d\n", run(10, page, 0));
    printf("the middle moves: %d\n", run(10, middle, 0));
    printf("one of the two: %d\n", run(10, beside, 0));
    printf("an animation somewhere: %d\n", run(10, row, 1));
    printf("rest: %d\n", run(10, nothing, 0));
    int32_t gap[4] = {80, 0, 220, 60}; printf("in the gap: %d\n", run(10, gap, 0));
    /* one turn of the page after a long rest: drawn at the next tick */
    uint64_t now = 900000000000ull; cvbl_drawn = now - 5000000000ull; cvbl_owed = 0;
    cvbl_look_at(&update); cvbl_undrawn(page, 0); printf("one turn: %d\n", cvbl_due(now + 4000000));
    cvbl_owed = 0; cvbl_drawn = now; cvbl_undrawn(row, 1); uint64_t late = cvbl_owed - now; cvbl_undrawn(page, 0); printf("the sooner one counts: %d %d\n", (int)(late / 1000000), (int)((cvbl_owed - now) / 1000000));
    for (int i = 0; i < 40; i++) place(i, 0x403, 1000, 1000, 1, 1);
    cvbl_drawn = cvbl_owed = 0; printf("more than are kept: %d\n", run(10, middle, 0)); none();
    cvbl_waits = 0; printf("a layout nobody read: %d %d\n", run(10, middle, 0), run(10, nothing, 0));
    return 0;
}
"""


def extract(text: str, start: str, end: str) -> str:
    at = text.index(start)
    return text[at : text.index(end, at)]


@unittest.skipUnless(CC, "no C compiler")
class UnwatchedPage(unittest.TestCase):
    def answers(self, header: str) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            (d / "dispatch").mkdir()
            (d / "dispatch/dispatch.h").write_text(DISPATCH)
            (d / "sw_backdrop_luma.h").write_text(
                header.replace("FL_ANCHOR(cvsc_vtable, qcBase)", "fl_test_no_vtable")
            )
            anchors = "#define fl_anchor_cvsc_vtable_23F77 0\nstatic const struct fl_anchor_row *fl_test_no_vtable;\n"
            include = '#include "sw_backdrop_luma.h"'
            (d / "t.c").write_text(HEAD.replace(include, anchors + include) + DRIVER)
            subprocess.run(
                [CC or "cc", "-std=gnu11", "-O1", "-Wall", "-Wno-unused-function"]
                + ["-Wno-unused-variable", "-I", tmp, "-o", str(d / "t"), str(d / "t.c")],
                check=True,
            )
            out = subprocess.run(
                [str(d / "t")], check=True, capture_output=True, text=True, timeout=60
            ).stdout
        return dict(line.split(": ") for line in out.splitlines())

    def test_a_change_behind_a_place_is_drawn_four_times_a_second_and_nothing_else(
        self,
    ) -> None:
        got = self.answers(HEADER.read_text())
        self.assertEqual(got["no place"], "0")
        self.assertEqual(got["a backdrop that does not ask"], "0")
        # every 0.25 s on a clock of 16.7 ms, the first at once and one after the last change
        self.assertTrue(36 <= int(got["the page moves"]) <= 41, got)
        self.assertEqual(got["the middle moves"], "0")
        self.assertTrue(36 <= int(got["one of the two"]) <= 41, got)
        self.assertEqual(got["in the gap"], "0")
        # QuartzCore's own animation does not say where: one a second, and one when it is over
        self.assertTrue(10 <= int(got["an animation somewhere"]) <= 11, got)
        self.assertEqual(got["rest"], "0")
        self.assertEqual(got["one turn"], "1")
        self.assertEqual(got["the sooner one counts"], "1000 250")
        # more places than are kept, or a build whose layout nobody read: any change, one a second
        self.assertTrue(10 <= int(got["more than are kept"]) <= 11, got)
        moves, rests = got["a layout nobody read"].split()
        self.assertTrue(10 <= int(moves) <= 11, got)
        self.assertEqual(rests, "0")

    def test_the_display_draws_what_is_owed_and_its_clock_wakes_for_it(self) -> None:
        text = OUTPUT.read_text()
        lines = [line.strip() for line in text.splitlines()]
        suppress = next(line for line in lines if line.startswith("BOOL suppress="))
        # (the last word: the first picture of the other screen of a phone that was folded is never suppressed)
        self.assertIn("&& demandQuiet && !owed && cvScreenShown();", suppress)
        self.assertIn("int owed=cvbl_due(nowNS());if(owed)cvbl_owed=0;", text)
        self.assertEqual(sum(line.startswith("if(cvbl_due(now))want=YES;") for line in lines), 1)
        # a sleeping clock wakes when it is due, and each drawn picture settles it
        delay = extract(text, "double cv_gca_pacing_next_delay_q(_Atomic int *quiet) {", "\n}\n")
        self.assertRegex(delay, re.escape("uint64_t o=cvbl_owed;if(o){"))
        self.assertIn("renderEndNS=nowNS();cvbl_drawn=renderEndNS;cvbl_owed=0;", text)
        # an undrawn tick says what it changed, once: one that was prepared, and one that only queried (test_unseen_motion)
        undrawn = extract(text, "    if(cvDemand.skipped) {", "Unobserved compositor update prepared without rasterization.")
        self.assertIn("cvbl_undrawn(ch,", undrawn)
        self.assertEqual(text.count("cvbl_undrawn("), 2)
        # only our own undrawn frame says where the places are
        raster = extract(text, "static int cvDemandRaster(", "\n}\n")
        self.assertIn("cvDemand.skipped=1;cvbl_look_at(update);", raster)
        self.assertLess(raster.index("atomic_load(&cvdmg.own)==update"), raster.index("cvbl_look_at"))


if __name__ == "__main__":
    unittest.main()
