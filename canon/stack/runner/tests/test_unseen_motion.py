"""A page that moves for good and that nobody looks at (runtime/arm-genuine-ca: cvunseen in genuine_ca_output.m, cvbl_pace in sw_backdrop_luma.h).

An app whose page beats on, also under another page, changes something at each of 60 ticks a second. For each of them the display host had QuartzCore
prepare every layer of the page, and four times a second it drew the whole picture to tell the app a brightness that it had. MEASURED: 0.24 to 0.47 of a
processor in the display host for a device that nobody watched. Now such a tick asks the damage query only, an update is prepared four times a second,
and the picture for the brightness is drawn whole once a second while it has nothing new to say, and between them only the rows of the status bar, or one
row on a page without it. What must not come back by that: a wait that sees no change, a picture without the last change, a bar that keeps the writing of
the page before, also when the page stops right after a picture of a few rows. Both rules' own C is compiled on the host; the wiring is read.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_page_brightness_unwatched as unwatched
from test_page_brightness_unwatched import extract
from test_sharp_picture_brightness import DISPATCH, FIXTURE, HEADER, OUTPUT

CC = shutil.which("cc")
MADE = unwatched.DRIVER[: unwatched.DRIVER.index("/* SECONDS of a page")]

UNSEEN = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
%s
static uint64_t now = 100000000000ull; static struct cvunseen st;
/* SECONDS of ticks: a commit at each EVERYth one, ALONE unless somebody asks. The ticks that only query, and those that prepare */
static void run(const char *name, int seconds, int every, int alone) {
    int query = 0, prepared = 0;
    for (int i = 0; i < 60 * seconds; i++, now += 16666667) {
        int damage = i %% every == 0;
        if (cvunseen_skip(&st, now, alone, damage)) { cvunseen_skipped(&st); query++; }
        else if (damage || cvunseen_due(&st, now)) { cvunseen_prepared(&st, now); prepared++; }
    }
    printf("%%s: %%d %%d\n", name, query, prepared);
}
int main(void) {
    printf("the first change: %%d\n", cvunseen_skip(&st, now, 1, 1));
    run("moves", 10, 1, 1); run("moves half as often", 10, 2, 1); run("somebody asks", 10, 1, 0);
    cvunseen_prepared(&st, now); now += 16666667;
    int query = cvunseen_skip(&st, now, 1, 1); cvunseen_skipped(&st); uint64_t at = now; int late = 0;
    while (!cvunseen_due(&st, now)) { now += 16666667; late++; }
    printf("the last change is prepared: %%d %%d\n", query, (int)((now - at) / 1000000)); cvunseen_prepared(&st, now);
    now += 60000000000ull; printf("then rests: %%d\n", cvunseen_due(&st, now)); printf("a change after a rest: %%d\n", cvunseen_skip(&st, now, 1, 1));
    return 0;
}
"""

