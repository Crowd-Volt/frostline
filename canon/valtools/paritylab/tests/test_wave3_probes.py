"""Static proofs for ParityLab Wave 3 P0 probes (16 probes from the census, section 6).

The Wave 3 flow (steps/wave3_v1.json) covers 14 probes listed in wave3_manifest.json plus `restore` and `url-replay`, two
rows of the closed v1 catalog that Wave 3 switched to active. The checks mirror the Wave 2 ones: routable, registered in the
Xcode project, flow budgets inside the probe caps, every identifier and every asserted receipt field defined by the Swift
sources, deterministic and loopback-only code, and known-bad controls proving each checker rejects a broken flow.
"""

from __future__ import annotations

import copy
import json
import plistlib
import re
import sys
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent
VALTOOLS = TESTS.parents[1]
for entry in (str(VALTOOLS), str(TESTS)):
    if entry not in sys.path:
        sys.path.insert(0, entry)

import test_wave2_probes as wave2  # noqa: E402
from paritylab.schema import DEFAULT_MANIFEST_PATH, load_manifest, validate_budgets  # noqa: E402

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent
SWIFT_DIR = PARITYLAB_DIR / "app" / "ParityLab"
HARNESS = PARITYLAB_DIR / "app" / "ParityLabHarness" / "ParityLabHarness.swift"
WAVE3_STEPS = PARITYLAB_DIR / "steps" / "wave3_v1.json"
WAVE3_MANIFEST = PARITYLAB_DIR / "wave3_manifest.json"
WAVE3_REL = "canon/valtools/paritylab/steps/wave3_v1.json"

# Census section 6 caps (seconds) for the 16 P0 probes; the total is the 167 s the census quotes.
CENSUS_CAPS = {
    "bg-fg-roundtrip": 12, "memory-warning": 8, "restore": 10, "url-open-cold-warm-fg": 10,
    "geo-live-resize": 12, "geo-size-class-flip": 10, "geo-safe-area-live": 9, "geo-state-keeping": 14,
    "url-replay": 8, "bg-url-download": 12, "share-sheet": 9, "notif-local-roundtrip": 12,
    "image-symbol-font-fidelity": 8, "scroll-indicator-refresh": 10, "metal-capabilities": 8, "engine-sdk-smoke": 15,
}
V1_ROWS = ("restore", "url-replay")
NEW_ACTIONS = {"home", "activate", "activate_icon", "terminate", "relaunch", "open_url", "tap_status_bar", "tap_text"}


def wave3_swift_files() -> list[Path]:
    # The Wave 3 P1 files (Wave3P1*.swift) have their own checks in test_wave3_p1_probes.py.
    return sorted(path for path in SWIFT_DIR.glob("Wave3*.swift") if not path.name.startswith("Wave3P1"))


def collect_wave3_identifiers() -> tuple[set[str], list[str]]:
    exact: set[str] = set()
    prefixes: list[str] = []
    literal = re.compile(r'"(parity\.[^"\\]*)(\\\()?')
    for path in [*wave3_swift_files(), SWIFT_DIR / "ParityLabApp.swift"]:
        for match in literal.finditer(path.read_text(encoding="utf-8")):
            if match.group(2):
                prefixes.append(match.group(1))
            else:
                exact.add(match.group(1))
    return exact, prefixes


def receipt_fields_for(probe: str, flow: dict) -> list[str]:
    keys: list[str] = []
    for step in flow["steps"]:
        spec = step.get("expect_receipt")
        if step.get("probe") == probe and spec:
            for kind in ("equals", "gt", "lt"):
                keys.extend(spec.get(kind, {}).keys())
            keys.extend(spec.get("has", []))
    return keys


