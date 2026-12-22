"""Static proofs for ParityLab Wave 2 torture probes.

Every active Wave 2 probe must: be routable by `parity.route.<probe-id>`, ship Swift in a registered project file,
ship a flow whose step budgets fit the probe cap, reference only accessibility identifiers that the Swift sources
actually define, and stay deterministic (no wall clock, random, external network). Known-bad controls prove each
checker rejects a broken flow.
"""

from __future__ import annotations

import copy
import json
import re
import sys
import tempfile
import unittest
from pathlib import Path

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.adapter import adapt_harness  # noqa: E402
from paritylab.schema import DEFAULT_MANIFEST_PATH, load_manifest, validate_budgets  # noqa: E402

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent
APP_DIR = PARITYLAB_DIR / "app"
SWIFT_DIR = APP_DIR / "ParityLab"
HARNESS = APP_DIR / "ParityLabHarness" / "ParityLabHarness.swift"
PBXPROJ = APP_DIR / "ParityLab.xcodeproj" / "project.pbxproj"
WAVE2_STEPS = PARITYLAB_DIR / "steps" / "wave2_v1.json"
WAVE2_REL = "canon/valtools/paritylab/steps/wave2_v1.json"
INFO_PLIST = SWIFT_DIR / "Info.plist"

WAVE2_IDS = (
    "table-footer glass-toolbar correction secure-field ime-composition sheet-detent popover-dismiss tcc-roundtrip "
    "push-pop reduced-motion interactive-cancel drag-coast bounce-inset nested-pan scroll-under-load "
    "web-frame-message web-reveal nw-loopback tls-trust coredata-migrate file-atomic keychain pasteboard deep-link "
    "ax-order ax-action dynamic-type"
).split()

FORBIDDEN_NONDETERMINISM = (
    re.compile(r"\bDate\(\)"),
    re.compile(r"\bUUID\(\)"),
    re.compile(r"\.random\("),
    re.compile(r"\barc4random"),
    re.compile(r"\brandom\(in"),
    re.compile(r"URLSession\.shared"),
)
RECEIPT_KEYS = {"id", "equals", "gt", "lt", "has", "timeout"}
STEP_NAME = re.compile(r"^[A-Za-z0-9_-]+$")


def wave2_swift_files() -> list[Path]:
    return sorted(SWIFT_DIR.glob("Wave2*.swift"))


def collect_identifiers() -> tuple[set[str], list[str]]:
    exact: set[str] = set()
    prefixes: list[str] = []
    literal = re.compile(r'"(parity\.[^"\\]*)(\\\()?')
    for path in [*wave2_swift_files(), SWIFT_DIR / "ParityLabApp.swift"]:
        for match in literal.finditer(path.read_text(encoding="utf-8")):
            if match.group(2):
                prefixes.append(match.group(1))
            else:
                exact.add(match.group(1))
    return exact, prefixes


def harness_actions() -> set[str]:
    text = HARNESS.read_text(encoding="utf-8")
    return set(re.findall(r'^\s{8}case "([a-z_]+)":', text, re.M))


def referenced_identifiers(step: dict) -> list[str]:
    ids: list[str] = []
    for key in ("id", "into", "route_id"):
        value = step.get(key)
        if isinstance(value, str) and value.startswith("parity."):
            ids.append(value)
    for value in step.get("expect", []):
        if isinstance(value, str) and value.startswith("parity."):
            ids.append(value)
    spec = step.get("expect_receipt")
    if isinstance(spec, dict) and isinstance(spec.get("id"), str):
        ids.append(spec["id"])
    for value in step.get("expect_order", []):
        ids.append(value)
    return ids