PACE = r"""
static uint64_t now = 100000000000ull;
static const int32_t page[4] = {0, 13, 402, 861}, rest[4] = {0};
static int whole, strips, last; static int32_t rows[4];
/* ticks of a page that changes BOX with nobody looking; NEWS: each picture has another answer */
static void go(int ticks, const int32_t box[4], int news) {
    whole = strips = 0;
    for (int i = 0; i < ticks; i++, now += 16666667) {
        if (cvbl_due(now)) {
            cvbl_owed = 0; int strip = cvbl_strip(now, rows); if (news) cvbl_news = 1;
            cvbl_looked(now, 1, strip); cvbl_drawn = now; last = strip; if (strip) strips++; else whole++;
        }
        cvbl_look_at(&update); cvbl_undrawn(box, 0);
    }
}
/* The page beats and stops at each of 60 ticks: how often its last change came right after a picture of a few rows (STRIP the tick before), how often no
 * picture came after it, and the longest wait for one, in ms */
static void stops(const char *name) {
    int after = 0, none = 0, longest = 0;
    for (int stop = 0; stop < 60; stop++) {
        go(600 + stop, page, 0); after += last && now - cvbl_drawn < 20000000;
        cvbl_look_at(&update); cvbl_undrawn(page, 0); uint64_t changed = now; int seen = 0;
        for (int i = 0; i < 120 && !seen; i++, now += 16666667) if (cvbl_due(now)) seen = 1 + (int)((now - changed) / 1000000);
        if (!seen) none++; else if (seen > longest) longest = seen;
        cvbl_pace_new(); go(60, rest, 0);
    }
    printf("%s: %d %d %d\n", name, after, none, longest);
}
static void say(const char *name) { printf("%s: %d %d\n", name, whole, strips); }
int main(void) {
    static const int32_t at[2][4] = {{309, 14, 37, 37}, {55, 14, 37, 37}};
    cvbl_waits = 1; none(); place(0, 0x403, 37, 14, 37, 37); cvbl_sq.on = 1; cvbl_sq.n = 2; memcpy(cvbl_sq.at, at, sizeof at);
    go(120, page, 0); say("at first"); go(600, page, 0); say("beats on"); printf("rows: %d %d %d %d\n", rows[0], rows[1], rows[2], rows[3]);
    go(600, page, 1); say("each has news"); go(600, page, 0);
    cvbl_looked(now, 1, 1); cvbl_news = 1; cvbl_looked(now, 1, 1); printf("the page turned: %d\n", cvbl_strip(now, rows));
    go(600, page, 0); cvbl_looked(now, 0, 0); printf("somebody looked: %d\n", cvbl_strip(now, rows));
    go(600, page, 0); cvbl_looked(now, 1, 0); printf("a black answer waits: %d", cvbl_strip(now, rows)); cvbl_kept = 1; printf(" %d\n", cvbl_strip(now, rows)); cvbl_kept = 0;
    cvbl_pace_new(); printf("an input: %d\n", cvbl_strip(now, rows));
    stops("stops");
    cvbl_sq.n = 0; go(600, page, 0); go(600, page, 0); say("no squares"); printf("one row: %d %d %d %d\n", rows[0], rows[1], rows[2], rows[3]);
    stops("stops without squares"); go(60, rest, 0); go(600, rest, 0); say("then rests");
    cvbl_sq.on = 0; go(600, page, 0); say("another build"); cvbl_sq.on = 1;
    cvbl_waits = 0; go(600, page, 0); go(600, page, 0); say("places not known");
    return 0;
}
"""

ASKED = FIXTURE[: FIXTURE.index("int main(void)")]
NEWS = r"""
/* the app is told LUMA of one place at AT ms: was it news */
static int tells(uint64_t at, float luma) {
    static asked b; b = (asked){.invoke = invoke, .about = &about, .layer = 7, .client = 1};
    cvbl_done *d = calloc(1, sizeof *d); d->block = &b; d->luma = luma; d->cover = 1;
    cvbl_news = 0; cvbl_tell(&b, d, at * 1000000, 0); return cvbl_news;
}
int main(void) {
    cvbl_waits = cvbl_listed = 1;
    printf("news:"); printf(" %d", tells(1000, 1)); printf(" %d", tells(1250, 1)); printf(" %d", tells(1500, .98f)); printf(" %d", tells(1750, .975f));
    printf(" %d", tells(2000, 0)); printf(" %d", tells(2400, 0)); printf(" %d\n", tells(2650, 0));
    tells(3000, 1); printf("taken by the clock: %d", tells(3250, 0)); cvbl_look_again(3530000000ull); cvbl_look_again(3600000000ull); printf(" %d\n", tells(3700, 0));
    return 0;
}
"""


