"""Tests for ParityLab v1 manifest integrity, 4-shard <=300s & 1-dim <=60s static budgets, floor & quarantine schemas."""

from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab.schema import (  # noqa: E402
    DEFAULT_MANIFEST_PATH,
    SchemaError,
    load_json_file,
    load_manifest,
    validate_budgets,
    validate_floor,
    validate_manifest,
    validate_quarantine,
)

PARITYLAB_DIR = DEFAULT_MANIFEST_PATH.parent


class ManifestAndBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, self.msha, self.summary = load_manifest(DEFAULT_MANIFEST_PATH)

    def test_v1_catalog_counts_and_exact_shard_budgets(self) -> None:
        self.assertEqual(self.summary["dimension_count"], 17)
        self.assertEqual(self.summary["probe_count"], 68)
        self.assertGreaterEqual(self.summary["hard_probe_count"], 17)
        self.assertEqual(self.summary["pilot_probe_count"], 9)

        budgets = self.summary["budgets"]
        self.assertEqual(budgets["total_probe_s"], 525.0)
        self.assertEqual(budgets["shards"]["phone-a"]["probe_cap_s"], 138.0)
        self.assertEqual(budgets["shards"]["phone-b"]["probe_cap_s"], 131.0)
        self.assertEqual(budgets["shards"]["phone-compact"]["probe_cap_s"], 144.0)
        self.assertEqual(budgets["shards"]["ipad"]["probe_cap_s"], 118.0)

        self.assertLessEqual(budgets["full_sweep_wall_s"], 300.0)
        self.assertEqual(budgets["full_sweep_wall_s"], 244.0)
        self.assertLessEqual(budgets["max_dimension_wall_s"], 60.0)
        self.assertEqual(budgets["dimensions"]["app-lifecycle-services"]["wall_s"], 59.0)
        self.assertEqual(budgets["dimensions"]["locale-geometry"]["wall_s"], 48.0)

    def test_budget_validator_rejects_shard_over_200s_and_sweep_over_300s(self) -> None:
        bad = copy.deepcopy(self.manifest)
        # Inflate probes on phone-compact so shard exceeds 200s and total wall exceeds 300s.
        for p in bad["probes"]:
            if p["shard"] == "phone-compact":
                p["cap_s"] = 30
        with self.assertRaises(SchemaError) as ctx:
            validate_budgets(bad)
        self.assertIn("phone-compact", str(ctx.exception))
        self.assertIn("exceeds", str(ctx.exception))

    def test_budget_validator_rejects_full_sweep_wall_over_300s_even_with_valid_shards(self) -> None:
        bad = copy.deepcopy(self.manifest)
        # Shards stay <= 200s, but pushing lease_prepare + reserve forces total wall > 300s.
        bad["budgets"]["lease_prepare_s"] = 90
        with self.assertRaises(SchemaError) as ctx:
            validate_budgets(bad)
        self.assertIn("full sweep wall", str(ctx.exception))

    def test_budget_validator_rejects_dimension_over_60s(self) -> None:
        bad = copy.deepcopy(self.manifest)
        for p in bad["probes"]:
            if p["id"] == "restore":
                p["cap_s"] = 12  # pushes app-lifecycle-services from 41s -> 43s (>42s cap, wall 61s > 60s)
        with self.assertRaises(SchemaError) as ctx:
            validate_budgets(bad)
        self.assertIn("app-lifecycle-services", str(ctx.exception))

    def test_manifest_validator_rejects_open_egress_and_missing_hard_probe(self) -> None:
        bad_net = copy.deepcopy(self.manifest)
        bad_net["fixture_app"]["network_egress"] = "open"
        with self.assertRaises(SchemaError):
            validate_manifest(bad_net)

        bad_hard = copy.deepcopy(self.manifest)
        for p in bad_hard["probes"]:
            if p["dimension"] == "performance":
                p["hard"] = False
        with self.assertRaises(SchemaError) as ctx:
            validate_manifest(bad_hard)
        self.assertIn("zero enrolled hard probes", str(ctx.exception))

    def test_manifest_validator_rejects_wrong_shard_count_and_unknown_channel(self) -> None:
        bad_shards = copy.deepcopy(self.manifest)
        bad_shards["shards"].pop()
        with self.assertRaises(SchemaError):
            validate_manifest(bad_shards)

        bad_ch = copy.deepcopy(self.manifest)
        bad_ch["probes"][0]["required_channels"].append("telemetry_magic")
        with self.assertRaises(SchemaError):
            validate_manifest(bad_ch)

    def test_example_floor_and_quarantine_schemas_validate(self) -> None:
        floor_doc, _ = load_json_file(PARITYLAB_DIR / "floor.example.json", "floor")
        res_f = validate_floor(floor_doc, self.manifest)
        self.assertTrue(res_f["ok"])

        q_doc, _ = load_json_file(PARITYLAB_DIR / "quarantine.example.json", "quarantine")
        res_q = validate_quarantine(q_doc, self.manifest)
        self.assertTrue(res_q["ok"])

    def test_floor_and_quarantine_validators_reject_invalid_entries(self) -> None:
        floor_doc, _ = load_json_file(PARITYLAB_DIR / "floor.example.json", "floor")
        bad_runs = copy.deepcopy(floor_doc)
        bad_runs["confirmed_runs"] = 2
        with self.assertRaises(SchemaError):
            validate_floor(bad_runs, self.manifest)

        bad_probe = copy.deepcopy(floor_doc)
        bad_probe["protected_probes"].append("does-not-exist")
        with self.assertRaises(SchemaError):
            validate_floor(bad_probe, self.manifest)

        q_doc, _ = load_json_file(PARITYLAB_DIR / "quarantine.example.json", "quarantine")
        bad_span = copy.deepcopy(q_doc)
        bad_span["entries"][0]["expires_utc"] = "2026-12-15T12:00:00Z"  # 24 days > 7d max
        with self.assertRaises(SchemaError) as ctx:
            validate_quarantine(bad_span, self.manifest)
        self.assertIn("exceeds max 7d", str(ctx.exception))

        bad_rel = copy.deepcopy(q_doc)
        bad_rel["entries"][0]["expires_release"] = bad_rel["entries"][0]["created_release"]
        with self.assertRaises(SchemaError):
            validate_quarantine(bad_rel, self.manifest)


if __name__ == "__main__":
    unittest.main()