def check_flow(
    flow: dict, manifest: dict, exact: set[str], prefixes: list[str], actions: set[str], steps_path: str = WAVE2_REL,
    extra_probes: tuple[dict, ...] = (),
) -> list[str]:
    """Return every problem found in a flow; an empty list means the flow is sound.

    `steps_path` selects the active manifest probes that must be routed by this flow. `extra_probes` adds probe rows that live
    outside manifest.json (the Wave 3 manifest).
    """
    problems: list[str] = []
    probes = {p["id"]: p for p in [*manifest["probes"], *extra_probes]}
    steps = flow.get("steps", [])
    names: set[str] = set()
    launches = [s for s in steps if s.get("do") == "launch"]
    if len(launches) != 1:
        problems.append(f"expected exactly one launch, found {len(launches)}")
    spent: dict[str, float] = {}
    routed: set[str] = set()
    captured: dict[str, int] = {}
    for step in steps:
        name = step.get("name", "")
        if not STEP_NAME.match(name) or name in names:
            problems.append(f"bad or duplicate step name {name!r}")
        names.add(name)
        action = step.get("do", "wait")
        if action not in actions and action != "wait":
            problems.append(f"{name}: harness has no action {action!r}")
        pid = step.get("probe")
        if pid is None:
            continue
        if pid not in probes:
            problems.append(f"{name}: unknown probe {pid}")
            continue
        if probes[pid]["status"] != "active":
            problems.append(f"{name}: probe {pid} is not active")
        spent[pid] = spent.get(pid, 0.0) + float(step.get("budget_s", 0))
        if step.get("capture", True) is not False:
            captured[pid] = captured.get(pid, 0) + 1
        if action == "route":
            routed.add(pid)
            if step.get("route_id") != probes[pid]["route_id"]:
                problems.append(f"{name}: route_id differs from manifest")
        spec = step.get("expect_receipt")
        if spec is not None:
            if not isinstance(spec, dict) or set(spec) - RECEIPT_KEYS or "id" not in spec:
                problems.append(f"{name}: malformed expect_receipt")
            elif not any(spec.get(key) for key in ("equals", "gt", "lt", "has")):
                problems.append(f"{name}: expect_receipt checks nothing")
        for ident in referenced_identifiers(step):
            if ident not in exact and not any(ident.startswith(prefix) for prefix in prefixes):
                problems.append(f"{name}: identifier {ident!r} is not defined in the Swift sources")
    active = {p["id"] for p in [*manifest["probes"], *extra_probes] if p["status"] == "active" and p.get("steps") == steps_path}
    if routed != active:
        problems.append(f"routed probes differ from active probes: {sorted(routed ^ active)}")
    for pid, total in spent.items():
        cap = probes[pid]["cap_s"]
        if total > cap:
            problems.append(f"{pid}: step budgets {total:.1f}s exceed cap {cap}s")
        if captured.get(pid, 0) == 0:
            problems.append(f"{pid}: no captured checkpoint")
    return problems


