"""The tools that copy or record a device's frames files (the audio capture, the motion export, the recorder's framebuffer
and present record, the shader counters and the frame-budget journal) read them as guest files: the app can replace any of
these names, or the frames folder itself, with a link to a host file, a FIFO, a hard link or a sparse file. A link or a
swapped folder is refused (no host byte reaches the output), a FIFO never blocks, a sparse file is read only up to its cap,
and a plain file is still copied or recorded.
Run: python3 -m unittest canon.stack.tools.tests.test_guest_tool_copies"""

import json
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import tracemalloc
import unittest
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
sys.dont_write_bytecode = True
import frostline_audio as FA  # noqa: E402
import frostline_motion as FM  # noqa: E402
import frostline_record as REC  # noqa: E402

W, H = 40, 30
N = W * H * 4
CANARY = b"HOST-CANARY-"


def finishes(fn: Callable[[], Any], timeout: float = 3.0) -> tuple[bool, Any]:
    """(finished_within_timeout, result or the exception raised): proves a reader does not block on a FIFO."""
    box: dict[str, Any] = {}

    def run() -> None:
        try:
            box["r"] = fn()
        except Exception as e:  # noqa: BLE001 - the case asserts on it
            box["r"] = e

    t = threading.Thread(target=run, daemon=True)
    t.start()
    t.join(timeout)
    return (not t.is_alive()), box.get("r")


