"""A phone with two screens that is folded while its app runs (`device posture`), as the Python tools see it: they take the screen that is lit
from display.present, believe only the two sizes the profile names, and say in `status` which one it is. Every other device is as before."""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path
from typing import cast

TOOLS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(TOOLS / "tests"))
from _scratch import run_folder_tmp, scratch_dir  # noqa: E402

os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-two-screens-"))
import frostline_core as F  # noqa: E402
import frostline_demand as DEMAND  # noqa: E402
import frostline_devices as DEV  # noqa: E402
from frostline_commands import app_only, status  # noqa: E402
from frostline_commands import input as input_verbs  # noqa: E402
from frostline_commands.host import Host  # noqa: E402

run_folder_tmp()  # the phone's files are opened beneath the run's folder
DEVICES = TOOLS.parent / "devices"
OPEN, CLOSED = (
    DEV.resolve_type(name, DEVICES) for name in ("iphone-duo", "iphone-duo-closed")
)
OUTER, INNER = (tuple(size) for size in DEV.screens(OPEN))


class TwoScreens(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.frames = Path(tmp.name) / "frames"
        self.frames.mkdir()

    def session(self, profile: dict) -> dict:
        return {
            "frames": str(self.frames),
            "device_type": DEV.profile_summary(profile, scale=2),
        }

    def drawn(self, size: tuple[int, int]) -> None:
        (self.frames / "display.present").write_bytes(
            struct.pack("<IIQQQddIIII", 0x52504C46, 1, 2, 1, 9, 0, 0, *size, 1, 0)
        )

    def test_the_record_names_both_and_every_other_phones_names_none(self) -> None:
        for profile in (OPEN, CLOSED):
            self.assertEqual(
                DEV.profile_summary(profile)["screens"], [list(OUTER), list(INNER)]
            )
        for profile in DEV.load_profiles(DEVICES):
            if profile.get("family") != "dual-panel":
                self.assertEqual(
                    set(DEV.profile_summary(profile)),
                    {"id", "name", "points", "scale", "profile_sha256"},
                )

    def test_the_lit_screen_is_the_one_the_display_says(self) -> None:
        s = self.session(OPEN)
        self.assertEqual(
            F.screen_size(s), INNER
        )  # nothing drawn yet: the one it starts with
        for size in (OUTER, INNER, OUTER):
            self.drawn(size)
            self.assertEqual(F.screen_size(s), size)
        self.drawn((402, 874))  # neither screen's: the phone's word is not taken
        self.assertEqual(F.screen_size(s), INNER)

    def test_status_says_how_it_is_folded(self) -> None:
        s = self.session(OPEN)
        self.drawn(OUTER)
        regions = OPEN["postures"]["half"]["regions"]
        whole = f"seq=9 posture=closed screen=1 hinge=1,0 regions={regions}\n"
        (self.frames / "posture").write_text(whole)
        said = F.folded(s)
        self.assertEqual(
            (said["posture"], said["device_type"]["id"], said["device_type"]["points"]),
            ("closed", "iphone-duo", list(OUTER)),
        )
        self.assertEqual(
            said["screen"],
            {
                "points": list(OUTER),
                "pixels": [2 * OUTER[0], 2 * OUTER[1]],
                "scale": 2,
            },
        )
        (self.frames / "posture").write_text("seq=9 posture=flat screen=1\n")
        self.assertNotIn("posture", F.folded(s))
        self.assertIn("host.folded(s)", Path(status.__file__).read_text())

    def test_an_upright_phone_shows_an_app_turned_on_the_inner_screen(self) -> None:
        """MEASURED on Apple's: that screen lies in the phone on its side, so each way of holding it is a quarter turn on for the app"""
        s = self.session(OPEN)
        self.drawn(INNER)
        self.assertEqual([F.interface_for(s, d) for d in (1, 2, 3, 4)], [4, 3, 1, 2])
        self.drawn(OUTER)
        self.assertEqual([F.interface_for(s, d) for d in (1, 2, 3, 4)], [1, 2, 3, 4])
        rotate = Path(input_verbs.__file__).read_text()
        self.assertIn("host.interface_for(s, d) if 1 <= d <= 4 else 0", rotate)

    def test_the_first_rows_of_the_outer_screen_are_the_apps(self) -> None:
        """its clock stands in a column at the side: what changes there is a change, as nowhere else"""
        for w, h in (OUTER, INNER, (402, 874)):
            seen = (w, h) == OUTER
            was = bytes(w * h * 4)
            at = (40 * w + 10) * 4  # row 40: a page's title
            now = was[:at] + b"\xff" + was[at + 1 :]
            self.assertEqual(F.content_sha(was, w) != F.content_sha(now, w), seen)
            tiles = [F.tile_hashes(raw, size=(w, h)) for raw in (was, now)]
            self.assertEqual(tiles[0] != tiles[1], seen)
            self.assertEqual(bool(F._flow_change(was, now, (w, h))["pixels"]), seen)
            shas = [F._region_sha(raw, w, None) for raw in (was, now)]
            self.assertEqual(shas[0] != shas[1], seen)
            self.assertEqual(F.tiles_in([0, 0, w, 20], size=(w, h)) != set(), seen)
            records = iter([{"count": n, "box": (10, 40, 60, 20)} for n in (1, 2)])
            watch = DEMAND.ActivityWatch(records.__next__, size=(w, h))
            self.assertEqual(watch.feed(1.0).feed(1.1).changed, seen)

    def test_an_app_that_stands_as_the_screen_lies_was_not_turned(self) -> None:
        """so `relaunch` replaces it alone on the opened phone as on every other"""
        s = self.session(OPEN)

        def turned(scene: str, size: tuple[int, int]) -> bool:
            self.drawn(size)
            (self.frames / "scene-orientation").write_text(scene + "\n")
            return app_only.turned(cast(Host, F), s, self.frames)

        self.assertEqual([turned(o, INNER) for o in "1234"], [False, True, True, False])
        self.assertEqual([turned(o, OUTER) for o in "134"], [False, True, True])
        (self.frames / "device-orientation").write_text("1\n")
        self.assertTrue(turned("4", INNER))  # by hand, whichever way

    def test_a_phone_with_one_screen_says_nothing_of_it(self) -> None:
        s = self.session(DEV.resolve_type("iphone-17", DEVICES))
        self.drawn((402, 874))
        self.assertEqual([F.interface_for(s, d) for d in (1, 2, 3, 4)], [1, 2, 3, 4])
        (self.frames / "posture").write_text(
            "seq=9 posture=closed screen=1 hinge=1,0 regions=\n"
        )
        self.assertEqual(F.folded(s), {})


if __name__ == "__main__":
    unittest.main()
