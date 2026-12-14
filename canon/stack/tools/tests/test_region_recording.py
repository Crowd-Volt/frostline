"""An animated card fixture evaluated on the app clock through the capture paths."""

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_motion as motion
import frostline_record as record
import frostline_region_record as region
import frostline_run as run
import record_analyze_front
from _scratch import run_folder_tmp
from test_flow_maestro import F
from test_goru_containment import _worker

run_folder_tmp()  # fixtures in a device run folder: its guest files are opened beneath it


def setUpModule() -> None:
    """record --element reads the region's moves with `record analyze`: the Go analyzer, built for this test process"""
    built = record_analyze_front.front()
    if built is None:
        raise unittest.SkipTest(
            "no Go toolchain to build record analyze (the region's moves)"
        )
    patcher = mock.patch.object(region, "FRONT", built)
    patcher.start()
    unittest.addModuleCleanup(patcher.stop)


def card_capture(folder: Path, scale: int = 1, first_frame: int = 0) -> motion.Motion:
    frames = folder / "frames"
    frames.mkdir(parents=True)
    width, height = 128, 64
    data = []
    events = [{"k": "meta"}]
    for i in range(11):
        x = 10 + min(8, i) * 8
        now = i * 100
        canvas = motion.Canvas(width * scale, height * scale, (1, 2, 3, 255))
        if i == first_frame:
            events.append({"k": "L", "id": 42, "ai": "fixture.card", "ax": "Card"})
        if i >= first_frame:
            canvas.rect(x * scale, 16 * scale, 8 * scale, 8 * scale, (255, 0, 0, 255))
        canvas.save(frames / f"{i:06d}.png")
        data.append({"i": i, "t_ms": now, "present_ns": (10000 + now) * 1_000_000})
        events.append(
            {
                "k": "F",
                "n": i,
                "t": 10 + now / 1000,
                "ch": [[42, x, 16, 8, 8, 1, 1, 1, 1, 0, 0, 0, 0]]
                if i >= first_frame
                else [],
            }
        )
    meta = {
        "origin_ns": 10_000_000_000,
        "frames": data,
        "scale": scale,
        "width": width * scale,
        "height": height * scale,
        "clock": "present",
        "window_ms": 1000,
        "time_scale": {"n": 4},
        "presented": 11,
        "missed": 0,
        "ended_by": "stop",
        "pace": {"expected": 11, "line": "fixture cadence"},
    }
    (folder / "frames.json").write_text(json.dumps(meta))
    (folder / "frames.ffconcat").write_text("ffconcat version 1.0\n")
    (folder / "timestamps.txt").write_text("0\n100\n200\n")
    (folder / "motion.jsonl").write_text("\n".join(json.dumps(line) for line in events))
    return motion.Motion(folder)


