"""The core's readers of a device's frames files (the native screenshot's answer, the appearance readback, the flow step's
framebuffer snapshot, a live motion ring, the context receipts' listing) and exec's program check read them as guest files:
the app can replace any of these names, or frames/ itself, with a link to a host file, a FIFO, a hard link or a sparse file.
A link or a swapped folder is refused (no host byte reaches the caller), a FIFO never blocks, a sparse file is read only up
to its cap, and a plain file is still read.
Run: python3 -m unittest canon.stack.tools.tests.test_guest_core_frames"""

import json
import os
import secrets
import shutil
import struct
import sys
import tempfile
import threading
import tracemalloc
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(Path(__file__).resolve().parent))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
sys.dont_write_bytecode = True
from _scratch import scratch_dir  # noqa: E402

STATE = Path(scratch_dir(prefix="fl-core-frames-"))
os.environ["FROSTLINE_STATE"] = str(STATE)
import frostline_core as F  # noqa: E402
import frostline_exec as FE  # noqa: E402
import frostline_framelogs as FL  # noqa: E402
import frostline_motion as FM  # noqa: E402
import frostline_runs as FRU  # noqa: E402

CANARY = b"HOST-CANARY-"
W, H = 4, 3
SEQ_NS = (
    5_000_000_000  # native_frame's request number is time_ns() // 1000 % 2e9: 5000000
)
PRESENT = struct.Struct("<IIQQQddIIII")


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


def sparse(path: Path, head: bytes, size: int) -> None:
    with path.open("wb") as f:
        f.write(head)
        f.truncate(size)


class GuestFrames(unittest.TestCase):
    """STATE/dn-<hex>/p/frames, the layout of a device below the state root; host/ is outside it"""

    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="fl-core-frames-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.run_root = STATE / ("dn-" + secrets.token_hex(4))
        self.addCleanup(shutil.rmtree, self.run_root, True)
        self.prefix = self.run_root / "p"
        self.frames = self.prefix / "frames"
        self.frames.mkdir(parents=True)
        self.host = self.root / "host"
        self.host.mkdir()
        self.s = {"id": "dev", "frames": str(self.frames)}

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


