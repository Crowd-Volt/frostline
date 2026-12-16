"""An animated card fixture evaluated on the app clock through the capture paths."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_motion as motion
import frostline_record as record
import frostline_region_record as region
import record_analyze_front
from _scratch import run_folder_tmp
from test_flow_maestro import F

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


# a run's picture budget (codemode/run maxRunImageBytes); d.record's bridge is codemode/run misc_record_bridge_linux_test.go
MAX_RUN_IMAGE_BYTES = 512 * 1024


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
            self.crop, 8, False, MAX_RUN_IMAGE_BYTES, expected_end=(74, 16, 8, 8)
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
        out, _ = region.contact_strip(self.crop, 5, True, MAX_RUN_IMAGE_BYTES)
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
            region.contact_strip(self.crop, 8, True, MAX_RUN_IMAGE_BYTES)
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