class Wave3ProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, _, _ = load_manifest(DEFAULT_MANIFEST_PATH)
        self.wave3 = json.loads(WAVE3_MANIFEST.read_text(encoding="utf-8"))
        self.flow = json.loads(WAVE3_STEPS.read_text(encoding="utf-8"))
        self.exact, self.prefixes = collect_wave3_identifiers()
        self.actions = wave2.harness_actions()
        self.extra = tuple(self.wave3["probes"])

    def check(self, flow: dict) -> list[str]:
        return wave2.check_flow(flow, self.manifest, self.exact, self.prefixes, self.actions, WAVE3_REL, self.extra)

    # ------------------------------------------------------------------------------------------------- catalog
    def test_sixteen_p0_probes_with_census_caps(self) -> None:
        rows = {p["id"]: p for p in self.wave3["probes"]}
        v1 = {p["id"]: p for p in self.manifest["probes"]}
        self.assertEqual(set(rows) | set(V1_ROWS), set(CENSUS_CAPS))
        self.assertEqual(set(rows) & set(v1), set(), "Wave 3 rows must not duplicate v1 catalog rows")
        self.assertEqual(self.wave3["v1_catalog_rows"], list(V1_ROWS))
        for pid in V1_ROWS:
            self.assertEqual(v1[pid]["status"], "active", pid)
            self.assertEqual(v1[pid]["steps"], WAVE3_REL, pid)
        for pid, row in rows.items():
            self.assertEqual(row["cap_s"], CENSUS_CAPS[pid], pid)
            self.assertEqual(row["route_id"], f"parity.route.{pid}")
            self.assertEqual(row["steps"], WAVE3_REL)
        for pid in V1_ROWS:
            self.assertEqual(v1[pid]["cap_s"], CENSUS_CAPS[pid], pid)
        self.assertEqual(sum(CENSUS_CAPS.values()), 167)

    def test_wave3_rows_use_known_dimensions_and_shards_and_unique_receipts(self) -> None:
        dimensions = {d["id"] for d in self.manifest["dimensions"]}
        shards = {s["id"] for s in self.manifest["shards"]}
        # root 2026-11-22: phone-d (wave3_p1_manifest.json approved_budgets) also holds re-sliced P0 rows
        shards |= set(json.loads((PARITYLAB_DIR / "wave3_p1_manifest.json").read_text())["approved_budgets"]["new_shards"])
        receipts = set()
        for row in self.wave3["probes"]:
            self.assertIn(row["dimension"], dimensions, row["id"])
            self.assertIn(row["shard"], shards, row["id"])
            self.assertRegex(row["receipt_id"], r"^parity\.[a-z]+\.receipt$")
            self.assertNotIn(row["receipt_id"], receipts)
            receipts.add(row["receipt_id"])

    def test_v1_catalog_budgets_still_validate_and_wave3_fits_the_shard_caps(self) -> None:
        validate_budgets(self.manifest)
        budgets = self.manifest["budgets"]
        shard_totals: dict[str, float] = {}
        for probe in [*self.manifest["probes"], *self.wave3["probes"]]:
            shard_totals[probe["shard"]] = shard_totals.get(probe["shard"], 0.0) + float(probe["cap_s"])
        for shard, total in shard_totals.items():
            self.assertLessEqual(total, budgets["shard_probe_cap_max_s"], shard)
            self.assertLessEqual(total + budgets["shard_startup_overhead_s"], budgets["run_parallel_cap_s"], shard)

    # ------------------------------------------------------------------------------------------------- app
    def test_every_probe_has_a_route_case_destination_and_receipt_element(self) -> None:
        app = (SWIFT_DIR / "ParityLabApp.swift").read_text(encoding="utf-8")
        text = "\n".join(path.read_text(encoding="utf-8") for path in wave3_swift_files())
        for pid in CENSUS_CAPS:
            self.assertIn(f'= "{pid}"', app, f"{pid} missing from ProbeRoute enum")
        for row in self.wave3["probes"]:
            self.assertIn(f'"{row["receipt_id"]}"', text, row["id"])
        self.assertIn("isWave3", app)
        self.assertIn("UIApplicationDelegateAdaptor(ParityAppDelegate.self)", app)
        self.assertIn('ParityURLHub.shared.record("onOpenURL"', app)

    def test_wave3_sources_are_deterministic_and_loopback_only(self) -> None:
        url = re.compile(r"https?://([^\s\"'<>)\\]+)")
        files = wave3_swift_files()
        self.assertEqual([p.name for p in files], ["Wave3Core.swift", "Wave3Geometry.swift", "Wave3Lifecycle.swift", "Wave3Rendering.swift", "Wave3Services.swift"])
        for path in files:
            text = path.read_text(encoding="utf-8")
            for pattern in wave2.FORBIDDEN_NONDETERMINISM:
                self.assertIsNone(pattern.search(text), f"{path.name}: nondeterministic API {pattern.pattern}")
            for match in url.finditer(text):
                self.assertTrue(match.group(1).startswith(("127.0.0.1", "localhost")), f"{path.name}: {match.group(0)}")

    def test_info_plist_allows_local_networking_for_loopback_http(self) -> None:
        plist = plistlib.loads((SWIFT_DIR / "Info.plist").read_bytes())
        self.assertIs(plist["NSAppTransportSecurity"]["NSAllowsLocalNetworking"], True)
        self.assertNotIn("NSAllowsArbitraryLoads", plist["NSAppTransportSecurity"])

    def test_harness_has_the_wave3_actions(self) -> None:
        self.assertTrue(NEW_ACTIONS <= self.actions, NEW_ACTIONS - self.actions)

    # ------------------------------------------------------------------------------------------------- flow
    def test_flow_is_sound_and_every_budget_fits_its_probe_cap(self) -> None:
        self.assertEqual(self.check(self.flow), [])
        routed = {s["probe"] for s in self.flow["steps"] if s.get("do") == "route"}
        self.assertEqual(routed, set(CENSUS_CAPS))

    def test_every_asserted_receipt_field_is_published_by_the_swift_sources(self) -> None:
        text = "\n".join(path.read_text(encoding="utf-8") for path in wave3_swift_files())
        # A key built with Swift interpolation ("symbol_\\(name)_coverage") matches by prefix and suffix.
        templates = []
        for literal in re.findall(r'"([a-z0-9_]*\\\([^"]*)"', text):
            head, _, tail = literal.partition("\\(")
            templates.append((head, tail.split(")")[-1]))
        for pid in CENSUS_CAPS:
            keys = receipt_fields_for(pid, self.flow)
            self.assertTrue(keys, f"{pid}: no receipt fields asserted")
            for key in keys:
                published = f'"{key}"' in text or any(key.startswith(h) and key.endswith(t) for h, t in templates)
                self.assertTrue(published, f"{pid}: flow asserts receipt field {key!r} that no Swift source publishes")

    def test_each_probe_reads_exactly_one_receipt_element(self) -> None:
        for pid in CENSUS_CAPS:
            ids = {s["expect_receipt"]["id"] for s in self.flow["steps"] if s.get("probe") == pid and "expect_receipt" in s}
            self.assertEqual(len(ids), 1, pid)
            self.assertRegex(next(iter(ids)), r"^parity\.[a-z]+\.receipt$")

    def test_geo_probes_report_unavailable_providers_instead_of_crashing(self) -> None:
        text = (SWIFT_DIR / "Wave3Geometry.swift").read_text(encoding="utf-8")
        for field in ("resizable_scene_supported", "live_size_change_without_rotation", "regular_width_reachable", "geometry_request"):
            self.assertIn(f'"{field}"', text)
        self.assertNotIn("fatalError", text.replace('fatalError("init(coder:) is not used")', ""))

    def test_geo_flows_hold_under_plain_rotation(self) -> None:
        for pid in ("geo-live-resize", "geo-size-class-flip", "geo-safe-area-live", "geo-state-keeping"):
            rotations = [s for s in self.flow["steps"] if s.get("probe") == pid and s.get("do") == "rotate"]
            self.assertGreaterEqual(len(rotations), 2, pid)
        counts = sum(1 for s in self.flow["steps"] if s.get("probe") == "geo-state-keeping" and s.get("do") == "rotate")
        self.assertEqual(counts, 4, "geo-state-keeping needs four geometry transitions")

    def test_diagnostic_flow_uses_known_actions_and_only_the_bg_fg_probe(self) -> None:
        diag = json.loads((PARITYLAB_DIR / "steps" / "wave3_diag_v1.json").read_text(encoding="utf-8"))
        self.assertEqual([s for s in diag["steps"] if s.get("do") == "launch"][0]["name"], "00-launch-home")
        for step in diag["steps"]:
            self.assertIn(step.get("do", "wait"), self.actions | {"wait"})
            self.assertIn(step.get("probe", "bg-fg-roundtrip"), ("bg-fg-roundtrip",))
        self.assertFalse(any(row["id"] in ("diag",) for row in self.wave3["probes"]))

    # ------------------------------------------------------------------------------------------ known-bad controls
    def test_control_unknown_identifier_is_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"][3]["id"] = "parity.nonexistent.control"
        self.assertTrue(any("parity.nonexistent.control" in p for p in self.check(bad)))

    def test_control_over_budget_probe_is_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        for step in bad["steps"]:
            if step.get("probe") == "memory-warning":
                step["budget_s"] = 30
        self.assertTrue(any("memory-warning" in p and "exceed cap" in p for p in self.check(bad)))

    def test_control_missing_probe_and_unknown_action_are_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"] = [s for s in bad["steps"] if s.get("probe") != "metal-capabilities"]
        self.assertTrue(any("routed probes differ" in p for p in self.check(bad)))
        bad = copy.deepcopy(self.flow)
        bad["steps"][5]["do"] = "teleport"
        self.assertTrue(any("teleport" in p for p in self.check(bad)))

    def test_control_second_launch_is_rejected_but_relaunch_is_allowed(self) -> None:
        self.assertTrue(any(s.get("do") == "relaunch" for s in self.flow["steps"]))
        bad = copy.deepcopy(self.flow)
        bad["steps"].append({"name": "00-launch-home", "do": "launch"})
        problems = self.check(bad)
        self.assertTrue(any("exactly one launch" in p for p in problems))
        self.assertTrue(any("duplicate step name" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