class NativeShot(GuestFrames):
    ANSWER = json.dumps({"ok": True, "w": W, "h": H, "scale": 1}).encode()

    def setUp(self) -> None:
        super().setUp()
        self.js = self.frames / "frostline-native-shot-5000000.json"
        self.bgra = self.frames / "frostline-native-shot-5000000.bgra"

    def shot(self) -> tuple[bool, Any]:
        with mock.patch.object(F.time, "time_ns", return_value=SEQ_NS):
            return finishes(lambda: F.native_frame(self.s, timeout=1.0), 10)

    def assert_refused(self) -> None:
        done, result = self.shot()
        self.assertTrue(done, "the native screenshot blocked")
        self.assertIsInstance(result, F.Fail)
        self.assertNotIn(CANARY, repr(result).encode())

    def test_plain_answer_is_the_screenshot(self) -> None:
        self.js.write_bytes(self.ANSWER)
        self.bgra.write_bytes(b"\x01\x02\x03\xff" * (W * H))
        done, result = self.shot()
        self.assertTrue(done)
        self.assertEqual(result[:3], (b"\x03\x02\x01\xff" * (W * H), W, H))

    def shots_answered(self, *errors: str) -> tuple[Any, int]:
        """the screenshot from a phone that answers the first requests with ERRORS and then with a picture; how often it was asked"""
        asked, real = [], F.OA.write_beneath

        def answer(root: Path, path: Path, data: bytes) -> None:
            real(root, path, data)
            seq = int(data.split()[0])
            asked.append(seq)
            said = self.ANSWER
            if len(asked) <= len(errors):
                said = json.dumps(
                    {"ok": False, "error": errors[len(asked) - 1]}
                ).encode()
            else:
                (self.frames / f"frostline-native-shot-{seq}.bgra").write_bytes(
                    b"\x01\x02\x03\xff" * (W * H)
                )
            (self.frames / f"frostline-native-shot-{seq}.json").write_bytes(said)

        with mock.patch.object(F.OA, "write_beneath", answer):
            done, result = finishes(lambda: F.native_frame(self.s, timeout=5.0), 10)
        self.assertTrue(done)
        self.assertEqual(len(set(asked)), len(asked))
        return result, len(asked)

    def test_a_render_that_failed_once_is_asked_for_again(self) -> None:
        result, asked = self.shots_answered("render failed")
        self.assertEqual((result[1:3], asked), ((W, H), 2))

    def test_a_render_that_keeps_failing_is_the_failure(self) -> None:
        result, asked = self.shots_answered(*["render failed"] * 9)
        self.assertIsInstance(result, F.Fail)
        self.assertIn("render failed", str(result))
        self.assertEqual(asked, F.NATIVE_TRIES)

    def test_another_failure_is_not_asked_for_again(self) -> None:
        result, asked = self.shots_answered("write failed")
        self.assertIsInstance(result, F.Fail)
        self.assertEqual(asked, 1)

    def test_link_to_a_host_file_is_refused(self) -> None:
        self.js.write_bytes(self.ANSWER)
        os.symlink(self.canary("pixels", CANARY * 4), self.bgra)
        self.assert_refused()

    def test_linked_answer_is_refused(self) -> None:
        os.symlink(self.canary("answer", self.ANSWER), self.js)
        self.bgra.write_bytes(bytes(W * H * 4))
        self.assert_refused()

    def test_fifos_do_not_block(self) -> None:
        self.js.write_bytes(self.ANSWER)
        os.mkfifo(self.bgra)
        self.assert_refused()
        os.mkfifo(self.js)
        self.assert_refused()

    def test_sparse_pixels_are_read_up_to_the_answer_size(self) -> None:
        self.js.write_bytes(self.ANSWER)
        sparse(self.bgra, b"", 256 << 20)
        tracemalloc.start()
        try:
            self.assert_refused()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 16 << 20)

    def test_hard_link_is_refused(self) -> None:
        self.js.write_bytes(self.ANSWER)
        os.link(self.canary("pixels", CANARY * 4), self.bgra)
        self.assert_refused()

    def test_swapped_frames_folder_is_refused(self) -> None:
        self.swap_frames({self.js.name: self.ANSWER, self.bgra.name: CANARY * 4})
        done, result = self.shot()
        self.assertTrue(done)
        self.assertIsInstance(result, Exception)
        self.assertNotIn(CANARY, repr(result).encode())


class Appearance(GuestFrames):
    READBACK = (
        b"scenes=1 sent=1 same=0 pending=0 refused=0 completed=1 failed=0 timeout=0\n"
    )

    def appear(self, plant: Callable[[Path], object]) -> tuple[bool, Any]:
        readback = self.frames / "scene-appearance"

        def send_plan(s: dict, steps: list) -> tuple[int, dict]:
            plant(readback)
            return 1, {"status": "done"}

        with (
            mock.patch.object(F, "live_session", return_value=self.s),
            mock.patch.object(F, "send_plan", send_plan),
            mock.patch.object(F, "frame_bytes", return_value=b""),
            mock.patch.object(F, "content_sha", return_value="same"),
            mock.patch.object(F, "session_time_scale", return_value=1),
        ):
            return finishes(
                lambda: F.cmd_appearance(SimpleNamespace(style="dark", wait=0.5)), 10
            )

    def assert_not_read(self, plant: Callable[[Path], object]) -> None:
        done, out = self.appear(plant)
        self.assertTrue(done, "the appearance readback blocked")
        self.assertIsInstance(out, dict)
        self.assertIsNone(out["host"])

    def test_plain_readback_is_read(self) -> None:
        done, out = self.appear(lambda p: p.write_bytes(self.READBACK))
        self.assertTrue(done)
        self.assertEqual((out["host"]["completed"], out["applied_scenes"]), (1, 1))

    def test_link_to_a_host_file_is_not_read(self) -> None:
        self.assert_not_read(
            lambda p: os.symlink(self.canary("readback", self.READBACK), p)
        )

    def test_fifo_does_not_block(self) -> None:
        self.assert_not_read(os.mkfifo)

    def test_sparse_readback_is_read_up_to_its_cap(self) -> None:
        tracemalloc.start()
        try:
            done, out = self.appear(lambda p: sparse(p, self.READBACK, 256 << 20))
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertTrue(done)
        self.assertLess(peak, 16 << 20)

    def test_hard_link_is_not_read(self) -> None:
        self.assert_not_read(
            lambda p: os.link(self.canary("readback", self.READBACK), p)
        )

    def test_swapped_frames_folder_is_not_read(self) -> None:
        self.swap_frames({"scene-appearance": self.READBACK})
        self.assert_not_read(lambda p: None)


