"""A take's video is video.mp4, which QuickTime, Safari, Chrome and Slack open. The native recorder's encoder writes a fragmented MP4
while the take runs, so what is on disk plays even if the encoder is killed, and the take ends by remuxing it. Before this the default
was Matroska, which QuickTime does not open, and whose first 7 seconds were still in ffmpeg's memory (MEASURED 12-13).

The cases with ffmpeg mocked run anywhere; the ones that encode need ffmpeg and ffprobe (or FROSTLINE_FFMPEG) and skip without them.
Run: python3 -m unittest canon/stack/tools/tests/test_record_video.py"""

import json
import shutil
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.dont_write_bytecode = True
import frostline_record as REC  # noqa: E402
from _scratch import run_folder_tmp  # noqa: E402

run_folder_tmp()  # fixtures in a device run folder: the audio capture is opened beneath it, as in production

W, H = 64, 48
NO_FFMPEG = "no ffmpeg/ffprobe for the take's MP4"


def probe_tool() -> str | None:
    ff = REC.ffmpeg()
    if not ff:
        return None
    beside = Path(ff).with_name("ffprobe")
    return shutil.which("ffprobe") or (str(beside) if beside.is_file() else None)


def streams(probe: str, video: Path) -> list[dict]:
    argv = [probe, "-v", "error", "-count_packets", "-of", "json", "-show_entries"]
    argv += ["stream=codec_type,codec_name,pix_fmt,level,nb_read_packets", str(video)]
    run = subprocess.run(argv, capture_output=True, text=True, timeout=60)
    return json.loads(run.stdout or "{}").get("streams", [])


class Take(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)

    def names(self) -> list[str]:
        return sorted(p.name for p in self.d.iterdir())