def assert_center(
    test: unittest.TestCase, path: Path, expected: tuple[int, int, int, int]
) -> None:
    width, height, rgba = motion.png_read(path)
    at = ((height // 2) * width + width // 2) * 4
    test.assertEqual(rgba[at : at + 4], bytes(expected))


TOKEN = {
    "name": "fixture",
    "hash": "f" * 64,
}  # a delegated token comes with its name and credential id


class Regions(unittest.TestCase):
    def setUp(self) -> None:
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.raw = self.path / "raw"
        self.crop = self.path / "cropped"
        self.crop.mkdir()

    def test_motion_layer_stays_in_each_frame_and_strip_has_ordered_stamps(
        self,
    ) -> None:
        export = card_capture(self.raw)
        values = region.crop_take(
            self.raw, self.crop, element="fixture.card", export=export
        )
        self.assertEqual(values["region"]["layer"], 42)
        self.assertEqual(values["region"]["tracking_gaps"], 0)
        self.assertTrue(
            any(
                move["duration_s"] > 0 and "overshoot_pct" in move
                for move in values["region"]["moves"]
            )
        )
        for png in (self.crop / "frames").glob("*.png"):
            assert_center(self, png, (255, 0, 0, 255))
        out, png = region.contact_strip(
            self.crop, 8, False, run.MAX_RUN_IMAGE_BYTES, expected_end=(74, 16, 8, 8)
        )
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertEqual(len(out["times_ms"]), 8)
        self.assertTrue(
            all(
                a < b
                for a, b in zip(out["times_ms"], out["times_ms"][1:], strict=False)
            )
        )
        self.assertLessEqual(out["image"]["claude_tokens"], 1500)
        self.assertEqual((out["time_scale"], out["expected_presented"]), (4, 11))
        self.assertNotIn(
            "presented", out
        )  # the take's own reply carries presented/missed, once
        self.assertTrue(out["ended_where_expected"])
        self.assertFalse(out["frame_exact"])

    def test_fixed_rect_and_native_pixels(self) -> None:
        card_capture(self.raw, scale=3)
        region.crop_take(self.raw, self.crop, rect=(10, 16, 8, 8), native=True)
        start, end = self.crop / "frames/000000.png", self.crop / "frames/000010.png"
        self.assertEqual(motion.png_read(start)[:2], (24, 24))
        assert_center(self, start, (255, 0, 0, 255))
        assert_center(self, end, (1, 2, 3, 255))
        out, _ = region.contact_strip(self.crop, 5, True, run.MAX_RUN_IMAGE_BYTES)
        self.assertEqual(out["image"]["pixel_scale"], 3)
        self.assertEqual(out["motion"]["from"], out["motion"]["to"])
        self.assertIn("no layer export", out["motion"]["no_track_reason"])

    def test_rect_tracks_a_layer_first_seen_after_the_take_starts(self) -> None:
        export = card_capture(self.raw, first_frame=3)
        rect = (12, 9, 82, 32)
        take = region.crop_take(self.raw, self.crop, rect=rect, export=export)
        explicit = region.analyzed(
            self.raw,
            "--element",
            "#42",
            "--channel",
            "cx,cy,w,h,opacity",
        )
        track = take["region"]
        self.assertEqual(track["layer"], 42)
        self.assertNotIn("no_track_reason", track)
        self.assertEqual(track["moves"], explicit["moves"])
        self.assertEqual(track["tracking_gaps"], 3)
        self.assertEqual(track["from"], rect)
        self.assertEqual(track["to"], rect)
        (move,) = track["moves"]
        self.assertEqual(move["channel"], "cx")
        self.assertEqual(move["measured"]["first_moved_s"], 0.4)
        self.assertEqual((move["from"], move["to"]), (38, 78))
        self.assertEqual(motion.png_read(self.crop / "frames/000004.png")[:2], (82, 32))

    def test_rect_without_an_overlapping_layer_explains_empty_moves(self) -> None:
        export = card_capture(self.raw, first_frame=3)
        track = region.crop_take(
            self.raw, self.crop, rect=(0, 38, 80, 20), export=export
        )["region"]
        self.assertEqual(track["moves"], [])
        self.assertEqual(track["tracking_gaps"], 11)
        self.assertIn("intersected", track["no_track_reason"])

    def test_rect_without_a_presentation_clock_explains_empty_moves(self) -> None:
        export = card_capture(self.raw, first_frame=3)
        _, rows = motion.record_frames(self.raw)
        track = region.rect_motion(export, (0, 0, 128, 64), None, rows)
        self.assertEqual(track["moves"], [])
        self.assertEqual(track["tracking_gaps"], 11)
        self.assertIn("no shared presentation clock", track["no_track_reason"])

    def test_a_layer_at_the_first_export_sample_can_fill_preroll(self) -> None:
        export = card_capture(self.raw)
        positions = region.layer_geometry(
            export, 42, 9.93, [{"t_ms": 0}, {"t_ms": 100}]
        )
        self.assertEqual(positions, [(10, 16, 8, 8), (10, 16, 8, 8)])

    def test_rect_only_reports_visible_motion_in_the_recorded_window(self) -> None:
        export = card_capture(self.raw, first_frame=3)
        _, rows = motion.record_frames(self.raw)
        # A faster layer moves before the take, and a hidden layer moves within it.
        box = (0, 10, 40, 30, 1, 1, 1, 1, 0, 0, 0, 0)
        far = (90, *box[1:])
        export.changes[10] = [(0, box), (1, far)]
        export.changes[11] = [(3, (*box[:-1], 1)), (4, (*far[:-1], 1))]
        export.changes[12] = [(3, None), (4, box), (5, None)]
        export.changes[42][-1] = (10, (95, *export.changes[42][-1][1][1:]))
        track = region.rect_motion(export, (0, 0, 128, 64), 10.0, rows[2:9])
        self.assertEqual(track["layer"], 42)
        self.assertEqual(
            [move["measured"]["first_moved_s"] for move in track["moves"]], [0.4]
        )

    def test_rect_reports_when_a_track_has_no_measurable_move(self) -> None:
        card_capture(self.raw)
        events = [
            json.loads(line)
            for line in (self.raw / "motion.jsonl").read_text().splitlines()
        ]
        for event in events:  # the card moves 0.1 pt once and rests
            if event["k"] == "F" and event["n"] >= 1:
                event["ch"] = (
                    [[42, 10.1, 16, 8, 8, 1, 1, 1, 1, 0, 0, 0, 0]]
                    if event["n"] == 1
                    else []
                )
        (self.raw / "motion.jsonl").write_text(
            "\n".join(json.dumps(event) for event in events)
        )
        _, rows = motion.record_frames(self.raw)
        track = region.rect_motion(motion.Motion(self.raw), (0, 0, 128, 64), 10.0, rows)
        self.assertEqual(track["moves"], [])
        self.assertEqual(track["tracking_gaps"], 0)
        self.assertIn("no measurable move", track["no_track_reason"])

    def test_a_missing_front_fails_the_take_and_names_it(self) -> None:
        """root 12-08: record --element never drops its moves silently: no analyzer is a refusal that names the missing front"""
        export = card_capture(self.raw)
        missing = self.path / "no-front"
        with mock.patch.object(region, "FRONT", missing):
            with self.assertRaises(region.RegionError) as caught:
                region.crop_take(
                    self.raw, self.crop, element="fixture.card", export=export
                )
        self.assertEqual(caught.exception.code, "unsupported")
        self.assertIn(str(missing), str(caught.exception))
        self.assertIn("frostline update", str(caught.exception))

    def test_a_refusing_front_fails_the_take_with_its_message(self) -> None:
        export = card_capture(self.raw)
        refusing = self.path / "refusing-front"
        refusing.write_text(
            '#!/bin/sh\necho \'{"ok": false, "message": "the export broke"}\'\nexit 2\n'
        )
        refusing.chmod(0o755)
        with mock.patch.object(region, "FRONT", refusing):
            with self.assertRaises(region.RegionError) as caught:
                region.crop_take(
                    self.raw, self.crop, element="fixture.card", export=export
                )
        self.assertEqual(caught.exception.code, "tracking")
        self.assertIn("the export broke", str(caught.exception))

    def test_native_strip_budget_is_checked_before_decoding_and_fixed_region_validates(
        self,
    ) -> None:
        meta = {
            "frames": [{"i": 0, "t_ms": 0}, {"i": 1, "t_ms": 1000}],
            "width": 900,
            "height": 600,
            "scale": 3,
        }
        (self.crop / "frames").mkdir()
        (self.crop / "frames.json").write_text(json.dumps(meta))
        with self.assertRaisesRegex(region.RegionError, "budget"):
            region.contact_strip(self.crop, 8, True, run.MAX_RUN_IMAGE_BYTES)
        with self.assertRaisesRegex(region.RegionError, "positive size"):
            region.point_rect("1,2,-3,4")

    def test_a_region_take_tracks_under_the_one_layer_guard_and_publishes_only_the_crop(
        self,
    ) -> None:
        """a rect take turns the layer export on like an element take: one start/stop path, and its failure fails the take
        (no best-effort branch); with --layers the export is the take's too (d.record's analyze reads DIR/motion)"""
        card_capture(self.raw)
        state = self.path / "service"
        session = {"id": "r-region"}

        class FixtureRecorder:
            def __init__(
                inner,
                frames_dir: Path,
                out: Path,
                seconds: float,
                *,
                control_out: Path | None,
                **options: object,
            ) -> None:
                self.assertEqual(control_out, destination)
                self.assertNotEqual(out.parent, destination)
                inner.out = out

            def run(inner) -> dict[str, int | str]:
                shutil.copytree(self.raw, inner.out, dirs_exist_ok=True)
                return {
                    "ok": True,
                    "frames": 11,
                    "kept": 11,
                    "clock": "present",
                    "scale": 1,
                    "ended_by": "stop",
                }

        def stop_motion(_session: dict, out: Path, **_options: object) -> None:
            out.mkdir()
            shutil.copyfile(self.raw / "motion.jsonl", out / "motion.jsonl")

        with (
            mock.patch.multiple(
                F,
                R=state,
                frames=lambda _: self.raw,
                record_frame_mb=lambda *a: (1.405, 1),
                _record_identity=lambda *a: {},
            ),
            mock.patch.object(F, "motion_start") as start_motion,
            mock.patch.object(F, "motion_stop") as finish_motion,
            mock.patch.multiple(
                record,
                Recorder=FixtureRecorder,
                publish_identity=lambda *a: None,
                complete_identity=lambda *a: None,
            ),
        ):
            state.mkdir()
            for case in ("rect", "layers", "busy", "start-failed", "stop-failed"):
                with self.subTest(case=case):
                    destination = self.path / case
                    flags = [
                        "record",
                        str(destination),
                        "--rect",
                        "10,16,8,8",
                        "--min-frames",
                        "1",
                        "--fps=15",
                        "--seconds=4.2",
                        "--max-mb=96",
                        *(["--layers"] if case == "layers" else []),
                    ]
                    start_motion.reset_mock()
                    finish_motion.reset_mock()
                    start_motion.side_effect = {
                        "busy": F.Fail(
                            "busy", "another take on this device keeps the layer export"
                        ),
                        "start-failed": F.Fail("unsupported", "no export"),
                    }.get(case)
                    finish_motion.side_effect = (
                        F.Fail("usage", "no export")
                        if case == "stop-failed"
                        else stop_motion
                    )
                    if case in ("busy", "start-failed", "stop-failed"):
                        with self.assertRaisesRegex(
                            F.Fail,
                            "keeps the layer export" if case == "busy" else "no export",
                        ):
                            F.cmd_record(F.parser().parse_args(flags), session=session)
                        self.assertEqual(start_motion.call_count, 1)
                        self.assertEqual(list((state / "tmp").iterdir()), [])
                        continue
                    result = F.cmd_record(F.parser().parse_args(flags), session=session)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(
                        (start_motion.call_count, finish_motion.call_count), (1, 1)
                    )
                    self.assertTrue(result["region"]["moves"], result["region"])
                    self.assertEqual(
                        motion.png_read(destination / "frames/000000.png")[:2], (8, 8)
                    )
                    self.assertFalse((destination / "motion.jsonl").exists())
                    if case == "layers":
                        self.assertTrue((destination / "motion/motion.jsonl").exists())
                        self.assertEqual(result["motion"]["moved"][0]["id"], 42)
                    else:
                        self.assertFalse((destination / "motion").exists())
                        self.assertNotIn("motion", result)
                    self.assertEqual(list((state / "tmp").iterdir()), [])

    def test_a_background_take_refuses_busy_before_its_worker_starts(self) -> None:
        """review N2: the worker claims the export, so a busy one would only kill the worker; the parent refuses first, and
        d.record's caller sees busy and its next"""
        card_capture(self.raw)
        state = self.path / "live.json"
        parent = os.getppid()
        state.write_text(
            json.dumps({"pid": parent, "ticks": record.proc_start(parent)[0]})
        )
        with (
            mock.patch.multiple(
                F,
                R=self.path / "service",
                frames=lambda _: self.raw,
                record_frame_mb=lambda *a: (1.405, 1),
                _record_identity=lambda *a: {},
                _motion_state=lambda _s: state,
            ),
            mock.patch.object(subprocess, "Popen") as spawn,
        ):
            for flags in (["--rect", "10,16,8,8"], ["--layers"]):
                with (
                    self.subTest(flags=flags),
                    self.assertRaisesRegex(F.Fail, "keeps the layer export") as caught,
                ):
                    F.cmd_record(
                        F.parser().parse_args(
                            [
                                "record",
                                str(self.path / "bg"),
                                *flags,
                                "--background",
                                "--min-frames",
                                "1",
                                "--seconds=4.2",
                            ]
                        ),
                        session={"id": "r-bg"},
                    )
                self.assertEqual(caught.exception.kind, "busy")
            spawn.assert_not_called()

    def test_the_layer_export_has_one_live_holder(self) -> None:
        """record --layers/--element/--rect/--slowmo all claim the session's one layer export: a live holder refuses busy,
        a dead one is replaced, the holder itself may claim again"""
        state = self.path / "live.json"
        session = {"id": "r-claim"}
        with mock.patch.object(F, "_motion_state", return_value=state):
            F._claim_motion(session)
            self.assertEqual(json.loads(state.read_text())["pid"], os.getpid())
            F._claim_motion(session)  # the holder itself
            parent = os.getppid()
            ticks = record.proc_start(parent)[0]
            state.write_text(json.dumps({"pid": parent, "ticks": ticks}))
            with self.assertRaisesRegex(F.Fail, "keeps the layer export") as caught:
                F._claim_motion(session)
            self.assertEqual(caught.exception.kind, "busy")
            dead = subprocess.Popen(["true"])
            dead.wait()
            for gone in (
                {"pid": dead.pid},  # it died
                {
                    "pid": parent,
                    "ticks": ticks + 1,
                },  # its PID now names another process
                None,  # an unreadable claim
            ):
                with self.subTest(gone=gone):
                    state.write_text("" if gone is None else json.dumps(gone))
                    F._claim_motion(session)
                    self.assertEqual(json.loads(state.read_text())["pid"], os.getpid())


def analyze_cli(folder: Path, *words: str) -> dict[str, Any]:
    """what `frostline record analyze FOLDER WORDS --json` prints, read by the test itself"""
    done = subprocess.run(
        [str(region.FRONT), "record", "analyze", str(folder), *words, "--json"],
        capture_output=True,
        text=True,
        check=True,
    )
    return json.loads(done.stdout)


# every test here runs its script through the contained worker: a checkout without a built one (FROSTLINE_TEST_GORU, which
# pr_check sets) skips them, as test_goru_containment does, instead of failing each on "frostline-goru is missing"
@unittest.skipUnless(
    os.getenv("FROSTLINE_TEST_GORU") and _worker(),
    "requires a built frostline-goru worker",
)
class RecordBridge(unittest.TestCase):
    def setUp(self) -> None:
        # a take reserves room in the token's area: here a ledger, a spool and a disk floor of this test's own. The box's
        # free disk and other tests' reservations refused it `space` on a check runner with 9.9 GB free (12-03).
        own = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name, value in (
            ("CONF", own / "conf"),
            ("SPOOL", own / "spool"),
            ("MIN_FREE", -(1 << 62)),
        ):
            self.enterContext(mock.patch.object(run.AUTH, name, value))
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(scratch)}))
        self.raw = scratch / "fixture"
        self.export = card_capture(self.raw)
        self.calls: list[str] = []
        self.directory: Path | None = None
        self.fail_tap = False
        self.no_export = False  # the layer export failed: the take has no DIR/motion
        self.layers_error = ""  # what the stop said of a layer export that failed
        self.start_reply: dict[str, Any] | None = None  # a start the recorder refused

    def backend(self, argv: list[str], run_id: str, **kwargs: object) -> dict[str, Any]:
        """the record worker's two answers: `record DIR --background` and `record --stop DIR` (a region take crops; --layers
        keeps the layer export in DIR/motion, as capture.py does)"""
        self.assertEqual(argv[1:3], ["--device", "fake"])
        verb = argv[3]
        if verb == "record" and "--background" in argv:
            self.directory = Path(argv[4])
            self.assertTrue(any(arg.startswith("--owner=") for arg in argv))
            self.layers = "--layers" in argv
            self.target = [
                arg for arg in argv if arg.startswith(("--element=", "--rect="))
            ]
            self.calls.append("start")
            if self.start_reply is not None:
                return self.start_reply
        elif verb == "record" and "--stop" in argv:
            assert self.directory is not None
            self.assertEqual(Path(argv[-1]), self.directory)
            self.directory.mkdir(parents=True)
            stopped: dict[str, Any] = {
                "ok": True,
                "presented": 11,
                "missed": 0,
                "kept": 11,
            }
            if self.target:
                region.crop_take(
                    self.raw, self.directory, element="Card", export=self.export
                )
            else:
                shutil.copytree(self.raw / "frames", self.directory / "frames")
            if self.layers and not self.no_export:
                (self.directory / "motion").mkdir()
                shutil.copyfile(
                    self.raw / "motion.jsonl", self.directory / "motion/motion.jsonl"
                )
                stopped["motion"] = {"moved": motion.moved(self.export, 6)}
            if self.layers_error:
                stopped["motion"] = {
                    "error": self.layers_error.format(take=self.directory)
                }
            self.calls.append("stop")
            return stopped
        else:
            self.calls.append(verb)
            if self.fail_tap and verb == "tap":
                return {
                    "ok": False,
                    "error": "not-found",
                    "message": "Go is not visible",
                }
        return {"ok": True}

    def run_js(self, script: str, **options: bool) -> dict[str, Any]:
        return run.run_script(
            script,
            self.backend,
            device="fake",
            journal=False,
            goru_bin=str(_worker()),
            token_policy={"scopes": ["drive"], "devices": ["fake"], **TOKEN},
            **options,
        )

    def test_scoped_record_runs_callback_between_start_and_stop_and_attaches_one_image(
        self,
    ) -> None:
        result = self.run_js(
            """
            const r = d.record({target:{label:"Card"}, keep:true, during:()=>d.tap("Go")});
            console.log(JSON.stringify({ok:r.ok, frames:r.region.frames, attached:r.image_attached, presented:r.presented,
                missed:r.missed, kind:typeof r.artifact.id}));
        """,
            capture_images=True,
        )
        self.assertTrue(result["ok"], result)
        self.assertIn("--element=Card", self.target)
        self.assertEqual(self.calls, ["start", "tap", "wait", "stop"])
        self.assertEqual(
            json.loads(result["stdout"]),
            {
                "ok": True,
                "frames": 8,
                "attached": True,
                "presented": 11,
                "missed": 0,
                "kind": "string",
            },
        )
        self.assertEqual(len(result["_images"]), 1)
        self.assertTrue(
            base64.b64decode(result["_images"][0]["data"]).startswith(b"\x89PNG")
        )
        assert self.directory is not None
        self.assertFalse(
            self.directory.exists()
        )  # published as the run's recording artifact, then removed

    def test_without_keep_the_take_is_analysed_and_dropped_with_no_artifact(
        self,
    ) -> None:
        """root's ruling on review N1: only keep: true publishes the take; the analysis and frame timing come back either way"""
        with mock.patch.object(
            run.ART, "publish", side_effect=run.ART.publish
        ) as publish:
            result = self.run_js(
                'console.log(JSON.stringify(d.record({analyze:{elements:["Card"]}, during:()=>d.tap("Go")})));'
            )
        self.assertTrue(result["ok"], result)
        reply = json.loads(result["stdout"])
        self.assertNotIn("artifact", reply)
        publish.assert_not_called()
        self.assertEqual((reply["presented"], reply["missed"]), (11, 0))
        self.assertEqual(
            reply["analysis"]["moves"]["Card"],
            analyze_cli(self.raw, "--element", "Card")["moves"],
        )
        assert self.directory is not None
        self.assertFalse(self.directory.exists())

    def test_a_kept_take_reserves_its_published_copy_and_a_dropped_one_does_not(
        self,
    ) -> None:
        """review N5: the area holds the take, and with keep its published copy (512 MB each, plus 32 MB of export)"""
        for keep, mb in ((False, 512 + 32), (True, 2 * 512 + 32)):
            with (
                self.subTest(keep=keep),
                mock.patch.object(run.AUTH, "room", side_effect=run.AUTH.room) as room,
            ):
                result = self.run_js(
                    f'd.record({{keep:{json.dumps(keep)}, during:()=>d.tap("Go")}});'
                )
                self.assertTrue(result["ok"], result)
                self.assertEqual(room.call_args.args[1], mb << 20)

    def test_a_refused_start_keeps_its_code_and_next_and_names_no_kit_path(
        self,
    ) -> None:
        """review r3/r4: a busy layer export (refused by the background parent) or an unsupported start reaches the script as
        its own code, with its next, never as capture-start, and no message names the kit's front path, quoted or not"""
        for code, message in (
            (
                "busy",
                "another take on this device keeps the layer export (pid 4242): stop it first",
            ),
            (
                "unsupported",
                f"the kit's front {region.FRONT} is missing, and the take's moves are read with it",
            ),
            ("unsupported", f"[Errno 8] Exec format error: '{region.FRONT}'"),
        ):
            self.start_reply = {
                "ok": False,
                "error": code,
                "message": message,
                "next": "frostline record --stop DIR",
            }
            with self.subTest(message=message):
                result = self.run_js(
                    "try { d.record({layers:true, during:()=>d.tap('Go')}) } catch (e) {"
                    " console.log(JSON.stringify({code: e.code, next: e.next, message: e.message})) }"
                )
                got = json.loads(result["stdout"])
                self.assertEqual(
                    (got["code"], got["next"]),
                    (code, "frostline record --stop DIR"),
                    result,
                )
                self.assertNotIn(str(region.FRONT), got["message"])

    def test_a_failed_callback_still_stops_the_take(self) -> None:
        self.fail_tap = True
        result = self.run_js(
            'd.record({target:{label:"Card"}, during:()=>d.tap("Go")});'
        )
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"], "not-found")
        self.assertEqual(
            self.calls, ["start", "tap", "wait", "stop"]
        )  # the take is still settled, stopped and kept
        assert self.directory is not None
        self.assertFalse(self.directory.exists())

    def test_analysis_is_what_record_analyze_prints_on_the_take(self) -> None:
        """DESIGN-8d gate: the reply's analysis is `frostline record analyze TAKE/motion --element X --json` (and --stutter)"""
        result = self.run_js(
            """
            const r = d.record({layers:true, analyze:{elements:["Card"], stutter:true}, during:()=>d.tap("Go")});
            console.log(JSON.stringify(r));
        """
        )
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.layers)
        reply = json.loads(result["stdout"])
        self.assertEqual((reply["presented"], reply["missed"]), (11, 0))
        self.assertEqual(reply["moved"][0]["id"], 42)
        moves = analyze_cli(self.raw, "--element", "Card")["moves"]
        self.assertTrue(moves)
        self.assertEqual(reply["analysis"]["moves"], {"Card": moves})
        stutter = {
            k: v
            for k, v in analyze_cli(self.raw, "--stutter").items()
            if k not in ("ok", "dir")
        }
        self.assertEqual(reply["analysis"]["stutter"], stutter)
        self.assertNotIn("refused", reply["analysis"])

    def test_analysis_without_elements_fits_the_element_that_moved_most(self) -> None:
        result = self.run_js(
            'console.log(JSON.stringify(d.record({analyze:{}, during:()=>d.tap("Go")})));'
        )
        self.assertTrue(result["ok"], result)
        self.assertTrue(self.layers)  # analyze turns the layer export on
        reply = json.loads(result["stdout"])
        self.assertEqual(
            list(reply["analysis"]["moves"]), ["#42"]
        )  # by its layer id: a label can be shared
        self.assertEqual(
            reply["analysis"]["moves"]["#42"],
            analyze_cli(self.raw, "--element", "#42")["moves"],
        )

    def test_analysis_past_its_budget_is_refused_with_the_command_and_the_take_stays_ok(
        self,
    ) -> None:
        read = r"frostline artifacts save {id} take.tar, tar -xf take.tar -C DIR, then frostline record analyze DIR --element \"Card\"$"
        for keep, expect in (
            ("true", "^" + read.format(id="[0-9a-f]{32}")),
            ("false", "^record again with keep: true, then " + read.format(id="ID")),
        ):
            with (
                self.subTest(keep=keep),
                mock.patch.object(run, "RECORD_ANALYSIS_S", 0.0),
            ):
                result = self.run_js(
                    f'console.log(JSON.stringify(d.record({{keep:{keep}, analyze:{{elements:["Card"]}}, during:()=>d.tap("Go")}})));'
                )
                self.assertTrue(result["ok"], result)
                analysis = json.loads(result["stdout"])["analysis"]
                self.assertEqual(analysis["error"], "budget")
                self.assertEqual(analysis["moves"], {})
                self.assertIn("analysis budget", analysis["refused"]["Card"])
                self.assertRegex(analysis["next"], expect)
                self.assertIn(
                    "the kept take"
                    if keep == "true"
                    else "a take kept with keep: true",
                    analysis["message"],
                )

    def test_a_take_with_no_layer_export_skips_the_analysis_and_names_no_host_path(
        self,
    ) -> None:
        """review N3: no export (or a failed one) is a note, never a front run or a `next` that points at a take without it"""
        for case in ("missing", "failed"):
            self.no_export = case == "missing"
            self.layers_error = (
                "" if self.no_export else "motion stop could not write {take}/motion"
            )
            with self.subTest(case), mock.patch.object(region, "analyzed") as reads:
                result = self.run_js(
                    'console.log(JSON.stringify(d.record({analyze:{elements:["Card"]}, during:()=>d.tap("Go")})));'
                )
                self.assertTrue(result["ok"], result)
                reply = json.loads(result["stdout"])
                reads.assert_not_called()
                if self.no_export:
                    self.assertEqual(
                        reply["analysis"],
                        {"moves": {}, "note": "the take has no layer export"},
                    )
                else:
                    self.assertEqual(set(reply["analysis"]), {"moves", "note"})
                    self.assertRegex(
                        reply["analysis"]["note"],
                        r"^the take has no layer export: motion stop could not write out/",
                    )
                    self.assertNotIn(os.environ["XDG_STATE_HOME"], result["stdout"])

    def test_a_missing_front_is_refused_without_the_kit_path(self) -> None:
        with mock.patch.object(region, "FRONT", Path("/nonexistent/kit/bin/frostline")):
            result = self.run_js(
                'console.log(JSON.stringify(d.record({analyze:{elements:["Card"]}, during:()=>d.tap("Go")})));'
            )
        self.assertTrue(result["ok"], result)
        refused = json.loads(result["stdout"])["analysis"]["refused"]["Card"]
        self.assertTrue(refused.startswith("the kit's front is missing"), refused)
        self.assertNotIn("/nonexistent", result["stdout"])

    def test_a_take_that_cannot_be_kept_says_so_and_leaves_nothing(self) -> None:
        full = run.ART.ArtifactError("budget", "artifact catalog is full")
        with mock.patch.object(run.ART, "publish", side_effect=full):
            result = self.run_js('d.record({keep:true, during:()=>d.tap("Go")});')
        self.assertFalse(result["ok"], result)
        self.assertEqual(result["error"], "budget")
        self.assertIn(
            "keep: true could not keep it: artifact catalog is full", result["message"]
        )
        self.assertIn(
            "Without keep the reply still has the analysis", result["message"]
        )
        assert self.directory is not None
        self.assertFalse(self.directory.exists())

    def test_a_slow_analysis_stops_at_the_budget_and_starts_nothing_after_it(
        self,
    ) -> None:
        """the 2 s cap is the call's: a front still running at the budget is stopped, and no later fit is started"""
        started = Path(self.enterContext(tempfile.TemporaryDirectory())) / "started"
        slow = started.with_name("slow-front")
        slow.write_text(f"#!/bin/sh\necho x >> {started}\nexec sleep 5\n")
        slow.chmod(0o755)
        with (
            mock.patch.object(run, "RECORD_ANALYSIS_S", 0.5),
            mock.patch.object(region, "FRONT", slow),
            mock.patch.object(region, "analyzed", side_effect=region.analyzed) as reads,
        ):
            t0 = time.monotonic()
            result = self.run_js(
                'const r = d.record({analyze:{elements:["Card"], stutter:true}, during:()=>d.tap("Go")});'
                " console.log(JSON.stringify(r.analysis));"
            )
            waited = time.monotonic() - t0
        self.assertTrue(result["ok"], result)
        analysis = json.loads(result["stdout"])
        self.assertEqual(analysis["error"], "budget")
        self.assertEqual(set(analysis["refused"]), {"Card", "--stutter"})
        self.assertEqual(reads.call_count, 1)  # the stutter read was never started
        self.assertEqual(started.read_text(), "x\n")
        self.assertLess(waited, 4)  # not the front's 5 s

    def test_six_elements_are_refused_before_the_take(
        self,
    ) -> None:
        six = ["A", "B", "C", "D", "E", "F"]
        result = self.run_js(
            f"d.record({{analyze:{{elements:{json.dumps(six)}}}, during:()=>d.tap('Go')}});"
        )
        self.assertFalse(result["ok"], result)
        self.assertIn("at most 5 elements", result["message"])
        self.assertIn(
            "record with keep: true, then frostline artifacts save ID take.tar, tar -xf take.tar -C DIR, then frostline record analyze DIR --element LABEL",
            result["message"],
        )
        self.assertEqual(self.calls, [])
        broker = run.Broker(mock.Mock(), run_id="rec", device="fake", journal=False)
        refused = broker.handle(
            {"op": "record", "args": {"action": "start", "analyze": {"elements": six}}}
        )
        self.assertFalse(refused["ok"])
        self.assertIn("at most 5 elements", refused["message"])
        broker.exec_cli.assert_not_called()

    def test_permission_and_fourth_image_are_checked_before_start(self) -> None:
        backend = mock.Mock()
        request = {"op": "record", "args": {"action": "start", "target": "Card"}}
        installed_only = run.Broker(
            backend,
            run_id="rec",
            device="fake",
            capture_images=True,
            journal=False,
            token_policy={"scopes": ["install"], "devices": ["fake"], **TOKEN},
        )
        self.assertEqual(installed_only.handle(request)["error"], "scope")
        broker = run.Broker(
            backend, run_id="rec", device="fake", capture_images=True, journal=False
        )
        broker.images.extend([{}, {}, {}])
        self.assertEqual(broker.handle(request)["error"], "image-budget")
        backend.assert_not_called()
