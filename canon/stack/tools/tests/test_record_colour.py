"""p-video-colour (12-08): a take's video and its frame PNGs keep the device's colours in every viewer.

The take's frames are sRGB. With no colour tags, ffmpeg converted them to YUV with the BT.601 matrix, and QuickTime, Safari and Chrome
read untagged HD video as BT.709: greens went dull and reds went orange. These tests encode known colours through both of the
recorder's encoders (the quality path from frames.ffconcat, and the fast path from raw BGRA on stdin), then check that:
- a decode that follows the stream's tags, the way a player does, gets the colours back within 2/255. An untagged stream is
  decoded as BT.709, which is what those players assume for HD;
- ffprobe reports the tags: BT.709 matrix and primaries, the sRGB transfer curve, limited range.
The frames themselves are sRGB, as the Mac simulator's are (`simctl io screenshot` stores sRGB values, Display P3 colours clipped,
under an sRGB chunk; MEASURED 12-08), so every PNG the tools write from a frame carries an sRGB chunk right after IHDR (PngTags).
The video tests need ffmpeg and ffprobe on PATH (or FROSTLINE_FFMPEG); without them they skip.
Run: python3 -m unittest canon/stack/tools/tests/test_record_colour.py"""

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True
import frostline_record as REC  # noqa: E402

RGB = tuple[int, int, int]
# sRGB patches, 2 columns x 4 rows: saturated primaries plus a grey, a sky blue, a skin tone and near-black
PATCHES: list[RGB] = [
    (255, 0, 0),
    (0, 200, 80),
    (40, 90, 255),
    (255, 200, 0),
    (128, 128, 128),
    (64, 160, 224),
    (224, 172, 140),
    (20, 20, 20),
]
PW, PH = 34, 33  # odd frame sides (67 x 131), so the even-side pad runs too
W, H = 2 * PW - 1, 4 * PH - 1
MATRIX = {
    "bt709": "bt709",
    "smpte170m": "bt601",
    "bt470bg": "bt601",
}  # ffprobe colour_space -> swscale matrix name


