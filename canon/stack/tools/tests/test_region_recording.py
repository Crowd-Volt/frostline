"""An animated card fixture evaluated on the app clock through the capture paths."""

import base64
import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import Any
from unittest import mock

import frostline_client_main as client
import frostline_motion as motion
import frostline_record as record
import frostline_region_record as region
import frostline_run as run
import record_analyze_front
from test_flow_maestro import F
from test_goru_containment import _worker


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
        self.assertEqual(
            (out["time_scale"], out["presented"], out["expected_presented"]),
            (4, 11, 11),
        )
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
            motion.Motion(self.raw),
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

    def test_watch_window_fits_the_record_budget_and_publishes_only_the_crop(
        self,
    ) -> None:
        card_capture(self.raw)
        state = self.path / "service"
        session = {"id": "r-region"}
        destination = self.path / "retained"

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
                self.assertGreater(seconds, 4)
                self.assertLessEqual(seconds * 15 * 1.405, 96)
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

        argv = [
            "record",
            str(destination),
            "--rect",
            "10,16,8,8",
            "--min-frames",
            "1",
            "--watch-window",
            "--fps=15",
            "--seconds=8",
            "--max-mb=96",
        ]
        with (
            mock.patch.multiple(
                F,
                R=state,
                frames=lambda _: self.raw,
                record_frame_mb=lambda *a: (1.405, 1),
                _record_identity=lambda *a: {},
                _motion_state=lambda *a: state / "motion-live.json",
            ),
            mock.patch.object(F, "motion_start") as start_motion,
            mock.patch.object(
                F, "motion_stop", side_effect=stop_motion
            ) as finish_motion,
            mock.patch.multiple(
                record,
                Recorder=FixtureRecorder,
                publish_identity=lambda *a: None,
                complete_identity=lambda *a: None,
            ),
        ):
            state.mkdir()
            marker = state / "motion-live.json"
            for case in (
                "available",
                "busy",
                "start-failed",
                "stop-failed",
                "ordinary",
                "explicit-busy",
                "explicit-start-failed",
                "explicit-stop-failed",
            ):
                with self.subTest(case=case):
                    destination = self.path / case
                    argv[1] = str(destination)
                    flags = (
                        argv
                        if case != "ordinary"
                        else [
                            "--seconds=4.2" if word == "--seconds=8" else word
                            for word in argv
                            if word != "--watch-window"
                        ]
                    )
                    explicit = case.startswith("explicit-")
                    condition = case.removeprefix("explicit-")
                    if explicit:
                        flags = [*flags, "--motion"]
                    if condition == "busy":
                        marker.touch()
                    else:
                        marker.unlink(missing_ok=True)
                    start_motion.reset_mock()
                    finish_motion.reset_mock()
                    start_motion.side_effect = (
                        F.Fail("unsupported", "no export")
                        if condition == "start-failed"
                        else None
                    )
                    finish_motion.side_effect = (
                        F.Fail("usage", "no export")
                        if condition == "stop-failed"
                        else stop_motion
                    )
                    if explicit:
                        with self.assertRaisesRegex(
                            F.Fail,
                            "motion capture" if condition == "busy" else "no export",
                        ):
                            F.cmd_record(F.parser().parse_args(flags), session=session)
                        continue
                    result = F.cmd_record(F.parser().parse_args(flags), session=session)
                    self.assertTrue(result["ok"], result)
                    self.assertEqual(
                        start_motion.call_count, int(case not in ("busy", "ordinary"))
                    )
                    self.assertEqual(
                        finish_motion.call_count,
                        int(case in ("available", "stop-failed")),
                    )
                    if case == "available":
                        self.assertTrue(result["region"]["moves"], result["region"])
                    else:
                        self.assertEqual(result["region"]["moves"], [])
                        self.assertIn(
                            "no layer export", result["region"]["no_track_reason"]
                        )
                    self.assertEqual(
                        motion.png_read(destination / "frames/000000.png")[:2], (8, 8)
                    )
                    self.assertFalse((destination / "motion.jsonl").exists())
                    self.assertEqual(list((state / "tmp").iterdir()), [])

    def test_legacy_watch_durations_compile_to_typed_options(self) -> None:
        from frostline_run_verbs import watch_action

        self.assertEqual(
            watch_action({"name": "key", "args": {"pos": ["return"], "hold-ms": 500}}),
            'd.key("return",{"holdMs": 500})',
        )
        for verb in ("tap", "type", "key"):
            with self.subTest(verb=verb):
                action = watch_action(
                    {"name": verb, "args": {"pos": ["Go"], "expect-timeout": "5s"}}
                )
                self.assertIn('"expect": {"timeout": 5.0}', action)

    def test_cli_uses_the_same_watch_and_preserves_image(self) -> None:
        image = {"type": "image", "mimeType": "image/png", "data": "fixture"}
        output = io.StringIO()

        def execute(
            argv: list[str], json_out: bool, interactive: bool, inline_script: str = ""
        ) -> None:
            self.assertIn("d.watch", inline_script)
            self.assertIn('d.tap({"label": "Card"},{})', inline_script)
            self.assertTrue(json_out)
            print(
                json.dumps(
                    {
                        "ok": True,
                        "run_id": "test-run",
                        "_images": [image],
                        "stdout": '{"ok":true,"frames":8,"actions":[{"ok":true}]}',
                    }
                )
            )

        with (
            mock.patch.object(client, "run_as_caller", side_effect=execute),
            redirect_stdout(output),
        ):
            self.assertEqual(
                client.watch_as_caller(["0,0,40,40", "--during", "tap Card"], False),
                0,
            )
        self.assertEqual(json.loads(output.getvalue())["_images"], [image])

    def test_watch_video_needs_an_out_folder(self) -> None:
        output = io.StringIO()
        with redirect_stdout(output):
            rc = client.watch_as_caller(
                ["0,0,40,40", "--during", "tap Card", "--video"], False
            )
        said = json.loads(output.getvalue())
        self.assertEqual((rc, said["error"]), (2, "usage"))
        self.assertIn("--out", said["message"])

    def test_watch_refuses_an_out_folder_only_frostline_sees(self) -> None:
        tmp = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        record = tmp / "userns.json"
        record.write_text("{}")
        out = tmp / "state" / "w1"
        output = io.StringIO()
        with (
            mock.patch.object(client, "STATE_VIEW", str(tmp / "state")),
            mock.patch.object(client, "NAMESPACE_RECORD", str(record)),
            mock.patch.object(client, "run_as_caller") as acted,
            redirect_stdout(output),
        ):
            rc = client.watch_as_caller(
                ["0,0,40,40", "--during", "tap Card", "--out", str(out)], False
            )
            with self.assertRaisesRegex(OSError, "would not be at that path"):
                client.OutputDirectory(out)
        said = json.loads(output.getvalue())
        self.assertEqual((rc, said["error"]), (2, "usage"), said)
        self.assertFalse(acted.called)
        self.assertFalse(out.parent.exists())

    def test_watch_video_is_kept_in_out_as_the_caller(self) -> None:
        image = {
            "type": "image",
            "mimeType": "image/png",
            "data": base64.b64encode(b"\x89PNG fixture").decode(),
        }
        output = io.StringIO()
        seen = {}

        def execute(
            argv: list[str], json_out: bool, interactive: bool, inline_script: str = ""
        ) -> None:
            seen["dir"] = os.environ.get(
                "FROSTLINE_WATCH_VIDEO"
            )  # what the broker of this process leaves the video in
            Path(str(seen["dir"]), "video.mp4").write_bytes(b"mp4 fixture")
            print(
                json.dumps(
                    {
                        "ok": True,
                        "run_id": "r",
                        "_images": [image],
                        "stdout": '{"ok":true,"frames":8,"video":"video.mp4","actions":[{"ok":true}]}',
                    }
                )
            )

        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "kept"
            with (
                mock.patch.object(client, "run_as_caller", side_effect=execute),
                redirect_stdout(output),
            ):
                rc = client.watch_as_caller(
                    ["0,0,40,40", "--during", "tap Card", "--video", "--out", str(out)],
                    False,
                )
            self.assertEqual(rc, 0, output.getvalue())
            self.assertEqual((out / "video.mp4").read_bytes(), b"mp4 fixture")
            self.assertEqual(
                sorted(path.name for path in out.iterdir()),
                ["strip.png", "video.mp4", "watch.json"],
            )
        self.assertIsNone(
            os.environ.get("FROSTLINE_WATCH_VIDEO")
        )  # the broker's folder is not left set
        self.assertFalse(os.path.exists(seen["dir"]))

    def test_the_broker_keeps_the_recorders_video_as_mp4_or_as_it_is(self) -> None:
        import frostline_run as RUN

        with tempfile.TemporaryDirectory() as folder:
            take, kept = Path(folder, "take"), Path(folder, "kept")
            take.mkdir()
            kept.mkdir()
            self.assertIsNone(
                RUN._keep_watch_video(take, kept)
            )  # the recorder made none
            (take / "video.mkv").write_bytes(b"mkv fixture")
            with mock.patch.object(RUN.shutil, "which", return_value=None):
                self.assertEqual(RUN._keep_watch_video(take, kept), "video.mkv")
            self.assertEqual((kept / "video.mkv").read_bytes(), b"mkv fixture")

            def remux(argv: list[str], **_: object) -> mock.Mock:
                self.assertEqual(
                    argv[argv.index("-c") + 1], "copy"
                )  # a remux, not a re-encode
                Path(argv[-1]).write_bytes(b"mp4 fixture")
                return mock.Mock(returncode=0)

            with (
                mock.patch.object(RUN.shutil, "which", return_value="/usr/bin/ffmpeg"),
                mock.patch.object(RUN.subprocess, "run", remux),
            ):
                self.assertEqual(RUN._keep_watch_video(take, kept), "video.mp4")