def wav(frames: int) -> bytes:
    return (
        b"RIFF"
        + bytes(40)
        + bytes(range(256)) * (frames * 4 // 256)
        + bytes(frames * 4 % 256)
    )


def present_header(count: int = 7, w: int = W, h: int = H) -> bytes:
    head = REC.HDR.pack(REC.MAGIC, 1, 2, count, 123456789, 1.0, 1.0, w, h, 1, 0)
    return head + bytes(64 - len(head)) + struct.pack("<IIQQQ", 0x4F434C46, 1, 2, 5, 99)


class GuestFrames(unittest.TestCase):
    """state/dn-0123abcd/p/frames, the layout of a device below the state root; host/ is outside it"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="fl-copies-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.state = self.root / "state"
        self.prefix = self.state / "dn-0123abcd" / "p"
        self.frames = self.prefix / "frames"
        self.frames.mkdir(parents=True)
        self.out = self.root / "out"
        self.out.mkdir()
        self.host = self.root / "host"
        self.host.mkdir()
        env = mock.patch.dict(os.environ, {"FROSTLINE_STATE": str(self.state)})
        env.start()
        self.addCleanup(env.stop)

    def canary(self, name: str, data: bytes) -> Path:
        p = self.host / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p

    def swap_frames(self, files: dict[str, bytes]) -> None:
        """frames/ replaced by a link to a host folder holding the same names"""
        for name, data in files.items():
            self.canary("frames/" + name, data)
        shutil.rmtree(self.frames)
        os.symlink(self.host / "frames", self.frames)

    def assert_no_canary(self, where: Path | None = None) -> None:
        for p in (where or self.out).rglob("*"):
            if p.is_file() and not p.is_symlink():
                self.assertNotIn(CANARY, p.read_bytes(), p)


class AudioCopy(GuestFrames):
    def setUp(self) -> None:
        super().setUp()
        self.audio = self.frames / "audio"
        self.audio.mkdir()
        self.dst = self.out / "audio.wav"

    def test_plain_capture_is_copied_with_its_header(self) -> None:
        (self.audio / "device.wav").write_bytes(wav(100))
        (self.audio / "device.json").write_text(json.dumps({"rate": 44100}))
        r = FA.copy(self.audio, self.dst)
        self.assertEqual((r["frames"], r["seconds"]), (100, round(100 / 44100, 3)))
        data = self.dst.read_bytes()
        self.assertEqual(len(data), 44 + 400)
        self.assertEqual(struct.unpack_from("<I", data, 24)[0], 44100)
        self.assertEqual(data[44:], wav(100)[44:])

    def test_link_to_a_host_file_is_refused(self) -> None:
        os.symlink(self.canary("secret.wav", CANARY * 4096), self.audio / "device.wav")
        with self.assertRaises(OSError):
            FA.copy(self.audio, self.dst)
        self.assert_no_canary()

    def test_fifo_capture_and_sidecar_do_not_block(self) -> None:
        os.mkfifo(self.audio / "device.wav")
        os.mkfifo(self.audio / "device.json")
        done, result = finishes(lambda: FA.copy(self.audio, self.dst))
        self.assertTrue(done, "the audio copy blocked on a FIFO")
        self.assertIsInstance(result, OSError)
        done, result = finishes(lambda: FA.meta(self.audio))
        self.assertTrue(done, "the capture's sidecar read blocked on a FIFO")
        self.assertEqual(result, {})

    def test_sparse_capture_is_copied_up_to_the_cap(self) -> None:
        with (self.audio / "device.wav").open("wb") as f:
            f.write(wav(10))
            f.truncate(64 << 20)
        with mock.patch.object(FA, "MAX_FRAMES", 1000, create=True):
            r = FA.copy(self.audio, self.dst)
        self.assertEqual(r["frames"], 1000)
        self.assertEqual(self.dst.stat().st_size, 44 + 4000)

    def test_hard_link_is_refused(self) -> None:
        os.link(self.canary("secret.wav", CANARY * 4096), self.audio / "device.wav")
        with self.assertRaises(OSError):
            FA.copy(self.audio, self.dst)
        self.assert_no_canary()

    def test_swapped_frames_folder_is_refused(self) -> None:
        self.swap_frames(
            {"audio/device.wav": CANARY * 4096, "audio/device.json": b'{"rate": 48000}'}
        )
        with self.assertRaises(OSError):
            FA.copy(self.frames / "audio", self.dst)
        self.assert_no_canary()


class MotionCopy(GuestFrames):
    def collect(self, max_mb: float = 512) -> bytes:
        path, _ = FM.collect(self.frames, self.out, max_mb)
        return path.read_bytes()

    def test_plain_segments_are_copied_older_first(self) -> None:
        (self.frames / "frostline-motion.1.jsonl").write_bytes(b'{"k":"meta"}\n')
        (self.frames / "frostline-motion.jsonl").write_bytes(b'{"k":"F","n":1}\n')
        self.assertEqual(self.collect(), b'{"k":"meta"}\n{"k":"F","n":1}\n')

    def test_link_to_a_host_file_is_not_copied(self) -> None:
        (self.frames / "frostline-motion.1.jsonl").write_bytes(b"own\n")
        os.symlink(
            self.canary("secret", CANARY * 100), self.frames / "frostline-motion.jsonl"
        )
        self.assertEqual(self.collect(), b"own\n")
        self.assert_no_canary()

    def test_fifo_segment_does_not_block(self) -> None:
        os.mkfifo(self.frames / "frostline-motion.jsonl")
        done, result = finishes(self.collect)
        self.assertTrue(done, "the motion export blocked on a FIFO")
        self.assertEqual(result, b"")

    def test_sparse_segment_over_the_budget_is_refused(self) -> None:
        with (self.frames / "frostline-motion.jsonl").open("wb") as f:
            f.truncate(64 << 20)
        done, result = finishes(lambda: self.collect(max_mb=1))
        self.assertTrue(done)
        self.assertIsInstance(result, FM.MotionError)
        self.assertFalse((self.out / "motion.jsonl").exists())

    def test_hard_link_is_not_copied(self) -> None:
        os.link(
            self.canary("secret", CANARY * 100), self.frames / "frostline-motion.jsonl"
        )
        self.assertEqual(self.collect(), b"")
        self.assert_no_canary()

    def test_swapped_frames_folder_is_not_copied(self) -> None:
        self.swap_frames(
            {
                "frostline-motion.jsonl": CANARY * 100,
                "frostline-motion.1.jsonl": CANARY * 100,
            }
        )
        self.assertEqual(self.collect(), b"")
        self.assert_no_canary()


class RecorderFrames(GuestFrames):
    """the framebuffer and present record the recorder reads every frame"""

    def recorder(self, seconds: float = 0.3) -> REC.Recorder:
        return REC.Recorder(
            self.frames, self.out / "take", seconds, raw=True, writers=1, size=(W, H)
        )

    def take(self, seconds: float = 0.3) -> dict[str, Any]:
        return self.recorder(seconds).run()

    def test_plain_framebuffer_is_recorded(self) -> None:
        (self.frames / "display.rgba").write_bytes(b"\x10\x20\x30\xff" * (W * H))
        s = self.take()
        self.assertEqual(s["clock"], "observed")
        self.assertGreaterEqual(s["kept"], 1)
        self.assertEqual(
            (self.out / "take" / "frames.raw").read_bytes()[:N],
            b"\x10\x20\x30\xff" * (W * H),
        )

    def test_plain_present_record_is_read(self) -> None:
        (self.frames / "display.present").write_bytes(present_header())
        self.assertEqual(REC.read_header(self.frames / "display.present")["count"], 7)
        self.assertEqual(
            REC.read_composed(self.frames / "display.present"), {"count": 5, "ns": 99}
        )

    def test_link_to_a_host_framebuffer_is_refused(self) -> None:
        os.symlink(self.canary("rgba", CANARY * N), self.frames / "display.rgba")
        done, result = finishes(self.take, 10)
        self.assertTrue(done)
        self.assertIsInstance(result, REC.NoFirstFrame)
        self.assert_no_canary()

    def test_link_to_a_host_present_record_is_not_read(self) -> None:
        (self.frames / "display.rgba").write_bytes(bytes(N))
        os.symlink(
            self.canary("present", present_header()), self.frames / "display.present"
        )
        self.assertIsNone(REC.read_header(self.frames / "display.present"))
        self.assertIsNone(REC.read_composed(self.frames / "display.present"))
        self.assertEqual(self.take()["clock"], "observed")

    def test_fifo_framebuffer_and_present_record_do_not_block(self) -> None:
        os.mkfifo(self.frames / "display.present")
        for fn in (
            lambda: REC.read_header(self.frames / "display.present"),
            lambda: REC.read_composed(self.frames / "display.present"),
        ):
            done, result = finishes(fn)
            self.assertTrue(done, "a present record read blocked on a FIFO")
            self.assertIsNone(result)
        os.mkfifo(self.frames / "display.rgba")
        done, result = finishes(self.take, 10)
        self.assertTrue(done, "record blocked on a FIFO")
        self.assertIsInstance(result, REC.NoFirstFrame)

    def test_sparse_present_record_reads_its_header_only(self) -> None:
        with (self.frames / "display.present").open("wb") as f:
            f.write(present_header())
            f.truncate(1 << 30)
        tracemalloc.start()
        try:
            self.assertEqual(
                REC.read_header(self.frames / "display.present")["count"], 7
            )
            self.assertEqual(
                REC.read_composed(self.frames / "display.present")["count"], 5
            )
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 1 << 20)

    def test_hard_link_is_refused(self) -> None:
        os.link(self.canary("rgba", CANARY * N), self.frames / "display.rgba")
        os.link(
            self.canary("present", present_header()), self.frames / "display.present"
        )
        self.assertIsNone(REC.read_header(self.frames / "display.present"))
        done, result = finishes(self.take, 10)
        self.assertTrue(done)
        self.assertIsInstance(result, REC.NoFirstFrame)
        self.assert_no_canary()

    def test_swapped_frames_folder_is_refused(self) -> None:
        self.swap_frames(
            {"display.rgba": CANARY * N, "display.present": present_header()}
        )
        self.assertIsNone(REC.read_header(self.frames / "display.present"))
        done, result = finishes(self.take, 10)
        self.assertTrue(done)
        self.assertIsInstance(result, REC.NoFirstFrame)
        self.assert_no_canary()

    def sized(self, w: int, h: int) -> None:
        """a present record naming a WxH display, and a sparse framebuffer of that size"""
        (self.frames / "display.present").write_bytes(present_header(w=w, h=h))
        with (self.frames / "display.rgba").open("wb") as f:
            f.truncate(w * h * 4)

    def test_an_oversized_frame_in_the_present_record_is_refused(self) -> None:
        for w, h in ((16384, 16384), (4097, 4096)):
            with self.subTest(size=(w, h)):
                self.sized(w, h)
                tracemalloc.start()
                try:
                    done, result = finishes(self.take, 10)
                    peak = tracemalloc.get_traced_memory()[1]
                finally:
                    tracemalloc.stop()
                self.assertTrue(done)
                self.assertIsInstance(result, ValueError)
                self.assertLess(peak, 16 << 20)

    def test_large_frames_wait_for_the_writers_in_bounded_memory(self) -> None:
        self.sized(2048, 2048)  # 16 MiB a frame: a display bigger than any device's
        rec = self.recorder()
        rec.run()
        self.assertLessEqual(rec.q.maxsize * (16 << 20), 512 << 20)
        self.assertGreaterEqual(rec.q.maxsize, 4)

    def test_framebuffer_cut_during_a_take_does_not_kill_the_recorder(self) -> None:
        """the app owns display.rgba and can cut it while the recorder reads it (a mapped page past the end is SIGBUS)"""
        fb = self.frames / "display.rgba"
        fb.write_bytes(b"\x01\x02\x03\xff" * (W * H))
        control = self.out / "control"
        control.mkdir()
        child = (
            f"import sys; sys.path.insert(0, {str(HERE)!r}); import frostline_record as REC; from pathlib import Path\n"
            f"s = REC.Recorder(Path(sys.argv[1]), Path(sys.argv[2]), 20.0, raw=True, writers=1, size=({W}, {H}),\n"
            "                 control_out=sys.argv[3]).run()\n"
            "print(s['kept'])\n"
        )
        p = subprocess.Popen(
            [
                sys.executable,
                "-c",
                child,
                str(self.frames),
                str(self.out / "take"),
                str(control),
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 20
            while (
                time.monotonic() < deadline
                and p.poll() is None
                and not (control / "capture-ready").exists()
            ):
                time.sleep(0.02)
            self.assertTrue(
                (control / "capture-ready").exists(),
                "the take never kept its first frame",
            )
            with fb.open("r+b") as f:
                f.truncate(0)
            time.sleep(
                0.5
            )  # the recorder reads the framebuffer every millisecond meanwhile
            (control / "stop").touch()
            _, err = p.communicate(timeout=30)
        finally:
            if p.poll() is None:
                p.kill()
                p.wait()
        self.assertEqual(p.returncode, 0, err.decode(errors="replace")[-400:])


class RecorderSummaryFiles(GuestFrames):
    """shader-counters.json and frame-budget.events, read when a take finishes"""

    def finish(self) -> dict[str, Any]:
        r = REC.Recorder(self.frames, self.out, 1)
        r.w, r.h, r.scale, r.clock = W, H, 1, "present"
        r.started_ns, r.ended_ns = 0, 10**9
        r.counts = {
            "missed": 0,
            "torn_retries": 0,
            "restarts": 0,
            "first_count": 0,
            "last_count": 0,
        }
        return r.finish()

    COUNTERS = json.dumps({"gl_shader_build_failed": 4242}).encode()
    EVENTS = b"1 100000000 B\n1 200000000 P\n1 300000000 E\n"

    def test_plain_counters_and_events_are_read(self) -> None:
        (self.frames / "shader-counters.json").write_bytes(self.COUNTERS)
        (self.prefix / "frames.g1").mkdir()
        (self.prefix / "frames.g1" / "frame-budget.events").write_bytes(self.EVENTS)
        s = self.finish()
        self.assertEqual(s["gl_shader_build_failed"], 4242)
        self.assertEqual(
            REC.frame_budget(self.frames, 0, 10**9)["throttled_samples"], 1
        )

    def test_links_to_host_files_are_not_read(self) -> None:
        os.symlink(
            self.canary("counters", self.COUNTERS), self.frames / "shader-counters.json"
        )
        os.symlink(
            self.canary("events", self.EVENTS), self.frames / "frame-budget.events"
        )
        self.assertNotIn("gl_shader_build_failed", self.finish())
        self.assertIsNone(REC.frame_budget(self.frames, 0, 10**9))

    def test_linked_generation_folder_is_not_read(self) -> None:
        self.canary("gen/frame-budget.events", self.EVENTS)
        os.symlink(self.host / "gen", self.prefix / "frames.g1")
        self.assertIsNone(REC.frame_budget(self.frames, 0, 10**9))

    def test_fifos_do_not_block(self) -> None:
        os.mkfifo(self.frames / "shader-counters.json")
        os.mkfifo(self.frames / "frame-budget.events")
        done, result = finishes(self.finish)
        self.assertTrue(done, "finishing a take blocked on a FIFO")
        self.assertIsInstance(result, dict)
        self.assertNotIn("frame_budget", result)

    def test_sparse_files_are_read_up_to_their_cap(self) -> None:
        with (self.frames / "shader-counters.json").open("wb") as f:
            f.write(self.COUNTERS)
            f.truncate(1 << 30)
        with (self.frames / "frame-budget.events").open("wb") as f:
            f.truncate(256 << 20)
        tracemalloc.start()
        try:
            s = self.finish()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertNotIn("gl_shader_build_failed", s)
        self.assertLess(peak, 64 << 20)

    def test_hard_links_are_not_read(self) -> None:
        os.link(
            self.canary("counters", self.COUNTERS), self.frames / "shader-counters.json"
        )
        os.link(self.canary("events", self.EVENTS), self.frames / "frame-budget.events")
        self.assertNotIn("gl_shader_build_failed", self.finish())
        self.assertIsNone(REC.frame_budget(self.frames, 0, 10**9))

    def test_swapped_frames_folder_is_not_read(self) -> None:
        self.swap_frames(
            {"shader-counters.json": self.COUNTERS, "frame-budget.events": self.EVENTS}
        )
        self.assertNotIn("gl_shader_build_failed", self.finish())
        self.assertIsNone(REC.frame_budget(self.frames, 0, 10**9))


if __name__ == "__main__":
    unittest.main()
