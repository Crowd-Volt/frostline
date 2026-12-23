"""The scene of an iPad: which orientation an app starts in (run.py launch_orientation, host_scene.m), its safe area on its side, that it may
stand upside down, and its screen edge without a sensor housing (initialization.m). The rules are in screen_geometry.h, tested by
runtime/arm-display/tests/test_screen_geometry.py; here, that every place asks them. On a phone only: what iOS makes of it."""

import importlib.util
import plistlib
import re
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location(
    "provider_runner_ipad_scene", ROOT / "runtime/app-runner/run.py"
)
assert spec is not None and spec.loader is not None
runner: Any = importlib.util.module_from_spec(spec)
spec.loader.exec_module(runner)
SCENE = (ROOT / "runtime/arm-frontboard-provider/host_scene.m").read_text()
EDGE = (ROOT / "runtime/arm-uis-initialization/initialization.m").read_text()
RUNNER = (ROOT / "runtime/app-runner/run.py").read_text()
ANY, PHONE, PAD = (
    "UISupportedInterfaceOrientations" + end for end in ("", "~iphone", "~ipad")
)
UP, LEFT, RIGHT = (
    "UIInterfaceOrientation" + end
    for end in ("Portrait", "LandscapeLeft", "LandscapeRight")
)


class LaunchOrientation(unittest.TestCase):
    def start(self, info: dict[str, Any], **idiom: str) -> tuple[int, str]:
        with tempfile.TemporaryDirectory() as app:
            (Path(app) / "Info.plist").write_bytes(plistlib.dumps(info))
            out = runner.launch_orientation(app, **idiom)
        return out["orientation"], out["source"]

    def test_each_device_goes_by_its_own_key(self) -> None:
        both = {ANY: [UP], PHONE: [UP], PAD: [LEFT, RIGHT]}
        self.assertEqual(self.start(both), (1, PHONE))
        self.assertEqual(self.start(both, idiom="phone"), (1, PHONE))
        self.assertEqual(self.start(both, idiom="pad"), (3, PAD))

    def test_the_other_devices_key_says_nothing(self) -> None:
        self.assertEqual(self.start({ANY: [LEFT], PAD: [UP]}), (4, ANY))
        self.assertEqual(self.start({ANY: [LEFT], PHONE: [UP]}, idiom="pad"), (4, ANY))

    def test_the_runner_and_the_scene_ask_for_the_same_key(self) -> None:
        self.assertIn(f'info[fl_screen_is_pad()?@"{PAD}":@"{PHONE}"]', SCENE)
        asked = re.findall(
            r"launch_orientation\(((?:[^()]|\([^()]*\)|\((?:[^()]|\([^()]*\))*\))*)\)",
            RUNNER,
        )
        self.assertEqual(
            sum("FROSTLINE_SCREEN_IDIOM" in a for a in asked),
            2,
            "a start and a claimed phone",
        )


class SceneRules(unittest.TestCase):
    def test_every_place_that_turns_a_scene_asks_the_shared_rules(self) -> None:
        self.assertEqual(SCENE.count("fl_upside_down(launch)"), 3)
        self.assertEqual(SCENE.count("FL_SIDE_INSETS(CVSceneInsets,top,lbottom)"), 2)
        self.assertNotRegex(SCENE, r"launch\s*[!=]=\s*2")
        self.assertNotIn("(CVSceneInsets){0,top,lbottom,top}", SCENE)

    def test_the_bars_height_is_given_for_two_sides_on_a_phone_and_four_on_an_ipad(
        self,
    ) -> None:
        self.assertEqual(SCENE.count("o<=(fl_screen_is_pad()?4:2)"), 1)

    def test_a_phones_edge_still_needs_its_housing(self) -> None:
        self.assertIn("BOOL housing = !fl_screen_is_pad();", EDGE)
        self.assertIn("if (fields != (housing ? 5 : 1) ||", EDGE)
        self.assertIn("double wantAllowance = housing ? 21 : 15;", EDGE)
        self.assertEqual(EDGE.count("if (!housing) wantTop = 0;"), 1)


if __name__ == "__main__":
    unittest.main()
