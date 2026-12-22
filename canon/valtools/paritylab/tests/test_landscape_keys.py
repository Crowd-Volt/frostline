"""The rotated keyboard regression flow (steps/landscape_keys_v1.json) and the strict proof products that carry it to a canary.

A rotated app's keyboard keys tapped through XCUITest must type the key that was tapped. The flow runs on a lab (canon/proofs
xctest.py `paritylab-landscape-keys`); these checks keep the file runnable by the harness and the proof fixture strict.
"""

from __future__ import annotations

import contextlib
import io
import json
import plistlib
import re
import sys
import tempfile
import unittest
from pathlib import Path

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.cli import main as cli_main  # noqa: E402
from paritylab.run_frostline import TARGET, proof_products  # noqa: E402
from paritylab.schema import DEFAULT_MANIFEST_PATH, SchemaError  # noqa: E402

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent
FLOW = PARITYLAB_DIR / "steps" / "landscape_keys_v1.json"
HARNESS = PARITYLAB_DIR / "app" / "ParityLabHarness" / "ParityLabHarness.swift"
FIELD = "parity.geosafe.field"


def harness_actions() -> set[str]:
    """The `do` values runStep's switch handles (anything else is a sleep)."""
    source = HARNESS.read_text(encoding="utf-8")
    body = source[source.index("func runStep("):source.index("let timeout = s[\"expect_timeout\"]")]
    return set(re.findall(r'^        case "([a-z_]+)":', body, re.M))


class LandscapeKeysFlow(unittest.TestCase):
    def setUp(self) -> None:
        self.doc = json.loads(FLOW.read_text(encoding="utf-8"))
        self.steps = self.doc["steps"]

    def test_every_step_is_a_harness_action(self) -> None:
        actions = harness_actions()
        self.assertTrue({"launch", "route", "rotate", "tap"} <= actions, actions)
        for step in self.steps:
            self.assertIn(step["do"], actions, step["name"])
            if step["do"] == "tap":
                self.assertTrue(step.get("label") or step.get("id") or step.get("point"), step["name"])
            if step["do"] == "rotate":
                self.assertIn(step["to"], {"landscapeLeft", "landscapeRight", "portrait"}, step["name"])
        names = [step["name"] for step in self.steps]
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual(self.doc["bundle"], "dev.frostline.parity.lab")

    def test_routed_to_the_text_field_and_probe_scoped(self) -> None:
        self.assertEqual(self.steps[0]["do"], "launch")
        enter, focus = self.steps[1], self.steps[2]
        self.assertEqual((enter["do"], enter["route_id"]), ("route", "parity.route.geo-safe-area-live"))
        self.assertIn(FIELD, enter["expect"])
        self.assertEqual((focus["do"], focus["id"]), ("tap", FIELD), "the field takes focus before any key")
        self.assertEqual({s.get("probe") for s in self.steps[1:]}, {"landscape-keys"})

    def test_keys_are_tapped_in_both_landscapes_then_portrait(self) -> None:
        """Replays the flow: each expected value is the text typed and the keys tapped so far, in each orientation."""
        orientation, text, checked = "portrait", "", []
        for step in self.steps:
            if step["do"] == "rotate":
                orientation = step["to"]
            elif step["do"] == "tap" and ("label" in step or "point" in step):
                key = step.get("label") or step["key"]
                # The field capitalises a sentence: shift is on for the first key only, and the keys are labelled that way.
                self.assertRegex(key, r"^[A-Z]$" if not text else r"^[a-z]$", step["name"])
                if orientation == "portrait":
                    self.assertIn("label", step, "portrait is the control: a key found by its label")
                else:
                    # A rotated key is a point in the interface's 874 x 402 points, inside the keyboard's lower half.
                    x, y = step["point"]
                    self.assertTrue(0 < x < 874 and 201 < y < 402, step["name"])
                text += key
            else:
                self.assertNotEqual(step["do"], "type", "no typeText: it leaves the keys labelled for shift on Frostline")
            want = (step.get("expect_values") or {}).get(FIELD)
            if want is not None:
                self.assertEqual(want, text, step["name"])
                checked.append((orientation, step["do"]))
        taps = list(dict.fromkeys(o for o, do in checked if do == "tap"))
        self.assertEqual(taps, ["portrait", "landscapeLeft", "landscapeRight"], "portrait first: the control")
        self.assertEqual(self.steps[-1]["to"], "portrait", "the app ends upright")


