"""The rotated multitouch receipts: steps/landscape_multitouch_v1.json and the multitouch steps of steps/wave3_p1_v1.json.

XCUITest pinch(withScale: 2) and rotate(1 rad) on ParityLab's multitouch canvas. The receipt carries the recognizers' own
values (UIPinchGestureRecognizer.scale and UIRotationGestureRecognizer.rotation, both restarted by each new gesture), so a
pinch step reads that pinch alone and a rotate step reads that rotation alone. The old floors (scale > 1.2, rotation > 0.3)
passed a landscape pinch that arrived as scale 1.58 with 0.74 rad of stray rotation (12-11, lab, 4.38.34.1), and a refused
rotate that left the pinch's stray 0.74 in the receipt. These checks evaluate every step's expectation the way the harness
does (ParityLabHarness.checkReceipt) against the Mac oracle's receipts and the measured Frostline receipts.
"""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.schema import DEFAULT_MANIFEST_PATH  # noqa: E402

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent
FLOW = PARITYLAB_DIR / "steps" / "landscape_multitouch_v1.json"
WAVE3_P1 = PARITYLAB_DIR / "steps" / "wave3_p1_v1.json"
HARNESS = PARITYLAB_DIR / "app" / "ParityLabHarness" / "ParityLabHarness.swift"
ORACLE = PARITYLAB_DIR / "oracle" / "mac-ios26.5-wave3" / "p1"
RECEIPT = "parity.multitouch.receipt"


def receipt_ok(spec: dict, receipt: dict) -> bool:
    """ParityLabHarness.checkReceipt's verdict: equals, gt (strict), lt (strict) and has."""
    if any(receipt.get(k) != v for k, v in spec.get("equals", {}).items()):
        return False
    for key, floor in spec.get("gt", {}).items():
        if not isinstance(receipt.get(key), (int, float)) or not receipt[key] > floor:
            return False
    for key, ceiling in spec.get("lt", {}).items():
        if not isinstance(receipt.get(key), (int, float)) or not receipt[key] < ceiling:
            return False
    return all(key in receipt for key in spec.get("has", []))


def gesture_steps(steps: list[dict], do: str) -> list[dict]:
    return [s for s in steps if s.get("do") == do and s.get("id") == "parity.mt.canvas"]


def receipt(scale: float, rotation: float) -> dict:
    return {"recognizer_states_order": "pinch:began", "pinch_scale": scale, "rotation_rad": rotation}


# MEASURED 12-11 on a device, 4.38.34.1 before and after the fix, ParityLab multitouch-gestures (pinch receipt, then rotate receipt).
SEALED_LANDSCAPE = (receipt(1.58, 0.74), receipt(1.58, 0.74))      # rotate refused: the pinch's stray stays
BRANCH_2287_LANDSCAPE = (receipt(1.58, 0.74), receipt(1.58, 1.23))
FROSTLINE_PORTRAIT = (receipt(2.0, 0.0), receipt(2.0, 1.01))
REFUSED_ROTATE = (receipt(2.0, 0.0), receipt(2.0, 0.0))             # a clean pinch, then a rotate that never arrives


class Thresholds:
    steps: list[dict]

    def verdict(self, pair: tuple[dict, dict]) -> bool:
        pinch, rotate = gesture_steps(self.steps, "pinch"), gesture_steps(self.steps, "rotate_gesture")
        assert pinch and len(pinch) == len(rotate)
        return all(receipt_ok(p["expect_receipt"], pair[0]) and receipt_ok(r["expect_receipt"], pair[1])
                   for p, r in zip(pinch, rotate))

    def test_the_mac_passes(self) -> None:
        for flavour in ("as-built", "fixed"):
            for run in json.loads((ORACLE / flavour / "multitouch-gestures.json").read_text())["runs"]:
                got = {s["step"]: s["receipt"] for s in run["steps"]}
                pair = (got["multitouch-gestures-01-pinch"], got["multitouch-gestures-02-rotate"])
                self.assertTrue(self.verdict(pair), (flavour, run["run"], pair))

    def test_frostline_portrait_passes(self) -> None:
        self.assertTrue(self.verdict(FROSTLINE_PORTRAIT))

    def test_the_landscape_distortion_fails(self) -> None:
        self.assertFalse(self.verdict(SEALED_LANDSCAPE))
        self.assertFalse(self.verdict(BRANCH_2287_LANDSCAPE))

    def test_a_refused_rotate_fails(self) -> None:
        self.assertFalse(self.verdict(REFUSED_ROTATE))


