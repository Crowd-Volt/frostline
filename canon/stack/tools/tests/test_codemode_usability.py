"""Code Mode usability (bench 11-24, findings 3 to 7): d.watch shapes, a clock that moves, tap_and_diff settling,
assert_clean reasons, failure messages and the image reason. The guest is node running the real prelude against a real
Broker (see codemode_bridge.py)."""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))

import codemode_bridge as bridge  # noqa: E402
import frostline_motion as motion  # noqa: E402
import frostline_region_record as region  # noqa: E402
import frostline_run as RUN  # noqa: E402
from test_codemode_failures import MISS, Device, Reply, tree  # noqa: E402
from test_goru_containment import _worker  # noqa: E402
from test_region_recording import card_capture  # noqa: E402

EXAMPLES = HERE.parent / "examples" / "run"
needs_node = unittest.skipUnless(bridge.NODE, "node runs the guest prelude here")


class WatchDevice(Device):
    """a recorder that starts on `record --background` and, at `record --stop`, writes the cropped take of the card fixture"""

    def __init__(self, raw: Path, export: motion.Motion, **replies: Reply) -> None:
        super().__init__(**replies)
        self.raw, self.export, self.directory, self.options = raw, export, None, []

    def __call__(self, argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
        if argv[3] == "record" and "--background" in argv:
            self.directory = Path(argv[4])
            self.options.append(
                [a for a in argv if a.startswith(("--element=", "--rect="))]
            )
        elif argv[3] == "record" and "--stop" in argv:
            assert self.directory is not None
            self.directory.mkdir(parents=True, exist_ok=True)
            rect = (10, 16, 8, 8) if self.options[-1][0].startswith("--rect=") else None
            region.crop_take(
                self.raw,
                self.directory,
                element=None if rect else "Card",
                rect=rect,
                export=self.export,
            )
            self.verbs.append("record-stop")
            return {"ok": True}
        return super().__call__(argv, run_id)


@needs_node
class Watch(unittest.TestCase):
    def setUp(self) -> None:
        scratch = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-uw-"))
        ).resolve()
        self.enterContext(
            mock.patch.dict("os.environ", {"XDG_STATE_HOME": str(scratch)})
        )
        self.raw = scratch / "raw"
        self.export = card_capture(self.raw)

    def watch(
        self, script: str, capture_images: bool
    ) -> tuple[int, str, "RUN.Broker", WatchDevice]:
        device = WatchDevice(self.raw, self.export)
        code, out, broker = bridge.run_guest(
            script, device, capture_images=capture_images
        )
        return code, out, broker, device

    def test_the_documented_shapes_work(self) -> None:
        """fl.d.ts documents {target, during}, a rect target and frames; each was refused as 'refused its options'"""
        for name, script, frames in (
            (
                "label",
                'const r = d.watch({target: "Card", during: () => { d.tap("Go") }}); return [r.ok, r.frames]',
                8,
            ),
            (
                "rect and frames:30",
                'const r = d.watch({target: {rect: {x: 10, y: 16, w: 8, h: 8}}, during: () => { d.tap("Go") }, frames: 30});'
                " return [r.ok, r.frames, r.frames_requested]",
                12,
            ),
        ):
            with self.subTest(name):
                code, out, broker, device = self.watch(script, capture_images=True)
                self.assertEqual(code, 0, out)
                got = json.loads(out)
                self.assertEqual(got[:2], [True, frames])
                if "30" in name:
                    self.assertEqual(got[2], 30)
                self.assertIsNone(broker.first_failure)
                self.assertIn("tap-label", device.verbs)

    def test_the_example_runs(self) -> None:
        device = WatchDevice(self.raw, self.export)
        code, out, _ = bridge.run_guest(
            (EXAMPLES / "watch-a-region.js").read_text(), device, capture_images=True
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)["requested"], 30)

    def test_without_an_image_channel_the_watch_still_measures_and_says_why(
        self,
    ) -> None:
        """a plain `frostline run` has no image channel: watch refused outright with a message the prelude replaced"""
        code, out, broker, _ = self.watch(
            'const r = d.watch({target: "Card", during: () => { d.tap("Go") }});'
            " return [r.ok, r.image_attached, r.image_reason, r.motion.moves.length > 0]",
            capture_images=False,
        )
        self.assertEqual(
            (code, json.loads(out)), (0, [True, False, "no-image-channel", True]), out
        )

    def test_a_refusal_says_what_was_refused_not_a_generic_line(self) -> None:
        code, out, _, _ = self.watch(
            'try { d.watch({target: "Card", scale: 7, during: () => {}}) } catch (e) { return e.message }',
            capture_images=True,
        )
        self.assertIn("scale", out)
        self.assertNotEqual(out.strip(), "d.watch refused its options")


