"""The status bar asks how bright the page is with two squares that show nothing (runtime/arm-genuine-ca/sw_backdrop_luma.h, cvbl_gate).

With them in a picture QuartzCore draws all of it into a surface of its own and copies it over, and the app hears of every picture: a watched page that
scrolls cost 0.13 of a processor more. Now they are in a drawn picture only when the page changed behind them and 0.25 s went by. What must not come
back by that: a page that stops, or turns between two of them, whose bar keeps the writing of the page before.
The header is compiled on the host with the stand-ins of test_page_brightness_unwatched, and asked as the display host asks it, with made-up layers that
have the layout of iOS 26.5.
"""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import test_page_brightness_unwatched as unwatched
from test_page_brightness_unwatched import extract
from test_sharp_picture_brightness import DISPATCH, HEADER, OUTPUT

CC = shutil.which("cc")
MADE = unwatched.DRIVER[: unwatched.DRIVER.index("/* SECONDS of a page")]

DRIVER = r"""
static struct { uint64_t w[8]; } bars, apps;   /* two contexts, their ids at +0x10 */
static int ours(uint32_t client) { return client == 9; }
static struct { uint64_t zero, size; } about = {0, 0x48};
static struct { uint8_t b[0x48]; } blocks[40];
static const void *object[40];
/* the square I: a tracked backdrop (FLAGS as in the running app) of CLIENT's, at X, with its layer's id */
static void square(int i, uint32_t flags, int x, int bar) {
    uint32_t id = 9, other = 1; memcpy((char *)&bars + 0x10, &id, 4); memcpy((char *)&apps + 0x10, &other, 4);
    static uint64_t objects[40][0x100 / 8];
    place(i, flags, x, 14, 37, 37);
    uint64_t layer = 70 + (uint64_t)i; uint32_t client = bar ? 9 : 1;
    put(data[i], 0, objects[i]); object[i] = objects[i]; memcpy((char *)objects[i] + 0xc, &flags, 4); memcpy((char *)objects[i] + 0x10, &layer, 8);
    put(objects[i], 0x88, &states[i]); put(&states[i], 0x10, bar ? (void *)&bars : (void *)&apps);
    memset(&blocks[i], 0, sizeof blocks[i]); put(&blocks[i], 0x18, &about); memcpy(blocks[i].b + 0x20, &layer, 8); memcpy(blocks[i].b + 0x40, &client, 4);
}
static int silent_now(int i) { const void *s = cvbl_gate(object[i]); if (s && s != &states[i]) printf("wrong state: 1\n"); return !s; }   /* no state: no part of the picture */
static uint64_t now = 100000000000ull; static int pictures, with, answers, refuses;
/* one tick as renderReservedRoot does it: BOX changed (ANYWHERE: an animation), PRE came in while it was prepared. Is a picture drawn, and are the squares in it */
static int tick(const int32_t box[4], const int32_t pre[4], int anywhere, int watched) {
    int owed = cvbl_due(now), undrawn = !watched && !owed, in = 0; if (owed) cvbl_owed = 0;
    if (!owed && !anywhere && box[2] <= 0 && !cvbl_kept) { now += 16666667; return 0; }   /* the clock wakes for a change or for what is owed */
    int due = cvbl_turn(now, box, anywhere, undrawn), empty = box[2] <= 0 && !due;
    now += 16666667;
    if (!undrawn && empty) return 0;   /* nothing to draw */
    cvbl_shut = cvbl_sq.out;
    for (int i = 0; i < 2; i++) if (!silent_now(i)) in++;
    if (undrawn) { cvbl_look_at(&update); cvbl_look_at_bar(&update); } else if (in) cvbl_look_at_bar(&update);
    if (in && !undrawn && !refuses) for (int i = 0; i < 2; i++) if (!silent_now(i)) { cvbl_measured(&blocks[i]); answers++; }
    cvbl_shut = 0;
    if (undrawn) { cvbl_undrawn(box, anywhere); cvbl_turned(pre, 0, 1); return 0; }
    cvbl_drawn = now; cvbl_owed = 0; cvbl_turned(pre, 0, 0); pictures++; with += in == 2;
    return 1 + (in == 2);
}
/* the same with a QuartzCore that comes only to what the picture is drawn for, whole rows from the top down to the change (cvdmg_union): a square
     * below it is not looked for, not listed and not measured */
static int hidden, at_y[2] = {14, 14};
static int near_only(const int32_t box[4]) {
    int owed = cvbl_due(now), heard = 0; if (owed) cvbl_owed = 0;
    if (!owed && box[2] <= 0 && !cvbl_kept) { now += 16666667; return 0; }
    int due = cvbl_turn(now, box, 0, 0), y1 = box[2] > 0 ? box[1] + box[3] : 0, in[2];
    if (due) for (int i = 0; i < cvbl_sq.n; i++) {
        const int32_t *p = cvbl_sq.at[i]; if (p[1] + p[3] > y1) y1 = p[1] + p[3];
    }
    now += 16666667; if (!y1) return 0;
    cvbl_shut = cvbl_sq.out; none();
    for (int i = 0, k = 0; i < 2; i++) {
        int32_t r[4] = {37, at_y[i], 37, 37}; memcpy((char *)&states[i] + 0x50, r, sizeof r);
        in[i] = !hidden && at_y[i] < y1 && !silent_now(i);
        if (in[i]) { k++; put(entries[i], 0, 0); if (k == 1) put(&update, 0x230, entries[i]); else put(entries[0], 0, entries[i]); }
    }
    cvbl_look_at_bar(&update); for (int i = 0; i < 2; i++) if (in[i]) { cvbl_measured(&blocks[i]); heard |= 1 << i; }
    cvbl_shut = 0; cvbl_drawn = now; cvbl_owed = 0; cvbl_turned((const int32_t[4]){0}, 0, 0);
    return heard;
}
static const int32_t row[4] = {0, 0, 402, 1};
static int heard_in(int ticks) { static const int32_t none_[4] = {0}; int heard = 0; while (ticks--) heard |= near_only(none_); return heard; }
static const int32_t page[4] = {0, 0, 402, 874}, middle[4] = {180, 400, 40, 40}, rest[4] = {0};
static void run(const char *name, int ticks, const int32_t box[4], int anywhere, int watched) {
    pictures = with = answers = 0;
    for (int i = 0; i < ticks; i++) tick(box, rest, anywhere, watched);
    int moving = pictures, asked = with; pictures = with = 0;
    for (int i = 0; i < 600; i++) tick(rest, rest, 0, watched);
    printf("%s: %d %d then %d %d\n", name, moving, asked, pictures, with);
}
int main(void) {
    cvbl_waits = 1; cvbl_bar = ours;
    none(); square(0, 0x80403, 37, 1); square(1, 0x80403, 308, 1);
    cvbl_shut = 1; printf("not patched: %d\n", cvbl_turn(now, page, 0, 0)); cvbl_shut = 0;
    cvbl_sq.on = 1;
    printf("the first picture: %d\n", tick(page, rest, 0, 1));
    run("scrolls watched", 605, page, 0, 1);
    run("scrolls unseen", 600, page, 0, 0);
    run("the middle moves", 600, middle, 0, 1);
    run("an animation somewhere", 600, middle, 1, 1);
    int late = 0; tick(page, rest, 0, 1); for (int i = 0; i < 4; i++) tick(page, rest, 0, 1);   /* it stops 4 pictures after they were in */
    while (tick(rest, rest, 0, 1) != 2) late++;
    printf("after the last move: %d ms\n", (int)((late + 5) * 16.67));
    for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    printf("a page that turns: %d\n", tick(page, rest, 0, 1));
    for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    tick(middle, page, 0, 1); printf("turns while it is prepared: %d\n", tick(rest, rest, 0, 1));
    for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    tick(page, rest, 0, 1); cvbl_kept = 1; printf("a black answer is kept: %d\n", tick(page, rest, 0, 1)); cvbl_kept = 0;
    for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    tick(page, rest, 0, 1); cvbl_kept = 1; for (int i = 0; i < 15; i++) tick(rest, rest, 0, 1);
    int again = tick(middle, rest, 0, 1); cvbl_kept = 0; for (int i = 0; i < 9; i++) tick(rest, rest, 0, 1);
    printf("looked at again, then it turns: %d %d\n", again, tick(page, rest, 0, 1));
    for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    refuses = 1; run("QuartzCore says not yet", 1, page, 0, 1); refuses = 0;
    /* the page turns too soon after the last answer, a row above the squares is drawn after it, and then it rests */
    near_only(page); heard_in(60); near_only(page); near_only(page); near_only(row); printf("turned, and then the top row: %d\n", heard_in(120));
    /* the bar was hidden, comes back in one picture soon after another, and then it rests; the same, and the page turns once more */
    hidden = 1; near_only(page); heard_in(60); near_only(page); hidden = 0; int back = near_only(page); printf("the bar comes back: %d\n", back | heard_in(120));
    hidden = 1; near_only(page); heard_in(60); near_only(page); hidden = 0; near_only(page); near_only(page); printf("and the page turns once more: %d\n", heard_in(120));
    /* the screen is turned in one step soon after an answer, and then it rests: the trailing square is far down */
    near_only(page); heard_in(60); near_only(page); at_y[1] = 800; near_only(page); printf("the bar moved: %d\n", heard_in(120));
    pictures = 0; for (int i = 0; i < 600; i++) pictures += near_only(rest) != 0; printf("and then rests: %d\n", pictures); at_y[1] = 14; near_only(page); heard_in(60);
    /* the app says itself how its bar looks (the squares do not ask), and then no longer: they are asked for in the next picture, wherever it is */
    tick(page, rest, 0, 1); for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    { uint32_t off = 0x80003, on = 0x80403; for (int i = 0; i < 2; i++) memcpy((char *)object[i] + 0xc, &off, 4);
      silent_now(0); silent_now(1); for (int i = 0; i < 2; i++) memcpy((char *)object[i] + 0xc, &on, 4); }
    cvbl_shut = 1; printf("asked for again: %d %d\n", silent_now(0), silent_now(1)); cvbl_shut = 0;
    square(0, 0x80403, 37, 1); square(1, 0x80403, 308, 1); tick(page, rest, 0, 1); for (int i = 0; i < 60; i++) tick(rest, rest, 0, 1);
    /* what the gate lets through while the squares stay out */
    square(2, 0x80403, 100, 0); square(3, 0x403, 100, 1); square(4, 0x80403, 200, 1);
    cvbl_shut = 1; printf("stay out: %d %d, glass of the app %d, one that shows %d, a new one %d\n", silent_now(0), silent_now(1), silent_now(2), silent_now(3), silent_now(4));
    cvbl_measured(&blocks[4]); printf("the new one once measured: %d\n", silent_now(4)); cvbl_shut = 0;
    cvbl_hold = 1; printf("a sharp picture: %d %d %d\n", silent_now(0), silent_now(2), silent_now(4));
    cvbl_sq.n = 2; none(); cvbl_look_at_bar(&update); printf("places after it: %d\n", cvbl_sq.n); cvbl_hold = 0;
    printf("else: %d %d\n", silent_now(0), silent_now(4));
    /* the bar goes: nothing is owed for what is behind it */
    none(); cvbl_look_at_bar(&update); cvbl_owed = 0; cvbl_sq.left = 0; cvbl_sq.out = 1; cvbl_turned(page, 0, 0); printf("no bar: %d\n", cvbl_owed != 0);
    return 0;
}
"""