def rgba_frame() -> bytes:
    out = bytearray(W * H * 4)
    for y in range(H):
        for x in range(W):
            r, g, b = PATCHES[min(y // PH, 3) * 2 + min(x // PW, 1)]
            out[(y * W + x) * 4 : (y * W + x) * 4 + 4] = bytes((r, g, b, 255))
    return bytes(out)


def tools() -> tuple[str | None, str | None]:
    ff = REC.ffmpeg()
    if not ff:
        return None, None
    beside = Path(ff).with_name("ffprobe")
    return ff, shutil.which("ffprobe") or (str(beside) if beside.is_file() else None)


def tags(probe: str, video: str | Path) -> dict[str, str]:
    entries = "stream=pix_fmt,color_range,color_space,color_transfer,color_primaries"
    argv = [
        probe,
        "-v",
        "error",
        "-select_streams",
        "v:0",
        "-of",
        "json",
        "-show_entries",
        entries,
        str(video),
    ]
    return json.loads(
        subprocess.run(argv, capture_output=True, text=True, check=True).stdout
    )["streams"][0]


def decoded_patches(ff: str, probe: str, video: str | Path) -> list[RGB]:
    """the first frame decoded to sRGB the way a player does: the matrix and range the stream is tagged with (BT.709 limited when
    untagged, as QuickTime, Safari and Chrome assume for HD), sampled at each patch's centre"""
    t = tags(probe, video)
    matrix = MATRIX.get(t.get("color_space", ""), "bt709")
    rng = "pc" if t.get("color_range") == "pc" else "tv"
    vf = f"scale=in_color_matrix={matrix}:in_range={rng}:flags=accurate_rnd+full_chroma_int,format=rgb24"
    argv = [
        ff,
        "-v",
        "error",
        "-i",
        str(video),
        "-frames:v",
        "1",
        "-vf",
        vf,
        "-f",
        "rawvideo",
        "-",
    ]
    raw = subprocess.run(argv, capture_output=True, check=True).stdout
    width = W + 1  # the even-side pad adds one column
    out: list[RGB] = []
    for r in range(4):
        for c in range(2):
            at = ((r * PH + PH // 2) * width + c * PW + PW // 2) * 3
            out.append((raw[at], raw[at + 1], raw[at + 2]))
    return out


def worst(got: list[RGB], sent: list[RGB]) -> int:
    return max(
        abs(a - b)
        for g, p in zip(got, sent, strict=True)
        for a, b in zip(g, p, strict=True)
    )


class TakeColours(unittest.TestCase):
    def setUp(self) -> None:
        ff, probe = tools()
        if not (ff and probe):
            self.skipTest(
                "no ffmpeg/ffprobe for the colour round trip (FROSTLINE_FFMPEG)"
            )
        self.ff, self.probe = ff, probe
        self.dir = Path(tempfile.mkdtemp(prefix="fl-colour-"))
        self.addCleanup(shutil.rmtree, self.dir, True)

    def check(self, video: str | Path, sent: list[RGB] = PATCHES) -> None:
        got = decoded_patches(self.ff, self.probe, video)
        self.assertLessEqual(worst(got, sent), 2, f"decoded {got}, sent {sent}")
        t = tags(self.probe, video)
        found = (
            t.get("color_space"),
            t.get("color_primaries"),
            t.get("color_transfer"),
            t.get("color_range"),
        )
        self.assertEqual(found, ("bt709", "bt709", REC.VIDEO_TRC, "tv"), t)
        self.assertEqual(t.get("pix_fmt"), "yuv420p")

    def quality_take(self) -> None:
        (self.dir / "frames").mkdir()
        (self.dir / "frames" / "000001.png").write_bytes(REC.png(rgba_frame(), W, H))
        concat = "ffconcat version 1.0\nfile frames/000001.png\nduration 0.5\nfile frames/000001.png\noption framerate 1000\n"
        (self.dir / "frames.ffconcat").write_text(concat)

    def test_quality_path_mp4_is_tagged_and_round_trips(self) -> None:
        self.quality_take()
        r = REC.encode(self.dir, None, 1, video_format="mp4")
        self.assertEqual(r["encode_status"], "complete", r)
        self.check(r["video"])
        self.assertIn(b"colr", Path(r["video"]).read_bytes())  # the mp4 colr atom

    def test_quality_path_mkv_is_tagged_and_round_trips(self) -> None:
        self.quality_take()
        r = REC.encode(self.dir, None, 1, video_format="mkv")
        self.assertEqual(r["encode_status"], "complete", r)
        self.check(r["video"])

    def test_fast_path_is_tagged_and_round_trips_through_the_mp4_remux(self) -> None:
        (self.dir / "frames").mkdir()
        argv = REC.encoder_command("fast", W, H, self.dir)
        assert argv is not None
        subprocess.run(argv, input=rgba_frame() * 3, check=True, timeout=120)
        # the fast path reads BGRA, so the frame above reached it with red and blue swapped
        self.check(self.dir / "video.mkv", [(b, g, r) for r, g, b in PATCHES])
        # `watch --video` keeps a fast take as video.mp4 by a -c copy remux: the tags travel in the H.264 stream
        import frostline_run as RUN

        (self.dir / "kept").mkdir()
        with mock.patch.object(
            RUN.shutil, "which", lambda name: self.ff if name == "ffmpeg" else None
        ):  # it looks on PATH only
            self.assertEqual(
                RUN._keep_watch_video(self.dir, self.dir / "kept"), "video.mp4"
            )
        kept = self.dir / "kept" / "video.mp4"
        t = tags(self.probe, kept)
        found = (
            t.get("color_space"),
            t.get("color_primaries"),
            t.get("color_transfer"),
            t.get("color_range"),
        )
        self.assertEqual(found, ("bt709", "bt709", REC.VIDEO_TRC, "tv"), t)
        self.assertIn(b"colr", kept.read_bytes())


class EncoderArgv(unittest.TestCase):
    """the matrix and the tags on the ffmpeg command lines themselves: these run on a box without ffmpeg"""

    def setUp(self) -> None:
        patcher = mock.patch.object(REC, "ffmpeg", lambda: "/usr/bin/ffmpeg")
        patcher.start()
        self.addCleanup(patcher.stop)

    def assert_converts_and_tags(self, argv: list[str]) -> None:
        self.assertTrue(
            argv[argv.index("-vf") + 1].endswith("," + REC.VIDEO_COLOUR_VF), argv
        )
        # the whole chain: this scale must output yuv420p itself, or an auto-inserted one converts with BT.601 again
        self.assertEqual(
            REC.VIDEO_COLOUR_VF,
            "scale=out_color_matrix=bt709:out_range=tv:flags=accurate_rnd,format=yuv420p",
        )
        at = argv.index("-color_range")
        tagged = dict(zip(argv[at::2], argv[at + 1 :: 2], strict=False))
        want = {
            "-color_range": "tv",
            "-colorspace": "bt709",
            "-color_primaries": "bt709",
            "-color_trc": "iec61966-2-1",
        }
        self.assertEqual({k: tagged.get(k) for k in want}, want)

    def test_quality_encode_converts_and_tags(self) -> None:
        for video_format in ("mp4", "mkv"):
            with (
                tempfile.TemporaryDirectory() as d,
                mock.patch.object(REC.subprocess, "run") as run,
            ):
                run.return_value = subprocess.CompletedProcess([], 0, "", "")
                self.assertEqual(
                    REC.encode(d, None, 1, video_format=video_format)["encode_status"],
                    "complete",
                )
                argv = run.call_args.args[0]
                self.assert_converts_and_tags(argv)
                movflags = (
                    argv[argv.index("-movflags") + 1] if "-movflags" in argv else None
                )
                self.assertEqual(
                    movflags, "+faststart+write_colr" if video_format == "mp4" else None
                )

    def test_fast_encoder_converts_and_tags(self) -> None:
        argv = REC.encoder_command("fast", W, H, "/o", ts_n=2)
        assert argv is not None
        self.assert_converts_and_tags(argv)

    def test_frame_png_writers_label_the_frames_srgb(self) -> None:
        argv = REC.encoder_command("full", W, H, "/o")
        assert argv is not None
        self.assertEqual(
            argv[argv.index("-vf") + 1],
            "setparams=color_primaries=bt709:color_trc=iec61966-2-1",
        )


def chunks(data: bytes) -> list[tuple[str, bytes]]:
    """[(type, body)] of a PNG, every CRC checked"""
    assert data[:8] == b"\x89PNG\r\n\x1a\n", data[:8]
    out, i = [], 8
    while i < len(data):
        (n,) = struct.unpack(">I", data[i : i + 4])
        kind, body = data[i + 4 : i + 8], data[i + 8 : i + 8 + n]
        assert (
            struct.unpack(">I", data[i + 8 + n : i + 12 + n])[0]
            == zlib.crc32(kind + body) & 0xFFFFFFFF
        ), kind
        out.append((kind.decode(), body))
        i += 12 + n
    return out


class PngTags(unittest.TestCase):
    def assert_srgb(self, data: bytes) -> None:
        got = chunks(data)
        self.assertEqual(got[0][0], "IHDR")
        self.assertEqual(
            got[1], ("sRGB", b"\x00"), [k for k, _ in got]
        )  # rendering intent 0, as the Mac's screenshots
        self.assertNotIn(
            "iCCP", [k for k, _ in got]
        )  # sRGB and iCCP must not both be present

    def test_frame_pngs_are_tagged_srgb(self) -> None:
        frame = rgba_frame()
        self.assert_srgb(REC.png(frame, W, H))
        self.assert_srgb(REC.png(frame, W, H, alpha=True))

    def test_mcp_clip_is_tagged_srgb(self) -> None:
        import frostline_mcpimg as IMG

        clip, _ = IMG.apng([(W, H, rgba_frame())] * 2, [100, 100])
        assert clip is not None
        self.assert_srgb(clip)

    def test_strip_png_is_tagged_srgb(self) -> None:
        import frostline_motion as MO

        with tempfile.TemporaryDirectory() as d:
            MO.png_write(Path(d) / "s.png", W, H, rgba_frame())
            self.assert_srgb((Path(d) / "s.png").read_bytes())

    def test_ffmpeg_frame_pngs_are_tagged_srgb(self) -> None:
        ff, _ = tools()
        if not ff:
            self.skipTest(
                "no ffmpeg/ffprobe for the colour round trip (FROSTLINE_FFMPEG)"
            )
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "frames").mkdir()
            argv = REC.encoder_command("full", W, H, d)
            assert argv is not None
            subprocess.run(argv, input=rgba_frame(), check=True, timeout=120)
            got = dict(chunks((Path(d) / "frames" / "000001.png").read_bytes()))
            self.assertIn(
                got.get("sRGB"), (b"\x00", b"\x01"), list(got)
            )  # ffmpeg writes intent 1, with cHRM and gAMA
            self.assertNotIn("iCCP", got)


if __name__ == "__main__":
    unittest.main()
