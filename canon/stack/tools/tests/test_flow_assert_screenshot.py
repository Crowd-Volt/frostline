"""assertScreenshot and cropOn by Maestro's rule: what counts as the same pixel, where the saved picture is looked for, two sizes that are never
scaled to fit, and the part of the screen an element stands on, to the pixel. No device."""

import collections
import io
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir
from PIL import Image  # ty: ignore

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-assert-shot-"))
sys.argv = ["frostline"]
import frostline_core as F  # noqa: E402
import frostline_flow_picture as FP  # noqa: E402

APP = "dev.example.app"
POINTS = (20, 40)  # a small phone: 60 x 120 pixels at 3x
W, H = 60, 120
GREY = (128, 128, 128)


def picture(size: tuple[int, int] = (W, H), changed: int = 0) -> Image.Image:
    """a grey picture, its first CHANGED pixels white"""
    out = Image.new("RGB", size, GREY)
    for n in range(changed):
        out.putpixel((n % size[0], n // size[0]), (255, 255, 255))
    return out


def file_of(image: Image.Image, kind: str = "PNG") -> bytes:
    data = io.BytesIO()
    image.save(data, kind)
    return data.getvalue()


def rgba(image: Image.Image) -> bytes:
    return image.convert("RGBA").tobytes()


class Rule(unittest.TestCase):
    def same(self, colour: tuple[int, int, int]) -> float:
        one = Image.new("RGB", (1, 1), colour)
        return FP.compare(
            file_of(Image.new("RGB", (1, 1), (0, 0, 0))), rgba(one), 1, 1, 0
        )

    def test_a_tenth_of_the_way_from_black_to_white_is_still_the_same(self) -> None:
        self.assertEqual(self.same((25, 25, 25)), 100)
        self.assertEqual(self.same((26, 26, 26)), 0)
        self.assertEqual(self.same((44, 0, 0)), 100)
        self.assertEqual(self.same((45, 0, 0)), 0)

    def test_the_share_of_pixels_decides(self) -> None:
        saved = file_of(picture())
        now = rgba(picture(changed=72))  # 1 %
        self.assertEqual(FP.compare(saved, now, W, H, 99), 99)
        with self.assertRaises(FP.NoMatch) as no:
            FP.compare(saved, now, W, H, 99.5)
        self.assertEqual(no.exception.same, 99)
        self.assertIn(
            "99.00% of the pixels are as in the saved picture, and the flow wants 99.5%",
            str(no.exception),
        )

    def test_a_percentage_never_reads_as_if_it_were_enough(self) -> None:
        self.assertEqual(FP.percent(99.99862, 100), "99.999%")
        self.assertEqual(FP.percent(99.99962, 99.9998), "99.9996%")
        self.assertEqual(FP.percent(91.47243, 95), "91.47%")

    def test_two_sizes_are_told_and_never_scaled(self) -> None:
        with self.assertRaisesRegex(
            FP.NoMatch, "30 x 60 pixels and this one is 60 x 120.*does not scale"
        ) as no:
            FP.compare(file_of(picture((30, 60))), rgba(picture()), W, H, 0)
        self.assertIsNone(no.exception.same)

    def test_what_can_be_read(self) -> None:
        for kind in FP.FORMATS:
            with self.subTest(kind=kind):
                saved = file_of(picture(), kind)
                self.assertEqual(FP.compare(saved, rgba(picture()), W, H, 100), 100)
        half = file_of(picture())[:60]
        for data in (b"", b"no picture", half, file_of(picture(), "TIFF")):
            with self.subTest(data=data[:12]), self.assertRaises(FP.NoMatch) as no:
                FP.compare(data, rgba(picture()), W, H, 0)
            self.assertIsNone(no.exception.same)

    def test_what_differs_is_red(self) -> None:
        out = FP.difference(file_of(picture()), rgba(picture(changed=1)), W, H)
        self.assertEqual(tuple(out[:4]), (230, 0, 40, 255))
        self.assertEqual(tuple(out[4:8]), (223, 223, 223, 255))

    def test_an_element_is_cut_as_maestro_cuts_it(self) -> None:
        for frame, box in (
            ([2, 3, 10, 5], (6, 9, 30, 15)),
            # the edges go to whole points first: 1.6 to 11.8 is 1 to 11
            ([1.6, 3.5, 10.2, 5.4], (3, 9, 30, 15)),
            ([-4, 0, 10, 5], (0, 0, 30, 15)),  # its width stays
            ([15, 38, 10, 5], (45, 114, 15, 6)),  # the screen ends
        ):
            with self.subTest(frame=frame):
                self.assertEqual(FP.crop_box(frame, 3, W, H), box)
        for frame in ([2, 3, 0, 5], [25, 3, 5, 5], [2, 3, 0.4, 5]):
            with self.subTest(frame=frame), self.assertRaisesRegex(ValueError, "noth"):
                FP.crop_box(frame, 3, W, H)

    def test_the_part_that_is_cut(self) -> None:
        whole = picture()
        whole.putpixel((7, 10), (1, 2, 3))
        part = FP.crop(rgba(whole), W, (6, 9, 4, 3))
        self.assertEqual(part, rgba(whole.crop((6, 9, 10, 12))))


class Flow(unittest.TestCase):
    def setUp(self) -> None:
        self.tree = Path(scratch_dir(prefix="fl-assert-shot-flow-")).resolve()
        for name in ("flows", "saved", "out"):
            (self.tree / name).mkdir()
        self.flow, self.out = self.tree / "flows/main.yaml", self.tree / "out"
        self.screens = [picture()]
        self.settled = 0
        self.turned = 1
        self.element: dict | None = {"f": [2, 3, 10, 5]}
        session = {"app": {"bundle_id": APP}}
        self.state: dict = {"session": session}
        for name, stand_in in (
            ("native_frame", self.native),
            ("screen_size", lambda *_a, **_k: POINTS),
            ("session_time_scale", lambda _s: 1),
            ("scene_orientation", lambda _s: self.turned),
            ("flow_settle", self.settle),
            ("flow_find", lambda *_a, **_k: (self.element, [])),
        ):
            patch = mock.patch.object(F, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def native(self, _s: object, **_kw: object) -> tuple[bytes, int, int, dict]:
        now = self.screens.pop(0) if len(self.screens) > 1 else self.screens[0]
        return rgba(now), now.width, now.height, {}

    def settle(self, *_a: object, **_k: object) -> bool:
        self.settled += 1
        return True

    def parse(self, step: object) -> dict:
        return F.flow_parse(
            [step],
            self.flow,
            [self.flow],
            {},
            {"commands": collections.Counter()},
            {"appId": APP},
        )[0]

    def step(self, step: object) -> dict:
        return F._flow_step(
            self.state["session"], self.parse(step), self.out, self.state
        )

    def save(self, name: str, image: Image.Image, kind: str = "PNG") -> None:
        (self.tree / name).write_bytes(file_of(image, kind))

    def test_a_picture_beside_the_flow(self) -> None:
        self.save("saved/home.png", picture())
        self.save("saved/photo.jpg", picture(), "JPEG")
        for arg in (
            "../saved/home",
            "../saved/home.png",
            {"path": "../saved/photo.jpg", "thresholdPercentage": "99.9"},
        ):
            with self.subTest(arg=arg):
                said = self.step({"assertScreenshot": arg})
                self.assertEqual((said["matches"], said["looks"]), (100, 1))
        self.assertEqual(self.settled, 0)

    def test_ninety_five_percent_when_the_flow_names_none(self) -> None:
        self.save("saved/home.png", picture(changed=360))  # 5 %
        said = self.step({"assertScreenshot": "../saved/home"})
        self.assertEqual((said["matches"], said["threshold"]), (95, 95))
        self.save("saved/home.png", picture(changed=361))
        with self.assertRaisesRegex(F.StepFailed, "94.99%.*wants 95%"):
            self.step({"assertScreenshot": "../saved/home"})

    def test_a_picture_that_this_flow_took_before(self) -> None:
        self.step({"takeScreenshot": "shots/of home"})
        said = self.step({"assertScreenshot": {"path": "shots/of home.png"}})
        self.assertEqual(said["matches"], 100)

    def test_a_picture_of_an_earlier_run_is_not_this_runs(self) -> None:
        (self.out / "home.png").write_bytes(file_of(picture()))
        with self.assertRaisesRegex(F.StepFailed, "there is no picture home.png"):
            self.step({"assertScreenshot": "home"})

    def test_a_missing_picture_says_where_it_was_looked_for(self) -> None:
        with self.assertRaises(F.StepFailed) as no:
            self.step({"assertScreenshot": "../saved/none"})
        self.assertIn(str(self.tree / "saved/none.png"), str(no.exception))
        self.assertIn("run the flow with takeScreenshot", str(no.exception))

    def test_another_size_keeps_the_screen_and_is_not_looked_at_again(self) -> None:
        self.save("saved/home.png", picture((W // 3, H // 3)))
        with self.assertRaisesRegex(F.StepFailed, "20 x 40 .* 60 x 120") as no:
            self.step({"assertScreenshot": "../saved/home"})
        self.assertEqual(self.settled, 0)
        self.assertEqual(
            sorted(p.name for p in self.out.iterdir()), ["home-screen.png"]
        )
        self.assertNotIn("matches", no.exception.detail or {"matches": 1})

    def test_a_screen_that_differs_leaves_it_and_what_differs(self) -> None:
        self.save("saved/home.png", picture())
        self.screens = [picture(changed=720)]
        with self.assertRaisesRegex(F.StepFailed, "90.00% of the pixels") as no:
            self.step({"assertScreenshot": "../saved/home"})
        self.assertEqual((no.exception.detail or {}).get("matches"), 90)
        with Image.open(self.out / "home-screen.png") as screen:
            self.assertEqual(rgba(screen), rgba(self.screens[0]))
        with Image.open(self.out / "home-difference.png") as red:
            self.assertEqual(red.convert("RGB").getpixel((0, 0)), (230, 0, 40))

    def test_a_screen_that_still_moves_is_looked_at_once_more(self) -> None:
        self.save("saved/home.png", picture())
        self.screens = [picture(changed=720), picture()]
        said = self.step({"assertScreenshot": "../saved/home"})
        self.assertEqual((said["looks"], self.settled), (2, 1))

    def test_only_the_element(self) -> None:
        self.screens = [picture(changed=3)]
        part = {"cropOn": {"id": "box"}}
        said = self.step({"takeScreenshot": {"path": "box", **part}})
        self.assertEqual((said["width"], said["height"]), (30, 15))
        said = self.step({"assertScreenshot": {"path": "box", **part}})
        self.assertEqual((said["matches"], said["width"]), (100, 30))
        with Image.open(self.out / "box.png") as box:
            self.assertEqual(box.size, (30, 15))
        self.element = None
        for cmd in ("takeScreenshot", "assertScreenshot"):
            with (
                self.subTest(cmd=cmd),
                self.assertRaisesRegex(F.StepFailed, "cropOn: no visible element"),
            ):
                self.step({cmd: {"path": "box", **part}})

    def test_only_the_element_on_a_phone_that_lies_on_its_side(self) -> None:
        self.turned = 3
        # the tree names it by the panel: 2,3 and 10 x 5 of the turned screen
        self.element = {"f": [12, 2, 5, 10]}
        upright = picture((H, W))
        upright.paste((9, 9, 9), (6, 9, 36, 24))
        self.screens = [upright.rotate(-90, expand=True)]
        raw = rgba(self.screens[0])
        self.assertEqual(F.rotate_upright(raw, W, H, 3), (rgba(upright), H, W))
        self.step({"takeScreenshot": {"path": "box", "cropOn": "x"}})
        F.shot_join(self.state, None)
        with Image.open(self.out / "box.png") as box:
            self.assertEqual(box.convert("RGB").getcolors(), [(30 * 15, (9, 9, 9))])

    def test_what_is_wrong_is_told_before_the_flow_runs(self) -> None:
        for arg, why in (
            ({"thresholdPercentage": 90}, "needs path"),
            ({"path": "x", "thresholdPercentage": "most"}, "0 to 100, not 'most'"),
            ({"path": "x", "thresholdPercentage": 101}, "from 0 to 100"),
            ({"path": "x", "cropOn": {"near": "y"}}, "selector key"),
            ({"path": "x", "threshold": 9}, "threshold not supported"),
        ):
            with self.subTest(arg=arg), self.assertRaisesRegex(F.FlowSpecError, why):
                self.parse({"assertScreenshot": arg})
        self.parse({"assertScreenshot": {"path": "x", "thresholdPercentage": "${T}"}})
        with (
            mock.patch.object(F, "FLOW_CORE_TREE", self.tree / "flows"),
            self.assertRaisesRegex(F.FlowSpecError, "outside the flow's.*--flow-root"),
        ):
            self.parse({"assertScreenshot": "../saved/home"})


if __name__ == "__main__":
    unittest.main()