@unittest.skipUnless(CC, "no C compiler")
class BarSquares(unittest.TestCase):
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
            (d / "t.c").write_text(unwatched.HEAD.replace(include, anchors + include) + MADE + DRIVER)
            subprocess.run(
                [CC or "cc", "-std=gnu11", "-O1", "-Wall", "-Wno-unused-function"]
                + ["-Wno-unused-variable", "-I", tmp, "-o", str(d / "t"), str(d / "t.c")],
                check=True,
            )
            out = subprocess.run(
                [str(d / "t")], check=True, capture_output=True, text=True, timeout=60
            ).stdout
        return dict(line.split(": ", 1) for line in out.splitlines())

    def test_the_squares_are_in_four_pictures_a_second_and_in_the_last_one(self) -> None:
        got = self.answers(HEADER.read_text())
        self.assertEqual(got["not patched"], "0")
        self.assertEqual(got["the first picture"], "2")   # 2: drawn, with both squares in it

        def counts(name: str) -> list[int]:
            return [int(x) for x in got[name].replace("then ", "").split()]

        drawn, asked, after, last = counts("scrolls watched")
        self.assertEqual(drawn, 605)
        self.assertTrue(36 <= asked <= 41, got)   # 10 s; before, 605 of 605
        self.assertEqual((after, last), (1, 1))   # it stopped between two of them: one more, and then it rests
        drawn, asked, after, last = counts("scrolls unseen")
        self.assertTrue(36 <= drawn <= 41 and asked == drawn, got)
        self.assertLessEqual(after, 1)
        # nothing changed behind them: never in it, and nothing is owed
        self.assertEqual(counts("the middle moves"), [600, 0, 0, 0])
        self.assertTrue(36 <= counts("an animation somewhere")[1] <= 41, got)

    def test_a_page_that_stops_or_turns_is_heard_of_in_time(self) -> None:
        got = self.answers(HEADER.read_text())
        self.assertLessEqual(int(got["after the last move"].split()[0]), 300)
        self.assertEqual(got["a page that turns"], "2")   # after a rest: in the very picture that shows it
        self.assertEqual(got["turns while it is prepared"], "2")   # in the next one
        self.assertEqual(got["a black answer is kept"], "2")   # it can be taken back at once, not 0.25 s later
        # black, looked at again after 0.26 s, white 0.17 s later: that is 0.43 s after the last change, not too soon
        self.assertEqual(got["looked at again, then it turns"], "2 2")
        # QuartzCore can refuse an answer: asked for again, but not for ever
        self.assertEqual(got["QuartzCore says not yet"], "1 1 then 2 2")

    def test_no_turn_is_lost_when_quartzcore_comes_only_to_what_is_drawn(self) -> None:
        got = self.answers(HEADER.read_text())
        # 3: both squares were measured after the last change
        self.assertEqual(got["turned, and then the top row"], "3")
        self.assertEqual(got["the bar comes back"], "3")
        self.assertEqual(got["and the page turns once more"], "3")
        self.assertEqual(got["the bar moved"], "3")
        self.assertEqual(got["and then rests"], "0")
        self.assertEqual(got["asked for again"], "0 0")

    def test_only_squares_that_were_measured_and_only_the_bars_stay_out(self) -> None:
        got = self.answers(HEADER.read_text())
        self.assertEqual(got["stay out"], "1 1, glass of the app 0, one that shows 0, a new one 0")
        self.assertEqual(got["the new one once measured"], "1")
        self.assertEqual(got["a sharp picture"], "1 0 1")
        self.assertEqual(got["places after it"], "2")
        self.assertEqual(got["else"], "0 0")
        self.assertEqual(got["no bar"], "0")

    def test_the_display_host_asks_for_each_picture(self) -> None:
        text = OUTPUT.read_text()
        self.assertIn("cvdmg_island(base,0x12c788,0xf9404419u,(void *)cvBarGate)", text)   # ldr x25, [x0, #0x88]
        gate = extract(text, "static __attribute__((naked)) void cvBarGate(void) {", "\n}\n")
        # every register that a call may change is put back, and x25 is the answer
        for i in range(0, 18, 2):
            self.assertEqual(gate.count("p x%d, x%d, [sp" % (i, i + 1)), 2, i)
        for i in [*range(0, 8, 2), *range(16, 32, 2)]:
            self.assertEqual(gate.count("p q%d, q%d, [sp" % (i, i + 1)), 2, i)
        self.assertLess(gate.index("bl _cvbl_gate\\n mov x25, x0"), gate.index("ldp"))
        self.assertIn("if(byPlace && cvDemand.installed && cvdmg.mode)cvBarGateInstall(_base);", text)
        # they are out while our own picture is drawn, never while the change is looked for
        self.assertEqual(text.count("cvbl_shut="), 2)
        at, shut, open_ = text.index("BOOL drawn=!testFail"), text.index("cvbl_shut=cvbl_sq.out;"), text.index("cvbl_shut=0;")
        self.assertTrue(text.index("dmgOk=cvdmg_collect(") < text.index("int barDue=cvbl_turn(") < shut < at < open_)
        self.assertLess(open_, text.index("cvbl_turned("))
        # a picture that is owed to them is drawn where they are, also when nothing else changed, and never held back
        self.assertIn("if(barDue)for(int i=0;i<cvbl_sq.n;i++){cvdmg_rect_union(dmgBox,cvbl_sq.at[i]);", text)
        self.assertIn("!cvclk.due && !barDue &&", text)
        # a take that steps its frames is the same each time: they are in each of its pictures
        step = text.index("if(cvstep_rendering())cvbl_sq.out=0;")
        self.assertTrue(text.index("int barDue=cvbl_turn(") < step < shut)
        self.assertEqual(text.count("cvbl_turned("), 2)

    def test_the_display_host_says_what_each_picture_was(self) -> None:
        text = OUTPUT.read_text()
        # where the squares are: from a picture that nobody sees, and from each of our own that is drawn
        self.assertIn("cvDemand.skipped=1;cvbl_look_at(update);", text)
        self.assertIn("\n        cvbl_look_at_bar(update);\n        return 1;", text)
        self.assertIn("if(atomic_load(&cvdmg.own)==update)cvbl_look_at_bar(update);", text)
        # what only the heartbeat drove is no change
        self.assertIn("int barDue=cvbl_turn(nowNS(),idle?still:dmgBox,!dmgOk || cvdmg.lastAnim,suppress);", text)
        end = "(cvdmg.preValid && !idle?cvdmg.prePB:still,cvdmg.preValid && cvdmg.preAnim,"
        undrawn = extract(text, "    if(cvDemand.skipped) {\n", "\n        return nil;\n")
        self.assertIn("cvbl_turned" + end + "1);", undrawn)
        self.assertIn("cvbl_drawn=renderEndNS;cvbl_owed=0;\n    cvbl_turned" + end + "0);", text)
        # only a square that was measured may stay out, so each measurement is noted
        calculate = extract(HEADER.read_text(), "static int cvbl_calculate(", "\n}\n")
        self.assertLess(calculate.index("cvbl_measured(block);"), calculate.index("cvbl_tell(block, d, cvbl_now(), 0);"))


if __name__ == "__main__":
    unittest.main()
