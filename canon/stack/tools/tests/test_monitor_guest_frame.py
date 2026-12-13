"""monitor.py reads frames/display.rgba and frames/display.present, which the app can replace: a link, a FIFO or an
oversized file there is refused like a missing frame, and a plain frame is still kept as first-presented.rgba.
Run: python3 -m unittest canon/stack/tools/tests/test_monitor_guest_frame.py"""

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.dont_write_bytecode = True
from _scratch import scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-monframe-"))

from test_monitor_park import FRAME, Launch, frame, wait_for  # noqa: E402

SETTLE_S = (
    3.0  # the monitor's passes are well under a second apart; this is several of them
)


class Planted(Launch):
    """a launch whose frames/display.rgba or display.present is replaced by what the app could plant there"""

    rgba = "file"
    present_kind = "file"
    target = None

    def set_frame(self, raw: bytes) -> None:
        if self.rgba == "file":
            return super().set_frame(raw)
        path = self.prefix / "frames/display.rgba"
        path.unlink(missing_ok=True)
        if self.rgba == "link":
            path.symlink_to(self.target)
        elif self.rgba == "fifo":
            os.mkfifo(path)
        elif self.rgba == "big":
            with open(path, "wb") as f:
                f.truncate(2000 * 3000 * 4 + 1)
        elif self.rgba in ("prefix", "folder"):
            # a host folder holding a frame-shaped host file; the app swaps its prefix (or frames/) for a link to it
            target = Path(str(self.target))
            host = target.parent / "h"
            (host / "frames").mkdir(parents=True, exist_ok=True)
            (host / "frames/display.rgba").write_bytes(target.read_bytes())
            swapped = self.prefix if self.rgba == "prefix" else self.prefix / "frames"
            swapped.rename(swapped.with_name(swapped.name + ".old"))
            swapped.symlink_to(host if self.rgba == "prefix" else host / "frames")
        self.present()

    def present(self) -> None:
        if self.present_kind == "file":
            return super().present()
        path = self.prefix / "frames/display.present"
        path.unlink(missing_ok=True)
        if self.present_kind == "link":
            path.symlink_to(self.target)
        else:
            os.mkfifo(path)


class MonitorGuestFrame(unittest.TestCase):
    def setUp(self) -> None:
        self.td = tempfile.TemporaryDirectory(dir=os.environ.get("TMPDIR"))
        self.d = Path(self.td.name)
        self.canary = self.d / "canary.bin"
        self.canary.write_bytes((b"HOSTSECRET-" * (FRAME // 11 + 1))[:FRAME])
        self.L = None

    def tearDown(self) -> None:
        if self.L:
            self.L.close()
        self.td.cleanup()

    def launch(self, **kw: object) -> Launch:
        cls = type("P", (Planted,), dict(kw, target=self.canary))
        self.L = cls(self.d / "run", 60, None)
        return self.L

    def started(self, L: Launch) -> None:
        self.assertTrue(
            wait_for(
                lambda: L.has(lambda r: r.get("marker") == "ms:did-finish-launching"),
                timeout=15,
            ),
            f"the monitor made no progress: {L.rows()!r}",
        )
        self.assertIsNone(L.p.poll())

    def still_running(self, L: Launch) -> None:
        """a marker the app logs after the refused file is still picked up: no pass is stuck"""
        wait_for(lambda: False, timeout=SETTLE_S)
        self.assertIsNone(L.p.poll())
        L.log("frostline-milestone name=home-shown\n")
        self.assertTrue(
            wait_for(
                lambda: L.has(lambda r: r.get("marker") == "ms:home-shown"), timeout=10
            ),
            f"the monitor is blocked: {L.rows()!r}",
        )

    def past_first_ui(self, L: Launch) -> None:
        """present_key is only read once the first UI frame is found"""
        self.started(L)
        L.set_frame(frame(b"\x01\x02\x03\xff"))
        self.assertTrue(
            wait_for(
                lambda: L.has(lambda r: r["event"] == "first-ui-frame"), timeout=15
            ),
            L.rows(),
        )

    def copied(self, L: Launch) -> Path:
        return L.out / "first-presented.rgba"

    def test_plain_frame_is_kept(self) -> None:
        L = self.launch()
        self.assertTrue(L.first_ui())
        self.assertEqual(self.copied(L).read_bytes(), frame(b"\x11\x22\x33\xff"))

    def test_linked_frame_is_not_copied(self) -> None:
        L = self.launch(rgba="link")
        self.started(L)
        self.still_running(L)
        out = self.copied(L)
        self.assertFalse(
            out.exists() and out.read_bytes() == self.canary.read_bytes(),
            "the linked file was copied",
        )
        self.assertFalse(L.has(lambda r: r["event"] == "frame"))

    def test_fifo_frame_does_not_block(self) -> None:
        L = self.launch(rgba="fifo")
        self.started(L)
        self.still_running(L)
        self.assertFalse(self.copied(L).exists())

    def test_swapped_prefix_or_frames_folder_is_not_followed(self) -> None:
        for kind in ("prefix", "folder"):
            with self.subTest(kind=kind):
                try:
                    L = self.launch(rgba=kind)
                    self.started(L)
                    wait_for(lambda: False, timeout=SETTLE_S)
                    out = self.copied(L)
                    self.assertFalse(
                        out.exists() and out.read_bytes() == self.canary.read_bytes(),
                        "a host file was copied through a swapped " + kind,
                    )
                finally:
                    if self.L:
                        self.L.close()
                        self.L = None
                    for left in ("h", "run"):
                        shutil.rmtree(self.d / left, ignore_errors=True)

    def test_oversized_frame_is_refused(self) -> None:
        L = self.launch(rgba="big")
        self.started(L)
        self.still_running(L)
        self.assertFalse(L.has(lambda r: r["event"] == "frame"))

    def test_linked_present_is_not_followed(self) -> None:
        # the link names a FIFO: following it would block the monitor's pass
        self.canary.unlink()
        os.mkfifo(self.canary)
        L = self.launch(present_kind="link")
        self.past_first_ui(L)
        self.still_running(L)

    def test_fifo_present_does_not_block(self) -> None:
        L = self.launch(present_kind="fifo")
        self.past_first_ui(L)
        self.still_running(L)


if __name__ == "__main__":
    unittest.main()
