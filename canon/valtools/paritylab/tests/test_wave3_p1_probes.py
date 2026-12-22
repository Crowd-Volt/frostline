"""Static proofs for ParityLab Wave 3 P1 probes (21 probes, census section 6, lifecycle areas first).

The P1 flow (steps/wave3_p1_v1.json) drives 21 probes listed in wave3_p1_manifest.json. The checks mirror the P0 ones: routable,
registered in the Xcode project, flow budgets inside the probe caps, every identifier and every asserted receipt field defined by
the Swift sources, deterministic and loopback-only code, plus the combined-budget arithmetic behind the proposal in the manifest
and known-bad controls proving each checker rejects a broken flow.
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
import test_wave3_probes as wave3  # noqa: E402
from paritylab.schema import DEFAULT_MANIFEST_PATH, load_manifest, validate_budgets  # noqa: E402

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent
SWIFT_DIR = PARITYLAB_DIR / "app" / "ParityLab"
HARNESS = PARITYLAB_DIR / "app" / "ParityLabHarness" / "ParityLabHarness.swift"
PROJECT = PARITYLAB_DIR / "app" / "ParityLab.xcodeproj" / "project.pbxproj"
P1_STEPS = PARITYLAB_DIR / "steps" / "wave3_p1_v1.json"
P1_MANIFEST = PARITYLAB_DIR / "wave3_p1_manifest.json"
P1_REL = "canon/valtools/paritylab/steps/wave3_p1_v1.json"

# Census section 6 caps (seconds) for the 21 P1 probes; the total is 204 s.
CENSUS_CAPS = {
    "bg-task-window": 10, "geo-posture-layout": 14, "websocket-stream": 9, "cookies-ats-localnet": 10,
    "audio-session-route": 10, "video-scrub": 7, "player-fullscreen-pip-captions": 9, "photo-picker": 10,
    "document-picker": 10, "context-edit-menu": 9, "notif-remote-sim": 12, "location-sim": 10,
    "map-projection-annotation": 7, "local-auth-biometry": 10, "keychain-groups-extension": 12,
    "textkit-bidi-layout": 8, "rtl-mirroring": 8, "materials-vibrancy": 9, "multitouch-gestures": 10,
    "list-editing-dnd": 10, "keyboard-avoidance-hw": 10,
}
P1_FILES = [
    "Wave3P1Core.swift", "Wave3P1Hosted.swift", "Wave3P1Input.swift", "Wave3P1Maps.swift", "Wave3P1Media.swift",
    "Wave3P1Network.swift", "Wave3P1System.swift", "Wave3P1Text.swift",
]
NEW_ACTIONS = {"long_press", "pinch", "rotate_gesture"}
V1_ROWS = ("video-scrub", "document-picker")  # planned v1 catalog rows that Wave 3 P1 switched to active
ALLOWED_HOSTS = ("127.0.0.1", "localhost", "ats-blocked.invalid", "ats-exception.invalid")


def p1_swift_files() -> list[Path]:
    return sorted(SWIFT_DIR.glob("Wave3P1*.swift"))


def p1_source() -> str:
    return "\n".join(path.read_text(encoding="utf-8") for path in p1_swift_files())


def collect_identifiers() -> tuple[set[str], list[str]]:
    exact: set[str] = set()
    prefixes: list[str] = []
    literal = re.compile(r'"(parity\.[^"\\]*)(\\\()?')
    for path in [*p1_swift_files(), SWIFT_DIR / "ParityLabApp.swift", *wave3.wave3_swift_files()]:
        for match in literal.finditer(path.read_text(encoding="utf-8")):
            if match.group(2):
                prefixes.append(match.group(1))
            else:
                exact.add(match.group(1))
    return exact, prefixes


def is_published(key: str, text: str) -> bool:
    """A receipt field is published when a Swift string literal holds it (interpolated keys match by prefix and suffix)."""
    if f'"{key}"' in text:
        return True
    for literal in re.findall(r'"([a-z0-9_]*\\\([^"]*)"', text):
        head, _, tail = literal.partition("\\(")
        tail = tail.split(")")[-1]
        if (head or tail) and key.startswith(head) and key.endswith(tail):
            return True
    return False


class Wave3P1ProbeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, _, _ = load_manifest(DEFAULT_MANIFEST_PATH)
        self.p0 = json.loads(wave3.WAVE3_MANIFEST.read_text(encoding="utf-8"))
        self.p1 = json.loads(P1_MANIFEST.read_text(encoding="utf-8"))
        self.flow = json.loads(P1_STEPS.read_text(encoding="utf-8"))
        self.exact, self.prefixes = collect_identifiers()
        self.actions = wave2.harness_actions()
        self.extra = tuple(self.p1["probes"])

    def check(self, flow: dict) -> list[str]:
        return wave2.check_flow(flow, self.manifest, self.exact, self.prefixes, self.actions, P1_REL, self.extra)

    # ------------------------------------------------------------------------------------------------- catalog
    def test_twenty_one_p1_probes_with_census_caps(self) -> None:
        rows = {p["id"]: p for p in self.p1["probes"]}
        v1 = {p["id"]: p for p in self.manifest["probes"]}
        self.assertEqual(set(rows) | set(V1_ROWS), set(CENSUS_CAPS))
        self.assertEqual(len(rows) + len(V1_ROWS), 21)
        self.assertEqual(sum(CENSUS_CAPS.values()), 204)
        known = set(v1) | {p["id"] for p in self.p0["probes"]}
        self.assertEqual(set(rows) & known, set(), "P1 rows must not duplicate v1 or P0 rows")
        self.assertEqual(self.p1["v1_catalog_rows"], list(V1_ROWS))
        for pid in V1_ROWS:
            self.assertEqual(v1[pid]["status"], "active", pid)
            self.assertEqual(v1[pid]["steps"], P1_REL, pid)
            self.assertEqual(v1[pid]["cap_s"], CENSUS_CAPS[pid], pid)
        for pid, row in rows.items():
            self.assertEqual(row["cap_s"], CENSUS_CAPS[pid], pid)
            self.assertEqual(row["tier"], "P1")
            self.assertEqual(row["status"], "active")
            self.assertEqual(row["route_id"], f"parity.route.{pid}")
            self.assertEqual(row["steps"], P1_REL)

    def test_rows_use_known_dimensions_and_shards_and_unique_receipts(self) -> None:
        dimensions = {d["id"] for d in self.manifest["dimensions"]}
        shards = {s["id"] for s in self.manifest["shards"]} | set(self.p1["approved_budgets"]["new_shards"])
        receipts = {p["receipt_id"] for p in self.p0["probes"]}
        for row in self.p1["probes"]:
            self.assertIn(row["dimension"], dimensions, row["id"])
            self.assertIn(row["shard"], shards, row["id"])
            self.assertRegex(row["receipt_id"], r"^parity\.[a-z]+\.receipt$")
            self.assertNotIn(row["receipt_id"], receipts, row["id"])
            receipts.add(row["receipt_id"])

    def test_lifecycle_areas_come_first_in_the_flow(self) -> None:
        routed = [s["probe"] for s in self.flow["steps"] if s.get("do") == "route"]
        self.assertEqual(routed[0], "bg-task-window")
        self.assertEqual(routed[-1], "rtl-mirroring", "the locale relaunch probe runs last")

    # ------------------------------------------------------------------------------------------ combined budget
    def test_v1_budget_validator_is_unchanged_and_still_passes(self) -> None:
        validate_budgets(self.manifest)

    def test_approved_budgets_match_a_recount_of_the_whole_catalog(self) -> None:
        proposal = self.p1["approved_budgets"]
        budgets = self.manifest["budgets"]
        allp = [*self.manifest["probes"], *self.p0["probes"], *self.p1["probes"]]
        shard: dict[str, float] = {}
        dim: dict[str, float] = {}
        for probe in allp:
            shard[probe["shard"]] = shard.get(probe["shard"], 0.0) + probe["cap_s"]
            dim[probe["dimension"]] = dim.get(probe["dimension"], 0.0) + probe["cap_s"]
        self.assertEqual(proposal["shard_probe_cap_s"], {k: int(v) for k, v in sorted(shard.items())})
        self.assertEqual(proposal["dimension_probe_total_s"], {k: int(v) for k, v in sorted(dim.items())})
        self.assertEqual(sum(shard.values()), 861)
        self.assertEqual(len(allp), 101)
        for name, total in shard.items():
            self.assertLessEqual(total, budgets["shard_probe_cap_max_s"], name)
            self.assertLessEqual(total + budgets["shard_startup_overhead_s"], budgets["run_parallel_cap_s"], name)
        caps = proposal["dimension_probe_cap_max_s_by_dimension"]
        self.assertEqual(set(caps), set(dim))
        for name, total in dim.items():
            self.assertLessEqual(total, caps[name], name)
            self.assertGreaterEqual(caps[name], budgets["dimension_probe_cap_max_s"], name)
        over = {k for k, v in dim.items() if v > budgets["dimension_probe_cap_max_s"]}
        self.assertEqual(set(proposal["dimensions_over_v1_cap"]), over)

    def test_every_dimension_slice_on_a_shard_fits_the_slice_cap(self) -> None:
        # phone-d and the raised dimension caps came in on 2026-11-22, with the P0 slices over 42 s re-sliced:
        # no (dimension, shard) slice of the combined catalog may exceed 42 s, and only P0 rows moved.
        budgets = self.p1["approved_budgets"]
        cap = budgets["dimension_shard_slice_cap_s"]
        self.assertEqual(cap, self.manifest["budgets"]["dimension_probe_cap_max_s"])
        slices: dict[tuple[str, str], float] = {}
        for probe in [*self.manifest["probes"], *self.p0["probes"], *self.p1["probes"]]:
            key = (probe["dimension"], probe["shard"])
            slices[key] = slices.get(key, 0.0) + probe["cap_s"]
        self.assertEqual({k: v for k, v in slices.items() if v > cap}, {})
        p0 = {p["id"]: p["shard"] for p in self.p0["probes"]}
        for pid, move in budgets["resliced_p0"].items():
            self.assertEqual(p0[pid], move["to"], pid)
            self.assertNotEqual(move["from"], move["to"], pid)
        self.assertEqual(set(budgets["new_shard_profiles"]), set(budgets["new_shards"]))

    def test_the_v1_shards_alone_cannot_hold_p1(self) -> None:
        # This is why the fifth shard was proposed (and approved): the four v1 shards, with the P0 rows where P0 placed them,
        # had 126 s of headroom for 187 s of new P1 rows.
        budgets = self.manifest["budgets"]
        moved = {pid: m["from"] for pid, m in self.p1["approved_budgets"]["resliced_p0"].items()}
        old: dict[str, float] = {}
        for probe in [*self.manifest["probes"], *self.p0["probes"]]:
            shard = moved.get(probe["id"], probe["shard"])
            old[shard] = old.get(shard, 0.0) + probe["cap_s"]
        headroom = sum(budgets["shard_probe_cap_max_s"] - total for total in old.values())
        self.assertLess(headroom, self.p1["approved_budgets"]["p1_new_rows_probe_seconds"])

    # ------------------------------------------------------------------------------------------------------ app
    def test_every_probe_has_a_route_case_destination_receipt_element_and_project_entry(self) -> None:
        app = (SWIFT_DIR / "ParityLabApp.swift").read_text(encoding="utf-8")
        text = p1_source()
        project = PROJECT.read_text(encoding="utf-8")
        for pid in CENSUS_CAPS:
            self.assertIn(f'= "{pid}"', app, f"{pid} missing from ProbeRoute enum")
        for receipt in [*(row["receipt_id"] for row in self.p1["probes"]), "parity.videoscrub.receipt", "parity.docpicker.receipt"]:
            self.assertIn(f'"{receipt}"', text, receipt)
        self.assertIn("isWave3P1", app)
        self.assertEqual([p.name for p in p1_swift_files()], P1_FILES)
        for name in P1_FILES:
            self.assertIn(f"{name} in Sources", project, name)

    def test_p1_routes_are_not_counted_as_p0_or_wave2(self) -> None:
        app = (SWIFT_DIR / "ParityLabApp.swift").read_text(encoding="utf-8")
        block = re.search(r"var isWave3: Bool \{.*?\n    \}\n", app, re.S)
        self.assertIsNotNone(block)
        for pid in self.p1["probes"]:
            camel = "".join(part.capitalize() if i else part for i, part in enumerate(pid["id"].split("-")))
            self.assertNotIn(f".{camel}", block.group(0), pid["id"])
        self.assertIn("!isWave3 && !isWave3P1", app)

    def test_p1_sources_are_deterministic_and_use_only_loopback_or_reserved_hosts(self) -> None:
        url = re.compile(r"https?://([^\s\"'<>)\\]+)|wss?://([^\s\"'<>)\\]+)")
        for path in p1_swift_files():
            text = path.read_text(encoding="utf-8")
            for pattern in wave2.FORBIDDEN_NONDETERMINISM:
                self.assertIsNone(pattern.search(text), f"{path.name}: nondeterministic API {pattern.pattern}")
            for match in url.finditer(text):
                host = match.group(1) or match.group(2)
                self.assertTrue(host.startswith(ALLOWED_HOSTS), f"{path.name}: {match.group(0)}")

    def test_info_plist_keeps_local_networking_and_scopes_the_one_ats_exception(self) -> None:
        plist = plistlib.loads((SWIFT_DIR / "Info.plist").read_bytes())
        ats = plist["NSAppTransportSecurity"]
        self.assertIs(ats["NSAllowsLocalNetworking"], True)
        self.assertNotIn("NSAllowsArbitraryLoads", ats)
        self.assertEqual(list(ats["NSExceptionDomains"]), ["ats-exception.invalid"])
        self.assertIs(ats["NSExceptionDomains"]["ats-exception.invalid"]["NSExceptionAllowsInsecureHTTPLoads"], True)
        self.assertEqual(set(plist["UIBackgroundModes"]), {"audio", "fetch", "processing", "remote-notification"})
        core = (SWIFT_DIR / "Wave3P1Core.swift").read_text(encoding="utf-8")
        for task in plist["BGTaskSchedulerPermittedIdentifiers"]:
            self.assertIn(f'"{task}"', core, "registered BGTask identifier missing from the hub")
        for key in ("NSLocationWhenInUseUsageDescription", "NSFaceIDUsageDescription", "NSLocalNetworkUsageDescription"):
            self.assertIn(key, plist)
        self.assertEqual(plist["NSBonjourServices"], ["_paritylab._tcp"])

    def test_background_tasks_are_registered_before_launch_finishes(self) -> None:
        core = (SWIFT_DIR / "Wave3Core.swift").read_text(encoding="utf-8")
        launch = core.index("didFinishLaunchingWithOptions")
        self.assertLess(launch, core.index("registerBackgroundTasks()"))
        self.assertLess(core.index("registerBackgroundTasks()"), core.index("return true"))
        for hook in ("didReceiveRemoteNotification", "didRegisterForRemoteNotificationsWithDeviceToken", "didFailToRegisterForRemoteNotificationsWithError"):
            self.assertIn(hook, core)

    def test_harness_has_the_p1_actions_and_p0_actions_remain(self) -> None:
        self.assertTrue(NEW_ACTIONS <= self.actions, NEW_ACTIONS - self.actions)
        self.assertTrue(wave3.NEW_ACTIONS <= self.actions)

    def test_probes_that_present_system_ui_have_a_safety_dismiss(self) -> None:
        text = p1_source()
        for needle in ("PHPickerViewController", "UIDocumentPickerViewController", "QLPreviewController", "AVPlayerViewController"):
            self.assertIn(needle, text)
        self.assertGreaterEqual(text.count("P1.safetyDismiss"), 4, "a hosted UI the harness cannot dismiss must not strand the flow")

    # ------------------------------------------------------------------------------------------------------ flow
    def test_flow_is_sound_and_every_budget_fits_its_probe_cap(self) -> None:
        self.assertEqual(self.check(self.flow), [])
        routed = {s["probe"] for s in self.flow["steps"] if s.get("do") == "route"}
        self.assertEqual(routed, set(CENSUS_CAPS))
        self.assertEqual(self.flow["tier"], "P1")

    def test_every_asserted_receipt_field_is_published_by_the_swift_sources(self) -> None:
        text = p1_source()
        for pid in CENSUS_CAPS:
            keys = wave3.receipt_fields_for(pid, self.flow)
            self.assertTrue(keys, f"{pid}: no receipt fields asserted")
            for key in keys:
                self.assertTrue(is_published(key, text), f"{pid}: flow asserts receipt field {key!r} that no Swift source publishes")

    def test_each_probe_reads_exactly_one_receipt_element_that_the_manifest_names(self) -> None:
        rows = {p["id"]: p for p in self.p1["probes"]}
        rows.update({pid: {"receipt_id": rid} for pid, rid in (("video-scrub", "parity.videoscrub.receipt"), ("document-picker", "parity.docpicker.receipt"))})
        for pid in CENSUS_CAPS:
            ids = {s["expect_receipt"]["id"] for s in self.flow["steps"] if s.get("probe") == pid and "expect_receipt" in s}
            self.assertEqual(ids, {rows[pid]["receipt_id"]}, pid)

    def test_only_the_rtl_probe_relaunches_with_a_locale_and_it_restores_the_default(self) -> None:
        for step in self.flow["steps"]:
            if step.get("args"):
                self.assertEqual(step["probe"], "rtl-mirroring")
        steps = [s for s in self.flow["steps"] if s.get("probe") == "rtl-mirroring"]
        self.assertEqual(steps[-1]["do"], "relaunch")
        self.assertFalse(steps[-1].get("args"))

    def test_lifecycle_probes_read_their_receipt_after_a_kill_and_relaunch(self) -> None:
        for pid in ("bg-task-window", "audio-session-route", "keychain-groups-extension"):
            names = [s["do"] for s in self.flow["steps"] if s.get("probe") == pid]
            self.assertIn("home", names, pid)
            self.assertEqual(names[-1], "relaunch", pid)
            self.assertNotIn("activate", names, "activate() aborts the XCTest session on Frostline today")

    # ------------------------------------------------------------------------------------------ known-bad controls
    def test_control_unknown_identifier_is_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"][3]["id"] = "parity.nonexistent.control"
        self.assertTrue(any("parity.nonexistent.control" in p for p in self.check(bad)))

    def test_control_over_budget_probe_is_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        for step in bad["steps"]:
            if step.get("probe") == "video-scrub":
                step["budget_s"] = 30
        self.assertTrue(any("video-scrub" in p and "exceed cap" in p for p in self.check(bad)))

    def test_control_missing_probe_unknown_action_and_second_launch_are_rejected(self) -> None:
        bad = copy.deepcopy(self.flow)
        bad["steps"] = [s for s in bad["steps"] if s.get("probe") != "map-projection-annotation"]
        self.assertTrue(any("routed probes differ" in p for p in self.check(bad)))
        bad = copy.deepcopy(self.flow)
        bad["steps"][5]["do"] = "teleport"
        self.assertTrue(any("teleport" in p for p in self.check(bad)))
        bad = copy.deepcopy(self.flow)
        bad["steps"].append({"name": "00-launch-home", "do": "launch"})
        problems = self.check(bad)
        self.assertTrue(any("exactly one launch" in p for p in problems))
        self.assertTrue(any("duplicate step name" in p for p in problems))

    def test_control_unpublished_receipt_field_is_detected(self) -> None:
        text = p1_source()
        self.assertTrue(is_published("pinch_scale", text))
        self.assertTrue(is_published("layout_sf_200", text), "interpolated keys match by prefix")
        self.assertFalse(is_published("field_nobody_publishes", text))

    def test_control_hosted_url_outside_loopback_would_be_rejected(self) -> None:
        url = re.compile(r"https?://([^\s\"'<>)\\]+)")
        self.assertFalse(url.search("http://example.com/x").group(1).startswith(ALLOWED_HOSTS))
        self.assertTrue(url.search("http://ats-blocked.invalid/").group(1).startswith(ALLOWED_HOSTS))


if __name__ == "__main__":
    unittest.main()