def write_products(root: Path, runs: int = 1) -> Path:
    products = root / "Products"
    (products / "Debug-iphonesimulator" / "ParityLabHarness.xctest").mkdir(parents=True)
    (products / "Debug-iphonesimulator" / "ParityLabHarness.xctest" / "ParityLabHarness").write_bytes(b"bin")
    for n in range(runs):
        doc = {"TestConfigurations": [{"TestTargets": [{
            "BlueprintName": TARGET,
            "EnvironmentVariables": {"KEEP": "1"},
            "TestingEnvironmentVariables": {"DYLD_INSERT_LIBRARIES": "/x/libMainThreadChecker.dylib:/y/keep.dylib"},
        }]}]}
        (products / f"flb{n}.xctestrun").write_bytes(plistlib.dumps(doc))
    return products


class ProofProducts(unittest.TestCase):
    def test_the_flow_travels_inline_and_strict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            products = write_products(Path(tmp))
            out = proof_products(products, FLOW, Path(tmp) / "proof")
            target = plistlib.loads((out / "flb0.xctestrun").read_bytes())["TestConfigurations"][0]["TestTargets"][0]
            env = target["EnvironmentVariables"]
            self.assertEqual(json.loads(env["PARITY_STEPS_JSON"]), json.loads(FLOW.read_text(encoding="utf-8")))
            self.assertEqual((env["PARITY_STRICT"], env["KEEP"]), ("1", "1"))
            self.assertNotIn("PARITY_STEPS", env, "a path would need a folder shared with the host")
            self.assertEqual(target["TestingEnvironmentVariables"]["DYLD_INSERT_LIBRARIES"], "/y/keep.dylib")
            self.assertEqual((out / "Debug-iphonesimulator/ParityLabHarness.xctest/ParityLabHarness").read_bytes(), b"bin")
            source = plistlib.loads((products / "flb0.xctestrun").read_bytes())
            self.assertNotIn("PARITY_STRICT", source["TestConfigurations"][0]["TestTargets"][0]["EnvironmentVariables"])

    def test_refuses_an_existing_out_and_ambiguous_products(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            products = write_products(Path(tmp) / "one")
            (Path(tmp) / "taken").mkdir()
            with self.assertRaises(SchemaError):
                proof_products(products, FLOW, Path(tmp) / "taken")
            with self.assertRaises(SchemaError):
                proof_products(write_products(Path(tmp) / "two", runs=2), FLOW, Path(tmp) / "p2")
            with self.assertRaises(SchemaError):
                proof_products(write_products(Path(tmp) / "none", runs=0), FLOW, Path(tmp) / "p0")

    def test_cli_writes_the_fixture(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            products = write_products(Path(tmp))
            with contextlib.redirect_stdout(io.StringIO()) as said:
                rc = cli_main(["proof-products", "--products", str(products), "--flow", str(FLOW), "--out", f"{tmp}/fx"])
            self.assertEqual(rc, 0)
            self.assertEqual(json.loads(said.getvalue())["products"], f"{tmp}/fx")
            self.assertTrue((Path(tmp) / "fx" / "flb0.xctestrun").is_file())


class HarnessStrictMode(unittest.TestCase):
    def test_strict_mode_fails_the_test_for_each_failed_step(self) -> None:
        source = HARNESS.read_text(encoding="utf-8")
        self.assertIn('env["PARITY_STEPS_JSON"]?.data(using: .utf8)', source)
        self.assertRegex(source, r'if env\["PARITY_STRICT"\] == "1" \{\s+for failure in failedSteps \{ XCTFail\(failure\) \}')
        self.assertIn("if !ok { failedSteps.append(", source)
        self.assertIn('r["values"] = seen', source, "a value mismatch names the text the field holds")

    def test_a_point_tap_is_an_app_coordinate(self) -> None:
        source = HARNESS.read_text(encoding="utf-8")
        self.assertIn('case "tap" where s["point"] != nil:', source)
        self.assertIn("app.coordinate(withNormalizedOffset: CGVector(dx: 0, dy: 0)).withOffset(CGVector(dx: p[0], dy: p[1])).tap()",
                      source)


if __name__ == "__main__":
    unittest.main()