class Wave2ProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, _, _ = load_manifest(DEFAULT_MANIFEST_PATH)
        self.flow = json.loads(WAVE2_STEPS.read_text(encoding="utf-8"))
        self.exact, self.prefixes = collect_identifiers()
        self.actions = harness_actions()

    def test_all_27_wave2_probes_are_active_and_pilot_count_is_unchanged(self) -> None:
        # restore and url-replay are v1 catalog rows that Wave 3 switched to active (their flow is wave3_v1.json).
        active = sorted(p["id"] for p in self.manifest["probes"] if p["status"] == "active" and p.get("wave") == 2)
        self.assertEqual(active, sorted(WAVE2_IDS))
        self.assertEqual(len(active), 27)
        self.assertEqual(sum(1 for p in self.manifest["probes"] if p["status"] == "pilot_v1"), 9)
        self.assertEqual(len([p for p in self.manifest["probes"] if p["status"] in ("active", "pilot_v1")]), 36 + 2 + 2)  # +2: restore, url-replay (P0); +2: video-scrub, document-picker (P1)
        for probe in self.manifest["probes"]:
            if probe["id"] in WAVE2_IDS:
                self.assertEqual(probe["route_id"], f"parity.route.{probe['id']}")
                self.assertEqual(probe["steps"], "canon/valtools/paritylab/steps/wave2_v1.json")

    def test_every_wave2_probe_has_a_route_case_and_destination(self) -> None:
        app = (SWIFT_DIR / "ParityLabApp.swift").read_text(encoding="utf-8")
        for pid in WAVE2_IDS:
            self.assertIn(f'= "{pid}"', app, f"{pid} missing from ProbeRoute enum")
        cases = len(re.findall(r'^\s{4}case \w+ = "[a-z0-9-]+"$', app, re.M))
        self.assertEqual(cases, 9 + 27 + 16 + 21 + 1)  # pilot + Wave 2 + P0 + P1 + review states (bet3)
        destinations = re.findall(r"^\s{8}case \.(\w+):\n\s{12}(\w+)\(\)$", app, re.M)
        self.assertEqual(len(destinations), 9 + 27 + 16 + 21 + 1)
        for _, screen in destinations:
            self.assertTrue(
                any(re.search(rf"struct {screen}\b", p.read_text(encoding="utf-8")) for p in SWIFT_DIR.glob("*.swift")),
                f"no struct {screen}",
            )

    def test_every_swift_file_is_registered_exactly_once_in_the_project(self) -> None:
        pbx = PBXPROJ.read_text(encoding="utf-8")
        for path in SWIFT_DIR.glob("*.swift"):
            self.assertEqual(len(re.findall(rf"/\* {re.escape(path.name)} in Sources \*/ = ", pbx)), 1, path.name)
            self.assertEqual(len(re.findall(rf"/\* {re.escape(path.name)} \*/ = \{{isa = PBXFileReference", pbx)), 1, path.name)
            self.assertEqual(len(re.findall(rf"/\* {re.escape(path.name)} in Sources \*/,", pbx)), 1, path.name)
        ids = re.findall(r"^\t\t(B[0-9A-F]{23}) /\*", pbx, re.M)
        self.assertEqual(len(ids), len(set(ids)), "duplicate object ids in project.pbxproj")
        self.assertEqual({len(i) for i in re.findall(r"\bB[0-9A-F]{20,30}\b", pbx)}, {24})

    def test_flow_is_sound_and_every_budget_fits_its_probe_cap(self) -> None:
        problems = check_flow(self.flow, self.manifest, self.exact, self.prefixes, self.actions)
        self.assertEqual(problems, [])

    def test_wave2_flow_cost_stays_inside_the_manifest_shard_and_dimension_budgets(self) -> None:
        validate_budgets(self.manifest)
        by_shard: dict[str, float] = {}
        by_dimension: dict[str, float] = {}
        probes = {p["id"]: p for p in self.manifest["probes"]}
        for step in self.flow["steps"]:
            pid = step.get("probe")
            if pid:
                probe = probes[pid]
                by_shard[probe["shard"]] = by_shard.get(probe["shard"], 0.0) + float(step.get("budget_s", 0))
                by_dimension[probe["dimension"]] = by_dimension.get(probe["dimension"], 0.0) + float(step.get("budget_s", 0))
        budgets = self.manifest["budgets"]
        for shard, spent in by_shard.items():
            self.assertLessEqual(spent, budgets["shard_probe_cap_max_s"], shard)
        for dimension, spent in by_dimension.items():
            self.assertLessEqual(spent, budgets["dimension_probe_cap_max_s"], dimension)
        self.assertLessEqual(sum(by_shard.values()) / max(1, len(by_shard)) + budgets["shard_startup_overhead_s"], 60 * 5)

    def test_wave2_sources_are_deterministic_and_loopback_only(self) -> None:
        url = re.compile(r"https?://([^\s\"'<>)\\]+)")
        files = wave2_swift_files()
        self.assertEqual(len(files), 9)
        for path in files:
            text = path.read_text(encoding="utf-8")
            for pattern in FORBIDDEN_NONDETERMINISM:
                self.assertIsNone(pattern.search(text), f"{path.name}: nondeterministic API {pattern.pattern}")
            for match in url.finditer(text):
                self.assertTrue(match.group(1).startswith(("127.0.0.1", "localhost")), f"{path.name}: {match.group(0)}")
        core = (SWIFT_DIR / "Wave2Core.swift").read_text(encoding="utf-8")
        self.assertIn("1_767_272_700", core, "pinned epoch 2026-01-01T13:05:00Z")
        self.assertIn("20_261_121", core, "pinned prng seed")

    def test_every_screen_publishes_one_json_receipt_element(self) -> None:
        for pid in WAVE2_IDS:
            specs = [s for s in self.flow["steps"] if s.get("probe") == pid and "expect_receipt" in s]
            self.assertTrue(specs, f"{pid}: no step checks the structured receipt")
            ids = {s["expect_receipt"]["id"] for s in specs}
            self.assertEqual(len(ids), 1, pid)
            self.assertRegex(next(iter(ids)), r"^parity\.[a-z]+\.receipt$")
        core = (SWIFT_DIR / "Wave2Core.swift").read_text(encoding="utf-8")
        self.assertIn(".sortedKeys", core)
        self.assertIn(".accessibilityLabel(json)", core)

    def test_info_plist_registers_the_deep_link_scheme_and_contacts_purpose(self) -> None:
        import plistlib

        plist = plistlib.loads(INFO_PLIST.read_bytes())
        schemes = [s for t in plist["CFBundleURLTypes"] for s in t["CFBundleURLSchemes"]]
        self.assertEqual(schemes, ["paritylab"])
        self.assertIn("NSContactsUsageDescription", plist)

    def test_tls_fixture_identity_is_a_decodable_test_only_blob(self) -> None:
        import base64

        text = (SWIFT_DIR / "Wave2Services.swift").read_text(encoding="utf-8")
        match = re.search(r'private let fixtureP12Base64 = """\n(.*?)\n"""', text, re.S)
        self.assertIsNotNone(match)
        blob = base64.b64decode("".join(match.group(1).split()))
        self.assertGreater(len(blob), 1000)
        self.assertEqual(blob[0], 0x30, "PKCS#12 starts with a DER SEQUENCE")
        self.assertIn("TEST-ONLY", text)

    def test_adapter_accepts_a_complete_synthetic_wave2_capture(self) -> None:
        flow = self.flow
        with tempfile.TemporaryDirectory(prefix="paritylab-wave2-") as tmp:
            capture = Path(tmp)
            rows = []
            for step in flow["steps"]:
                row = {"app": "paritylab", "step": step["name"], "do": step.get("do", "wait"), "ok": True, "settled": True}
                if "probe" in step:
                    row["probe"] = step["probe"]
                if step.get("expect") or step.get("expect_receipt") or step.get("expect_order"):
                    row["expect"] = {"x": True}
                rows.append(row)
            (capture / "steps.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            out = adapt_harness(capture, flow, self.manifest, shard=None, output_root=capture)
            self.assertEqual(set(out["probes"]), set(WAVE2_IDS))

    # ----------------------------------------------------------------------------------------- known-bad controls
    def test_control_unknown_identifier_is_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"][5]["id"] = "parity.nonexistent.control"
        problems = check_flow(bad, self.manifest, self.exact, self.prefixes, self.actions)
        self.assertTrue(any("parity.nonexistent.control" in p for p in problems), problems)

    def test_control_over_budget_probe_is_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        for step in bad["steps"]:
            if step.get("probe") == "table-footer":
                step["budget_s"] = 30
        problems = check_flow(bad, self.manifest, self.exact, self.prefixes, self.actions)
        self.assertTrue(any("table-footer" in p and "exceed cap" in p for p in problems), problems)

    def test_control_missing_probe_and_unknown_action_and_empty_receipt_are_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"] = [s for s in bad["steps"] if s.get("probe") != "keychain"]
        self.assertTrue(any("routed probes differ" in p for p in check_flow(bad, self.manifest, self.exact, self.prefixes, self.actions)))
        bad = copy.deepcopy(self.flow)
        bad["steps"][3]["do"] = "teleport"
        self.assertTrue(any("teleport" in p for p in check_flow(bad, self.manifest, self.exact, self.prefixes, self.actions)))
        bad = copy.deepcopy(self.flow)
        for step in bad["steps"]:
            if "expect_receipt" in step:
                step["expect_receipt"] = {"id": step["expect_receipt"]["id"]}
                break
        self.assertTrue(any("checks nothing" in p for p in check_flow(bad, self.manifest, self.exact, self.prefixes, self.actions)))

    def test_control_second_launch_and_duplicate_step_names_are_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"].append({"name": "00-launch-home", "do": "launch"})
        problems = check_flow(bad, self.manifest, self.exact, self.prefixes, self.actions)
        self.assertTrue(any("exactly one launch" in p for p in problems))
        self.assertTrue(any("duplicate step name" in p for p in problems))


if __name__ == "__main__":
    unittest.main()