class FlowFrame(GuestFrames):
    PIXELS = b"\x05\x06\x07\xff" * (W * H)
    HEADER = PRESENT.pack(0x52504C46, 1, 2, 9, 123, 1.0, 1.0, W, H, 1, 0)

    def snap(self) -> tuple[bool, Any]:
        with (
            mock.patch.object(F, "screen_size", return_value=(W, H)),
            mock.patch.object(F.DEMAND, "fresh_frame", return_value={"served": True}),
        ):
            return finishes(lambda: F.flow_frame(self.s))

    def plant(self, present: bytes = HEADER, pixels: bytes = PIXELS) -> None:
        (self.frames / "display.present").write_bytes(present)
        (self.frames / "display.rgba").write_bytes(pixels)

    def assert_refused(self) -> None:
        done, result = self.snap()
        self.assertTrue(done, "the flow snapshot blocked")
        raw, meta = result
        self.assertIsNone(raw)
        self.assertEqual(meta["quality"], "missing")

    def test_plain_frame_is_read(self) -> None:
        self.plant()
        done, (raw, meta) = self.snap()
        self.assertTrue(done)
        self.assertEqual((raw, meta["quality"]), (self.PIXELS, "valid"))

    def test_links_to_host_files_are_refused(self) -> None:
        os.symlink(self.canary("present", self.HEADER), self.frames / "display.present")
        os.symlink(self.canary("pixels", CANARY * 4), self.frames / "display.rgba")
        self.assert_refused()

    def test_fifo_does_not_block(self) -> None:
        (self.frames / "display.present").write_bytes(self.HEADER)
        os.mkfifo(self.frames / "display.rgba")
        self.assert_refused()

    def test_sparse_framebuffer_is_read_up_to_its_size(self) -> None:
        (self.frames / "display.present").write_bytes(self.HEADER)
        sparse(self.frames / "display.rgba", b"", 256 << 20)
        done, (raw, meta) = self.snap()
        self.assertTrue(done)
        self.assertEqual((raw, meta["quality"]), (None, "wrong-size"))

    def test_hard_link_is_refused(self) -> None:
        (self.frames / "display.present").write_bytes(self.HEADER)
        os.link(self.canary("pixels", CANARY * 4), self.frames / "display.rgba")
        self.assert_refused()

    def test_swapped_frames_folder_is_refused(self) -> None:
        self.swap_frames({"display.present": self.HEADER, "display.rgba": CANARY * 4})
        self.assert_refused()