@unittest.skipUnless(CC, "no C compiler")
class UnseenMotion(unittest.TestCase):
    def ran(self, tmp: str, program: str, *flags: str) -> dict[str, str]:
        d = Path(tmp)
        (d / "t.c").write_text(program)
        subprocess.run(
            [CC or "cc", "-std=gnu11", "-O1", "-Wall", "-Wno-unused-function", "-Wno-unused-variable"]
            + [*flags, "-I", tmp, "-o", str(d / "t"), str(d / "t.c")],
            check=True,
        )
        out = subprocess.run([str(d / "t")], check=True, capture_output=True, text=True, timeout=60).stdout
        return dict(line.split(": ") for line in out.splitlines())

    def header(self, tmp: str, program: str) -> str:
        """PROGRAM, with the header beside it as test_sharp_picture_brightness compiles it"""
        d = Path(tmp)
        (d / "dispatch").mkdir()
        (d / "dispatch/dispatch.h").write_text(DISPATCH)
        (d / "sw_backdrop_luma.h").write_text(
            HEADER.read_text().replace("FL_ANCHOR(cvsc_vtable, qcBase)", "fl_test_no_vtable")
        )
        anchors = "#define fl_anchor_cvsc_vtable_23F77 0\nstatic const struct fl_anchor_row *fl_test_no_vtable;\n"
        include = '#include "sw_backdrop_luma.h"'
        return program.replace(include, anchors + include)

    def test_a_tick_that_nobody_looks_at_only_queries(self) -> None:
        region = extract(OUTPUT.read_text(), "/* cvunseen-begin", "/* cvunseen-end */")
        with tempfile.TemporaryDirectory() as tmp:
            got = self.ran(tmp, UNSEEN % region)
        self.assertEqual(got["the first change"], "0")
        query, prepared = map(int, got["moves"].split())
        self.assertEqual(query + prepared, 600)
        self.assertTrue(36 <= prepared <= 41, got)   # before: 600
        self.assertLessEqual(int(got["moves half as often"].split()[1]), 41)
        self.assertEqual(got["somebody asks"], "0 600")
        query, late = map(int, got["the last change is prepared"].split())
        self.assertTrue(query == 1 and late <= 260, got)
        self.assertEqual((got["then rests"], got["a change after a rest"]), ("0", "0"))

    def test_a_picture_for_the_brightness_is_whole_once_a_second_while_it_has_no_news(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            got = self.ran(tmp, self.header(tmp, unwatched.HEAD + MADE + PACE))
        both = {k: [int(x) for x in v.split()] for k, v in got.items()}
        self.assertEqual(both["at first"][1], 0)   # two seconds as before
        whole, strips = both["beats on"]
        self.assertTrue(9 <= whole <= 12 and 36 <= whole + strips <= 41, got)   # 10 s; before: 38 whole ones
        self.assertEqual(both["rows"], [55, 14, 291, 37])
        self.assertTrue(36 <= both["each has news"][0] and both["each has news"][1] <= 1, got)
        self.assertEqual(got["the page turned"], "0")
        self.assertEqual(got["somebody looked"], "0")
        self.assertEqual(got["a black answer waits"], "1 0")
        self.assertEqual(got["an input"], "0")
        # a page without a status bar is no dearer: the places are measured whatever rows are drawn
        whole, strips = both["no squares"]
        self.assertTrue(9 <= whole <= 12 and 36 <= whole + strips <= 41, got)
        self.assertEqual(got["one row"], "0 0 1 1")
        self.assertEqual(got["then rests"], "0 0")
        # a build whose squares or places nobody read has every picture whole
        self.assertTrue(both["another build"][0] >= 36 and not both["another build"][1], got)
        self.assertTrue(both["places not known"][0] >= 9 and not both["places not known"][1], got)
        # the last change of a page that stops, also right after a picture of a few rows: a picture comes for it, and as soon as for any other
        for name in ("stops", "stops without squares"):
            after, none, longest = both[name]
            self.assertGreaterEqual(after, 2, got)   # the case is among the 60
            self.assertTrue(none == 0 and longest <= 260, got)

    def test_an_answer_that_the_app_has_is_no_news(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            got = self.ran(tmp, self.header(tmp, ASKED + NEWS))
        # a new place; the same; a step darker; less than a step; black, which is kept; black still, said now; the same again
        self.assertEqual(got["news"], "1 0 1 0 1 1 0", got)
        self.assertEqual(got["taken by the clock"], "1 0")   # kept again, then said by the clock: the next one is what the app has

    def test_the_display_host_only_queries_when_nothing_else_asks(self) -> None:
        text = OUTPUT.read_text()
        tick = extract(text, "- (BOOL)unseenTick:", "\n}\n")
        alone = extract(tick, "int alone=", ";\n")
        for asks in (
            "!asked", "_previous", "!(cvclk.next<1e300)", "!cvdmg.settleFull", "!cvdmg.glassAnim", "!cvGlassRedraw.pending", "now>=cvInputUntilNS",
            "!cvbl_kept", "!cvbl_due(now)", "!cvst.active", "!cvstep_rendering()", "!cvNativeRequested()", "!cvNativeRecording()", "!cvDemandPending()",
        ):
            self.assertIn(asks, alone)
        self.assertIn("|| !cvDemandSuppressed())return NO;", tick)
        # an animation of QuartzCore's own is prepared at each tick, from the same baseline
        refused, moved = tick.index("if(!ok || cvdmg.lastAnim){cvdmg.animTail=tail;return NO;}"), tick.index("cvdmg.prev=seed;")
        self.assertLess(refused, moved)
        # every wait of the host reads the record; the next drawn picture has what this tick changed; the app's places are told
        for kept in ("cvact_publish(", "cvdmg_rect_union(cvdmg.undrawn,box)", "cvdmg_rect_union(cvUnseen.box,box)", "cvbl_undrawn(box,0)", "cvbl_turn(now,box,0,1)"):
            self.assertLess(moved, tick.index(kept))
        wants = extract(text, "- (BOOL)pacingWantsFrame {", "\n}\n")
        self.assertLess(wants.index("if(cvDemandPending())want=YES;"), wants.index("[self unseenTick:"))
        self.assertIn("if(unseen){want=NO;_pcSeedHash=h;_pcRestEqual=NO;}", wants)
        self.assertIn("if(cvunseen_due(&cvUnseen,now))want=YES;", wants)
        self.assertIn("!cvUnseen.owed && !cvbl_kept", wants)   # the clock does not sleep on it
        self.assertIn("if(now<cvInputUntilNS)cvbl_pace_new();", wants)

    def test_a_picture_of_the_rows_alone_keeps_the_rest_for_the_next_one(self) -> None:
        text = OUTPUT.read_text()
        # the places are measured in it because they are in its update's own damage: a strip takes nothing out of what QuartzCore draws, only out of what is kept
        island = extract(text, "static void cvdmg_union(", "\n}\n")
        self.assertEqual(island.count("cvdmg.strip"), 1)
        self.assertLess(island.index("cvdmg.strip"), island.index("cvdmg.invalidate("))
        render = text[text.index("int32_t rows[4];int strip=owed && demandQuiet && dmgOk && !cvDemand.refresh") :]
        self.assertIn("if(strip){cvdmg_rect_union(cvdmg.undrawn,dmgBox);memcpy(dmgBox,rows,sizeof(dmgBox));}", render)
        self.assertIn("if(strip)cvdmg_rect_union(cvdmg.undrawn,cvdmg.prePB);", render)
        # what its own update changed besides is not kept either, unless an animation runs: that one is whole
        self.assertIn("if(!cvdmg.strip || cvdmg.preAnim)cvdmg_rect_union(k,pb);", text)
        # after the picture before it gave back what it kept, before the clip is cut
        self.assertLess(text.index("memset(cvdmg.undrawn,0,sizeof(cvdmg.undrawn));}"), text.index("cvdmg.strip=strip;"))
        self.assertLess(text.index("cvdmg.strip=strip;"), text.index("int clip=cvdmg.mode"))


if __name__ == "__main__":
    unittest.main()