class Finishing(Take):
    """finish_video with ffmpeg mocked: what is left on disk, and what the take says, whichever way the remux goes"""

    argv: list[str]

    def finish(self, returncode: int) -> dict:
        (self.d / REC.VIDEO_UNFINISHED).write_bytes(b"live")

        def ran(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
            self.argv = argv
            (Path(str(kw["cwd"])) / argv[-1]).write_bytes(b"remuxed")
            return subprocess.CompletedProcess(argv, returncode, "", "disk full")

        with mock.patch.object(REC.subprocess, "run", side_effect=ran):
            return REC.finish_video(self.d)

    def test_success_leaves_only_the_mp4(self) -> None:
        result = self.finish(0)
        want = {"video": str(self.d / "video.mp4"), "encode_status": "ok"}
        self.assertEqual(result, want)
        self.assertEqual(self.names(), ["video.mp4"])
        self.assertEqual(self.argv[self.argv.index("-c:v") + 1], "copy")  # no re-encode
        self.assertIn("+faststart+write_colr", self.argv)

    def test_failure_keeps_the_live_file_and_names_it(self) -> None:
        result = self.finish(1)
        self.assertEqual(result["video"], str(self.d / "video.unfinished.mp4"))
        self.assertEqual(result["encode_status"], "unfinished")
        self.assertIn("video.unfinished.mp4", result["why"])
        self.assertIn("disk full", result["why"])
        self.assertEqual(self.names(), ["video.unfinished.mp4"])  # no half-written mp4
        self.assertEqual((self.d / "video.unfinished.mp4").read_bytes(), b"live")


class RealEncoder(Take):
    def setUp(self) -> None:
        super().setUp()
        probe = probe_tool()
        if not probe:
            self.skipTest(NO_FFMPEG)
        self.probe = probe

    def test_a_killed_encoder_leaves_a_video_that_plays(self) -> None:
        argv = REC.encoder_command("fast", W, H, self.d)
        assert argv is not None
        encoder = subprocess.Popen(argv, stdin=subprocess.PIPE)
        assert encoder.stdin is not None
        try:
            for i in range(90):  # 3 s at 30 frames a second, as a moving screen
                encoder.stdin.write(bytes((i % 256, 90, 200, 255)) * (W * H))
                encoder.stdin.flush()
                time.sleep(1 / 30)
        finally:
            encoder.kill()
            encoder.wait()
            encoder.stdin.close()
        video = streams(self.probe, self.d / REC.VIDEO_UNFINISHED)
        self.assertTrue(video, "nothing playable was left on disk")
        self.assertGreaterEqual(int(video[0]["nb_read_packets"]), 30)
        self.assertEqual(
            (video[0]["codec_name"], video[0]["pix_fmt"]), ("h264", "yuv420p")
        )

    def test_a_3x_take_stays_at_a_level_apple_decodes(self) -> None:
        """x264 takes the input's 1000 fps timebase for the frame rate: a 3x phone came out level 6.2, and Apple decodes to 5.2"""
        w, h = 1206, 2622
        frame = bytes((10, 90, 200, 255)) * (w * h)
        live = REC.encoder_command("fast", w, h, self.d)
        assert live is not None
        subprocess.run(live, input=frame * 3, check=True, timeout=120)
        (self.d / "frames").mkdir()
        (self.d / "frames" / "000000.png").write_bytes(REC.png(frame, w, h))
        entry = "file frames/000000.png\noption framerate 1000\n"
        concat = "ffconcat version 1.0\n" + entry + "duration 0.1\n" + entry
        (self.d / "frames.ffconcat").write_text(concat)
        self.assertEqual(REC.encode(self.d, None, 1)["encode_status"], "complete")
        for name in (REC.VIDEO_UNFINISHED, REC.VIDEO):
            self.assertLessEqual(
                streams(self.probe, self.d / name)[0]["level"], 52, name
            )

    def test_a_take_with_device_audio_is_h264_and_aac_in_mp4(self) -> None:
        (self.d / "frames").mkdir()
        frame = bytes((10, 90, 200, 255)) * (W * H)
        (self.d / "frames" / "000000.png").write_bytes(REC.png(frame, W, H))
        entry = "file frames/000000.png\noption framerate 1000\n"
        concat = "ffconcat version 1.0\n" + entry + "duration 1.0\n" + entry
        (self.d / "frames.ffconcat").write_text(concat)
        rows = [{"t_ms": 0.0, "present_ns": 10**9}]
        take = {"frames": rows, "origin_ns": 10**9, "window_ms": 1000.0}
        (self.d / "frames.json").write_text(json.dumps(take))
        audio = self.d / "capture"
        audio.mkdir()
        meta = {"rate": 48000, "epoch": {"monotonic_ns": 10**9}}
        (audio / "device.json").write_text(json.dumps(meta))
        samples = struct.pack("<hh", 8000, -8000) * 48000
        (audio / "device.wav").write_bytes(b"\0" * 44 + samples)
        result = REC.encode(self.d, None, 1, audio_dir=audio)
        self.assertEqual(result["encode_status"], "complete", result)
        self.assertEqual(result["video"], str(self.d / "video.mp4"))
        codecs = {
            s["codec_type"]: s["codec_name"]
            for s in streams(self.probe, self.d / "video.mp4")
        }
        self.assertEqual(codecs, {"video": "h264", "audio": "aac"})
        data = (self.d / "video.mp4").read_bytes()
        self.assertLess(data.index(b"moov"), data.index(b"mdat"))  # faststart
        self.assertNotIn("video.writing.mp4", self.names())

    def heard(self, video: Path) -> list[float]:
        """the seconds of VIDEO at which its sound begins"""
        argv = [str(REC.ffmpeg()), "-v", "info", "-i", str(video), "-af"]
        argv += ["silencedetect=n=-30dB:d=0.1", "-f", "null", "-"]
        run = subprocess.run(argv, capture_output=True, text=True, timeout=60)
        rows = [r for r in run.stderr.splitlines() if "silence_end" in r]
        return [float(r.split("silence_end: ")[1].split()[0]) for r in rows]

    def live_take(self, epoch_ns: int) -> tuple[REC.FrameStream, Path]:
        """two seconds of frames through the live encoder, and a phone whose sound begins 1 s after the first one's present"""
        host = self.d / "host"
        host.mkdir()
        out = self.d / "out"
        out.mkdir()
        command = REC.encoder_command("fast", W, H, out)
        stream = REC.FrameStream(host, out, "fast", cmd=command, pace=lambda ns: ns)
        raw = (host / REC.NATIVE_RAW).open("wb")
        idx = (host / REC.NATIVE_IDX).open("w")
        idx.write(f"native-rec 1 w={W} h={H} scale=1\n")
        idx.flush()
        stream.start()
        first = time.monotonic_ns()
        for i in range(40):
            raw.write(bytes((i % 256, 90, 200, 255)) * (W * H))
            raw.flush()
            idx.write(f"{i + 1} {time.monotonic_ns()} 0 0 0 1\n")
            idx.flush()
            time.sleep(0.05)
        raw.close()
        idx.close()
        self.assertTrue(stream.finish())
        audio = self.d / "capture"
        audio.mkdir()
        meta = {"rate": 48000, "epoch": {"monotonic_ns": first - epoch_ns}}
        (audio / "device.json").write_text(json.dumps(meta))
        still = b"\0" * 4 * round((epoch_ns / 1e9 + 1) * 48000)
        loud = struct.pack("<hh", 8000, -8000) * 24000
        (audio / "device.wav").write_bytes(b"\0" * 44 + still + loud + b"\0" * 192000)
        return stream, audio

    def test_a_live_take_has_the_sound_at_its_own_moment(self) -> None:
        """`record --native --video` had no sound at all; here the capture began 5 s before the take"""
        stream, audio = self.live_take(5 * 10**9)
        zero = stream.video_zero_ns()
        out = self.d / "out"
        assert zero is not None
        said = REC.finish_video(out, sound=(audio, zero, 2.0))
        self.assertEqual(said["encode_status"], "ok", said)
        self.assertEqual(said["audio"]["track"], "aac", said)
        self.assertEqual(said["audio"]["wav_s"], 2.0)  # not the 7.5 s of the capture
        codecs = [s["codec_type"] for s in streams(self.probe, out / REC.VIDEO)]
        self.assertEqual(codecs, ["video", "audio"])
        self.assertAlmostEqual(self.heard(out / REC.VIDEO)[0], 1.0, delta=0.15)
        self.assertEqual([p.name for p in out.glob("*.wav")], [])

    def test_a_sound_that_cannot_go_in_does_not_cost_the_video(self) -> None:
        stream, audio = self.live_take(0)
        (audio / "device.json").write_text("{}")
        out = self.d / "out"
        zero = stream.video_zero_ns()
        assert zero is not None
        said = REC.finish_video(out, sound=(audio, zero, 2.0))
        self.assertEqual(said["encode_status"], "ok", said)
        self.assertIsNone(said["audio"]["track"])
        codecs = [s["codec_type"] for s in streams(self.probe, out / REC.VIDEO)]
        self.assertEqual(codecs, ["video"])


if __name__ == "__main__":
    unittest.main()