class LiveMotion(GuestFrames):
    RING = (
        json.dumps({"k": "L", "id": 1, "n": "Own"})
        + "\n"
        + json.dumps({"k": "F", "n": 1, "t": 1.0, "ch": []})
        + "\n"
    ).encode()
    HOSTILE = (
        json.dumps({"k": "L", "id": 2, "n": CANARY.decode()})
        + "\n"
        + json.dumps({"k": "F", "n": 2, "t": 2.0})
        + "\n"
    ).encode()

    def motion(self) -> FM.Motion:
        done, m = finishes(lambda: FM.Motion(self.frames))
        self.assertTrue(done)
        self.assertIsInstance(m, FM.Motion)
        return m

    def test_plain_ring_is_read(self) -> None:
        (self.frames / "frostline-motion.jsonl").write_bytes(self.RING)
        m = self.motion()
        self.assertEqual((len(m.frames), m.layers[1]["n"]), (1, "Own"))

    def test_link_to_a_host_file_is_not_read(self) -> None:
        (self.frames / "frostline-motion.1.jsonl").write_bytes(self.RING)
        os.symlink(
            self.canary("ring", self.HOSTILE), self.frames / "frostline-motion.jsonl"
        )
        self.assertEqual(list(self.motion().layers), [1])

    def test_fifo_does_not_block(self) -> None:
        os.mkfifo(self.frames / "frostline-motion.jsonl")
        done, result = finishes(lambda: FM.Motion(self.frames))
        self.assertTrue(done, "the motion loader blocked on a FIFO")
        self.assertIsInstance(result, FM.MotionError)

    def test_sparse_ring_is_read_in_bounded_memory(self) -> None:
        sparse(self.frames / "frostline-motion.jsonl", self.RING, 256 << 20)
        tracemalloc.start()
        try:
            m = self.motion()
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(len(m.frames), 1)
        self.assertLess(peak, 32 << 20)

    def test_hard_link_is_not_read(self) -> None:
        (self.frames / "frostline-motion.1.jsonl").write_bytes(self.RING)
        os.link(
            self.canary("ring", self.HOSTILE), self.frames / "frostline-motion.jsonl"
        )
        self.assertEqual(list(self.motion().layers), [1])

    def test_swapped_frames_folder_is_not_read(self) -> None:
        self.swap_frames({"frostline-motion.jsonl": self.HOSTILE})
        self.assertIsInstance(
            finishes(lambda: FM.Motion(self.frames))[1], FM.MotionError
        )


class ContextReceipts(GuestFrames):
    def test_plain_receipt_names_the_context(self) -> None:
        snap = {
            "event": "owned-portrait-frame-refused",
            "frame": {
                "snapshot": {
                    "layers": [{"is_ca_context": True, "level": 0, "context_id": 77}]
                }
            },
        }
        (self.frames / "uis-initialization-1.json").write_text(json.dumps(snap))
        self.assertEqual(FL.context_id(self.frames), 77)

    def watch(self) -> list[tuple[str, bool]]:
        """(name, followed) of every stat context_id makes of a receipt"""
        seen: list[tuple[str, bool]] = []
        real = Path.stat

        def stat(p: Path, *, follow_symlinks: bool = True) -> os.stat_result:
            if p.name.startswith("uis-initialization-"):
                seen.append((p.name, follow_symlinks))
            return real(p, follow_symlinks=follow_symlinks)

        patch = mock.patch.object(Path, "stat", stat)
        patch.start()
        self.addCleanup(patch.stop)
        return seen

    def test_a_link_is_never_followed_to_order_the_receipts(self) -> None:
        os.symlink(
            self.canary("receipt", CANARY), self.frames / "uis-initialization-1.json"
        )
        seen = self.watch()
        self.assertIsNone(FL.context_id(self.frames))
        self.assertEqual(seen, [("uis-initialization-1.json", False)])

    def test_the_listing_is_bounded(self) -> None:
        for i in range(700):
            (self.frames / f"uis-initialization-{i}.json").write_bytes(b"{}")
        seen = self.watch()
        FL.context_id(self.frames)
        self.assertLessEqual(len(seen), 512)