class LandscapeMultitouchFlow(Thresholds, unittest.TestCase):
    def setUp(self) -> None:
        self.doc = json.loads(FLOW.read_text(encoding="utf-8"))
        self.steps = self.doc["steps"]

    def test_every_step_is_a_harness_action(self) -> None:
        source = HARNESS.read_text(encoding="utf-8")
        body = source[source.index("func runStep("):source.index("let timeout = s[\"expect_timeout\"]")]
        actions = set(re.findall(r'^        case "([a-z_]+)":', body, re.M))
        for step in self.steps:
            self.assertIn(step["do"], actions, step["name"])
        names = [step["name"] for step in self.steps]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(self.doc["bundle"], "dev.frostline.parity.lab")
        self.assertIn('spec["lt"]', source)   # the harness checks the stray-rotation ceiling

    def test_portrait_then_both_landscapes_each_entered_fresh(self) -> None:
        """Each orientation enters the probe again, so no receipt carries another orientation's gesture."""
        self.assertEqual(self.steps[0]["do"], "launch")
        segments, current = [], None
        for step in self.steps[1:]:
            if step["do"] == "route":
                self.assertEqual(step["route_id"], "parity.route.multitouch-gestures")
                self.assertEqual(step["expect_receipt"]["equals"]["recognizer_states_order"], "")
                current = {"orientation": "portrait", "do": []}
                segments.append(current)
            elif step["do"] == "rotate" and not current["do"]:
                current["orientation"] = step["to"]
            else:
                current["do"].append(step["do"])
        self.assertEqual([s["orientation"] for s in segments], ["portrait", "landscapeLeft", "landscapeRight"])
        for segment in segments:
            gestures = [d for d in segment["do"] if d != "rotate"]
            self.assertEqual(gestures, ["pinch", "rotate_gesture"], segment)
            if segment["orientation"] != "portrait":
                self.assertEqual(segment["do"][-1], "rotate")   # back to portrait before the next entry
        for step in gesture_steps(self.steps, "pinch"):
            self.assertEqual((step["scale"], step["rate"]), (2.0, 1.0))
        for step in gesture_steps(self.steps, "rotate_gesture"):
            self.assertEqual((step["radians"], step["rate"]), (1.0, 1.0))

    def test_old_floors_passed_the_distortion(self) -> None:
        """The floors this flow replaces (wave3_p1 before it): the measured landscape receipts passed them."""
        old = [dict(s, expect_receipt={"id": RECEIPT, "has": ["recognizer_states_order"], "gt": {k: v}})
               for s, (k, v) in ((gesture_steps(self.steps, "pinch")[0], ("pinch_scale", 1.2)),
                                 (gesture_steps(self.steps, "rotate_gesture")[0], ("rotation_rad", 0.3)))]
        self.assertTrue(receipt_ok(old[0]["expect_receipt"], SEALED_LANDSCAPE[0]))
        self.assertTrue(receipt_ok(old[1]["expect_receipt"], SEALED_LANDSCAPE[1]))


class Wave3P1Multitouch(Thresholds, unittest.TestCase):
    """The portrait flow's multitouch steps hold the same bar."""

    def setUp(self) -> None:
        steps = json.loads(WAVE3_P1.read_text(encoding="utf-8"))["steps"]
        self.steps = [s for s in steps if s.get("probe") == "multitouch-gestures"]


if __name__ == "__main__":
    unittest.main()