@unittest.skipUnless(_worker(), "requires a built goru worker")
class WatchBridge(unittest.TestCase):
    def setUp(self) -> None:
        # a watch reserves room in the token's area: here a ledger, a spool and a disk floor of this test's own. The box's
        # free disk and other tests' reservations refused it `space` on a check runner with 9.9 GB free (12-03).
        own = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        for name, value in (
            ("CONF", own / "conf"),
            ("SPOOL", own / "spool"),
            ("MIN_FREE", -(1 << 62)),
        ):
            self.enterContext(mock.patch.object(run.AUTH, name, value))

    def test_scoped_watch_runs_callback_between_ready_and_stop_and_attaches_one_image(
        self,
    ) -> None:
        scratch = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(scratch)}))
        raw = scratch / "fixture"
        export = card_capture(raw)
        calls = []
        directory = None
        fail_tap = False

        def backend(argv: list[str], run_id: str, **kwargs: object) -> dict[str, Any]:
            nonlocal directory
            self.assertEqual(argv[1:3], ["--device", "fake"])
            verb = argv[3]
            if verb == "record" and "--background" in argv:
                directory = Path(argv[4])
                self.assertIn("--element=Card", argv)
                self.assertTrue(any(arg.startswith("--owner=") for arg in argv))
                calls.append("start-ready")
            elif verb == "record" and "--stop" in argv:
                assert directory is not None
                self.assertEqual(Path(argv[-1]), directory)
                directory.mkdir(parents=True)
                region.crop_take(raw, directory, element="Card", export=export)
                calls.append("stop")
            else:
                calls.append(verb)
                if fail_tap and verb == "tap":
                    return {
                        "ok": False,
                        "error": "not-found",
                        "message": "Go is not visible",
                    }
            return {"ok": True}

        result = run.run_script(
            """
            const r = d.watch({target:{label:"Card"}, during:()=>d.tap("Go")});
            console.log(JSON.stringify({ok:r.ok, frames:r.frames, attached:r.image_attached}));
        """,
            backend,
            device="fake",
            capture_images=True,
            journal=False,
            goru_bin=str(_worker()),
            token_policy={"scopes": ["drive"], "devices": ["fake"], **TOKEN},
        )
        self.assertTrue(result["ok"], result)
        self.assertEqual(calls, ["start-ready", "tap", "wait", "stop"])
        self.assertEqual(
            json.loads(result["stdout"]), {"ok": True, "frames": 8, "attached": True}
        )
        self.assertEqual(len(result["_images"]), 1)
        self.assertTrue(
            base64.b64decode(result["_images"][0]["data"]).startswith(b"\x89PNG")
        )
        assert directory is not None
        self.assertFalse(directory.exists())

        fail_tap = True
        calls.clear()
        output = io.StringIO()

        def execute(
            argv: list[str], json_out: bool, interactive: bool, *, inline_script: str
        ) -> None:
            result = run.run_script(
                inline_script,
                backend,
                device="fake",
                capture_images=True,
                journal=False,
                goru_bin=str(_worker()),
                token_policy={"scopes": ["drive"], "devices": ["fake"], **TOKEN},
            )
            self.assertTrue(
                result["ok"], result
            )  # the generated script caught the miss: the run goes on and reports it in actions
            print(json.dumps(result))

        with (
            mock.patch.object(client, "run_as_caller", side_effect=execute),
            redirect_stdout(output),
        ):
            rc = client.watch_as_caller(["Card", "--during", 'tap "Go"'], False)
        self.assertEqual(rc, 2)
        failed = json.loads(output.getvalue())
        self.assertEqual(failed["error"], "not-found")
        self.assertEqual(failed["message"], "Go is not visible")
        self.assertEqual(
            failed["actions"],
            [{"ok": False, "error": "not-found", "message": "Go is not visible"}],
        )
        self.assertEqual(
            calls, ["start-ready", "tap", "wait", "stop"]
        )  # a caught miss no longer skips the settle
        self.assertEqual(len(failed["_images"]), 1)
        self.assertTrue(
            base64.b64decode(failed["_images"][0]["data"]).startswith(b"\x89PNG")
        )

    def test_permission_and_fourth_image_are_checked_before_start(self) -> None:
        backend = mock.Mock()
        request = {"op": "watch", "args": {"action": "start", "target": "Card"}}
        installed_only = run.Broker(
            backend,
            run_id="watch",
            device="fake",
            capture_images=True,
            journal=False,
            token_policy={"scopes": ["install"], "devices": ["fake"], **TOKEN},
        )
        self.assertEqual(installed_only.handle(request)["error"], "scope")
        broker = run.Broker(
            backend, run_id="watch", device="fake", capture_images=True, journal=False
        )
        broker.images.extend([{}, {}, {}])
        self.assertEqual(broker.handle(request)["error"], "image-budget")
        backend.assert_not_called()
