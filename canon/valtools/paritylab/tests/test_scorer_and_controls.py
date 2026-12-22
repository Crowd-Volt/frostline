"""Known-bad control proofs, strict scorer tests, release ratchet, >90% headroom, quarantine, and CLI tests."""

from __future__ import annotations

import copy
import datetime as dt
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image

VALTOOLS = Path(__file__).resolve().parents[2]
if str(VALTOOLS) not in sys.path:
    sys.path.insert(0, str(VALTOOLS))

from paritylab import EXIT_FAIL, EXIT_INVALID, EXIT_PASS  # noqa: E402
from paritylab.cli import main as cli_main  # noqa: E402
from paritylab.schema import DEFAULT_MANIFEST_PATH, SchemaError, document_sha256, load_manifest, sha256_file  # noqa: E402
from paritylab.scorer import build_sealed_floor, compare_images, oracle_index_sha256, score_run  # noqa: E402


def _make_pattern_png(path: Path, size: tuple[int, int] = (120, 120), *, delta_rgb: int = 0, shift_x: int = 0) -> None:
    """Create a deterministic high-contrast striped RGB fixture PNG."""
    w, h = size
    arr = np.full((h, w, 3), 230, dtype=np.int16)
    for x in range(w):
        sx = (x - shift_x) % 24
        if sx < 10:
            arr[:, x, 0] = 40
            arr[:, x, 1] = 110
            arr[:, x, 2] = 210
    arr[40:80, 30:90, :] = np.clip(arr[40:80, 30:90, :] + delta_rgb, 0, 255)
    Image.fromarray(arr.astype(np.uint8), mode="RGB").save(path)


def _make_black_png(path: Path, size: tuple[int, int] = (120, 120)) -> None:
    w, h = size
    Image.fromarray(np.zeros((h, w, 3), dtype=np.uint8), mode="RGB").save(path)


def _base_ax_nodes(
    *,
    hittable: bool = True,
    y_offset: float = 0.0,
    label: str = "Action",
    parent: int = 0,
) -> list[dict]:
    return [
        {"i": 0, "p": -1, "type": "application", "type_raw": 2, "id": "paritylab", "label": "ParityLab", "frame": [0, 0, 402, 874]},
        {
            "i": 1,
            "p": parent,
            "type": "button",
            "type_raw": 9,
            "id": "parity.control.primary",
            "label": label,
            "value": "",
            "traits": ["button"],
            "enabled": True,
            "selected": False,
            "focused": False,
            "hittable": hittable,
            "frame": [20.0, 100.0 + y_offset, 120.0, 44.0],
        },
        {
            "i": 2,
            "p": 0,
            "type": "staticText",
            "type_raw": 48,
            "id": "parity.echo.state",
            "label": "state=ready",
            "traits": ["staticText"],
            "enabled": True,
            "selected": False,
            "focused": False,
            "hittable": None,
            "frame": [20.0, 160.0, 200.0, 20.0],
        },
    ]


def _make_clean_checkpoint(cp_id: str, png_rel: str, channels: list[str], *, gen: int = 1, glass: bool = False) -> dict:
    cp: dict = {
        "id": cp_id,
        "channels": list(channels),
        "action_ok": True,
        "scale": 3,
        "viewport": [40, 40],
        "present_generation": gen,
        "frame_age_ms": 120,
        "png": png_rel,
        "glass": glass,
        "ax_nodes": _base_ax_nodes(),
        "action_receipts": {"underneath_taps": 0, "result": "ok"},
        "motion": {
            "onset_s": 0.016,
            "settle_s": 0.450,
            "samples": [
                {"t": 0.0, "x": 0.0, "y": 0.0, "opacity": 1.0},
                {"t": 0.25, "x": 110.0, "y": 0.0, "opacity": 0.6},
                {"t": 0.45, "x": 200.0, "y": 0.0, "opacity": 0.2},
            ],
        },
        "data_media": {
            "bytes_sha256": "abc123",
            "semantic": {"status": 200},
            "video_seek_frame": 24,
            "audio_samples": 4800,
            "audio_buffer_size": 512,
            "tone_freq_hz": 440.0,
            "av_sync_offset_frames": 0.2,
            "decode_rgb_mae": 1.0,
        },
        "performance": {
            "launch_s": 0.85,
            "launch_median_s": 0.80,
            "p95_gap_ms": 16.8,
            "p95_gap_median_ms": 16.7,
            "dropped_frame_ratio": 0.005,
        },
    }
    return cp


