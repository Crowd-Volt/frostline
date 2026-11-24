"""Render on demand (active-density r7): the demand page the host writes and DisplayHost's decision.

The decision's C (region fldemand-page of runtime/arm-genuine-ca/genuine_ca_output.m) is compiled by the host's C compiler and fed
pages written by frostline_demand (the CLI) and by run.py's demand_page_init (the runner)."""

import contextlib
import importlib.util
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_demand as D  # noqa: E402

REPO = Path(__file__).resolve().parents[4]
SOURCE = REPO / "runtime/arm-genuine-ca/genuine_ca_output.m"
RUNNER = REPO / "runtime/demoapp-launch/run.py"
CC = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
S = 1_000_000_000

HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
#include <string.h>
#include <fcntl.h>
#include <unistd.h>
#include <sys/stat.h>
#include <sys/types.h>
%s
int main(void) {
    struct fldemandstate st; memset(&st, 0, sizeof st);
    struct fldemandsrc src = { .fd = -1 }; struct fldemandpage buf;
    char line[512]; static uint64_t page[512];
    while (fgets(line, sizeof line, stdin)) {
        unsigned long long now; char op[16]; char hex[200];
        if (sscanf(line, "%%15s %%llu %%199s", op, &now, hex) != 3) return 2;
        if (!strncmp(op, "fowedm", 6)) {   /* pacingWantsFrame's question: fowedm1 demand mode, fowedm0 a launch that draws every tick */
            printf("%%d\n", fldemand_owed_mode(op[6] == '1', &st, &src, hex, now)); fflush(stdout); continue; }
        if (!strcmp(op, "fowed")) { printf("%%d\n", fldemand_owed(&st, &src, hex, now)); fflush(stdout); continue; }
        if (!strcmp(op, "fskip0") || !strcmp(op, "fskip1")) {   /* DisplayHost's per-render decision: installed or a launch that draws every tick */
            int fd = fldemand_open(&src, hex, now);
            printf("%%d\n", fldemand_skip(op[5] == '1', &st, fldemand_load(fd, &buf), now)); fflush(stdout); continue;
        }
        if (!strcmp(op, "fdecide") || !strcmp(op, "fpending")) {   /* the page is a FILE: opened, re-checked and read as DisplayHost does */
            if (op[1] == 'd') { int fd = fldemand_open(&src, hex, now); const struct fldemandpage *pg = fldemand_load(fd, &buf);
                                printf("%%d %%d\n", fd >= 0, fldemand_decide(&st, pg, now)); }
            else printf("%%d\n", fldemand_pending(&st, fldemand_load(src.fd, &buf)));
            fflush(stdout); continue;
        }
        memset(page, 0, sizeof page);
        for (size_t i = 0; hex[2*i] && hex[2*i+1]; i++) { unsigned v; sscanf(hex + 2*i, "%%2x", &v); ((unsigned char *)page)[i] = (unsigned char)v; }
        const struct fldemandpage *pg = strcmp(hex, "none") ? (const struct fldemandpage *)page : NULL;
        if (!strcmp(op, "decide")) printf("%%d\n", fldemand_decide(&st, pg, now));
        else if (!strcmp(op, "pending")) printf("%%d\n", fldemand_pending(&st, pg));
        else if (!strcmp(op, "served")) { fldemand_served(&st); printf("%%llu\n", (unsigned long long)st.served); }
        fflush(stdout);
    }
    return 0;
}
"""


def region() -> str:
    text = SOURCE.read_text()
    return text[
        text.index("/* fldemand-page-begin */") : text.index("/* fldemand-page-end */")
    ]


@unittest.skipUnless(CC, "no C compiler")
class Decision(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp()
        src = Path(cls.tmp) / "d.c"
        src.write_text(HARNESS % region())
        cls.exe = Path(cls.tmp) / "d"
        assert CC is not None
        subprocess.run(
            [CC, "-O1", "-Wall", "-Werror", "-o", str(cls.exe), str(src)], check=True
        )

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self) -> None:
        self.p = subprocess.Popen(
            [str(self.exe)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True
        )

    def tearDown(self) -> None:
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.close()
        self.p.wait()
        self.p.stdout.close()

    def ask(self, op: str, now: int, page: bytes | None) -> int:
        assert self.p.stdin is not None and self.p.stdout is not None
        self.p.stdin.write(f"{op} {now} {page.hex() if page is not None else 'none'}\n")
        self.p.stdin.flush()
        return int(self.p.stdout.readline())

    def test_no_page_renders_every_tick(self) -> None:
        self.assertEqual(self.ask("decide", S, None), 1)

    def test_an_idle_page_draws_nothing_after_the_first_look(self) -> None:
        page = D.page_bytes()
        self.assertEqual(self.ask("decide", S, page), 0)
        self.assertEqual(self.ask("decide", 9 * S, page), 0)

    def test_the_runners_fresh_page_is_the_same_bytes(self) -> None:
        spec = importlib.util.spec_from_file_location("flrun_demand", RUNNER)
        text = RUNNER.read_text()
        start, end = (
            text.index("DEMAND_PAGE, DEMAND_MAGIC"),
            text.index("def standby_reset_frames"),
        )
        assert spec is not None
        ns: dict[str, Any] = {"struct": __import__("struct"), "os": os, "Path": Path}
        exec(compile(text[start:end], str(spec.origin), "exec"), ns)
        with tempfile.TemporaryDirectory() as d:
            ns["demand_page_init"](d)
            raw = (Path(d) / D.PAGE).read_bytes()
        self.assertEqual(len(raw), 4096)
        self.assertEqual(raw[: D.HEAD.size], D.page_bytes())

    def test_a_request_renders_once_and_is_served(self) -> None:
        self.assertEqual(self.ask("decide", S, D.page_bytes()), 0)
        asked = D.page_bytes(want=1)
        self.assertEqual(self.ask("pending", S, asked), 1)
        self.assertEqual(self.ask("decide", S + 1, asked), 1)
        self.assertEqual(self.ask("served", S + 2, asked), 1)
        self.assertEqual(self.ask("pending", S + 3, asked), 0)
        self.assertEqual(self.ask("decide", S + 4, asked), 0)

    def test_a_lease_draws_while_it_beats_and_stops_two_seconds_after(self) -> None:
        self.assertEqual(self.ask("decide", S, D.page_bytes()), 0)
        self.assertEqual(self.ask("pending", S, D.page_bytes(beat=1)), 1)
        self.assertEqual(self.ask("decide", S, D.page_bytes(beat=1)), 1)
        self.assertEqual(self.ask("decide", 2 * S, D.page_bytes(beat=1)), 1)
        self.assertEqual(self.ask("decide", 3 * S + 1, D.page_bytes(beat=1)), 0)
        self.assertEqual(self.ask("decide", 4 * S, D.page_bytes(beat=2)), 1)

    def test_a_released_lease_stops_drawing_at_once(self) -> None:
        # r8: a tap's pixel lease lets go (beat 0) when its settle ends: nothing is drawn for the two seconds after the last beat
        self.assertEqual(self.ask("decide", S, D.page_bytes()), 0)
        self.assertEqual(self.ask("decide", S + 1, D.page_bytes(beat=1)), 1)
        self.assertEqual(self.ask("decide", S + 2, D.page_bytes(beat=2)), 1)
        self.assertEqual(self.ask("decide", S + 3, D.page_bytes(beat=0)), 0)  # released
        self.assertEqual(self.ask("decide", S + 4, D.page_bytes(beat=0)), 0)
        self.assertEqual(
            self.ask("decide", 2 * S, D.page_bytes(beat=1)), 1
        )  # a new holder draws again

    def test_a_torn_or_foreign_record_is_never_believed(self) -> None:
        self.assertEqual(self.ask("decide", S, D.page_bytes()), 0)
        torn = bytearray(D.page_bytes(want=5))
        torn[8] ^= 1  # want changed under the check word
        self.assertEqual(self.ask("pending", S, bytes(torn)), 0)
        self.assertEqual(
            self.ask("decide", S, bytes(torn)), 0
        )  # the last coherent record stays in force
        foreign = bytearray(D.page_bytes(want=5))
        foreign[0] ^= 0xFF
        self.assertEqual(self.ask("decide", S, bytes(foreign)), 0)

    def test_nothing_coherent_yet_renders(self) -> None:
        torn = bytearray(D.page_bytes(want=1))
        torn[16] ^= 1
        self.assertEqual(self.ask("decide", S, bytes(torn)), 1)


class HeartbeatNoop(unittest.TestCase):
    """r7 lab (parity2, Bark): QuartzCore re-reports the same no-op damage box on every 1 s heartbeat. An undrawn heartbeat must
    not advance the activity count, or every signal-only wait sees a screen that changes once a second."""

    def setUp(self) -> None:
        self.text = SOURCE.read_text()

    def test_the_pacing_tick_marks_a_tick_no_change_signal_drove(self) -> None:
        start = self.text.index("- (BOOL)pacingWantsFrame {")
        body = self.text[start : self.text.index("- (void)pacingRendered:", start)]
        line = body[
            body.index("cvActNoSignal=") : body.index(";", body.index("cvActNoSignal="))
        ]
        for signal in (
            "!damage",
            "!broke",
            "!glassRedraw",
            "_pcSettle<=0",
            "now>=cvInputUntilNS",
            "cvBoostUntilNS",
            "!cvclk.due",
            "!cvstep_rendering()",
            "!cvNativeRequested()",
            "!cvNRecOn",
            "cvdmg.carry[2]>0",
            "cvdmg.glassAnim",
        ):
            self.assertIn(signal, line)
        self.assertNotIn(
            "cvDemandPending", line
        )  # a pixel request draws the tree; it is not a screen change
        self.assertLess(
            body.index("if(cvDemandPending())want=YES;"), body.index("cvActNoSignal=")
        )

    def test_the_render_consumes_the_mark_and_skips_the_no_op_box(self) -> None:
        start = self.text.index("- (NSDictionary *)renderReservedRoot:")
        body = self.text[start : self.text.index("- (BOOL)pacingWantsFrame {")]
        consume = body.index("int noSignal=cvActNoSignal;cvActNoSignal=0;")
        publish = body.index(
            "cvact_publish((uint32_t)_width,(uint32_t)_height,dmgOk?dmgBox:full"
        )
        self.assertLess(consume, publish)
        gate = body[body.rindex("if(", 0, publish) : publish]
        self.assertIn(
            "!(noSignal && dmgOk && !cvdmg.lastAnim)", gate
        )  # a running animation still counts (whole frame)
        skipped = body[body.index("if(cvDemand.skipped) {") :]
        self.assertIn(
            "if(noSignal && dmgOk && !cvdmg.lastAnim)_pcRestEqual=YES;",
            skipped[: skipped.index("fail(error")],
        )
        # a pending glass redraw ends only with a full render; the next drawn frame is full (refresh), so an undrawn tick ends it
        self.assertIn(
            "cvGlassRedrawDone(_pcFullRender);_pcFullRender=NO;",
            skipped[: skipped.index("fail(error")],
        )


class HostSide(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.fr = Path(self.tmp.name)
        (self.fr / D.PAGE).write_bytes(D.page_bytes().ljust(4096, b"\0"))
        self.present = self.fr / D.PRESENT
        self.present.write_bytes(b"\0" * 4096)
        self.servers: list[tuple[threading.Event, threading.Thread]] = []
        self.act(
            count=1, ns=1, box=(0, 200, 10, 10)
        )  # DisplayHost is up, in demand mode

    def tearDown(self) -> None:
        for stop, thread in self.servers:
            stop.set()
            thread.join(2)
        self.tmp.cleanup()

    def act(
        self,
        count: int = 0,
        ns: int = 0,
        box: tuple[int, int, int, int] = (0, 0, 0, 0),
        served: int = 0,
        seq: int = 2,
        demand: bool = True,
    ) -> None:
        raw = bytearray(self.present.read_bytes())
        raw[D.ACT_OFFSET : D.ACT_OFFSET + D.ACT.size] = D.ACT.pack(
            D.ACT_MAGIC, 1, seq, count, ns, *box, served, 0, int(demand)
        )
        tmp = self.fr / ".present.tmp"
        tmp.write_bytes(bytes(raw))
        os.replace(tmp, self.present)

    def head(self) -> tuple[int, ...]:
        return D.HEAD.unpack((self.fr / D.PAGE).read_bytes()[: D.HEAD.size])

    def test_fresh_frame_asks_and_waits_for_its_own_request(self) -> None:
        def serve() -> None:
            for _ in range(500):
                w = self.head()[1]
                if w:
                    self.act(served=w)
                    return
                time.sleep(0.002)

        t = threading.Thread(target=serve)
        t.start()
        r = D.fresh_frame(self.fr, timeout=2.0)
        t.join()
        self.assertTrue(r["requested"] and r["served"], r)
        self.assertEqual(self.head()[1], 1)

    def test_fresh_frame_times_out_without_a_server_and_says_so(self) -> None:
        r = D.fresh_frame(self.fr, timeout=0.05)
        self.assertEqual((r["requested"], r["served"]), (True, False))

    def test_a_page_that_is_gone_is_made_again_and_the_request_is_asked(self) -> None:
        (self.fr / D.PAGE).unlink()
        self.serve_in_background()
        r = D.fresh_frame(self.fr, timeout=2.0)
        self.assertTrue(r["requested"] and r["served"], r)
        self.assertTrue((self.fr / D.PAGE).is_file())

    def test_a_torn_activity_record_is_not_read(self) -> None:
        self.act(count=3, seq=3)
        self.assertIsNone(D.activity(self.fr))
        self.act(count=3, seq=4, box=(1, 2, 3, 4))
        got = D.activity(self.fr)
        assert got is not None
        self.assertEqual(got["box"], (1, 2, 3, 4))

    def serve_in_background(self) -> threading.Thread:
        """a stand-in DisplayHost: answers every request of the page at once"""

        stop = threading.Event()

        def serve() -> None:
            while not stop.is_set():
                with contextlib.suppress(OSError, struct.error):
                    w = self.head()[1]
                    if w:
                        self.act(served=w)
                time.sleep(0.002)

        t = threading.Thread(target=serve, daemon=True)
        t.start()
        self.servers.append((stop, t))
        return t

    def test_a_lease_beats_and_reads_inside_it_ask_for_nothing(self) -> None:
        self.serve_in_background()
        t0 = time.monotonic()
        with D.Lease(self.fr, beat_s=0.02) as lease:
            self.assertLess(
                time.monotonic() - t0, 1.0
            )  # the first frame was served, not waited out
            assert lease.fresh is not None
            self.assertTrue(lease.fresh["served"], lease.fresh)
            self.assertTrue(D.leased(self.fr))
            time.sleep(0.1)
            want_before = self.head()[1]
            self.assertFalse(D.fresh_frame(self.fr, timeout=0.05)["requested"])
            self.assertEqual(self.head()[1], want_before)
            self.assertGreaterEqual(self.head()[2], 3)  # it beat while it was held
        self.assertEqual(
            self.head()[2], 0
        )  # and let go: DisplayHost stops drawing now, not two seconds later
        self.assertFalse(D.leased(self.fr))


class Watch(unittest.TestCase):
    def run_watch(
        self, records: list[dict[str, Any]], status_rows: int = 100
    ) -> D.ActivityWatch:
        it = iter(records)
        w = D.ActivityWatch(lambda: next(it), status_rows=status_rows)
        for t, _ in enumerate(records):
            w.feed(float(t))
        return w

    @staticmethod
    def rec(count: int, box: tuple[int, int, int, int]) -> dict[str, Any]:
        return {"count": count, "ns": 0, "box": box, "served": 0, "rasterized": 0}

    def test_status_bar_damage_is_not_a_change(self) -> None:
        w = self.run_watch(
            [
                self.rec(0, (0, 0, 0, 0)),
                self.rec(1, (300, 10, 60, 30)),
                self.rec(2, (300, 10, 60, 30)),
            ]
        )
        self.assertFalse(w.changed)

    def test_content_damage_is_a_change_and_restarts_quiet(self) -> None:
        w = self.run_watch(
            [
                self.rec(0, (0, 0, 0, 0)),
                self.rec(1, (0, 200, 402, 400)),
                self.rec(1, (0, 200, 402, 400)),
            ]
        )
        self.assertTrue(w.changed)
        self.assertEqual(w.quiet_s(2.0), 1.0)

    def test_a_caret_that_keeps_blinking_is_a_loop(self) -> None:
        caret = (40, 300, 2, 20)
        w = self.run_watch(
            [self.rec(0, (0, 0, 0, 0))] + [self.rec(i, caret) for i in range(1, 8)]
        )
        self.assertIsNotNone(w.loop)
        self.assertLessEqual(w.changes, D.LOOP_PROOF - 1)

    def test_a_sliding_sheet_is_never_a_loop(self) -> None:
        sheet = (0, 300, 402, 574)
        w = self.run_watch(
            [self.rec(0, (0, 0, 0, 0))] + [self.rec(i, sheet) for i in range(1, 8)]
        )
        self.assertIsNone(w.loop)
        self.assertEqual(w.changes, 7)


if __name__ == "__main__":
    unittest.main()
