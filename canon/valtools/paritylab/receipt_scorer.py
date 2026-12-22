"""Compare repeated XCTest receipt values with an observed Apple envelope."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from .schema import SchemaError, load_json_file

MISSING = object()


def _number(value: Any) -> bool:
    return type(value) in (int, float) and math.isfinite(value)


def _key(value: Any) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False)


def classify(mac: list[Any], candidate: list[Any], tolerance: float) -> str:
    if any(value is MISSING for value in mac):
        return "missing_oracle"
    if any(value is MISSING for value in candidate):
        return "missing_candidate"

    observed = {_key(value) for value in mac}
    if all(_key(value) in observed for value in candidate):
        return "exact" if len(observed) == 1 else "within_mac_variance"

    if all(_number(value) for value in mac + candidate):
        lower, upper = min(mac), max(mac)
        if all(lower <= value <= upper for value in candidate):
            return "within_mac_variance"
        if all(lower - tolerance <= value <= upper + tolerance for value in candidate):
            return "within_tolerance"

    return "outside_mac_variance"


def _steps(document: dict, probe: str) -> dict[int, dict[str, dict]]:
    if document.get("probe") != probe:
        raise SchemaError(f"{probe}: mismatched probe in receipt document")
    runs = {}
    for run in document.get("runs", []):
        number = run["run"]
        steps = {step["step"]: step for step in run["steps"]}
        if number in runs or len(steps) != len(run["steps"]):
            raise SchemaError(f"{probe}: duplicate run or checkpoint")
        runs[number] = steps
    return runs


def _score_probe(probe: str, mac_doc: dict, candidate_doc: dict, tolerances: dict) -> dict:
    mac = _steps(mac_doc, probe)
    candidate = _steps(candidate_doc, probe)
    if len(mac) < 2:
        raise SchemaError(f"{probe}: at least two Mac observations are required")

    checkpoints = {}
    for step in sorted({name for run in mac.values() for name in run}):
        mac_steps = [run.get(step, {}) for run in mac.values()]
        candidate_steps = [candidate.get(n, {}).get(step, {}) for n in mac]
        mac_receipts = [item.get("receipt", {}) for item in mac_steps]
        candidate_receipts = [item.get("receipt", {}) for item in candidate_steps]
        fields = {}
        keys = {key for receipt in mac_receipts + candidate_receipts for key in receipt}
        for key in sorted(keys):
            mac_values = [receipt.get(key, MISSING) for receipt in mac_receipts]
            values = [receipt.get(key, MISSING) for receipt in candidate_receipts]
            tolerance = tolerances.get(step, {}).get(key, 0)
            fields[key] = {
                "status": classify(mac_values, values, tolerance),
                "mac": {n: v for n, v in zip(mac, mac_values) if v is not MISSING},
                "candidate": {n: v for n, v in zip(mac, values) if v is not MISSING},
                "absolute_tolerance": tolerance,
            }
        checkpoints[step] = {
            "mac_pass": {n: item.get("ok") for n, item in zip(mac, mac_steps)},
            "candidate_pass": {n: item.get("ok") for n, item in zip(mac, candidate_steps)},
            "candidate_failures": {
                n: item.get("expect_false") or item.get("why")
                for n, item in zip(mac, candidate_steps) if item.get("ok") is False
            },
            "fields": fields,
        }

    if set(candidate) - set(mac) or any(
        set(steps) - {name for run in mac.values() for name in run}
        for steps in candidate.values()
    ):
        raise SchemaError(f"{probe}: unexpected candidate run or checkpoint")

    passes = {
        n: all(run[step]["ok"] for step in checkpoints)
        if (run := candidate.get(n, {})).keys() == checkpoints.keys()
        else None
        for n in mac
    }
    return {
        "candidate_pass": passes,
        "checkpoints": checkpoints,
        "passing_with_value_gap": all(value is True for value in passes.values()) and any(
            field["status"] in {"outside_mac_variance", "missing_candidate"}
            for cp in checkpoints.values() for field in cp["fields"].values()
        ),
    }


def score_receipts(oracle: Path, candidate: Path, tolerances: dict) -> dict:
    """Score aligned checkpoints. Fixed oracle files replace their as-built counterparts."""
    for probe, checkpoints in tolerances.items():
        for step, fields in checkpoints.items():
            for key, tolerance in fields.items():
                if not _number(tolerance) or tolerance < 0:
                    raise SchemaError(f"{probe}/{step}/{key}: invalid absolute tolerance")

    probes = {}
    if not (oracle / "as-built").is_dir() or not candidate.is_dir():
        raise SchemaError("expected an oracle with as-built/ and a candidate receipt directory")
    for source in sorted((oracle / "as-built").glob("*.json")):
        if source.stem == "summary":
            continue
        fixed = oracle / "fixed" / source.name
        mac_doc, _ = load_json_file(fixed if fixed.exists() else source, "Mac receipts")
        path = candidate / source.name
        candidate_doc = (
            load_json_file(path, "candidate receipts")[0]
            if path.exists() else {"probe": source.stem, "runs": []}
        )
        score = _score_probe(source.stem, mac_doc, candidate_doc, tolerances.get(source.stem, {}))
        for step, fields in tolerances.get(source.stem, {}).items():
            measured_fields = score["checkpoints"].get(step, {}).get("fields", {})
            if set(fields) - measured_fields.keys():
                raise SchemaError(f"{source.stem}/{step}: tolerance names an unknown field")
        probes[source.stem] = score
    if not probes or tolerances.keys() - probes.keys():
        raise SchemaError("empty oracle or tolerance names an unknown probe")
    return {"probes": probes}