def _build_full_clean_runs(manifest: dict, root: Path) -> tuple[dict, dict]:
    """Create a complete 68-probe clean Apple oracle + matching candidate run backed by real PNGs."""
    oracle_dir = root / "oracle"
    cand_dir = root / "cand"
    oracle_dir.mkdir(parents=True, exist_ok=True)
    cand_dir.mkdir(parents=True, exist_ok=True)
    _make_pattern_png(oracle_dir / "base.png")
    _make_pattern_png(cand_dir / "base.png")

    png_sha = sha256_file(oracle_dir / "base.png")
    o_probes: dict = {}
    c_probes: dict = {}
    for idx, p in enumerate(manifest["probes"]):
        pid = p["id"]
        glass = bool((p.get("tolerances") or {}).get("geometry_pixels", {}).get("glass"))
        cp1 = _make_clean_checkpoint(f"{pid}-cp0", "base.png", p["required_channels"], gen=idx * 2 + 1, glass=glass)
        cp2 = _make_clean_checkpoint(f"{pid}-cp1", "base.png", p["required_channels"], gen=idx * 2 + 2, glass=glass)
        cp1["png_sha256"] = cp2["png_sha256"] = png_sha
        o_probes[pid] = {"checkpoints": [cp1, cp2]}
        c_probes[pid] = {"checkpoints": [copy.deepcopy(cp1), copy.deepcopy(cp2)]}

    oracle_doc = {"probes": o_probes}
    oracle_doc["index_sha256"] = oracle_index_sha256(oracle_doc)
    cand_doc = {
        "kit_id": "4.37.10-sealed",
        "overlay_sha256": "2" * 64,
        "device_profile": "4-shard-v1",
        "shards": {s["id"]: {"ok": True} for s in manifest["shards"]},
        "probes": c_probes,
    }
    return oracle_doc, cand_doc


class ScorerAndKnownBadControlTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manifest, self.msha, _ = load_manifest(DEFAULT_MANIFEST_PATH)
        self._tmp = tempfile.TemporaryDirectory(prefix="paritylab-test-")
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.oracle, self.cand = _build_full_clean_runs(self.manifest, self.tmp)
        self.oracle_root = self.tmp / "oracle"
        self.cand_root = self.tmp / "cand"
        self.now = dt.datetime(2026, 11, 22, 12, 0, tzinfo=dt.timezone.utc)

    def _score(self, oracle=None, cand=None, **kwargs):
        if kwargs.get("gate_mode"):
            kwargs.setdefault("current_release", "4.37.10")
            if kwargs.get("floor"):
                kwargs.setdefault("expected_floor_sha", document_sha256(kwargs["floor"]))
        clock = kwargs.pop("clock", self.now)

        class Clock(dt.datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.astimezone(tz)

        with patch("paritylab.scorer.dt.datetime", Clock):
            return self._score_at_clock(oracle, cand, **kwargs)

    def _score_at_clock(self, oracle, cand, **kwargs):
        return score_run(
            self.manifest,
            self.oracle if oracle is None else oracle,
            self.cand if cand is None else cand,
            manifest_sha=self.msha,
            now_utc=kwargs.pop("now_utc", self.now),
            oracle_root=self.oracle_root,
            candidate_root=self.cand_root,
            **kwargs,
        )

    def test_clean_sweep_passes_and_emits_headroom_obligations_above_90_pct(self) -> None:
        # All 68 probes passing -> every dimension is 100% > 90% with NO failing hard probe ->
        # headroom obligations MUST be emitted for all 17 dimensions and absolute_parity_green is False!
        res = self._score()
        self.assertEqual(res["exit_code"], EXIT_PASS)
        self.assertEqual(res["verdict"], "PASS")
        self.assertEqual(res["overall_score"], 1.0)
        self.assertEqual(res["counts"]["passed"], 68)
        self.assertEqual(res["counts"]["false_passes"], 0)
        self.assertEqual(res["rerun_commands"], [])
        self.assertEqual(len(res["headroom_obligations"]), 17)
        self.assertFalse(res["absolute_parity_green"])

    def test_known_bad_false_hittability_scores_red(self) -> None:
        oracle = copy.deepcopy(self.oracle)
        cand = copy.deepcopy(self.cand)
        # Apple says underlying control is NOT hittable; Frostline wrongly says hittable=True.
        oracle["probes"]["alert-hit"]["checkpoints"][0]["ax_nodes"][1]["hittable"] = False
        cand["probes"]["alert-hit"]["checkpoints"][0]["ax_nodes"][1]["hittable"] = True

        res = self._score(oracle, cand, dimension_filter="alerts-permissions", probe_filter="alert-hit")
        self.assertEqual(res["exit_code"], EXIT_FAIL)
        self.assertEqual(res["verdict"], "FAIL")
        self.assertEqual(res["counts"]["false_passes"], 1)
        self.assertEqual(res["false_passes"][0]["probe"], "alert-hit")
        self.assertIn("hit_false_pass", res["false_passes"][0]["reason"])
        self.assertEqual(
            res["rerun_commands"],
            ["frostline parity --dimension alerts-permissions --probe alert-hit"],
        )

    def test_known_bad_negative_oracle_action_acceptance_and_leaked_tap_score_red(self) -> None:
        oracle = copy.deepcopy(self.oracle)
        cand = copy.deepcopy(self.cand)
        # Explicit Apple negative oracle: action rejected validly, candidate wrongly accepted it.
        oracle["probes"]["alert-hit"]["checkpoints"][0]["action_ok"] = False
        oracle["probes"]["alert-hit"]["checkpoints"][0]["rejection_valid"] = True
        cand["probes"]["alert-hit"]["checkpoints"][0]["action_ok"] = True

        res = self._score(oracle, cand, probe_filter="alert-hit")
        self.assertEqual(res["exit_code"], EXIT_FAIL)
        self.assertEqual(res["counts"]["false_passes"], 1)
        self.assertIn("action_false_pass", res["probes"][0]["reason"])

        # Underlying tap receipt leaked on Frostline (1 vs Apple 0)
        oracle2 = copy.deepcopy(self.oracle)
        cand2 = copy.deepcopy(self.cand)
        cand2["probes"]["alert-hit"]["checkpoints"][0]["action_receipts"]["underneath_taps"] = 1
        res2 = self._score(oracle2, cand2, probe_filter="alert-hit")
        self.assertEqual(res2["exit_code"], EXIT_FAIL)
        self.assertEqual(res2["counts"]["false_passes"], 1)

    def test_known_bad_missing_channel_fails_closed(self) -> None:
        cand = copy.deepcopy(self.cand)
        # Remove motion payload from spring-curves (where motion is a required channel)
        del cand["probes"]["spring-curves"]["checkpoints"][0]["motion"]

        res = self._score(cand=cand, probe_filter="spring-curves")
        self.assertEqual(res["exit_code"], EXIT_INVALID)
        self.assertEqual(res["verdict"], "INVALID")
        self.assertEqual(res["probes"][0]["status"], "invalid_evidence")
        self.assertIn("motion", res["probes"][0]["failed_channels"])

    def test_known_bad_stale_frame_fails_closed(self) -> None:
        # Case A: compositor present_generation does not advance between cp0 and cp1
        cand = copy.deepcopy(self.cand)
        g0 = cand["probes"]["tabs"]["checkpoints"][0]["present_generation"]
        cand["probes"]["tabs"]["checkpoints"][1]["present_generation"] = g0
        res = self._score(cand=cand, probe_filter="tabs")
        self.assertEqual(res["exit_code"], EXIT_INVALID)
        self.assertEqual(res["probes"][0]["status"], "invalid_evidence")
        self.assertIn("stale_frame", res["probes"][0]["reason"])

        # Case B: frame_stale flag explicitly true
        cand2 = copy.deepcopy(self.cand)
        cand2["probes"]["tabs"]["checkpoints"][0]["frame_stale"] = True
        res2 = self._score(cand=cand2, probe_filter="tabs")
        self.assertEqual(res2["exit_code"], EXIT_INVALID)
        self.assertIn("stale_frame", res2["probes"][0]["reason"])

        # Case C: frame_age_ms exceeds max_frame_age_ms
        cand3 = copy.deepcopy(self.cand)
        cand3["probes"]["tabs"]["checkpoints"][0]["frame_age_ms"] = 5000
        res3 = self._score(cand=cand3, probe_filter="tabs")
        self.assertEqual(res3["exit_code"], EXIT_INVALID)
        self.assertIn("stale_frame", res3["probes"][0]["reason"])

    def test_known_bad_apple_crash_blank_capture_and_not_run_fail_closed(self) -> None:
        # Unexpected Apple crash
        oracle = copy.deepcopy(self.oracle)
        oracle["probes"]["tabs"]["apple_crash"] = True
        res = self._score(oracle=oracle, probe_filter="tabs")
        self.assertEqual(res["exit_code"], EXIT_INVALID)
        self.assertIn("unexpected_apple_crash", res["probes"][0]["reason"])

        # Blank Apple PNG -> invalid_evidence
        _make_black_png(self.oracle_root / "blank.png")
        oracle_b = copy.deepcopy(self.oracle)
        oracle_b["probes"]["tabs"]["checkpoints"][0]["png"] = "blank.png"
        res_b = self._score(oracle=oracle_b, probe_filter="tabs")
        self.assertEqual(res_b["exit_code"], EXIT_INVALID)
        self.assertIn("apple_blank_capture", res_b["probes"][0]["reason"])

        # Blank candidate PNG -> fail (never silently skipped!)
        _make_black_png(self.cand_root / "blank.png")
        cand_b = copy.deepcopy(self.cand)
        cand_b["probes"]["tabs"]["checkpoints"][0]["png"] = "blank.png"
        res_cb = self._score(cand=cand_b, probe_filter="tabs")
        self.assertEqual(res_cb["exit_code"], EXIT_FAIL)
        self.assertIn("candidate_blank_capture", res_cb["probes"][0]["reason"])

        # Probe marked not_run -> invalid_evidence and stays in denominator
        cand_nr = copy.deepcopy(self.cand)
        cand_nr["probes"]["tabs"] = {"status": "not_run"}
        res_nr = self._score(cand=cand_nr, dimension_filter="layout-glass")
        self.assertEqual(res_nr["exit_code"], EXIT_INVALID)
        self.assertEqual(res_nr["dimensions"]["layout-glass"]["enrolled"], 5)
        self.assertEqual(res_nr["dimensions"]["layout-glass"]["passed"], 4)
        self.assertEqual(res_nr["dimensions"]["layout-glass"]["score"], 0.8)

    def test_known_bad_sub_point_drift_over_half_point_scores_red(self) -> None:
        # 0.45 pt stays green
        cand_ok = copy.deepcopy(self.cand)
        cand_ok["probes"]["stack-wrap"]["checkpoints"][0]["ax_nodes"][1]["frame"][1] += 0.45
        res_ok = self._score(cand=cand_ok, probe_filter="stack-wrap")
        self.assertEqual(res_ok["exit_code"], EXIT_PASS)

        # 0.60 pt (> 0.5 pt strict bound, even though legacy parity_board allowed 2.0 pt!) MUST score RED
        cand_bad = copy.deepcopy(self.cand)
        cand_bad["probes"]["stack-wrap"]["checkpoints"][0]["ax_nodes"][1]["frame"][1] += 0.60
        res_bad = self._score(cand=cand_bad, probe_filter="stack-wrap")
        self.assertEqual(res_bad["exit_code"], EXIT_FAIL)
        self.assertIn("anchor_drift_gt_0.5pt", res_bad["probes"][0]["reason"])

    def test_known_bad_glass_mae_over_4_and_edge_mask_scoping(self) -> None:
        _make_pattern_png(self.oracle_root / "glass_ref.png", delta_rgb=0)
        _make_pattern_png(self.cand_root / "glass_ok.png", delta_rgb=2)
        _make_pattern_png(self.cand_root / "glass_bad.png", delta_rgb=10)  # MAE inside [40:80, 30:90] = 10 > 4

        oracle = copy.deepcopy(self.oracle)
        cand_ok = copy.deepcopy(self.cand)
        cand_bad = copy.deepcopy(self.cand)
        glass_rect = [{"x": 10, "y": 13, "w": 20, "h": 13}]  # points at scale 3 -> [30..90, 39..78] px
        for doc, png in ((oracle, "glass_ref.png"), (cand_ok, "glass_ok.png"), (cand_bad, "glass_bad.png")):
            doc["probes"]["glass-overlap"]["checkpoints"][0]["png"] = png
            doc["probes"]["glass-overlap"]["checkpoints"][0]["glass_regions"] = glass_rect

        res_ok = self._score(oracle, cand_ok, probe_filter="glass-overlap")
        self.assertEqual(res_ok["exit_code"], EXIT_PASS)

        res_bad = self._score(oracle, cand_bad, probe_filter="glass-overlap")
        self.assertEqual(res_bad["exit_code"], EXIT_FAIL)
        self.assertIn("glass_mae_rgb", res_bad["probes"][0]["reason"])

        # Verify 1 px antialiasing forgiveness applies ONLY inside declared edge_masks (at strict ssim_min=0.99)
        p_a = self.oracle_root / "aa_a.png"
        p_b = self.cand_root / "aa_b.png"
        arr_a = np.full((300, 300, 3), 235, dtype=np.uint8)
        arr_b = np.full((300, 300, 3), 235, dtype=np.uint8)
        arr_a[20:280, 80:220, :] = (221, 221, 221)
        arr_b[20:280, 81:221, :] = (221, 221, 221)  # 1 px shift: 520 edge px (~0.578% > 0.5%), delta 14 > 8
        Image.fromarray(arr_a, mode="RGB").save(p_a)
        Image.fromarray(arr_b, mode="RGB").save(p_b)
        tol = {"ssim_min": 0.99, "rgb_channel_delta_max": 8, "rgb_diff_pixel_fraction_max": 0.005}
        no_mask = compare_images(p_a, p_b, scale=1, tolerances=tol, edge_masks=[])
        with_mask = compare_images(
            p_a,
            p_b,
            scale=1,
            tolerances=tol,
            edge_masks=[{"x": 78, "y": 18, "w": 6, "h": 264}, {"x": 218, "y": 18, "w": 6, "h": 264}],
        )
        self.assertFalse(no_mask["ok"])
        self.assertGreater(no_mask["rgb_diff_fraction"], 0.005)
        self.assertTrue(with_mask["ok"], with_mask)
        self.assertEqual(with_mask["rgb_diff_fraction"], 0.0)

    def test_known_bad_ratchet_regressed_protected_probe_and_floor_drop(self) -> None:
        # Seed a valid sealed floor from 3 clean runs where glass-overlap (Hard) is failing, everything else passes.
        cand_base = copy.deepcopy(self.cand)
        _make_pattern_png(self.cand_root / "glass_bad_floor.png", delta_rgb=12)
        cand_base["probes"]["glass-overlap"]["checkpoints"][0]["png"] = "glass_bad_floor.png"
        base_receipt = self._score(cand=cand_base)
        self.assertEqual(base_receipt["exit_code"], EXIT_FAIL)  # no floor -> failing probe fails

        # Layout-glass is 4/5 = 0.80 <= 0.90 and glass-overlap is failing -> NO headroom obligation on layout-glass!
        self.assertFalse(base_receipt["dimensions"]["layout-glass"]["headroom_obligation"])

        floor = build_sealed_floor(
            [base_receipt, base_receipt, base_receipt],
            self.manifest,
            manifest_sha=self.msha,
            seal="4.37.10",
            index_sha256=self.oracle["index_sha256"],
            captured_at_utc="2026-11-21T12:00:00Z",
        )
        self.assertNotIn("glass-overlap", floor["protected_probes"])
        self.assertIn("stack-wrap", floor["protected_probes"])

        # Same candidate against its own sealed floor -> relative acceptance PASSES (exit 0)!
        rel_pass = self._score(cand=cand_base, floor=floor, gate_mode=True)
        self.assertEqual(rel_pass["exit_code"], EXIT_PASS)
        self.assertEqual(rel_pass["verdict"], "PASS")
        self.assertFalse(rel_pass["absolute_parity_green"])

        # Regress a protected probe (stack-wrap) -> MUST fail gate (exit 1) with floor_regressions!
        cand_reg = copy.deepcopy(cand_base)
        cand_reg["probes"]["stack-wrap"]["checkpoints"][0]["ax_nodes"][1]["frame"][0] += 1.0
        reg_res = self._score(cand=cand_reg, floor=floor, gate_mode=True)
        self.assertEqual(reg_res["exit_code"], EXIT_FAIL)
        self.assertEqual(reg_res["verdict"], "FAIL")
        self.assertEqual(reg_res["floor_regressions"][0]["probe"], "stack-wrap")
        self.assertEqual(reg_res["dimension_floor_regressions"][0]["dimension"], "layout-glass")

        # Raising floor with < 3 runs must be rejected.
        with self.assertRaises(SchemaError):
            build_sealed_floor(
                [base_receipt, base_receipt],
                self.manifest,
                manifest_sha=self.msha,
                seal="4.37.11",
                index_sha256=self.oracle["index_sha256"],
                captured_at_utc="2026-11-22T12:00:00Z",
            )

    def test_known_bad_quarantine_denominator_protected_gate_and_expiry(self) -> None:
        # Build floor where glass-overlap is NOT protected, stack-wrap IS protected.
        cand_base = copy.deepcopy(self.cand)
        _make_pattern_png(self.cand_root / "glass_q.png", delta_rgb=12)
        cand_base["probes"]["glass-overlap"]["checkpoints"][0]["png"] = "glass_q.png"
        r = self._score(cand=cand_base)
        floor = build_sealed_floor(
            [r, r, r],
            self.manifest,
            manifest_sha=self.msha,
            seal="4.37.10",
            index_sha256=self.oracle["index_sha256"],
            captured_at_utc="2026-11-21T12:00:00Z",
        )
        quarantine = {
            "schema_version": 1,
            "entries": [
                {
                    "probe": "glass-overlap",
                    "owner": "lab2",
                    "issue": "#1105",
                    "signature": "glass_mae_rgb>4.0",
                    "receipt_path": "receipts/glass.json",
                    "created_utc": "2026-11-21T12:00:00Z",
                    "expires_utc": "2026-11-28T12:00:00Z",
                    "created_release": "4.37.10",
                    "expires_release": "4.37.11",
                }
            ],
        }

        # Active quarantine: glass-overlap stays in denominator (score stays 4/5 = 0.80, NOT 4/4 = 1.0!)
        res_active = self._score(
            cand=cand_base,
            floor=floor,
            quarantine=quarantine,
            gate_mode=True,
            now_utc=dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.timezone.utc),
            current_release="4.37.10",
        )
        self.assertEqual(res_active["exit_code"], EXIT_INVALID)
        self.assertEqual(res_active["verdict"], "incomplete")
        self.assertEqual(res_active["dimensions"]["layout-glass"]["enrolled"], 5)
        self.assertEqual(res_active["dimensions"]["layout-glass"]["score"], 0.8)
        self.assertEqual(res_active["dimensions"]["layout-glass"]["quarantined_unresolved"], 1)

        # Expired by time (> 7 days) -> BLOCKS gate (exit 1)!
        res_exp_time = self._score(
            cand=cand_base,
            floor=floor,
            quarantine=quarantine,
            gate_mode=True,
            clock=dt.datetime(2026, 11, 29, 0, 0, tzinfo=dt.timezone.utc),
            now_utc=self.now,
            current_release="4.37.10",
        )
        self.assertEqual(res_exp_time["exit_code"], EXIT_FAIL)
        self.assertEqual(res_exp_time["expired_quarantines"][0]["expiry_reason"], "time_expired")

        # Expired by release (4.37.11 >= expires_release) -> BLOCKS gate (exit 1)!
        res_exp_rel = self._score(
            cand=cand_base,
            floor=floor,
            quarantine=quarantine,
            gate_mode=True,
            now_utc=dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.timezone.utc),
            current_release="4.37.11",
        )
        self.assertEqual(res_exp_rel["exit_code"], EXIT_FAIL)
        self.assertEqual(res_exp_rel["expired_quarantines"][0]["expiry_reason"], "release_expired")

        # Quarantining a PROTECTED probe still holds the gate when it fails!
        q_prot = copy.deepcopy(quarantine)
        q_prot["entries"][0]["probe"] = "stack-wrap"
        cand_reg = copy.deepcopy(cand_base)
        cand_reg["probes"]["stack-wrap"]["checkpoints"][0]["ax_nodes"][1]["frame"][0] += 1.0
        res_prot_q = self._score(
            cand=cand_reg,
            floor=floor,
            quarantine=q_prot,
            gate_mode=True,
            now_utc=dt.datetime(2026, 11, 24, 12, 0, tzinfo=dt.timezone.utc),
            current_release="4.37.10",
        )
        self.assertEqual(res_prot_q["exit_code"], EXIT_INVALID)
        self.assertEqual(res_prot_q["verdict"], "incomplete")
        self.assertEqual(res_prot_q["floor_regressions"][0]["probe"], "stack-wrap")
        self.assertTrue(res_prot_q["floor_regressions"][0]["quarantined"])

    def _floor(self, oracle=None, cand=None):
        oracle = self.oracle if oracle is None else oracle
        receipt = self._score(oracle=oracle, cand=cand)
        return build_sealed_floor(
            [receipt] * 3, self.manifest, manifest_sha=self.msha, seal="4.37.10",
            index_sha256=oracle["index_sha256"], captured_at_utc="2026-11-21T12:00:00Z",
        )

    def test_non_numeric_or_nonfinite_evidence_fails_closed(self):
        for value in (float("nan"), float("inf"), float("-inf"), "0.85", True):
            with self.subTest(value=value):
                cand = copy.deepcopy(self.cand)
                cand["probes"]["launch-first-frame"]["checkpoints"][0]["performance"]["launch_s"] = value
                result = self._score(cand=cand, probe_filter="launch-first-frame")
                self.assertEqual(result["exit_code"], EXIT_INVALID)
                self.assertIn("missing_channel:performance", result["probes"][0]["reason"])
        for value in ("NaN", "Infinity", "-Infinity", "1e999"):
            cand_path = self.cand_root / "nonfinite.json"
            cand_path.write_text('{"number": ' + value + '}', encoding="utf-8")
            with self.subTest(json_number=value), redirect_stderr(io.StringIO()) as err:
                oracle_path = self.oracle_root / "oracle.json"
                oracle_path.write_text(json.dumps(self.oracle), encoding="utf-8")
                self.assertEqual(cli_main(["score", "--oracle", str(oracle_path), "--candidate", str(cand_path)]), EXIT_INVALID)
                self.assertIn("non-finite JSON number", err.getvalue())

    def test_missing_required_channels_and_metric_keys(self):
        fields = {
            "behavior_ax": ("ax_nodes", "action_ok", "hittable"),
            "geometry_pixels": ("png", "scale", "viewport", "frame_age_ms", "present_generation"),
            "motion": ("motion", "onset_s", "settle_s", "samples"),
            "data_media": ("data_media", "av_sync_offset_frames", "decode_rgb_mae", "audio_buffer_size"),
            "performance": ("performance", "launch_s", "p95_gap_ms", "dropped_frame_ratio"),
        }
        for channel, missing in fields.items():
            pid = next(probe["id"] for probe in self.manifest["probes"] if channel in probe["required_channels"])
            for key in missing:
                with self.subTest(channel=channel, key=key):
                    cand = copy.deepcopy(self.cand)
                    cp = cand["probes"][pid]["checkpoints"][0]
                    if key == "hittable":
                        del cp["ax_nodes"][1][key]
                    else:
                        del (cp if key in cp else cp[channel])[key]
                    result = self._score(cand=cand, probe_filter=pid)
                    self.assertEqual(result["exit_code"], EXIT_INVALID)
                    self.assertIn(channel, result["probes"][0]["failed_channels"])

    def test_empty_data_media_does_not_count_as_evidence(self):
        oracle, cand = copy.deepcopy(self.oracle), copy.deepcopy(self.cand)
        pid = next(probe["id"] for probe in self.manifest["probes"] if "data_media" in probe["required_channels"])
        oracle["probes"][pid]["checkpoints"][0]["data_media"] = {}
        cand["probes"][pid]["checkpoints"][0]["data_media"] = {}
        result = self._score(oracle=oracle, cand=cand, probe_filter=pid)
        self.assertEqual(result["exit_code"], EXIT_INVALID)
        self.assertIn("missing_channel:data_media.metrics", result["probes"][0]["reason"])

    def test_mask_area_cap_per_checkpoint_and_across_probe(self):
        oracle = copy.deepcopy(self.oracle)
        cps = oracle["probes"]["stack-wrap"]["checkpoints"]
        cps[0]["ignore_masks"] = [[0, 0, 40, 40]]
        result = self._score(oracle=oracle, probe_filter="stack-wrap")
        self.assertEqual(result["exit_code"], EXIT_INVALID)
        self.assertIn("ignore_mask_area_exceeded", result["probes"][0]["reason"])
        # Overlapping rectangles count as a union. Two 3% checkpoints exceed the probe cap.
        cps[0]["ignore_masks"] = [[0, 0, 40, 1.2], [0, 0, 40, 1.2]]
        self.assertEqual(self._score(oracle=oracle, probe_filter="stack-wrap")["exit_code"], EXIT_PASS)
        cps[1]["ignore_masks"] = [[0, 0, 40, 1.2]]
        result = self._score(oracle=oracle, probe_filter="stack-wrap")
        self.assertEqual(result["exit_code"], EXIT_INVALID)
        self.assertIn("probe_ignore_mask_area_exceeded", result["probes"][0]["reason"])

    def test_gate_refuses_edited_floor_and_oracle(self):
        floor = self._floor()
        pin = document_sha256(floor)
        edited = dict(floor, protected_probes=[], overall_floor=0)
        cand = copy.deepcopy(self.cand)
        cand["probes"]["stack-wrap"]["checkpoints"][0]["ax_nodes"][1]["frame"][0] += 1
        floor_path = self.tmp / "floor.json"
        oracle_path, cand_path = self.oracle_root / "oracle.json", self.cand_root / "cand.json"
        oracle_path.write_text(json.dumps(self.oracle), encoding="utf-8")
        cand_path.write_text(json.dumps(cand), encoding="utf-8")
        args = ["score", "--oracle", str(oracle_path), "--candidate", str(cand_path), "--floor", str(floor_path),
                "--floor-sha256", pin, "--gate", "--release", "4.37.10"]
        floor_path.write_text(json.dumps(floor), encoding="utf-8")
        with redirect_stdout(io.StringIO()) as out:
            self.assertEqual(cli_main(args + ["--now-utc", "ignored-even-if-malformed"]), EXIT_FAIL)
            self.assertEqual(json.loads(out.getvalue())["floor_regressions"][0]["probe"], "stack-wrap")
        floor_path.write_text(json.dumps(edited), encoding="utf-8")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli_main(args), EXIT_INVALID)
            self.assertIn("sealed floor digest", err.getvalue())
        # Also reject a nonempty floor that would accept the candidate if trusted.
        softened = dict(
            floor,
            protected_probes=[probe for probe in floor["protected_probes"] if probe != "stack-wrap"],
            dimension_floors=dict(floor["dimension_floors"], **{"layout-glass": 0.8}),
            overall_floor=0.98,
        )
        self.assertEqual(self._score(cand=cand, floor=softened)["exit_code"], EXIT_PASS)
        with self.assertRaisesRegex(SchemaError, "sealed floor digest"):
            self._score(cand=cand, floor=softened, gate_mode=True, expected_floor_sha=pin)
        with self.assertRaisesRegex(SchemaError, "non-empty, positive sealed floor"):
            self._score(floor=edited, gate_mode=True)
        oracle = copy.deepcopy(self.oracle)
        oracle["probes"]["stack-wrap"]["checkpoints"].pop()
        with self.assertRaisesRegex(SchemaError, "oracle index digest"):
            self._score(oracle=oracle, floor=floor, gate_mode=True)
        _make_pattern_png(self.oracle_root / "base.png", delta_rgb=1)
        with self.assertRaisesRegex(SchemaError, "oracle PNG digest mismatch"):
            self._score(floor=floor, gate_mode=True)

    def test_gate_requires_floor_and_refuses_partial_mode(self):
        with self.assertRaisesRegex(SchemaError, "requires a sealed floor"):
            self._score(gate_mode=True)
        with self.assertRaisesRegex(SchemaError, "subsets"):
            self._score(gate_mode=True, require_full_catalog=False)
        with self.assertRaisesRegex(SchemaError, "requires --release"):
            self._score(gate_mode=True, current_release=None)
        manifest = copy.deepcopy(self.manifest)
        manifest["probes"] = [p for p in manifest["probes"] if p["id"] != "stack-wrap"]
        with self.assertRaisesRegex(SchemaError, "68 probes"):
            score_run(manifest, self.oracle, self.cand, gate_mode=True, current_release="4.37.10")
        with redirect_stderr(io.StringIO()) as err:
            self.assertEqual(cli_main(["score", "--oracle", "unused", "--candidate", "unused",
                                       "--gate", "--allow-partial"]), EXIT_INVALID)
            self.assertIn("forbids subsets", err.getvalue())

    def test_gate_reference_gap_is_incomplete(self):
        floor = self._floor()
        oracle = copy.deepcopy(self.oracle)
        oracle["probes"]["stack-wrap"] = {"reference_gap": True}
        oracle["index_sha256"] = oracle_index_sha256(oracle)
        floor["index_sha256"] = oracle["index_sha256"]
        result = self._score(oracle=oracle, floor=floor, gate_mode=True)
        self.assertEqual((result["exit_code"], result["verdict"]), (EXIT_INVALID, "incomplete"))

    def test_candidate_cannot_waive_generation_or_shard_receipts(self):
        cand = copy.deepcopy(self.cand)
        cps = cand["probes"]["stack-wrap"]["checkpoints"]
        cps[1].update(present_generation=cps[0]["present_generation"], requires_new_frame=False)
        result = self._score(cand=cand, probe_filter="stack-wrap")
        self.assertIn("stale_frame:generation_", result["probes"][0]["reason"])
        cand = copy.deepcopy(self.cand)
        del cand["shards"]
        result = self._score(cand=cand, floor=self._floor(), gate_mode=True)
        self.assertEqual(result["exit_code"], EXIT_INVALID)
        self.assertEqual(result["counts"]["failed_shards"], 4)

    def test_safari_rule_masks_only_the_ephemeral_port(self):
        oracle, cand = copy.deepcopy(self.oracle), copy.deepcopy(self.cand)
        ocp = oracle["probes"]["safari-service"]["checkpoints"][0]
        ccp = cand["probes"]["safari-service"]["checkpoints"][0]
        for cp, port in ((ocp, 51234), (ccp, 60123)):
            cp["ax_nodes"][2].update(id="parity.safari.state", label=f"port={port}|loaded=true|served=1")
        self.assertEqual(self._score(oracle=oracle, cand=cand, probe_filter="safari-service")["exit_code"], EXIT_PASS)
        ccp["ax_nodes"][2]["label"] = "port=60123|loaded=false|served=1"
        self.assertEqual(self._score(oracle=oracle, cand=cand, probe_filter="safari-service")["exit_code"], EXIT_FAIL)

    def test_glass_edge_miss_tolerance_is_manifest_controlled(self):
        mac, lin = self.oracle_root / "base.png", self.cand_root / "base.png"
        _make_pattern_png(lin, shift_x=3)
        tolerances = dict(self.manifest["default_tolerances"]["geometry_pixels"], glass=True,
                          ssim_min=0, rgb_diff_pixel_fraction_max=1, glass_mae_rgb_max=255)
        self.assertEqual(tolerances["glass_edge_miss_ratio_max"], 0)
        strict = compare_images(mac, lin, scale=1, tolerances=tolerances)
        self.assertIn("glass_edge_shift_ratio", strict["reason"])
        glass = next(p for p in self.manifest["probes"] if p["id"] == "glass-overlap")
        tolerances["glass_edge_miss_ratio_max"] = glass["tolerances"]["geometry_pixels"]["glass_edge_miss_ratio_max"]
        pilot = compare_images(mac, lin, scale=1, tolerances=tolerances)
        self.assertIn("glass_edge_shift_ratio", pilot["reason"])
        tolerances["glass_edge_miss_ratio_max"] = 1
        self.assertTrue(compare_images(mac, lin, scale=1, tolerances=tolerances)["ok"])

    def test_known_bad_motion_media_and_performance_regressions(self) -> None:
        # Motion trajectory drift > 2.0 pt
        cand_m = copy.deepcopy(self.cand)
        cand_m["probes"]["spring-curves"]["checkpoints"][0]["motion"]["samples"][1]["x"] += 3.5
        res_m = self._score(cand=cand_m, probe_filter="spring-curves")
        self.assertEqual(res_m["exit_code"], EXIT_FAIL)
        self.assertIn("motion_trajectory_err", res_m["probes"][0]["reason"])

        # Audio tone frequency drift > 1%
        cand_a = copy.deepcopy(self.cand)
        cand_a["probes"]["audio-queue"]["checkpoints"][0]["data_media"]["tone_freq_hz"] = 460.0
        res_a = self._score(cand=cand_a, probe_filter="audio-queue")
        self.assertEqual(res_a["exit_code"], EXIT_FAIL)
        self.assertIn("tone_freq_out_of_tolerance", res_a["probes"][0]["reason"])

        # Launch time exceeds Mac median * 1.2 + 0.100s (0.80 * 1.2 + 0.1 = 1.06s)
        cand_p = copy.deepcopy(self.cand)
        cand_p["probes"]["launch-first-frame"]["checkpoints"][0]["performance"]["launch_s"] = 1.20
        res_p = self._score(cand=cand_p, probe_filter="launch-first-frame")
        self.assertEqual(res_p["exit_code"], EXIT_FAIL)
        self.assertIn("launch_s", res_p["probes"][0]["reason"])

    def test_cli_validate_plan_score_and_gate_subset_refusal(self) -> None:
        oracle_p = self.oracle_root / "oracle.json"
        cand_p = self.cand_root / "cand.json"
        oracle_p.write_text(json.dumps(self.oracle), encoding="utf-8")
        cand_p.write_text(json.dumps(self.cand), encoding="utf-8")

        buf = io.StringIO()
        with redirect_stdout(buf):
            rc = cli_main(["validate"])
        self.assertEqual(rc, EXIT_PASS)
        self.assertTrue(json.loads(buf.getvalue())["ok"])

        buf_plan = io.StringIO()
        with redirect_stdout(buf_plan):
            rc_plan = cli_main(["plan", "--pilot-only"])
        self.assertEqual(rc_plan, EXIT_PASS)
        self.assertEqual(json.loads(buf_plan.getvalue())["selected_probe_count"], 9)

        buf_sc = io.StringIO()
        with redirect_stdout(buf_sc):
            rc_sc = cli_main(["score", "--oracle", str(oracle_p), "--candidate", str(cand_p), "--dimension", "webkit"])
        self.assertEqual(rc_sc, EXIT_PASS)
        self.assertEqual(json.loads(buf_sc.getvalue())["verdict"], "PASS")

        # Gate mode MUST refuse subset filtering (exit 2)
        err = io.StringIO()
        with redirect_stderr(err):
            rc_gate_sub = cli_main(
                ["score", "--oracle", str(oracle_p), "--candidate", str(cand_p), "--dimension", "webkit", "--gate"]
            )
        self.assertEqual(rc_gate_sub, EXIT_INVALID)
        self.assertIn("subset", err.getvalue().lower())


if __name__ == "__main__":
    unittest.main()
