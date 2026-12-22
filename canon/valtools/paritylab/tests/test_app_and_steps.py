"""Static validation of ParityLab routed fixture app v1, bundled assets, Xcode project, and pilot steps."""

from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.schema import DEFAULT_MANIFEST_PATH, load_manifest  # noqa: E402

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent
APP_DIR = PARITYLAB_DIR / "app"
SWIFT_DIR = APP_DIR / "ParityLab"
HARNESS_DIR = APP_DIR / "ParityLabHarness"
PBXPROJ = APP_DIR / "ParityLab.xcodeproj" / "project.pbxproj"
SCHEME = APP_DIR / "ParityLab.xcodeproj" / "xcshareddata" / "xcschemes" / "ParityLab.xcscheme"
PILOT_STEPS = PARITYLAB_DIR / "steps" / "pilot_v1.json"


class RoutedFixtureAppAndStepsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, _, _ = load_manifest(DEFAULT_MANIFEST_PATH)
        self.pilot_probes = [p for p in self.manifest["probes"] if p["status"] == "pilot_v1"]

    def test_xcode_project_and_all_referenced_sources_exist(self) -> None:
        self.assertTrue(PBXPROJ.is_file())
        self.assertTrue(SCHEME.is_file())
        pbx = PBXPROJ.read_text(encoding="utf-8")
        expected_files = [
            SWIFT_DIR / "ParityLabApp.swift",
            SWIFT_DIR / "PilotScreens.swift",
            SWIFT_DIR / "HardScreens.swift",
            SWIFT_DIR / "Info.plist",
            SWIFT_DIR / "Resources" / "landmarks.html",
            HARNESS_DIR / "ParityLabHarness.swift",
        ]
        for path in expected_files:
            self.assertTrue(path.is_file(), f"missing app file: {path}")
            self.assertIn(path.name, pbx, f"{path.name} missing from project.pbxproj")
        self.assertIn("dev.frostline.parity.lab", pbx)
        self.assertIn("dev.frostline.parity.lab.harness", pbx)
        self.assertIn('TARGETED_DEVICE_FAMILY = "1,2"', pbx)

    def test_router_exposes_all_pilot_and_at_least_two_hard_probes_by_stable_ax_ids(self) -> None:
        app_swift = (SWIFT_DIR / "ParityLabApp.swift").read_text(encoding="utf-8")
        self.assertIn('accessibilityIdentifier("parity.nav.home")', app_swift)
        self.assertIn('accessibilityIdentifier("parity.nav.reset")', app_swift)
        self.assertIn("parity.route.\\(rawValue)", app_swift)

        hard_pilot = [p for p in self.pilot_probes if p["hard"]]
        self.assertGreaterEqual(len(hard_pilot), 2, "Work Item 1 requires at least 2 enrolled Hard probe screens")

        for probe in self.pilot_probes:
            self.assertIn(f'"{probe["id"]}"', app_swift, f"pilot probe {probe['id']} missing from ProbeRoute enum")

    def test_bundled_html_has_landmarks_and_zero_external_network_urls(self) -> None:
        html = (SWIFT_DIR / "Resources" / "landmarks.html").read_text(encoding="utf-8")
        for role in ('role="banner"', 'role="navigation"', 'role="main"', 'role="complementary"', 'role="contentinfo"'):
            self.assertIn(role, html)

        # Ensure zero external HTTP(S) URLs exist in app Swift sources or bundled HTML (loopback 127.0.0.1 only).
        url_rx = re.compile(r"https?://([^\s\"'<>)]+)")
        for path in [
            SWIFT_DIR / "ParityLabApp.swift",
            SWIFT_DIR / "PilotScreens.swift",
            SWIFT_DIR / "HardScreens.swift",
            SWIFT_DIR / "Resources" / "landmarks.html",
        ]:
            text = path.read_text(encoding="utf-8")
            for match in url_rx.finditer(text):
                host_part = match.group(1)
                self.assertTrue(
                    host_part.startswith(("127.0.0.1", "localhost")),
                    f"external URL found in {path.name}: {match.group(0)}",
                )

    def test_pilot_steps_use_single_launch_and_match_manifest_routes(self) -> None:
        doc = json.loads(PILOT_STEPS.read_text(encoding="utf-8"))
        self.assertEqual(doc["bundle"], self.manifest["fixture_app"]["bundle_id"])
        self.assertTrue(doc["single_launch_routed"])
        steps = doc["steps"]

        launches = [s for s in steps if s.get("do") == "launch"]
        self.assertEqual(len(launches), 1, "routed pilot flow must launch the resident app once")

        routes_by_probe = {p["id"]: p["route_id"] for p in self.manifest["probes"]}
        routed_probes = set()
        for step in steps:
            if step.get("do") == "route":
                pid = step["probe"]
                self.assertIn(pid, routes_by_probe)
                self.assertEqual(step["route_id"], routes_by_probe[pid])
                routed_probes.add(pid)

        expected_pilot_ids = {p["id"] for p in self.pilot_probes}
        self.assertEqual(routed_probes, expected_pilot_ids)


if __name__ == "__main__":
    unittest.main()