class ExecProgram(GuestFrames):
    """a program found below the device's prefix is the guest's: checked on the opened file"""

    MACHO = b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01"

    def resolve(
        self,
        prog: str = "/usr/bin/tool",
        env: dict[str, str] | None = None,
        mapped: dict[str, str] | None = None,
    ) -> tuple[bool, Any]:
        maps = SimpleNamespace(host_of=lambda p: (mapped or {}).get(p))
        host = (STATE, self.root / "kit")
        return finishes(
            lambda: FE.resolve_program(prog, maps, self.prefix, env or {}, host=host)
        )

    def program(self, path: Path, tag: bytes) -> Path:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(self.MACHO + tag)
        return path

    def test_a_prefix_copy_never_shadows_a_host_program(self) -> None:
        host = self.program(self.host / "Agents/xctest", b"HOSTPROG")
        self.program(Path(str(self.prefix) + str(host)), b"GUESTOWN")
        self.assertEqual(self.resolve(str(host)), (True, str(host)))

    def test_a_missing_state_or_kit_program_is_not_looked_up_in_the_prefix(
        self,
    ) -> None:
        for host in (
            STATE / "resources/Developer/Library/Xcode/Agents/xctest",
            self.root / "kit/libexec/tool",
        ):
            with self.subTest(host=str(host)):
                self.program(Path(str(self.prefix) + str(host)), b"GUESTOWN")
                done, result = self.resolve(str(host))
                self.assertTrue(done)
                self.assertIsInstance(result, FE.ExecError)
                self.assertEqual(result.code, FE.EXIT_NOT_FOUND)

    def test_a_link_at_the_prefix_copy_is_refused(self) -> None:
        target = self.program(self.host / "other/tool", b"OUTSIDE!")
        (self.prefix / "usr/bin").mkdir(parents=True)
        os.symlink(target, self.prefix / "usr/bin/tool")
        done, result = self.resolve()
        self.assertTrue(done)
        self.assertIsInstance(result, FE.ExecError)
        self.assertIn("refused", str(result))

    def test_a_swapped_prefix_folder_is_refused(self) -> None:
        self.program(self.host / "usr/bin/tool", b"OUTSIDE!")
        os.symlink(self.host / "usr", self.prefix / "usr")
        done, result = self.resolve()
        self.assertTrue(done)
        self.assertIsInstance(result, FE.ExecError)

    def test_a_hard_linked_prefix_copy_is_refused(self) -> None:
        tool = self.program(self.prefix / "usr/bin/tool", b"GUESTOWN")
        os.link(tool, self.prefix / "usr/bin/second")
        _, result = self.resolve()
        self.assertIsInstance(result, FE.ExecError)

    def test_a_runtime_tool_is_found_before_a_prefix_copy(self) -> None:
        runtime = self.root / "runtime"
        tool = self.program(runtime / "usr/bin/tool", b"RUNTIME!")
        self.program(self.prefix / "usr/bin/tool", b"GUESTOWN")
        env = {"DYLD_ROOT_PATH": FE.SYSTEM_ROOT + str(runtime)}
        self.assertEqual(self.resolve(env=env), (True, str(tool)))

    def test_a_mapped_program_is_found(self) -> None:
        tool = self.program(self.host / "work/tool", b"MAPPED!!")
        self.assertEqual(
            self.resolve("/work/tool", mapped={"/work/tool": str(tool)}),
            (True, str(tool)),
        )

    def test_plain_program_is_found(self) -> None:
        tool = self.prefix / "usr/bin/tool"
        tool.parent.mkdir(parents=True)
        tool.write_bytes(b"\xcf\xfa\xed\xfe\x0c\x00\x00\x01" + bytes(24))
        self.assertEqual(self.resolve(), (True, str(tool)))

    def test_the_program_head_is_read_from_the_file_the_check_opened(self) -> None:
        tool = self.program(self.prefix / "usr/bin/tool", b"GUESTOWN")
        script = self.host / "script"
        script.write_bytes(b"#!/bin/sh\n")
        opened = FRU._open_guest

        def swap_after_open(
            path: str, anchor: str | None
        ) -> tuple[int | None, str | None]:
            got = opened(path, anchor)
            if path == str(tool) and not tool.is_symlink():
                tool.rename(tool.with_name("tool.old"))
                tool.symlink_to(script)
            return got

        with mock.patch.object(FRU, "_open_guest", swap_after_open):
            done, result = self.resolve()
        self.assertTrue(done)
        self.assertEqual(result, str(tool))

    def test_fifo_swapped_in_after_the_check_does_not_block(self) -> None:
        tool = self.prefix / "usr/bin/tool"
        tool.parent.mkdir(parents=True)
        os.mkfifo(tool)
        with mock.patch.object(FE.os.path, "isfile", lambda p: p == str(tool)):
            done, result = self.resolve()
        self.assertTrue(done, "exec blocked on a FIFO")
        self.assertIsInstance(result, FE.ExecError)


if __name__ == "__main__":
    unittest.main()
