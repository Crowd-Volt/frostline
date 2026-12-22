"""Strict fail-closed ParityLab scorer, release ratchet, headroom tracker, and quarantine validator."""

from __future__ import annotations

import datetime as dt
import importlib.util
import json
import math
import re
import sys
from pathlib import Path
from typing import Any

from . import EXIT_FAIL, EXIT_INVALID, EXIT_PASS, SCORER_VERSION
from .schema import (
    SchemaError,
    document_sha256,
    finite_number,
    is_sha256,
    merged_probe_tolerances,
    parse_utc,
    sha256_bytes,
    sha256_file,
    validate_floor,
    validate_manifest,
    validate_quarantine,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
PARITY_BOARD_PATH = REPO_ROOT / "canon/stack/scoreboard/tools/parity_board.py"
_PARITY_BOARD_MOD = None


def load_parity_board():
    """Lazily import canon/stack/scoreboard/tools/parity_board.py to reuse proven image/mask primitives."""
    global _PARITY_BOARD_MOD
    if _PARITY_BOARD_MOD is not None:
        return _PARITY_BOARD_MOD
    if not PARITY_BOARD_PATH.is_file():
        raise RuntimeError(f"parity_board.py not found at {PARITY_BOARD_PATH}")
    tools_dir = str(PARITY_BOARD_PATH.parent)
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    spec = importlib.util.spec_from_file_location("paritylab_parity_board", PARITY_BOARD_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load spec for {PARITY_BOARD_PATH}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _PARITY_BOARD_MOD = mod
    return mod


MAX_IGNORE_FRACTION = 0.05


def _missing(channel: str) -> dict[str, Any]:
    return {"ok": False, "invalid_evidence": True, "reason": f"missing_channel:{channel}"}


def _numeric_vector(value: Any, size: int) -> bool:
    return isinstance(value, list) and len(value) == size and all(finite_number(v) for v in value)


def _has_nonfinite(value: Any) -> bool:
    if type(value) in (float, int):
        return not finite_number(value)
    if isinstance(value, list):
        return any(_has_nonfinite(v) for v in value)
    if isinstance(value, dict):
        return any(_has_nonfinite(v) for v in value.values())
    return False


def _normalize_volatile(text: Any, patterns: list[re.Pattern[str]]) -> str:
    s = " ".join(str(text or "").split())
    for rx in patterns:
        if rx.fullmatch(s):
            return "<VOLATILE>"
    return s


def _rect_to_px(rect: Any, scale: float, w: int, h: int) -> tuple[int, int, int, int]:
    if isinstance(rect, dict):
        x, y, rw, rh = rect["x"], rect["y"], rect["w"], rect["h"]
    else:
        x, y, rw, rh = rect
    if not all(finite_number(value) for value in (x, y, rw, rh)) or rw <= 0 or rh <= 0:
        raise ValueError("pixel rectangle needs finite coordinates and positive dimensions")
    x0 = max(0, min(w, int(round(x * scale))))
    y0 = max(0, min(h, int(round(y * scale))))
    x1 = max(x0, min(w, int(round((x + rw) * scale))))
    y1 = max(y0, min(h, int(round((y + rh) * scale))))
    return x0, y0, x1, y1


def _build_mask(rects: list[Any] | None, scale: float, w: int, h: int):
    import numpy as np

    mask = np.zeros((h, w), dtype=bool)
    for rect in rects or ():
        x0, y0, x1, y1 = _rect_to_px(rect, scale, w, h)
        mask[y0:y1, x0:x1] = True
    return mask


def _ssim_region(luma_a, luma_b, ignore_mask, pb) -> float:
    import numpy as np

    a = luma_a.copy()
    b = luma_b.copy()
    a[ignore_mask] = 0.0
    b[ignore_mask] = 0.0
    if a.shape[0] < 7 or a.shape[1] < 7:
        # Small region fallback: global SSIM over unmasked pixels.
        keep = ~ignore_mask
        if not keep.any():
            return 1.0
        va_arr, vb_arr = a[keep], b[keep]
        mu_a, mu_b = float(va_arr.mean()), float(vb_arr.mean())
        va, vb = float(va_arr.var()), float(vb_arr.var())
        cov = float(((va_arr - mu_a) * (vb_arr - mu_b)).mean())
        c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
        return float(((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a**2 + mu_b**2 + c1) * (va + vb + c2)))
    c1, c2 = (0.01 * 255) ** 2, (0.03 * 255) ** 2
    mu_a, mu_b = pb._box(a), pb._box(b)
    va = np.maximum(0.0, pb._box(a * a) - mu_a**2)
    vb = np.maximum(0.0, pb._box(b * b) - mu_b**2)
    cov = pb._box(a * b) - mu_a * mu_b
    s = ((2 * mu_a * mu_b + c1) * (2 * cov + c2)) / ((mu_a**2 + mu_b**2 + c1) * (va + vb + c2))
    keep = ~pb._box(ignore_mask.astype(np.float64)).astype(bool)
    return float(s[keep].mean()) if keep.any() else 1.0


def _rgb_far_3x3(rgb_a, rgb_b, delta_max: float):
    """True where pixel in rgb_a has no pixel within delta_max on all RGB channels in rgb_b's 3x3 window."""
    import numpy as np

    h, w, _ = rgb_a.shape
    padded = np.pad(rgb_b, ((1, 1), (1, 1), (0, 0)), mode="edge")
    matched = np.zeros((h, w), dtype=bool)
    for dy in range(3):
        for dx in range(3):
            neigh = padded[dy : dy + h, dx : dx + w, :]
            within = np.max(np.abs(rgb_a - neigh), axis=2) <= delta_max
            matched |= within
    return ~matched


def _dilate_bool(mask, radius: int):
    import numpy as np

    if radius <= 0:
        return mask
    h, w = mask.shape
    padded = np.pad(mask, radius, mode="constant", constant_values=False)
    out = np.zeros_like(mask)
    for dy in range(2 * radius + 1):
        for dx in range(2 * radius + 1):
            out |= padded[dy : dy + h, dx : dx + w]
    return out


def _edge_map(luma, thresh: float = 20.0):
    import numpy as np

    gx = np.abs(np.diff(luma, axis=1, append=luma[:, -1:]))
    gy = np.abs(np.diff(luma, axis=0, append=luma[-1:, :]))
    return (gx > thresh) | (gy > thresh)


def compare_images(
    mac_png: Path | str,
    lin_png: Path | str,
    *,
    scale: float,
    tolerances: dict[str, Any],
    ignore_masks: list[Any] | None = None,
    edge_masks: list[Any] | None = None,
    regions: list[Any] | None = None,
    glass_regions: list[Any] | None = None,
) -> dict[str, Any]:
    """Strict native-scale RGB image comparison reusing parity_board._box and blank_capture.

    Enforces:
    - Exact pixel dimensions (no silent resampling)
    - Blank (one-colour) capture rejection (fail closed)
    - Per-region SSIM >= 0.99
    - <= 0.5% pixels exceeding 8/255 on any RGB channel, with 1 px AA allowance ONLY inside declared edge_masks
    - Glass: MAE <= 4/255 and edges within 1 px across declared glass backdrop regions
    """
    import numpy as np
    from PIL import Image

    pb = load_parity_board()
    mp, lp = Path(mac_png), Path(lin_png)
    if not mp.is_file():
        return {"ok": False, "invalid_evidence": True, "reason": f"missing_apple_png:{mp}"}
    if not lp.is_file():
        return {"ok": False, "invalid_evidence": True, "reason": f"missing_candidate_png:{lp}"}

    if pb.blank_capture(mp):
        return {"ok": False, "invalid_evidence": True, "reason": "apple_blank_capture"}
    if pb.blank_capture(lp):
        return {"ok": False, "invalid_evidence": False, "reason": "candidate_blank_capture"}

    with Image.open(mp) as im_a, Image.open(lp) as im_b:
        if im_a.size != im_b.size:
            return {
                "ok": False,
                "invalid_evidence": False,
                "reason": f"image_dimension_mismatch:apple={list(im_a.size)},candidate={list(im_b.size)}",
            }
        rgb_a = np.asarray(im_a.convert("RGB"), dtype=np.float64)
        rgb_b = np.asarray(im_b.convert("RGB"), dtype=np.float64)

    h, w, _ = rgb_a.shape
    luma_a = 0.299 * rgb_a[:, :, 0] + 0.587 * rgb_a[:, :, 1] + 0.114 * rgb_a[:, :, 2]
    luma_b = 0.299 * rgb_b[:, :, 0] + 0.587 * rgb_b[:, :, 1] + 0.114 * rgb_b[:, :, 2]

    try:
        ignore = _build_mask(ignore_masks, scale, w, h)
        edge_allowed = _build_mask(edge_masks, scale, w, h)
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"ok": False, "invalid_evidence": True, "reason": "invalid_pixel_mask"}
    ignore_fraction = float(ignore.mean())
    if ignore_fraction > MAX_IGNORE_FRACTION:
        return {"ok": False, "invalid_evidence": True, "reason": "ignore_mask_area_exceeded"}

    ssim_min = float(tolerances.get("ssim_min", 0.99))
    delta_max = float(tolerances.get("rgb_channel_delta_max", 8))
    diff_frac_max = float(tolerances.get("rgb_diff_pixel_fraction_max", 0.005))

    # Always score the full image alongside declared regions.
    region_ssims = [_ssim_region(luma_a, luma_b, ignore, pb)]
    try:
        pixel_regions = [_rect_to_px(rect, scale, w, h) for rect in regions or ()]
    except (KeyError, TypeError, ValueError, OverflowError):
        return {"ok": False, "invalid_evidence": True, "reason": "invalid_pixel_region"}
    for x0, y0, x1, y1 in pixel_regions:
        sub_ignore = ignore[y0:y1, x0:x1]
        if not sub_ignore.size:
            return {"ok": False, "invalid_evidence": True, "reason": "empty_pixel_region"}
        if sub_ignore.mean() > MAX_IGNORE_FRACTION:
            return {"ok": False, "invalid_evidence": True, "reason": "ignore_mask_region_area_exceeded"}
        region_ssims.append(_ssim_region(luma_a[y0:y1, x0:x1], luma_b[y0:y1, x0:x1], sub_ignore, pb))
    min_ssim = min(region_ssims)

    # Pixel RGB delta check: exact outside edge_masks, 1 px neighborhood ONLY inside declared edge_masks.
    max_rgb_diff = np.max(np.abs(rgb_a - rgb_b), axis=2)
    direct_bad = max_rgb_diff > delta_max
    if edge_allowed.any():
        aa_bad = _rgb_far_3x3(rgb_a, rgb_b, delta_max) & _rgb_far_3x3(rgb_b, rgb_a, delta_max)
        bad_px = np.where(edge_allowed, aa_bad, direct_bad) & ~ignore
    else:
        bad_px = direct_bad & ~ignore

    valid_count = int((~ignore).sum())
    diff_frac = float(bad_px.sum() / max(1, valid_count))

    failures: list[str] = []
    if min_ssim < ssim_min:
        failures.append(f"ssim {min_ssim:.4f} < {ssim_min:.4f}")
    if diff_frac > diff_frac_max:
        failures.append(f"rgb_diff_fraction {diff_frac:.4f} > {diff_frac_max:.4f}")

    result: dict[str, Any] = {
        "ok": False,
        "invalid_evidence": False,
        "ignore_mask_fraction": ignore_fraction,
        "ssim_min_observed": round(min_ssim, 6),
        "rgb_diff_fraction": round(diff_frac, 6),
        "max_rgb_delta": round(float(max_rgb_diff[~ignore].max()) if valid_count else 0.0, 2),
    }

    if tolerances.get("glass"):
        glass_mae_max = float(tolerances.get("glass_mae_rgb_max", 4.0))
        glass_edge_px = int(tolerances.get("glass_edge_px_max", 1))
        edge_miss_max = float(tolerances.get("glass_edge_miss_ratio_max", 0.0))
        g_rects = glass_regions or regions or [{"x": 0, "y": 0, "w": w / scale, "h": h / scale}]
        g_maes: list[float] = []
        g_edge_misses: list[float] = []
        try:
            glass_pixel_regions = [_rect_to_px(rect, scale, w, h) for rect in g_rects]
        except (KeyError, TypeError, ValueError, OverflowError):
            return {"ok": False, "invalid_evidence": True, "reason": "invalid_glass_region"}
        for x0, y0, x1, y1 in glass_pixel_regions:
            sub_ignore = ignore[y0:y1, x0:x1]
            if not sub_ignore.size:
                return {"ok": False, "invalid_evidence": True, "reason": "empty_glass_region"}
            if sub_ignore.mean() > MAX_IGNORE_FRACTION:
                return {"ok": False, "invalid_evidence": True, "reason": "ignore_mask_glass_area_exceeded"}
            sub_valid = ~sub_ignore
            mae = float(np.abs(rgb_a[y0:y1, x0:x1] - rgb_b[y0:y1, x0:x1])[sub_valid].mean())
            g_maes.append(mae)
            ea = _edge_map(luma_a[y0:y1, x0:x1]) & sub_valid
            eb = _edge_map(luma_b[y0:y1, x0:x1]) & sub_valid
            eb_dil = _dilate_bool(eb, glass_edge_px)
            ea_dil = _dilate_bool(ea, glass_edge_px)
            edge_total = int(ea.sum() + eb.sum())
            if edge_total > 0:
                edge_miss = float(((ea & ~eb_dil).sum() + (eb & ~ea_dil).sum()) / edge_total)
            else:
                edge_miss = 0.0
            g_edge_misses.append(edge_miss)

        max_mae = max(g_maes) if g_maes else 0.0
        max_edge_miss = max(g_edge_misses) if g_edge_misses else 0.0
        result["glass_mae_rgb"] = round(max_mae, 4)
        result["glass_edge_miss_ratio"] = round(max_edge_miss, 4)
        if max_mae > glass_mae_max:
            failures.append(f"glass_mae_rgb {max_mae:.2f} > {glass_mae_max:.2f}")
        if max_edge_miss > edge_miss_max:
            failures.append(f"glass_edge_shift_ratio {max_edge_miss:.4f} > {edge_miss_max:.4f} (tol {glass_edge_px}px)")

    result["ok"] = not failures
    if failures:
        result["reason"] = "; ".join(failures)
    return result


def _semantic_nodes(nodes: list[dict[str, Any]], volatile_patterns: list[re.Pattern[str]]) -> list[dict[str, Any]]:
    by_i = {n.get("i"): n for n in nodes if "i" in n}
    out: list[dict[str, Any]] = []
    for n in nodes:
        ntype = str(n.get("type") or "")
        if ntype in ("application", "window"):
            continue
        norm_id = _normalize_volatile(n.get("id") or "", volatile_patterns)
        norm_label = _normalize_volatile(n.get("label") or "", volatile_patterns)
        if norm_id == "parity.safari.state":
            norm_label = re.sub(r"^port=[1-9][0-9]{0,4}(?=\|)", "port=<LOOPBACK>", norm_label)
        if not norm_id and not norm_label:
            continue
        p_idx = n.get("p")
        parent = by_i.get(p_idx)
        parent_key = (
            str(parent.get("type") or parent.get("type_raw") or ""),
            _normalize_volatile(parent.get("id") or "", volatile_patterns),
        ) if parent else ("ROOT", "")
        out.append({
            "type_raw": n.get("type_raw"),
            "type": ntype,
            "id": norm_id,
            "label": norm_label,
            "value": _normalize_volatile(n.get("value") or "", volatile_patterns) if "value" in n else None,
            "traits": sorted(str(t) for t in (n.get("traits") or [])),
            "enabled": n.get("enabled"),
            "selected": n.get("selected"),
            "focused": n.get("focused"),
            "hittable": n.get("hittable"),
            "frame": n.get("frame"),
            "parent_key": parent_key,
        })
    return out


def compare_behavior_ax(
    mac_cp: dict[str, Any],
    lin_cp: dict[str, Any],
    *,
    ax_tol: dict[str, Any],
    geom_tol: dict[str, Any],
    step_rules: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compare action oracle, exact semantic AX tree, parentage, order, hittability, anchor frames, and receipts."""
    pb = load_parity_board()
    if mac_cp.get("apple_crash"):
        return {"ok": False, "invalid_evidence": True, "false_pass": False, "reason": "unexpected_apple_crash"}

    mac_action_ok = mac_cp.get("action_ok")
    lin_action_ok = lin_cp.get("action_ok")
    if type(mac_action_ok) is not bool or type(lin_action_ok) is not bool:
        return _missing("behavior_ax.action_ok")
    if mac_action_ok is False:
        if mac_cp.get("rejection_valid") is True:
            if lin_action_ok is True:
                return {
                    "ok": False,
                    "invalid_evidence": False,
                    "false_pass": True,
                    "reason": "action_false_pass:candidate_accepted_valid_apple_rejection",
                }
        else:
            return {
                "ok": False,
                "invalid_evidence": True,
                "false_pass": False,
                "reason": "apple_unexpected_action_failure",
            }
    elif lin_action_ok is False:
        return {
            "ok": False,
            "invalid_evidence": False,
            "false_pass": False,
            "reason": f"candidate_action_failed:{lin_cp.get('why') or 'unknown'}",
        }

    mac_nodes_raw = mac_cp.get("ax_nodes")
    lin_nodes_raw = lin_cp.get("ax_nodes")
    if (
        not isinstance(mac_nodes_raw, list) or not mac_nodes_raw
        or not isinstance(lin_nodes_raw, list) or not lin_nodes_raw
        or any(not isinstance(node, dict) for node in mac_nodes_raw + lin_nodes_raw)
    ):
        return {
            "ok": False,
            "invalid_evidence": True,
            "false_pass": False,
            "reason": "missing_channel:behavior_ax.ax_nodes",
        }

    if step_rules:
        mac_nodes_raw, _, _ = pb.apply_step_rules(step_rules, mac_nodes_raw)
        lin_nodes_raw, _, _ = pb.apply_step_rules(step_rules, lin_nodes_raw)

    patterns = [re.compile(p) for p in (ax_tol.get("volatile_id_patterns") or [])]
    mac_nodes = _semantic_nodes(mac_nodes_raw, patterns)
    lin_nodes = _semantic_nodes(lin_nodes_raw, patterns)
    if not mac_nodes:
        return _missing("behavior_ax.oracle_semantic_nodes")

    anchor_pt = float(geom_tol.get("anchor_pt", 0.5))
    failures: list[str] = []
    hit_false_pass: list[str] = []
    hit_false_fail: list[str] = []
    frame_drifts: list[dict[str, Any]] = []

    mac_seq = [(n["type_raw"], n["id"], n["label"]) for n in mac_nodes]
    lin_seq = [(n["type_raw"], n["id"], n["label"]) for n in lin_nodes]

    # Build indexed maps by (type_raw, id, label, occurrence) so we detect hittable false pass even if order differs.
    def _index(seq_nodes: list[dict[str, Any]]) -> dict[tuple[Any, ...], dict[str, Any]]:
        out: dict[tuple[Any, ...], dict[str, Any]] = {}
        seen: dict[tuple[Any, ...], int] = {}
        for n in seq_nodes:
            base = (n["type_raw"], n["id"], n["label"])
            k = seen.get(base, 0)
            seen[base] = k + 1
            out[base + (k,)] = n
        return out

    mac_map = _index(mac_nodes)
    lin_map = _index(lin_nodes)

    missing = [k for k in mac_map if k not in lin_map]
    extra = [k for k in lin_map if k not in mac_map]
    if missing:
        failures.append(f"missing_ax_elements:{len(missing)}")
    if extra:
        failures.append(f"extra_ax_elements:{len(extra)}")
    if ax_tol.get("exact_order", True) and not missing and not extra and mac_seq != lin_seq:
        failures.append("ax_order_mismatch")

    for key, a in mac_map.items():
        b = lin_map.get(key)
        if b is None:
            continue
        name = f"{a['type'] or a['type_raw']}:{a['id'] or a['label']}"
        if ax_tol.get("exact_parentage", True) and a["parent_key"] != b["parent_key"]:
            failures.append(f"parentage_mismatch:{name}")
        if a["value"] != b["value"]:
            failures.append(f"value_mismatch:{name}")
        if ax_tol.get("exact_traits", True) and a["traits"] != b["traits"]:
            failures.append(f"traits_mismatch:{name}")
        if ax_tol.get("exact_enabled", True) and a["enabled"] != b["enabled"]:
            failures.append(f"enabled_mismatch:{name}")
        if a["selected"] != b["selected"]:
            failures.append(f"selected_mismatch:{name}")
        if ax_tol.get("exact_focus", True) and a["focused"] != b["focused"]:
            failures.append(f"focus_mismatch:{name}")
        if ax_tol.get("exact_hittable", True) and (a["hittable"] is not None or b["hittable"] is not None):
            if type(a["hittable"]) is not bool or type(b["hittable"]) is not bool:
                return _missing("behavior_ax.hittable")
            if a["hittable"] != b["hittable"]:
                if b["hittable"] and not a["hittable"]:
                    hit_false_pass.append(name)
                else:
                    hit_false_fail.append(name)
        fa, fb = a.get("frame"), b.get("frame")
        if fa is not None or fb is not None:
            if not (_numeric_vector(fa, 4) and _numeric_vector(fb, 4)):
                return _missing("behavior_ax.frame")
            drift = max(abs(float(x) - float(y)) for x, y in zip(fa, fb))
            if drift > anchor_pt + 1e-9:
                frame_drifts.append({"element": name, "max_pt": round(drift, 4), "mac": fa, "lin": fb})

    if hit_false_pass:
        failures.append(f"hit_false_pass:{hit_false_pass[:5]}")
    if hit_false_fail:
        failures.append(f"hit_false_fail:{hit_false_fail[:5]}")
    if frame_drifts:
        failures.append(f"anchor_drift_gt_{anchor_pt}pt:{len(frame_drifts)}")

    # Action receipts (deterministic app-owned tap/callback counters)
    receipt_false_pass = False
    if ax_tol.get("exact_action_receipts", True):
        mac_rcpt = mac_cp.get("action_receipts")
        lin_rcpt = lin_cp.get("action_receipts")
        if mac_rcpt is not None or lin_rcpt is not None:
            if mac_rcpt is None or lin_rcpt is None:
                return {
                    "ok": False,
                    "invalid_evidence": True,
                    "false_pass": False,
                    "reason": "missing_channel:behavior_ax.action_receipts",
                }
            if mac_rcpt != lin_rcpt:
                failures.append(f"action_receipt_mismatch:mac={mac_rcpt},lin={lin_rcpt}")
                # Underlying tap leak when Apple had 0 hits is a false pass.
                if isinstance(mac_rcpt, dict) and isinstance(lin_rcpt, dict):
                    for k, mv in mac_rcpt.items():
                        lv = lin_rcpt.get(k)
                        if ("underneath" in k or "blocked" in k or "leaked" in k) and mv == 0 and isinstance(lv, (int, float)) and lv > 0:
                            receipt_false_pass = True

    false_pass = bool(hit_false_pass or receipt_false_pass)
    return {
        "ok": not failures,
        "invalid_evidence": False,
        "false_pass": false_pass,
        "hit_false_pass": hit_false_pass,
        "hit_false_fail": hit_false_fail,
        "frame_drifts": frame_drifts[:10],
        "missing_count": len(missing),
        "extra_count": len(extra),
        "reason": "; ".join(failures) if failures else None,
    }


def compare_motion(mac_cp: dict[str, Any], lin_cp: dict[str, Any], *, tol: dict[str, Any]) -> dict[str, Any]:
    mac_m = mac_cp.get("motion")
    lin_m = lin_cp.get("motion")
    if not isinstance(mac_m, dict) or not isinstance(lin_m, dict):
        return {"ok": False, "invalid_evidence": True, "reason": "missing_channel:motion"}

    fps = float(tol.get("fps", 60))
    frame_s = 1.0 / fps
    onset_max = float(tol.get("onset_frames_max", 1)) * frame_s
    settle_max = float(tol.get("settle_frames_max", 1)) * frame_s
    traj_max = float(tol.get("trajectory_pt_max", 2.0))
    op_max = float(tol.get("opacity_max", 0.03))
    term_pt_max = float(tol.get("terminal_pt_max", 0.5))
    term_op_max = float(tol.get("terminal_opacity_max", 0.01))

    failures: list[str] = []
    for k in ("onset_s", "settle_s"):
        if not (finite_number(mac_m.get(k)) and finite_number(lin_m.get(k))):
            return {"ok": False, "invalid_evidence": True, "reason": f"missing_channel:motion.{k}"}
    onset_err = abs(float(mac_m["onset_s"]) - float(lin_m["onset_s"]))
    settle_err = abs(float(mac_m["settle_s"]) - float(lin_m["settle_s"]))
    if onset_err > onset_max + 1e-9:
        failures.append(f"motion_onset_err {onset_err:.4f}s > {onset_max:.4f}s")
    if settle_err > settle_max + 1e-9:
        failures.append(f"motion_settle_err {settle_err:.4f}s > {settle_max:.4f}s")

    # Trajectory samples: list of {"t": float, "x": float, "y": float, "opacity": float}
    ma_samples = mac_m.get("samples")
    li_samples = lin_m.get("samples")
    if not isinstance(ma_samples, list) or not isinstance(li_samples, list) or not ma_samples:
        return {"ok": False, "invalid_evidence": True, "reason": "missing_channel:motion.samples"}
    for sample in ma_samples + li_samples:
        if not isinstance(sample, dict) or not all(finite_number(sample.get(k)) for k in ("t", "x", "y", "opacity")):
            return _missing("motion.samples")
    if len(ma_samples) != len(li_samples):
        failures.append(f"motion_sample_count_mismatch:{len(ma_samples)} vs {len(li_samples)}")
    else:
        max_pt_err = 0.0
        max_op_err = 0.0
        for sa, sb in zip(ma_samples, li_samples):
            pt_err = math.hypot(float(sa["x"]) - float(sb["x"]), float(sa["y"]) - float(sb["y"]))
            op_err = abs(float(sa["opacity"]) - float(sb["opacity"]))
            max_pt_err = max(max_pt_err, pt_err)
            max_op_err = max(max_op_err, op_err)
        if max_pt_err > traj_max + 1e-9:
            failures.append(f"motion_trajectory_err {max_pt_err:.3f}pt > {traj_max:.3f}pt")
        if max_op_err > op_max + 1e-9:
            failures.append(f"motion_opacity_err {max_op_err:.4f} > {op_max:.4f}")

        # Terminal state
        ta, tb = ma_samples[-1], li_samples[-1]
        term_pt = math.hypot(float(ta["x"]) - float(tb["x"]), float(ta["y"]) - float(tb["y"]))
        term_op = abs(float(ta["opacity"]) - float(tb["opacity"]))
        if term_pt > term_pt_max + 1e-9:
            failures.append(f"motion_terminal_pt {term_pt:.3f} > {term_pt_max:.3f}")
        if term_op > term_op_max + 1e-9:
            failures.append(f"motion_terminal_opacity {term_op:.4f} > {term_op_max:.4f}")

    return {"ok": not failures, "invalid_evidence": False, "reason": "; ".join(failures) if failures else None}


def compare_data_media(mac_cp: dict[str, Any], lin_cp: dict[str, Any], *, tol: dict[str, Any]) -> dict[str, Any]:
    mac_d = mac_cp.get("data_media")
    lin_d = lin_cp.get("data_media")
    if not isinstance(mac_d, dict) or not isinstance(lin_d, dict):
        return {"ok": False, "invalid_evidence": True, "reason": "missing_channel:data_media"}

    numeric_metrics = {
        "video_seek_frame", "audio_samples", "audio_buffer_size", "tone_freq_hz",
        "av_sync_offset_frames", "decode_rgb_mae",
    }
    metrics = (numeric_metrics | {"bytes_sha256", "semantic"}) & (mac_d.keys() | lin_d.keys())
    if not metrics:
        return _missing("data_media.metrics")
    if "audio_samples" in metrics:
        metrics.add("audio_buffer_size")
    for key in sorted(metrics):
        if mac_d.get(key) is None or lin_d.get(key) is None:
            return _missing(f"data_media.{key}")
        if key in numeric_metrics and not (finite_number(mac_d[key]) and finite_number(lin_d[key])):
            return _missing(f"data_media.{key}")
    if metrics == {"audio_buffer_size"}:
        return _missing("data_media.metrics")

    failures: list[str] = []
    if "bytes_sha256" in metrics:
        if mac_d.get("bytes_sha256") != lin_d.get("bytes_sha256"):
            failures.append("bytes_sha256_mismatch")
    if "semantic" in metrics:
        if mac_d.get("semantic") != lin_d.get("semantic"):
            failures.append("semantic_outcome_mismatch")
    if "video_seek_frame" in mac_d:
        if abs(int(mac_d["video_seek_frame"]) - int(lin_d["video_seek_frame"])) > int(tol.get("video_seek_frames_max", 1)):
            failures.append("video_seek_frame_exceeded")
    if "audio_samples" in mac_d:
        buf = int(mac_d["audio_buffer_size"]) * int(tol.get("audio_buffer_delta_max", 1))
        if abs(int(mac_d["audio_samples"]) - int(lin_d["audio_samples"])) > buf:
            failures.append("audio_sample_delta_exceeded")
    if "tone_freq_hz" in mac_d:
        ref_f = float(mac_d["tone_freq_hz"])
        if ref_f > 0 and abs(float(lin_d["tone_freq_hz"]) - ref_f) / ref_f > float(tol.get("tone_freq_rel_max", 0.01)):
            failures.append("tone_freq_out_of_tolerance")
    if "av_sync_offset_frames" in lin_d:
        if abs(float(lin_d["av_sync_offset_frames"])) > float(tol.get("av_sync_video_frames_max", 1)):
            failures.append("av_sync_exceeded")
    if "decode_rgb_mae" in lin_d:
        if float(lin_d["decode_rgb_mae"]) > float(tol.get("decode_rgb_mae_max", 4.0)):
            failures.append("decode_rgb_mae_exceeded")

    return {"ok": not failures, "invalid_evidence": False, "reason": "; ".join(failures) if failures else None}


def compare_performance(mac_cp: dict[str, Any], lin_cp: dict[str, Any], *, tol: dict[str, Any]) -> dict[str, Any]:
    mac_p = mac_cp.get("performance")
    lin_p = lin_cp.get("performance")
    if not isinstance(mac_p, dict) or not isinstance(lin_p, dict):
        return {"ok": False, "invalid_evidence": True, "reason": "missing_channel:performance"}

    metrics = {"launch_s": "launch_median_s", "p95_gap_ms": "p95_gap_median_ms",
               "dropped_frame_ratio": "dropped_frame_ratio"}
    required = {key for key, ref in metrics.items() if ref in mac_p or key in mac_p or key in lin_p}
    if not required:
        return _missing("performance.metrics")
    for key in sorted(required):
        if not all(finite_number(v) and v >= 0 for v in (lin_p.get(key), mac_p.get(metrics[key]))):
            return _missing(f"performance.{key}")

    failures: list[str] = []
    if "launch_s" in lin_p:
        launch_s = float(lin_p["launch_s"])
        cap = float(tol.get("launch_max_s", 1.5))
        rel_cap = float(mac_p["launch_median_s"]) * float(tol.get("launch_mac_multiplier", 1.2)) + float(
            tol.get("launch_mac_add_s", 0.1)
        )
        cap = min(cap, rel_cap)
        if launch_s > cap + 1e-9:
            failures.append(f"launch_s {launch_s:.3f} > cap {cap:.3f}")
    if "p95_gap_ms" in lin_p:
        p95 = float(lin_p["p95_gap_ms"])
        cap = float(tol.get("p95_gap_max_ms", 20.0))
        cap = min(cap, float(mac_p["p95_gap_median_ms"]) + float(tol.get("p95_gap_mac_add_ms", 4.0)))
        if p95 > cap + 1e-9:
            failures.append(f"p95_gap_ms {p95:.2f} > cap {cap:.2f}")
    if "dropped_frame_ratio" in lin_p:
        drop = float(lin_p["dropped_frame_ratio"])
        cap = float(tol.get("dropped_frame_ratio_max", 0.02))
        if drop > cap + 1e-9:
            failures.append(f"dropped_frame_ratio {drop:.4f} > cap {cap:.4f}")

    return {"ok": not failures, "invalid_evidence": False, "reason": "; ".join(failures) if failures else None}


def rerun_command(dimension: str, probe: str) -> str:
    return f"frostline parity --dimension {dimension} --probe {probe}"


def _freshness_error(cp, previous, requires_new_frame, max_age_ms):
    if cp.get("display_error"):
        return str(cp["display_error"])
    scale, viewport = cp.get("scale"), cp.get("viewport")
    if not finite_number(scale) or scale <= 0 or not _numeric_vector(viewport, 2) or min(viewport) <= 0:
        return "missing_channel:geometry_pixels.scale_or_viewport"
    if cp.get("frame_stale") is True:
        return "stale_frame"
    generation = cp.get("present_generation")
    if type(generation) is not int or generation <= 0:
        return "missing_present_generation"
    if previous is not None and (generation < previous or (requires_new_frame and generation == previous)):
        return f"stale_frame:generation_{generation}_le_{previous}"
    age = cp.get("frame_age_ms")
    if not finite_number(age) or age < 0:
        return "missing_channel:geometry_pixels.frame_age_ms"
    if age > max_age_ms:
        return f"stale_frame:age_ms_{age}"
    return None


def score_probe(
    probe: dict[str, Any],
    manifest: dict[str, Any],
    oracle_probe: dict[str, Any] | None,
    candidate_probe: dict[str, Any] | None,
    *,
    oracle_root: Path | None = None,
    candidate_root: Path | None = None,
) -> dict[str, Any]:
    """Score one probe across all declared checkpoints and required channels (strict fail-closed)."""
    pid = probe["id"]
    did = probe["dimension"]
    owner = probe["owner"]
    tols = merged_probe_tolerances(manifest, probe)
    req_channels = list(probe["required_channels"])

    base: dict[str, Any] = {
        "probe": pid,
        "dimension": did,
        "owner": owner,
        "hard": bool(probe["hard"]),
        "required_channels": req_channels,
        "status": "invalid_evidence",
        "false_pass": False,
        "failed_checkpoint": None,
        "failed_channels": [],
        "evidence_paths": [],
        "suggested_owner": owner,
        "rerun_command": rerun_command(did, pid),
        "checkpoints": [],
        "reason": None,
    }

    if not isinstance(oracle_probe, dict):
        base["reason"] = "missing_apple_oracle"
        return base
    if oracle_probe.get("reference_gap"):
        base["status"] = "reference_gap"
        base["reason"] = str(oracle_probe.get("reference_gap_reason") or "mac_capability_gap")
        return base
    if oracle_probe.get("apple_crash"):
        base["reason"] = "unexpected_apple_crash"
        return base

    if not isinstance(candidate_probe, dict) or candidate_probe.get("status") == "not_run":
        base["reason"] = "probe_not_run"
        return base
    if candidate_probe.get("observer_lost"):
        base["reason"] = "observer_lost"
        return base
    if candidate_probe.get("candidate_crash") or candidate_probe.get("deadline_exceeded"):
        if candidate_probe.get("runner_verified") is True:
            base["status"] = "fail"
            base["reason"] = "candidate_crash" if candidate_probe.get("candidate_crash") else "deadline_exceeded"
        else:
            base["status"] = "invalid_evidence"
            base["reason"] = "unverified_runner_loss"
        return base

    oracle_cps = oracle_probe.get("checkpoints")
    cand_cps = candidate_probe.get("checkpoints")
    if not isinstance(oracle_cps, list) or not oracle_cps:
        base["reason"] = "oracle_missing_checkpoints"
        return base
    if not isinstance(cand_cps, list):
        base["reason"] = "candidate_missing_checkpoints"
        return base

    for arm, checkpoints in (("oracle", oracle_cps), ("candidate", cand_cps)):
        if any(not isinstance(cp, dict) or not isinstance(cp.get("id"), str) or not cp["id"] for cp in checkpoints):
            base["reason"] = f"{arm}_invalid_checkpoint_id"
            return base
        if len({cp["id"] for cp in checkpoints}) != len(checkpoints):
            base["reason"] = f"{arm}_duplicate_checkpoint_id"
            return base
    cand_by_id = {cp["id"]: cp for cp in cand_cps}
    previous_oracle: int | None = None
    previous_candidate: int | None = None
    ignored_screen_equivalents = 0.0
    any_invalid = False
    any_fail = False
    any_false_pass = False
    first_failed_cp: str | None = None
    failed_channels: set[str] = set()
    evidence_paths: list[str] = []
    reasons: list[str] = []

    for ocp in oracle_cps:
        cp_id = ocp["id"]
        ccp = cand_by_id.get(cp_id)
        if ccp is None:
            any_invalid = True
            first_failed_cp = first_failed_cp or cp_id
            reasons.append(f"{cp_id}:missing_candidate_checkpoint")
            base["checkpoints"].append({"id": cp_id, "ok": False, "invalid_evidence": True, "reason": "missing_candidate_checkpoint"})
            continue

        cp_channels = ocp.get("channels", req_channels)
        if not isinstance(cp_channels, list) or not cp_channels or any(not isinstance(ch, str) for ch in cp_channels):
            base["reason"] = f"{cp_id}:invalid_checkpoint_channels"
            return base
        nonfinite = _has_nonfinite(ocp) or _has_nonfinite(ccp)
        cp_res: dict[str, Any] = {"id": cp_id, "channels": {}, "ok": True, "invalid_evidence": False, "false_pass": False}

        # Check all required channels for this checkpoint
        for ch in cp_channels:
            if nonfinite:
                res = _missing(ch)
            elif ch == "behavior_ax":
                res = compare_behavior_ax(ocp, ccp, ax_tol=tols["behavior_ax"], geom_tol=tols["geometry_pixels"])
            elif ch == "geometry_pixels":
                # Validate exact scale, viewport, and present_generation / stale frame FIRST.
                oscale, cscale = ocp.get("scale"), ccp.get("scale")
                ovp, cvp = ocp.get("viewport"), ccp.get("viewport")
                max_age_ms = float(tols["geometry_pixels"].get("max_frame_age_ms", 2000))
                new_frame = ocp.get("requires_new_frame", True)
                oracle_error = _freshness_error(ocp, previous_oracle, new_frame, max_age_ms)
                candidate_error = _freshness_error(ccp, previous_candidate, new_frame, max_age_ms)
                if oracle_error or candidate_error:
                    failures = [f"{arm}:{error}" for arm, error in (
                        ("oracle", oracle_error), ("candidate", candidate_error)
                    ) if error]
                    res = {"ok": False, "invalid_evidence": True, "reason": "; ".join(failures)}
                elif float(oscale) != float(cscale):
                    res = {"ok": False, "invalid_evidence": False, "reason": f"scale_mismatch:{oscale}_vs_{cscale}"}
                elif list(ovp) != list(cvp):
                    res = {"ok": False, "invalid_evidence": False, "reason": f"viewport_mismatch:{ovp}_vs_{cvp}"}
                else:
                    opng = ocp.get("png")
                    cpng = ccp.get("png")
                    if not all(isinstance(png, str) and png for png in (opng, cpng)):
                        res = {"ok": False, "invalid_evidence": True, "reason": "missing_channel:geometry_pixels.png"}
                    else:
                        op_path = (oracle_root / opng) if (oracle_root and not Path(opng).is_absolute()) else Path(opng)
                        cp_path = (candidate_root / cpng) if (candidate_root and not Path(cpng).is_absolute()) else Path(cpng)
                        evidence_paths.append(str(cp_path))
                        cp_geom_tol = dict(tols["geometry_pixels"])
                        if ocp.get("glass") is True:
                            cp_geom_tol["glass"] = True
                        try:
                            res = compare_images(
                                op_path,
                                cp_path,
                                scale=float(oscale),
                                tolerances=cp_geom_tol,
                                ignore_masks=ocp.get("ignore_masks"),
                                edge_masks=ocp.get("edge_masks"),
                                regions=ocp.get("regions"),
                                glass_regions=ocp.get("glass_regions"),
                            )
                        except OSError:
                            res = {"ok": False, "invalid_evidence": True, "reason": "unreadable_capture"}
                        ignored_screen_equivalents += res.get("ignore_mask_fraction", 0.0)
                        if ignored_screen_equivalents > MAX_IGNORE_FRACTION + 1e-12:
                            res = {"ok": False, "invalid_evidence": True, "reason": "probe_ignore_mask_area_exceeded"}
                if not oracle_error:
                    previous_oracle = ocp["present_generation"]
                if not candidate_error:
                    previous_candidate = ccp["present_generation"]
            elif ch == "motion":
                errors = [f"{arm}:{cp['motion_error']}" for arm, cp in (
                    ("oracle", ocp), ("candidate", ccp)
                ) if cp.get("motion_error")]
                res = ({"ok": False, "invalid_evidence": True, "reason": "; ".join(errors)} if errors
                       else compare_motion(ocp, ccp, tol=tols["motion"]))
            elif ch == "data_media":
                res = compare_data_media(ocp, ccp, tol=tols["data_media"])
            elif ch == "performance":
                res = compare_performance(ocp, ccp, tol=tols["performance"])
            else:
                res = {"ok": False, "invalid_evidence": True, "reason": f"unknown_channel:{ch}"}

            cp_res["channels"][ch] = res
            if res.get("false_pass"):
                cp_res["false_pass"] = True
                any_false_pass = True
            if res.get("invalid_evidence"):
                cp_res["invalid_evidence"] = True
                cp_res["ok"] = False
                any_invalid = True
                failed_channels.add(ch)
                first_failed_cp = first_failed_cp or cp_id
                reasons.append(f"{cp_id}.{ch}:{res.get('reason')}")
            elif not res.get("ok"):
                cp_res["ok"] = False
                any_fail = True
                failed_channels.add(ch)
                first_failed_cp = first_failed_cp or cp_id
                reasons.append(f"{cp_id}.{ch}:{res.get('reason')}")

        base["checkpoints"].append(cp_res)

    # Ensure every probe-level required_channel was actually covered by at least one checkpoint.
    covered_channels = {ch for cp in base["checkpoints"] for ch in (cp.get("channels") or {})}
    missing_req = [ch for ch in req_channels if ch not in covered_channels]
    if missing_req:
        any_invalid = True
        for ch in missing_req:
            failed_channels.add(ch)
            reasons.append(f"missing_required_channel:{ch}")

    base["false_pass"] = any_false_pass
    base["failed_checkpoint"] = first_failed_cp
    base["failed_channels"] = sorted(failed_channels)
    base["evidence_paths"] = sorted(set(evidence_paths))
    base["reason"] = "; ".join(reasons) if reasons else None

    if any_invalid:
        base["status"] = "invalid_evidence"
    elif any_fail or any_false_pass:
        base["status"] = "fail"
    else:
        base["status"] = "pass"
    return base


def _parse_release_tuple(rel: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", rel)]
    return tuple(nums) if nums else (0,)


def evaluate_quarantines(
    quarantine: dict[str, Any] | None,
    *,
    now_utc: dt.datetime,
    current_release: str | None = None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Return (active_by_probe, expired_list). Expired quarantines block the gate."""
    if not quarantine:
        return {}, []
    active: dict[str, dict[str, Any]] = {}
    expired: list[dict[str, Any]] = []
    for entry in quarantine.get("entries") or []:
        exp_ts = parse_utc(entry["expires_utc"], "quarantine.expires_utc")
        time_expired = now_utc >= exp_ts
        release_expired = False
        if current_release:
            release_expired = _parse_release_tuple(current_release) >= _parse_release_tuple(entry["expires_release"])
        rec = {
            "probe": entry["probe"],
            "owner": entry["owner"],
            "issue": entry["issue"],
            "signature": entry["signature"],
            "expires_utc": entry["expires_utc"],
            "expires_release": entry["expires_release"],
            "expired": time_expired or release_expired,
            "expiry_reason": (
                "time_expired" if time_expired else ("release_expired" if release_expired else None)
            ),
        }
        if rec["expired"]:
            expired.append(rec)
        else:
            active[entry["probe"]] = rec
    return active, expired


def oracle_index_sha256(oracle: dict[str, Any]) -> str:
    """Hash the oracle index payload with its declared digest omitted."""
    try:
        return document_sha256({key: value for key, value in oracle.items() if key != "index_sha256"})
    except (TypeError, ValueError) as exc:
        raise SchemaError("oracle index contains invalid JSON evidence") from exc


def _verify_gate_oracle(oracle: dict[str, Any], expected: str, root: Path | None) -> None:
    if oracle.get("index_sha256") != expected or oracle_index_sha256(oracle) != expected:
        raise SchemaError("gate oracle index digest does not match the sealed floor")
    checked: dict[Path, str] = {}
    for pid, probe in oracle["probes"].items():
        if not isinstance(probe, dict) or not isinstance(probe.get("checkpoints", []), list):
            raise SchemaError(f"gate oracle has malformed probe: {pid}")
        for cp in probe.get("checkpoints", []):
            if not isinstance(cp, dict):
                raise SchemaError(f"gate oracle has malformed checkpoint: {pid}")
            if "png" not in cp:
                continue
            if not isinstance(cp["png"], str) or not cp["png"]:
                raise SchemaError(f"gate oracle has invalid PNG path: {pid}")
            png = Path(cp["png"])
            if not png.is_absolute() and root is not None:
                png = root / png
            expected_png = cp.get("png_sha256")
            if not is_sha256(expected_png):
                raise SchemaError(f"gate oracle missing PNG digest: {png}")
            try:
                if png not in checked:
                    checked[png] = sha256_file(png)
            except OSError as exc:
                raise SchemaError(f"gate oracle cannot read PNG: {png}") from exc
            if checked[png] != expected_png:
                raise SchemaError(f"gate oracle PNG digest mismatch: {png}")


def score_run(
    manifest: dict[str, Any],
    oracle_doc: dict[str, Any],
    candidate_doc: dict[str, Any],
    *,
    manifest_sha: str | None = None,
    floor: dict[str, Any] | None = None,
    floor_sha: str | None = None,
    expected_floor_sha: str | None = None,
    quarantine: dict[str, Any] | None = None,
    quarantine_sha: str | None = None,
    dimension_filter: str | None = None,
    probe_filter: str | None = None,
    gate_mode: bool = False,
    now_utc: dt.datetime | None = None,
    current_release: str | None = None,
    oracle_root: Path | None = None,
    candidate_root: Path | None = None,
    require_full_catalog: bool = True,
) -> dict[str, Any]:
    """Score a ParityLab run and apply release ratchet, >90% headroom obligations, and quarantine rules."""
    if gate_mode and (dimension_filter is not None or probe_filter is not None or not require_full_catalog):
        raise SchemaError("gate_mode forbids subsets (--dimension, --probe, --allow-partial)")
    if gate_mode and not re.fullmatch(r"[0-9]+(?:\.[0-9]+){1,4}", current_release or ""):
        raise SchemaError("gate_mode requires --release with a numeric release version")
    validate_manifest(manifest, require_full_catalog=require_full_catalog)
    if gate_mode and len(manifest["probes"]) < 68:
        raise SchemaError("gate_mode requires at least the 68 probes of the v1 catalog")
    if manifest_sha is None:
        manifest_sha = sha256_bytes(json.dumps(manifest, sort_keys=True).encode("utf-8"))
    if gate_mode:
        if not floor:
            raise SchemaError("gate_mode requires a sealed floor")
        if not is_sha256(expected_floor_sha) or document_sha256(floor) != expected_floor_sha:
            raise SchemaError("sealed floor digest does not match --floor-sha256 from the release plan")
        floor_sha = expected_floor_sha
        validate_floor(floor, manifest, manifest_sha=manifest_sha)
        if not floor["protected_probes"] or floor["overall_floor"] <= 0:
            raise SchemaError("gate_mode requires a non-empty, positive sealed floor")
        if set(floor["dimension_floors"]) != {dim["id"] for dim in manifest["dimensions"]}:
            raise SchemaError("gate_mode requires a sealed floor for every dimension")
    elif floor is not None:
        validate_floor(floor, manifest, manifest_sha=manifest_sha if floor.get("catalog_sha256") else None)
    if quarantine is not None:
        validate_quarantine(quarantine, manifest)

    dims_by_id = {d["id"]: d for d in manifest["dimensions"]}
    probes_by_id = {p["id"]: p for p in manifest["probes"]}
    if dimension_filter and dimension_filter not in dims_by_id:
        raise SchemaError(f"unknown dimension filter {dimension_filter!r}")
    if probe_filter and probe_filter not in probes_by_id:
        raise SchemaError(f"unknown probe filter {probe_filter!r}")
    if dimension_filter and probe_filter and probes_by_id[probe_filter]["dimension"] != dimension_filter:
        raise SchemaError(f"probe {probe_filter!r} does not belong to dimension {dimension_filter!r}")

    selected_probes = [
        p
        for p in manifest["probes"]
        if (not dimension_filter or p["dimension"] == dimension_filter)
        and (not probe_filter or p["id"] == probe_filter)
    ]

    oracle_probes = oracle_doc.get("probes") if isinstance(oracle_doc, dict) else None
    cand_probes = candidate_doc.get("probes") if isinstance(candidate_doc, dict) else None
    if not isinstance(oracle_probes, dict) or not isinstance(cand_probes, dict):
        raise SchemaError("oracle and candidate documents must contain a 'probes' object keyed by probe id")

    if gate_mode:
        _verify_gate_oracle(oracle_doc, floor["index_sha256"], oracle_root)

    # Check shard health, including missing receipts in gate mode.
    failed_shards: list[dict[str, Any]] = []
    shards_status = candidate_doc.get("shards")
    if not isinstance(shards_status, dict):
        shards_status = {}
    if gate_mode:
        for shard in manifest["shards"]:
            sid = shard["id"]
            info = shards_status.get(sid)
            if not isinstance(info, dict) or info.get("ok") is not True:
                reason = info.get("reason") if isinstance(info, dict) else None
                failed_shards.append({"shard": sid, "reason": reason or "shard_missing_or_failed"})
    accounted = {item["shard"] for item in failed_shards}
    for sid, sinfo in sorted(shards_status.items()):
        if sid not in accounted and isinstance(sinfo, dict) and sinfo.get("ok") is False:
            failed_shards.append({"shard": sid, "reason": sinfo.get("reason") or "shard_failed"})

    now = dt.datetime.now(dt.timezone.utc) if gate_mode or now_utc is None else now_utc
    if gate_mode and quarantine:
        for entry in quarantine["entries"]:
            if parse_utc(entry["created_utc"], "quarantine.created_utc") > now:
                raise SchemaError(f"quarantine entry for {entry['probe']} has a future creation time")
    active_quarantines, expired_quarantines = evaluate_quarantines(
        quarantine, now_utc=now, current_release=current_release
    )

    probe_results: list[dict[str, Any]] = []
    for p in selected_probes:
        res = score_probe(
            p,
            manifest,
            oracle_probes.get(p["id"]),
            cand_probes.get(p["id"]),
            oracle_root=oracle_root,
            candidate_root=candidate_root,
        )
        if p["id"] in active_quarantines:
            res["quarantined"] = True
            res["quarantine"] = active_quarantines[p["id"]]
            # Quarantined probes stay in denominator and are marked unresolved if not cleanly passing.
            if res["status"] == "fail" and not res["false_pass"]:
                res["status"] = "quarantined_unresolved"
        else:
            res["quarantined"] = False
        probe_results.append(res)

    by_dim: dict[str, list[dict[str, Any]]] = {}
    for pr in probe_results:
        by_dim.setdefault(pr["dimension"], []).append(pr)

    headroom_threshold = float(manifest["budgets"]["headroom_threshold"])
    dim_summaries: dict[str, dict[str, Any]] = {}
    headroom_obligations: list[dict[str, Any]] = []

    for did, rows in sorted(by_dim.items()):
        enrolled = len(rows)
        passed = sum(1 for r in rows if r["status"] == "pass")
        failed = sum(1 for r in rows if r["status"] == "fail")
        invalid = sum(1 for r in rows if r["status"] == "invalid_evidence")
        quarantined_unres = sum(1 for r in rows if r["status"] == "quarantined_unresolved")
        ref_gaps = sum(1 for r in rows if r["status"] == "reference_gap")
        score = round(passed / enrolled, 6) if enrolled else 0.0

        dim_meta = dims_by_id[did]
        # >90% Headroom Rule: when confirmed dimension score > 0.90 and NO enrolled hard probe is failing.
        hard_rows = [r for r in rows if r["hard"]]
        failing_hard = [r["probe"] for r in hard_rows if r["status"] in ("fail", "quarantined_unresolved")]
        headroom_due = score > headroom_threshold and not failing_hard and invalid == 0
        if headroom_due:
            owners = sorted({"lab4", dim_meta["owner"], *(dim_meta.get("co_owners") or [])})
            headroom_obligations.append({
                "dimension": did,
                "score": score,
                "threshold": headroom_threshold,
                "owners": owners,
                "enrolled_hard_probes": [r["probe"] for r in hard_rows],
                "reason": (
                    f"Confirmed dimension score {score:.4f} exceeds {headroom_threshold:.2f} "
                    f"without an enrolled failing hard challenge"
                ),
                "action_required": (
                    "Enroll at least one harder probe with a stable Apple oracle and a demonstrated miss "
                    "on the sealed Frostline kit before approving the next catalog revision"
                ),
            })

        dim_summaries[did] = {
            "dimension": did,
            "name": dim_meta["name"],
            "owner": dim_meta["owner"],
            "enrolled": enrolled,
            "passed": passed,
            "failed": failed,
            "invalid_evidence": invalid,
            "quarantined_unresolved": quarantined_unres,
            "reference_gaps": ref_gaps,
            "score": score,
            "headroom_obligation": headroom_due,
        }

    overall_score = (
        round(sum(d["score"] for d in dim_summaries.values()) / len(dim_summaries), 6) if dim_summaries else 0.0
    )

    false_passes = [
        {"probe": r["probe"], "dimension": r["dimension"], "checkpoint": r["failed_checkpoint"], "reason": r["reason"]}
        for r in probe_results
        if r["false_pass"]
    ]
    invalid_items = [
        {"probe": r["probe"], "dimension": r["dimension"], "checkpoint": r["failed_checkpoint"], "reason": r["reason"]}
        for r in probe_results
        if r["status"] == "invalid_evidence"
    ]
    ref_gaps = [
        {"probe": r["probe"], "dimension": r["dimension"], "reason": r["reason"]}
        for r in probe_results
        if r["status"] == "reference_gap"
    ]

    # Release ratchet comparison against immutable sealed floor
    floor_regressions: list[dict[str, Any]] = []
    dim_floor_regressions: list[dict[str, Any]] = []
    overall_floor_regression: dict[str, Any] | None = None
    results_by_probe = {r["probe"]: r for r in probe_results}

    if floor is not None:
        for pid in floor.get("protected_probes") or []:
            if pid not in results_by_probe:
                if gate_mode:
                    floor_regressions.append({"probe": pid, "status": "missing", "reason": "protected_probe_not_in_run"})
                continue
            pr = results_by_probe[pid]
            # A protected probe MUST stay green — even if quarantined!
            if pr["status"] != "pass":
                floor_regressions.append({
                    "probe": pid,
                    "dimension": pr["dimension"],
                    "status": pr["status"],
                    "quarantined": pr["quarantined"],
                    "reason": pr["reason"] or "protected_probe_regressed",
                })
        for did, min_score in sorted((floor.get("dimension_floors") or {}).items()):
            if did not in dim_summaries:
                continue
            got = dim_summaries[did]["score"]
            if got + 1e-9 < float(min_score):
                dim_floor_regressions.append({
                    "dimension": did,
                    "floor": float(min_score),
                    "observed": got,
                })
        if not dimension_filter and not probe_filter:
            min_overall = float(floor["overall_floor"])
            if overall_score + 1e-9 < min_overall:
                overall_floor_regression = {"floor": min_overall, "observed": overall_score}

    # Exit code & verdict determination (fail closed):
    # - Exit 2 (INVALID): any invalid/missing evidence or failed shard
    # - Exit 1 (FAIL): any false pass, floor regression, expired quarantine, or (when no floor) any failing probe
    # - Exit 0 (PASS): valid evidence, zero false passes, zero expired quarantines, and
    #                  either floor satisfied (relative acceptance) or all probes passed (no floor)
    has_invalid = bool(invalid_items or failed_shards)
    non_pass_probes = [r for r in probe_results if r["status"] in ("fail", "invalid_evidence")]

    incomplete = gate_mode and any(
        r["status"] in ("quarantined_unresolved", "reference_gap") or (r["quarantined"] and r["status"] == "fail")
        for r in probe_results
    )
    if incomplete:
        verdict = "incomplete"
        exit_code = EXIT_INVALID
    elif has_invalid:
        verdict = "INVALID"
        exit_code = EXIT_INVALID
    elif false_passes or floor_regressions or dim_floor_regressions or overall_floor_regression or expired_quarantines:
        verdict = "FAIL"
        exit_code = EXIT_FAIL
    elif floor is None and non_pass_probes:
        verdict = "FAIL"
        exit_code = EXIT_FAIL
    else:
        verdict = "PASS"
        exit_code = EXIT_PASS

    absolute_parity_green = (
        not has_invalid
        and not false_passes
        and not expired_quarantines
        and not active_quarantines
        and not headroom_obligations
        and all(r["status"] == "pass" for r in probe_results)
    )

    rerun_cmds = [r["rerun_command"] for r in probe_results if r["status"] != "pass"]

    return {
        "schema_version": 1,
        "verdict": verdict,
        "exit_code": exit_code,
        "gate_mode": gate_mode,
        "overall_score": overall_score,
        "absolute_parity_green": absolute_parity_green,
        "scored_at_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "pinned_inputs": {
            "catalog_version": manifest["catalog_version"],
            "catalog_sha256": manifest_sha,
            "scorer_version": SCORER_VERSION,
            "floor_sha256": floor_sha,
            "floor_seal": floor.get("seal") if floor else None,
            "quarantine_sha256": quarantine_sha,
            "oracle_index_sha256": oracle_doc.get("index_sha256"),
            "kit_id": candidate_doc.get("kit_id"),
            "overlay_sha256": candidate_doc.get("overlay_sha256"),
            "device_profile": candidate_doc.get("device_profile"),
            "dimension_filter": dimension_filter,
            "probe_filter": probe_filter,
        },
        "counts": {
            "enrolled": len(probe_results),
            "passed": sum(1 for r in probe_results if r["status"] == "pass"),
            "failed": sum(1 for r in probe_results if r["status"] == "fail"),
            "invalid_evidence": len(invalid_items),
            "quarantined_unresolved": sum(1 for r in probe_results if r["status"] == "quarantined_unresolved"),
            "reference_gaps": len(ref_gaps),
            "false_passes": len(false_passes),
            "failed_shards": len(failed_shards),
        },
        "dimensions": dim_summaries,
        "probes": probe_results,
        "false_passes": false_passes,
        "invalid_evidence": invalid_items,
        "failed_shards": failed_shards,
        "floor_regressions": floor_regressions,
        "dimension_floor_regressions": dim_floor_regressions,
        "overall_floor_regression": overall_floor_regression,
        "expired_quarantines": expired_quarantines,
        "active_quarantines": list(active_quarantines.values()),
        "headroom_obligations": headroom_obligations,
        "reference_gaps": ref_gaps,
        "rerun_commands": rerun_cmds,
    }


def build_sealed_floor(
    receipts: list[dict[str, Any]],
    manifest: dict[str, Any],
    *,
    manifest_sha: str,
    seal: str,
    index_sha256: str,
    captured_at_utc: str,
    previous_floor: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Promote >=3 clean B runs against stable C into a new immutable sealed floor without regressing."""
    min_runs = int(manifest["budgets"]["floor_confirm_runs_min"])
    if len(receipts) < min_runs:
        raise SchemaError(f"raising floor requires >= {min_runs} confirmed runs, got {len(receipts)}")
    for idx, rcpt in enumerate(receipts):
        pinned = rcpt.get("pinned_inputs", {})
        if pinned.get("catalog_sha256") != manifest_sha or pinned.get("oracle_index_sha256") != index_sha256:
            raise SchemaError(f"run[{idx}] uses a different catalog or oracle index")
        if rcpt.get("counts", {}).get("enrolled") != len(manifest["probes"]):
            raise SchemaError(f"run[{idx}] does not cover the full catalog")
        if any(rcpt.get("counts", {}).get(k, 0) for k in ("failed_shards", "quarantined_unresolved", "reference_gaps")):
            raise SchemaError(f"run[{idx}] is incomplete; cannot seed or raise floor")
        if rcpt.get("counts", {}).get("invalid_evidence", 0) > 0:
            raise SchemaError(f"run[{idx}] has invalid evidence; cannot seed or raise floor")
        if rcpt.get("counts", {}).get("false_passes", 0) > 0:
            raise SchemaError(f"run[{idx}] has false passes; cannot seed or raise floor")

    # A probe is protected only when it passed in ALL confirmed runs.
    probe_ids = [p["id"] for p in manifest["probes"]]
    protected: list[str] = []
    for pid in probe_ids:
        statuses = []
        for rcpt in receipts:
            match = next((r for r in rcpt.get("probes", []) if r["probe"] == pid), None)
            statuses.append(match["status"] if match else "missing")
        if all(s == "pass" for s in statuses):
            protected.append(pid)

    if previous_floor is not None:
        lost = sorted(set(previous_floor.get("protected_probes") or []) - set(protected))
        if lost:
            raise SchemaError(f"cannot raise floor: previously protected probes regressed: {lost}")

    by_dim: dict[str, list[str]] = {}
    for p in manifest["probes"]:
        by_dim.setdefault(p["dimension"], []).append(p["id"])

    protected_set = set(protected)
    dim_floors = {
        did: round(sum(1 for pid in pids if pid in protected_set) / len(pids), 6)
        for did, pids in sorted(by_dim.items())
    }
    overall_floor = round(sum(dim_floors.values()) / len(dim_floors), 6) if dim_floors else 0.0

    if previous_floor is not None:
        for did, score in previous_floor["dimension_floors"].items():
            if dim_floors.get(did, 0) < score:
                raise SchemaError(f"cannot lower the sealed dimension floor: {did}")
        if overall_floor < previous_floor["overall_floor"]:
            raise SchemaError("cannot lower the sealed overall floor")

    floor_doc = {
        "schema_version": 1,
        "seal": seal,
        "catalog_version": manifest["catalog_version"],
        "catalog_sha256": manifest_sha,
        "index_sha256": index_sha256,
        "captured_at_utc": captured_at_utc,
        "confirmed_runs": len(receipts),
        "protected_probes": protected,
        "dimension_floors": dim_floors,
        "overall_floor": overall_floor,
    }
    validate_floor(floor_doc, manifest, manifest_sha=manifest_sha)
    return floor_doc