@needs_node
class Clock(unittest.TestCase):
    def test_a_loop_that_never_calls_the_device_sees_time_pass(self) -> None:
        """Date.now() moved only when a device call returned: a compute loop waiting on it spun until the CPU limit"""
        started = time.monotonic()
        code, out, broker = bridge.run_guest(
            "const t0 = Date.now(); let spins = 0;\n"
            "while (Date.now() - t0 < 200 && spins < 5e6) spins++;\n"
            "return {waited: Date.now() - t0, spun: spins > 0};",
            Device(),
            timeout=20,
        )
        wall = time.monotonic() - started
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertTrue(200 <= got["waited"] < 600, got)
        self.assertTrue(got["spun"])
        self.assertLess(wall, 10)
        self.assertEqual(broker.calls, 0)  # a reading of the clock is not a call

    def test_the_same_loop_under_time_scale_4_waits_four_times_longer_on_the_host(
        self,
    ) -> None:
        def scaled(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            return {"ok": True, "cmd": argv[3], "rows": [], "time_scale": 4}

        started = time.monotonic()
        code, out, _ = bridge.run_guest(
            "d.look();\nconst t0 = Date.now();\nlet n = 0; while (Date.now() - t0 < 200 && n++ < 5e6) {}\nreturn Date.now() - t0;",
            scaled,
            timeout=20,
        )
        wall = time.monotonic() - started
        self.assertEqual(code, 0, out)
        waited = int(out)
        self.assertTrue(200 <= waited < 500, waited)  # 200 app ms
        self.assertGreater(
            wall, 0.75
        )  # about 800 ms of host time (plus the node start-up)

    def test_the_script_clock_clamps_a_reading_that_arrives_out_of_order(self) -> None:
        """the broker stamps monotonically; the prelude still never lets Date.now() step back (a reply read late, a restarted clock)"""
        assert bridge.NODE is not None
        stamps = [10, 50, 30, 60, 20, 90]
        source = (
            f"const stamps = {json.dumps(stamps)}; let i = 0;\n"
            + "globalThis.call = (op, args) => ({ok: true, run_elapsed_ms: stamps[Math.min(i++, stamps.length - 1)], call_ms: 0});\n"
            + RUN.goru_prelude(started_ms=1_000_000)
            + RUN.guest_body(
                "const seen = []; for (let k = 0; k < 6; k++) seen.push(Date.now()); return seen;"
            )
        )
        done = subprocess.run(
            [bridge.NODE, "-"], input=source, capture_output=True, text=True, timeout=30
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        seen = json.loads(done.stdout)
        self.assertEqual(seen, sorted(seen))
        self.assertEqual(
            seen, [1_000_000, 1_000_040, 1_000_040, 1_000_050, 1_000_050, 1_000_080]
        )

    def test_the_clock_never_moves_backwards_across_re_anchors(self) -> None:
        """readings between calls, the reading a device reply gives, and a change of scale in the middle (4 -> real time)"""
        ended = {"down": False}

        def device(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.02)
            if argv[3] == "down":
                ended["down"] = True
            reply: dict[str, Any] = {
                "ok": True,
                "cmd": argv[3],
                "rows": [],
                "state": "ready",
            }
            if not ended["down"]:
                reply["time_scale"] = 4
            return reply

        code, out, _ = bridge.run_guest(
            "const seen = [];\n"
            "const read = () => { seen.push(Date.now()); };\n"
            "for (let i = 0; i < 40; i++) {\n"
            "    read(); read();\n"
            "    if (i % 5 === 0) { d.look(); read(); }\n"
            "    if (i === 20) { d.down(); read(); }\n"
            "}\n"
            "return seen",
            device,
            timeout=30,
        )
        self.assertEqual(code, 0, out)
        seen = json.loads(out)
        self.assertGreater(len(seen), 80)
        self.assertEqual(seen, sorted(seen))
        self.assertGreater(seen[-1], seen[0])

    def test_date_now_moves_with_the_calls(self) -> None:
        """the sandbox clock is frozen (the bridge reproduces it); Date.now() now follows the run's elapsed time"""

        def slow(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.05)
            return {"ok": True, "cmd": argv[3]}

        code, out, _ = bridge.run_guest(
            "const t0 = Date.now(); const first = d.look(); d.look(); const spent = Date.now() - t0;"
            " return {spent, per_call: first.call_ms, run: first.run_elapsed_ms, later: d.look().run_elapsed_ms}",
            slow,
        )
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertGreaterEqual(got["spent"], 90)
        self.assertGreaterEqual(got["per_call"], 45)
        self.assertGreater(got["later"], got["run"])

    def test_new_date_and_date_now_agree_and_date_arguments_are_untouched(self) -> None:
        code, out, _ = bridge.run_guest(
            "d.look(); return [(() => { const a = new Date().getTime(); const b = Date.now(); return a <= b && b - a < 100; })(), new Date(0).toISOString(), typeof Date(), Date.parse('2020-01-01T00:00:00Z')]",
            Device(),
        )
        self.assertEqual(
            (code, json.loads(out)),
            (0, [True, "1970-01-01T00:00:00.000Z", "string", 1577836800000]),
            out,
        )

    def test_run_elapsed_never_moves_backwards_whatever_call_stamps_it(self) -> None:
        """tree and wait stamped an unrounded time, every other call a rounded one: 10.08 after 10.1 (review of #1487)"""
        code, out, _ = bridge.run_guest(
            "const seen = [];\n"
            "for (let i = 0; i < 80; i++) {\n"
            "    const reply = [() => d.look(), () => d.wait({still: true}), () => call('tree', {compact: false}), () => d.status()][i % 4]();\n"
            "    seen.push(reply.run_elapsed_ms);\n"
            "}\n"
            "return seen",
            Device(
                look={"ok": True, "cmd": "look", "rows": []},
                **{"wait-stable": {"ok": True, "cmd": "wait-stable"}},
            ),
        )
        self.assertEqual(code, 0, out)
        seen = json.loads(out)
        self.assertEqual(len(seen), 80)
        self.assertEqual(seen, sorted(seen))
        self.assertTrue(all(round(value, 1) == value for value in seen), seen)

    def test_time_is_app_time_on_a_time_scaled_device(self) -> None:
        """SKILL.md: durations are app time. At --time-scale 8, 160 ms of host time is 20 ms of app time"""

        def scaled(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.16)
            return {"ok": True, "cmd": argv[3], "rows": [], "time_scale": 8}

        code, out, _ = bridge.run_guest(
            "const t0 = Date.now(); const r = d.look(); d.look(); return {spent: Date.now() - t0, call: r.call_ms, scale: r.time_scale}",
            scaled,
        )
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertEqual(got["scale"], 8)
        self.assertTrue(10 <= got["call"] <= 60, got)  # the host spent 160+ ms
        self.assertTrue(30 <= got["spent"] <= 120, got)  # two calls, not 320 ms

    def test_the_scale_is_read_from_the_verbs_reply_before_it_is_projected_away(
        self,
    ) -> None:
        """status, up, down, relaunch, rotate and appearance replies are projected: time_scale was gone before the broker looked"""

        def scaled(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.16)
            return {"ok": True, "cmd": argv[3], "state": "ready", "time_scale": 8}

        code, out, _ = bridge.run_guest(
            "const first = d.status(); return [first.call_ms, first.time_scale]", scaled
        )
        self.assertEqual(code, 0, out)
        call, scale = json.loads(out)
        self.assertEqual(scale, 8)
        self.assertTrue(10 <= call <= 60, call)  # the host spent 160+ ms

    def test_a_restart_from_a_scaled_device_into_real_time_resets_the_scale(
        self,
    ) -> None:
        """a run that takes a --time-scale 8 device down and up again unscaled kept dividing by 8"""
        ended = {"down": False}

        def restarted(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.16)
            if argv[3] == "down":
                ended["down"] = True
            reply: dict[str, Any] = {
                "ok": True,
                "cmd": argv[3],
                "rows": [],
                "state": "ready",
            }
            if not ended["down"]:
                reply["time_scale"] = 8
            return reply

        code, out, _ = bridge.run_guest(
            "const scaled = d.look().call_ms; d.down(); d.up('App'); const real = d.look().call_ms; return [scaled, real]",
            restarted,
        )
        self.assertEqual(code, 0, out)
        scaled, real = json.loads(out)
        self.assertTrue(10 <= scaled <= 60, scaled)
        self.assertGreaterEqual(real, 120)  # real time again: the 160 ms the host spent

    def test_the_time_before_a_scale_change_keeps_the_old_scale(self) -> None:
        """0.8 s of host time at --time-scale 8 is 100 ms of app time, whatever the next reply says"""
        broker = RUN.Broker(Device(), run_id="r-gap", device="d1", journal=False)
        broker.time_scale = 8
        broker._stamped = time.monotonic() - 0.8
        reply = broker.handle(
            {"op": "device", "args": {"path": "down", "options": {}}}
        )  # no time_scale: real time again
        self.assertEqual(broker.time_scale, 1)
        self.assertTrue(90 <= reply["run_elapsed_ms"] <= 300, reply)

    def test_clock_readings_are_paced(self) -> None:
        """a Date.now() loop is not a call, so nothing else bounds the broker's work for it"""
        broker = RUN.Broker(Device(), run_id="r-pace", device="d1", journal=False)
        started = time.monotonic()
        for _ in range(400):
            self.assertTrue(broker.handle({"op": "clock", "args": {}})["ok"])
        self.assertGreaterEqual(
            time.monotonic() - started, 400 * RUN.CLOCK_MIN_INTERVAL_S * 0.9
        )
        self.assertEqual(broker.calls, 0)

    def test_a_clock_loop_does_not_hold_up_a_real_call(self) -> None:
        broker = RUN.Broker(
            Device(look={"ok": True, "cmd": "look", "rows": []}),
            run_id="r-busy",
            device="d1",
            journal=False,
        )
        stop = threading.Event()
        readings = []

        def spin() -> None:
            while not stop.is_set():
                broker.handle({"op": "clock", "args": {}})
                readings.append(1)

        spinner = threading.Thread(target=spin)
        spinner.start()
        try:
            time.sleep(0.05)
            slowest = 0.0
            for _ in range(20):
                began = time.monotonic()
                self.assertTrue(
                    broker.handle(
                        {"op": "device", "args": {"path": "look", "options": {}}}
                    )["ok"]
                )
                slowest = max(slowest, time.monotonic() - began)
                time.sleep(0.01)
        finally:
            stop.set()
            spinner.join(timeout=10)
        self.assertLess(slowest, 0.2)  # not queued behind the readings
        self.assertGreater(len(readings), 10)  # and the spinner did run meanwhile
        self.assertLess(
            len(readings), 20 * 1000
        )  # paced: far fewer than an unpaced loop's tens of thousands

    def test_a_malformed_clock_call_is_refused(self) -> None:
        broker = RUN.Broker(Device(), run_id="r-clk", device="d1", journal=False)
        self.assertEqual(
            broker.handle({"op": "clock", "args": {"x": 1}})["error"], "usage"
        )
        self.assertEqual(
            broker.handle({"op": "clock", "args": {}, "extra": 1})["error"], "usage"
        )
        self.assertIsNone(broker.first_failure)

    def test_the_clock_starts_at_the_run_start(self) -> None:
        before = int(time.time() * 1000)
        code, out, _ = bridge.run_guest("d.look(); return Date.now()", Device())
        self.assertEqual(code, 0, out)
        self.assertTrue(before <= int(out) <= int(time.time() * 1000) + 5, out)


@needs_node
class TapAndDiff(unittest.TestCase):
    def sheet_device(self) -> Device:
        """the sheet joins the tree only after the screen has been waited on, as a sliding sheet does"""
        state = {"settled": False}

        def view(argv: list[str]) -> dict[str, Any]:
            return tree("Home", "Go", *(("Share Sheet",) if state["settled"] else ()))

        def wait(argv: list[str]) -> dict[str, Any]:
            state["settled"] = True
            return {"ok": True, "cmd": "wait-stable", "still": True}

        return Device(**{"ui-tree": view, "wait-stable": wait})

    def test_the_diff_waits_for_the_sheet_to_settle(self) -> None:
        code, out, _ = bridge.run_guest(
            'const r = fl.tap_and_diff("Go"); return {added: r.diff.added.map(x => x.label), settled: r.settled}',
            self.sheet_device(),
        )
        self.assertEqual(
            (code, json.loads(out)),
            (0, {"added": ["Share Sheet"], "settled": True}),
            out,
        )

    def test_the_settle_wait_is_app_time_and_capped_at_three_app_seconds(self) -> None:
        argvs: list[list[str]] = []
        device = self.sheet_device()
        inner = device.replies["wait-stable"]

        def spy(argv: list[str]) -> dict[str, Any]:
            argvs.append(argv[3:])
            return dict(inner) if isinstance(inner, dict) else inner(argv)

        device.replies["wait-stable"] = spy
        code, out, _ = bridge.run_guest(
            'fl.tap_and_diff("Go", {settle_ms: 500}); return 1', device
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            argvs, [["wait-stable", "app:500ms", "--whole", "--or-after", "app:3.000s"]]
        )

    def test_settle_ms_is_zero_or_fifty_to_three_thousand(self) -> None:
        for bad in (10, 4000, -1, 1.5):
            with self.subTest(bad=bad):
                device = self.sheet_device()
                code, out, _ = bridge.run_guest(
                    f'try {{ fl.tap_and_diff("Go", {{settle_ms: {bad}}}) }} catch (e) {{ return e.name }}\nreturn "ran"',
                    device,
                )
                self.assertEqual((code, out.strip()), (0, "RangeError"), out)
                self.assertNotIn("tap-label", device.verbs)

    def test_settle_ms_zero_diffs_at_once(self) -> None:
        code, out, _ = bridge.run_guest(
            'const r = fl.tap_and_diff("Go", {settle_ms: 0}); return r.diff.added.length',
            self.sheet_device(),
        )
        self.assertEqual((code, out.strip()), (0, "0"), out)

    def test_a_screen_that_never_settles_is_reported_not_fatal(self) -> None:
        device = Device(
            **{
                "wait-stable": {
                    "ok": False,
                    "cmd": "wait-stable",
                    "error": "timeout",
                    "message": "still moving",
                }
            }
        )
        code, out, _ = bridge.run_guest('return fl.tap_and_diff("Go").settled', device)
        self.assertEqual((code, out.strip()), (0, "false"), out)


@needs_node
class AssertClean(unittest.TestCase):
    def test_it_says_what_was_incomplete(self) -> None:
        device = Device(**{"ui-tree": tree("Home", ax_skipped=3, ax_budget_hit=True)})
        code, out, _ = bridge.run_guest("return fl.assert_clean()", device)
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertFalse(got["ok"])
        self.assertEqual(
            got["incomplete"],
            [
                "3 accessibility node(s) were skipped",
                "the accessibility read hit its time budget",
            ],
        )
        self.assertEqual(
            got["issues"],
            [
                "Observation incomplete: 3 accessibility node(s) were skipped; the accessibility read hit its time budget"
            ],
        )

    def test_the_log_reads_are_skipped_and_reported_once_the_budget_is_spent(
        self,
    ) -> None:
        def slow_tree(argv: list[str]) -> dict[str, Any]:
            time.sleep(0.2)
            return tree("Home")

        device = Device(**{"ui-tree": slow_tree})
        code, out, _ = bridge.run_guest(
            "return fl.assert_clean({check_logs: true, timeout: 0.1})", device
        )
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertEqual(device.verbs, ["ui-tree"])
        self.assertEqual(
            got["incomplete"],
            [
                "the js log check was skipped: the 0.1 s budget was spent",
                "the native log check was skipped: the 0.1 s budget was spent",
            ],
        )
        self.assertGreaterEqual(got["elapsed_ms"], 150)

    def test_the_budget_is_checked_again_before_the_second_log_read(self) -> None:
        """a slow first read must not buy a second one (review of #1487)"""

        def slow_logs(argv: list[str]) -> dict[str, Any]:
            time.sleep(0.15)
            return {
                "ok": True,
                "cmd": "logs",
                "cursor": "1:2:3",
                "lines": [],
                "truncated": False,
            }

        device = Device(logs=slow_logs)
        code, out, _ = bridge.run_guest(
            "return fl.assert_clean({check_logs: true, timeout: 0.1})", device
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(device.verbs, ["ui-tree", "logs"])
        self.assertEqual(
            json.loads(out)["incomplete"],
            ["the native log check was skipped: the 0.1 s budget was spent"],
        )

    def test_a_clean_screen_is_clean(self) -> None:
        code, out, _ = bridge.run_guest("return fl.assert_clean()", Device())
        self.assertEqual((code, json.loads(out)["ok"]), (0, True), out)


@needs_node
class Messages(unittest.TestCase):
    def test_expect_says_what_was_unmet_and_what_the_screen_shows(self) -> None:
        screen = {"labels": ["Home", "Go"], "diff": None}
        device = Device(
            expect={
                "ok": False,
                "cmd": "expect",
                "error": "expectation",
                "first_unmet": "visible 'Done'",
                "screen": screen,
            }
        )
        code, out, _ = bridge.run_guest(
            'try { d.expect({visible: "Done"}) } catch (e) { return [e.code, e.message, e.first_unmet, e.screen.labels] }',
            device,
        )
        self.assertEqual(code, 0, out)
        got = json.loads(out)
        self.assertEqual(got[0], "expectation")
        self.assertNotEqual(got[1], "expect failed (expectation)")
        self.assertIn("visible 'Done'", got[1])
        self.assertIn("Home | Go", got[1])
        self.assertEqual(got[2:], ["visible 'Done'", ["Home", "Go"]])

    def test_the_verbs_own_words_survive(self) -> None:
        device = Device(
            **{
                "frame": {
                    "ok": False,
                    "cmd": "frame",
                    "error": "unsupported",
                    "message": "frame freeze needs a CPU variant",
                }
            }
        )
        code, out, _ = bridge.run_guest(
            "try { d.frame.freeze() } catch (e) { return e.message }", device
        )
        self.assertEqual(out.strip(), "frame freeze needs a CPU variant")

    def test_frame_freeze_unsupported_says_why_and_what_to_do(self) -> None:
        """the bench's 'frame failed (unsupported)': the verb says why and what to run, and the error carries both (live frame
        step: a device this kit's up started can be stepped, so the hint is a plain relaunch, which a member also sees)"""
        said = "this device started without frame stepping (no FRAMES/display.step: a launch from an older kit, or --variant noframestep)"
        hint = "frostline down; frostline up APP"
        device = Device(
            frame={
                "ok": False,
                "cmd": "frame",
                "error": "unsupported",
                "message": said,
                "next": hint,
            }
        )
        code, out, _ = bridge.run_guest(
            "try { d.frame.freeze() } catch (e) { return [e.code, e.next, e.reply.next, e.message] }",
            device,
        )
        self.assertEqual(code, 0, out)
        error, next_hint, reply_hint, message = json.loads(out)
        self.assertEqual((error, next_hint, reply_hint), ("unsupported", hint, hint))
        self.assertTrue(message.startswith(said))

    def test_an_unknown_url_scheme_says_it_is_not_registered(self) -> None:
        """the client's refusal was shown as 'd.device.openUrl refused its options'"""
        refused = {
            "ok": False,
            "cmd": "open-url",
            "error": "usage",
            "message": "The installed app does not register this URL scheme.",
            "url_schemes": ["demo", "toy"],
        }
        code, out, broker = bridge.run_guest(
            'try { d.device.openUrl({url: "nosuch://x/y?token=secret"}) } catch (e) { return [e.name, e.code, e.message, e.url_schemes] }',
            Device(**{"open-url": refused}),
        )
        self.assertEqual(code, 0, out)
        name, error, message, schemes = json.loads(out)
        self.assertEqual(
            (name, error, schemes),
            ("FrostlineError", "scheme-not-registered", ["demo", "toy"]),
        )
        self.assertIn("'nosuch'", message)
        self.assertIn("demo, toy", message)
        self.assertNotIn("token", message)
        self.assertIsNone(broker.first_failure)


@needs_node
class Artifacts(unittest.TestCase):
    def test_fl_artifacts_throws_the_same_error_as_every_other_call(self) -> None:
        code, out, broker = bridge.run_guest(
            f'try {{ fl.artifacts.read("{"0" * 32}") }} catch (e) {{ return [e.name, e.code, e.call] }}',
            Device(),
        )
        self.assertEqual(
            (code, json.loads(out)),
            (0, ["FrostlineError", "not-found", "artifacts.read"]),
            out,
        )
        self.assertIsNone(broker.first_failure)


@needs_node
class LookImage(unittest.TestCase):
    def test_no_image_channel_is_a_reason_not_silence(self) -> None:
        code, out, _ = bridge.run_guest(
            "const r = d.look({image: true}); return [r.image_attached, r.image_reason, typeof r.png_b64]",
            Device(look={"ok": True, "cmd": "look", "rows": []}),
        )
        self.assertEqual(
            (code, json.loads(out)), (0, [False, "no-image-channel", "undefined"]), out
        )

    def test_a_zoom_rect_and_its_string_form_reach_look_as_the_same_region(
        self,
    ) -> None:
        """the DJ team's d.look({zoom: {x,y,w,h}}) and zoom: "0,180,402,280" were reported rejected: both pass as --zoom=x,y,w,h
        (a region too big for 3x now comes back at a smaller scale, in the core)"""

        class Spy(Device):
            argvs: list[list[str]] = []

            def __call__(
                self, argv: list[str], run_id: str, **more: object
            ) -> dict[str, Any]:
                if argv[3] == "look":
                    self.argvs.append(list(argv))
                return super().__call__(argv, run_id, **more)

        device = Spy(look={"ok": True, "cmd": "look", "labels": []})
        code, out, _ = bridge.run_guest(
            'd.look({zoom: {x: 0, y: 180, w: 402, h: 280}}); d.look({zoom: "0,180,402,280"}); return 1',
            device,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(
            [[a for a in argv if a.startswith("--zoom")] for argv in device.argvs],
            [["--zoom=0,180,402,280"]] * 2,
        )

    def test_raw_asks_look_for_every_named_node(self) -> None:
        """a default look leaves out covered views, keyboard keys, id-only text and repeats; raw: true is the opt-in"""

        class Spy(Device):
            argvs: list[list[str]] = []

            def __call__(
                self, argv: list[str], run_id: str, **more: object
            ) -> dict[str, Any]:
                if argv[3] == "look":
                    self.argvs.append(list(argv))
                return super().__call__(argv, run_id, **more)

        device = Spy(look={"ok": True, "cmd": "look", "labels": []})
        code, out, _ = bridge.run_guest(
            "d.look(); d.look({raw: true, labels: 80}); return 1", device
        )
        self.assertEqual(code, 0, out)
        self.assertNotIn("--raw", device.argvs[0])
        self.assertIn("--raw", device.argvs[1])

    def test_a_zoom_without_a_channel_says_why_too(self) -> None:
        code, out, _ = bridge.run_guest(
            "const r = d.look({zoom: {x: 0, y: 0, w: 10, h: 10}}); return [r.image_attached, r.image_reason]",
            Device(look={"ok": True, "cmd": "look", "rows": []}),
        )
        self.assertEqual((code, json.loads(out)), (0, [False, "no-image-channel"]), out)

    def test_with_a_channel_the_image_is_attached(self) -> None:
        import base64

        png = base64.b64encode(
            bytes.fromhex(
                "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d49444154789c6360f8cfc0f01f0005000201a5f645400000000049454e44ae426082"
            )
        ).decode()
        device = Device(look={"ok": True, "cmd": "look", "rows": [], "png_b64": png})
        code, out, broker = bridge.run_guest(
            "const r = d.look({image: true}); return [r.image_attached, r.image_reason ?? null]",
            device,
            capture_images=True,
        )
        self.assertEqual(code, 0, out)
        self.assertEqual(json.loads(out)[0], True)
        self.assertEqual(len(broker.images), 1)


@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU") and _worker(),
    "requires a built frostline-goru worker",
)
class InTheWorker(unittest.TestCase):
    """the same behaviour in the contained QuickJS worker: its WASI clock is fixed (new Date() reads 2022-01-01 at 1 ms), and
    run_script decides the run's result"""

    def setUp(self) -> None:
        state = self.enterContext(tempfile.TemporaryDirectory(prefix="fl-uw-"))
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": state}))

    def run_script(
        self, script: str, cli: Callable[..., dict[str, Any]]
    ) -> dict[str, Any]:
        return RUN.run_script(
            script, cli, device="d1", journal=False, goru_bin=str(_worker())
        )

    def test_a_loop_that_never_calls_the_device_finishes(self) -> None:
        """MEASURED in the contained worker: with the broker's clock a compute loop on Date.now() ends after its 200 ms"""
        started = time.monotonic()
        result = self.run_script(
            "const t0 = Date.now(); let n = 0; while (Date.now() - t0 < 200 && n++ < 5e6) {} return Date.now() - t0",
            Device(),
        )
        self.assertTrue(result["ok"], result)
        self.assertTrue(200 <= int(result["stdout"]) < 600, result["stdout"])
        self.assertLess(time.monotonic() - started, 15)
        self.assertEqual(result["calls"], 0)

    def test_the_clock_follows_the_calls(self) -> None:
        def slow(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.15)
            return {"ok": True, "cmd": argv[3], "rows": []}

        result = self.run_script(
            "const t0 = Date.now(); d.look(); d.look(); return Date.now() - t0", slow
        )
        self.assertTrue(result["ok"], result)
        self.assertGreaterEqual(int(result["stdout"]), 280)

    def test_a_caught_miss_goes_on_and_an_uncaught_one_fails_the_run_with_its_evidence(
        self,
    ) -> None:
        device = Device(
            **{"tap-label": MISS},
            look={"ok": True, "cmd": "look", "rows": [{"label": "Home"}]},
        )
        caught = self.run_script(
            'try { d.tap("x") } catch (e) {} d.look(); return "went on"', device
        )
        self.assertTrue(caught["ok"], caught)
        self.assertEqual(caught["stdout"].strip(), "went on")
        device = Device(
            **{"tap-label": MISS},
            look={"ok": True, "cmd": "look", "rows": [{"label": "Home"}]},
        )
        failed = self.run_script('d.tap("Definitely Not Here 123")', device)
        self.assertFalse(failed["ok"], failed)
        self.assertEqual(
            (failed["error"], failed["failed_call"]["verb"], failed["rows"]),
            ("not-found", "tap", [{"label": "Home"}]),
        )
        device = Device(
            **{"tap-label": {"ok": False, "error": "timeout", "message": "lost"}}
        )
        stopped = self.run_script('try { d.tap("x") } catch (e) {} d.look()', device)
        self.assertEqual((stopped["ok"], stopped["error"]), (False, "timeout"))
        self.assertEqual(
            device.verbs, ["tap-label", "look"]
        )  # the script's own look was refused; one diagnostic lookup ran

    def test_the_examples_run(self) -> None:
        for name, want in (("try-then-branch.js", "not on this screen"),):
            result = self.run_script(
                (EXAMPLES / name).read_text(), Device(**{"tap-label": MISS})
            )
            self.assertEqual(
                (result["ok"], result["stdout"].strip()), (True, want), result
            )


@needs_node
class Examples(unittest.TestCase):
    def run_example(
        self, name: str, device: Callable[..., dict[str, Any]]
    ) -> tuple[int, str, "RUN.Broker"]:
        return bridge.run_guest((EXAMPLES / name).read_text(), device)

    def test_time_a_screen_read(self) -> None:
        def slow(argv: list[str], run_id: str, **_: object) -> dict[str, Any]:
            time.sleep(0.03)
            return {"ok": True, "cmd": argv[3], "rows": []}

        code, out, _ = self.run_example("time-a-call.js", slow)
        self.assertEqual(code, 0, out)
        self.assertGreaterEqual(json.loads(out)["ms"], 25)

    def test_tap_and_see_the_sheet(self) -> None:
        device = TapAndDiff().sheet_device()
        code, out, _ = self.run_example("tap-and-see-sheet.js", device)
        self.assertEqual((code, out.strip()), (0, "Share Sheet"), out)


if __name__ == "__main__":
    unittest.main()
