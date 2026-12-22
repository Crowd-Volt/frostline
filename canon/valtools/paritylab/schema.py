"""Manifest, wall-budget, sealed-floor, and quarantine schema loader and validator for ParityLab."""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
DEFAULT_MANIFEST_PATH = HERE / "manifest.json"

VALID_CHANNELS = frozenset({
    "behavior_ax",
    "geometry_pixels",
    "motion",
    "data_media",
    "performance",
})
VALID_OWNERS = frozenset({"lab2", "lab3", "lab4", "canon", "tooling"})
VALID_PROBE_STATUSES = frozenset({"pilot_v1", "active", "planned"})


class SchemaError(ValueError):
    """Raised when a ParityLab manifest, floor, or quarantine file is malformed or violates hard budgets."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def document_sha256(doc: dict[str, Any]) -> str:
    """Hash a JSON document independently of whitespace or key order."""
    return sha256_bytes(json.dumps(doc, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8"))


def is_sha256(value: Any) -> bool:
    return isinstance(value, str) and len(value) == 64 and all(c in "0123456789abcdef" for c in value)


def finite_number(value: Any) -> bool:
    if type(value) not in (int, float):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def _reject_nonfinite(value: str) -> float:
    raise ValueError(f"missing_channel: non-finite JSON number {value}")


def _parse_finite_float(value: str) -> float:
    parsed = float(value)
    return parsed if finite_number(parsed) else _reject_nonfinite(value)


def sha256_file(path: Path | str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def parse_utc(value: Any, field: str) -> dt.datetime:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"{field}: expected ISO-8601 UTC timestamp string")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(raw)
    except ValueError as exc:
        raise SchemaError(f"{field}: invalid ISO-8601 timestamp {value!r}") from exc
    if parsed.tzinfo is None:
        raise SchemaError(f"{field}: timestamp {value!r} must include timezone (UTC)")
    return parsed.astimezone(dt.timezone.utc)


def _require_bool(value: Any, field: str) -> bool:
    if not isinstance(value, bool):
        raise SchemaError(f"{field}: expected boolean, got {type(value).__name__}")
    return value


def _require_number(value: Any, field: str, *, allow_zero: bool = False) -> float:
    if not finite_number(value):
        raise SchemaError(f"{field}: expected finite number")
    if allow_zero:
        if value < 0:
            raise SchemaError(f"{field}: must be >= 0, got {value}")
    elif value <= 0:
        raise SchemaError(f"{field}: must be > 0, got {value}")
    return float(value)


def _require_nonempty_str(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise SchemaError(f"{field}: expected non-empty string")
    return value.strip()


def load_json_file(path: Path | str, kind: str) -> tuple[dict[str, Any], str]:
    p = Path(path)
    try:
        raw = p.read_bytes()
    except OSError as exc:
        raise SchemaError(f"{kind}: cannot read {p}: {exc}") from exc
    try:
        doc = json.loads(raw.decode("utf-8"), parse_constant=_reject_nonfinite, parse_float=_parse_finite_float)
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise SchemaError(f"{kind}: invalid JSON in {p}: {exc}") from exc
    if not isinstance(doc, dict):
        raise SchemaError(f"{kind}: root must be a JSON object")
    return doc, sha256_bytes(raw)


def validate_budgets(manifest: dict[str, Any]) -> dict[str, Any]:
    """Statically validate the 4-shard full sweep (<=300s) and 1-dimension (<=60s) wall budgets.

    Returns a structured budget report dict; raises SchemaError on any violation.
    """
    budgets = manifest.get("budgets")
    if not isinstance(budgets, dict):
        raise SchemaError("manifest.budgets: missing or not an object")

    full_wall_max = _require_number(budgets.get("full_sweep_wall_max_s"), "budgets.full_sweep_wall_max_s")
    lease_prepare = _require_number(budgets.get("lease_prepare_s"), "budgets.lease_prepare_s", allow_zero=True)
    shard_probe_max = _require_number(budgets.get("shard_probe_cap_max_s"), "budgets.shard_probe_cap_max_s")
    shard_startup = _require_number(
        budgets.get("shard_startup_overhead_s"), "budgets.shard_startup_overhead_s", allow_zero=True
    )
    run_parallel_cap = _require_number(budgets.get("run_parallel_cap_s"), "budgets.run_parallel_cap_s")
    gather_score = _require_number(budgets.get("gather_score_s"), "budgets.gather_score_s", allow_zero=True)
    reserve = _require_number(budgets.get("reserve_s"), "budgets.reserve_s", allow_zero=True)
    dim_wall_max = _require_number(budgets.get("dimension_wall_max_s"), "budgets.dimension_wall_max_s")
    dim_probe_max = _require_number(budgets.get("dimension_probe_cap_max_s"), "budgets.dimension_probe_cap_max_s")
    dim_overhead = _require_number(budgets.get("dimension_overhead_s"), "budgets.dimension_overhead_s", allow_zero=True)

    if full_wall_max > 300:
        raise SchemaError(f"budgets.full_sweep_wall_max_s ({full_wall_max}s) exceeds hard design cap 300s")
    if dim_wall_max > 60:
        raise SchemaError(f"budgets.dimension_wall_max_s ({dim_wall_max}s) exceeds hard design cap 60s")

    shards = manifest.get("shards") or []
    shard_ids = [s["id"] for s in shards]
    if len(shard_ids) != 4:
        raise SchemaError(f"manifest.shards: expected exactly 4 shards, got {len(shard_ids)}")

    shard_probe_sums: dict[str, float] = {sid: 0.0 for sid in shard_ids}
    shard_probe_counts: dict[str, int] = {sid: 0 for sid in shard_ids}
    dim_probe_sums: dict[str, float] = {d["id"]: 0.0 for d in manifest.get("dimensions") or []}
    dim_shard_sums: dict[str, dict[str, float]] = {d["id"]: {} for d in manifest.get("dimensions") or []}

    total_probe_s = 0.0
    for probe in manifest.get("probes") or []:
        cap = float(probe["cap_s"])
        total_probe_s += cap
        dim_id = probe["dimension"]
        dim_probe_sums[dim_id] += cap
        assigned = [probe["shard"], *(probe.get("extra_shards") or [])]
        for sid in assigned:
            shard_probe_sums[sid] += cap
            shard_probe_counts[sid] += 1
            dim_shard_sums[dim_id][sid] = dim_shard_sums[dim_id].get(sid, 0.0) + cap

    errors: list[str] = []
    shard_report: dict[str, dict[str, Any]] = {}
    for sid in shard_ids:
        probe_s = shard_probe_sums[sid]
        parallel_s = probe_s + shard_startup
        headroom_s = shard_probe_max - probe_s
        shard_report[sid] = {
            "probe_count": shard_probe_counts[sid],
            "probe_cap_s": probe_s,
            "startup_overhead_s": shard_startup,
            "parallel_wall_s": parallel_s,
            "probe_headroom_s": headroom_s,
        }
        if probe_s > shard_probe_max:
            errors.append(f"shard {sid}: probe sum {probe_s}s exceeds shard_probe_cap_max_s {shard_probe_max}s")
        if parallel_s > run_parallel_cap:
            errors.append(f"shard {sid}: parallel wall {parallel_s}s exceeds run_parallel_cap_s {run_parallel_cap}s")

    max_shard_probe_s = max(shard_probe_sums.values()) if shard_probe_sums else 0.0
    max_parallel_wall_s = max_shard_probe_s + shard_startup
    full_sweep_wall_s = lease_prepare + max_parallel_wall_s + gather_score + reserve
    if full_sweep_wall_s > full_wall_max:
        errors.append(
            f"full sweep wall {full_sweep_wall_s}s (lease {lease_prepare} + parallel {max_parallel_wall_s} "
            f"+ gather {gather_score} + reserve {reserve}) exceeds {full_wall_max}s"
        )

    dim_report: dict[str, dict[str, Any]] = {}
    for dim in manifest.get("dimensions") or []:
        did = dim["id"]
        parallel_shards = dim.get("parallel_shards") or []
        if parallel_shards:
            # Dimension executes across multiple warm profiles in parallel; wall cost is max shard cost.
            per_shard = dim_shard_sums[did]
            dim_effective_probe_s = max(per_shard.values()) if per_shard else 0.0
        else:
            dim_effective_probe_s = dim_probe_sums[did]
        dim_wall_s = dim_effective_probe_s + dim_overhead
        dim_report[did] = {
            "probe_cap_s": dim_probe_sums[did],
            "effective_wall_probe_s": dim_effective_probe_s,
            "overhead_s": dim_overhead,
            "wall_s": dim_wall_s,
            "headroom_s": dim_wall_max - dim_wall_s,
        }
        if dim_effective_probe_s > dim_probe_max:
            errors.append(
                f"dimension {did}: effective probe cap {dim_effective_probe_s}s exceeds "
                f"dimension_probe_cap_max_s {dim_probe_max}s"
            )
        if dim_wall_s > dim_wall_max:
            errors.append(f"dimension {did}: wall {dim_wall_s}s exceeds dimension_wall_max_s {dim_wall_max}s")

    if errors:
        raise SchemaError("budget validation failed:\n- " + "\n- ".join(errors))

    return {
        "ok": True,
        "total_probe_s": total_probe_s,
        "full_sweep_wall_s": full_sweep_wall_s,
        "full_sweep_wall_max_s": full_wall_max,
        "max_shard_probe_s": max_shard_probe_s,
        "max_dimension_wall_s": max((d["wall_s"] for d in dim_report.values()), default=0.0),
        "dimension_wall_max_s": dim_wall_max,
        "shards": shard_report,
        "dimensions": dim_report,
    }


def validate_manifest(manifest: dict[str, Any], *, require_full_catalog: bool = True) -> dict[str, Any]:
    """Validate manifest structure, references, tolerances, and wall budgets."""
    if manifest.get("schema_version") != 1:
        raise SchemaError(f"manifest.schema_version: expected 1, got {manifest.get('schema_version')!r}")
    _require_nonempty_str(manifest.get("catalog_version"), "manifest.catalog_version")

    fixture = manifest.get("fixture_app")
    if not isinstance(fixture, dict):
        raise SchemaError("manifest.fixture_app: missing or not an object")
    _require_nonempty_str(fixture.get("bundle_id"), "fixture_app.bundle_id")
    if fixture.get("network_egress") != "closed":
        raise SchemaError("fixture_app.network_egress: must be 'closed'")

    shards = manifest.get("shards")
    if not isinstance(shards, list) or len(shards) != 4:
        raise SchemaError("manifest.shards: must be a list of 4 shard definitions")
    shard_ids: set[str] = set()
    for idx, sh in enumerate(shards):
        if not isinstance(sh, dict):
            raise SchemaError(f"manifest.shards[{idx}]: must be an object")
        sid = _require_nonempty_str(sh.get("id"), f"shards[{idx}].id")
        if sid in shard_ids:
            raise SchemaError(f"duplicate shard id {sid!r}")
        shard_ids.add(sid)
        _require_nonempty_str(sh.get("profile"), f"shards[{idx}].profile")
        scale = _require_number(sh.get("scale"), f"shards[{idx}].scale")
        if scale not in (1.0, 2.0, 3.0):
            raise SchemaError(f"shards[{idx}].scale: expected 1, 2, or 3, got {scale}")
        pts = sh.get("points")
        if not isinstance(pts, list) or len(pts) != 2 or any(
            isinstance(v, bool) or not isinstance(v, (int, float)) or v <= 0 for v in pts
        ):
            raise SchemaError(f"shards[{idx}].points: expected [width, height] positive numbers")

    dimensions = manifest.get("dimensions")
    if not isinstance(dimensions, list) or not dimensions:
        raise SchemaError("manifest.dimensions: must be a non-empty list")
    if require_full_catalog and len(dimensions) != 17:
        raise SchemaError(f"manifest.dimensions: expected 17 dimensions, got {len(dimensions)}")
    dim_ids: set[str] = set()
    for idx, dim in enumerate(dimensions):
        if not isinstance(dim, dict):
            raise SchemaError(f"manifest.dimensions[{idx}]: must be an object")
        did = _require_nonempty_str(dim.get("id"), f"dimensions[{idx}].id")
        if did in dim_ids:
            raise SchemaError(f"duplicate dimension id {did!r}")
        dim_ids.add(did)
        _require_nonempty_str(dim.get("name"), f"dimensions[{idx}].name")
        owner = _require_nonempty_str(dim.get("owner"), f"dimensions[{idx}].owner")
        if owner not in VALID_OWNERS:
            raise SchemaError(f"dimensions[{idx}].owner: invalid owner {owner!r}")
        pshard = _require_nonempty_str(dim.get("primary_shard"), f"dimensions[{idx}].primary_shard")
        if pshard not in shard_ids:
            raise SchemaError(f"dimensions[{idx}].primary_shard: unknown shard {pshard!r}")
        for sh_id in dim.get("parallel_shards") or []:
            if sh_id not in shard_ids:
                raise SchemaError(f"dimensions[{idx}].parallel_shards: unknown shard {sh_id!r}")

    probes = manifest.get("probes")
    if not isinstance(probes, list) or not probes:
        raise SchemaError("manifest.probes: must be a non-empty list")
    probe_ids: set[str] = set()
    route_ids: set[str] = set()
    dim_has_probe: dict[str, int] = {did: 0 for did in dim_ids}
    dim_has_hard: dict[str, int] = {did: 0 for did in dim_ids}

    for idx, pr in enumerate(probes):
        if not isinstance(pr, dict):
            raise SchemaError(f"manifest.probes[{idx}]: must be an object")
        pid = _require_nonempty_str(pr.get("id"), f"probes[{idx}].id")
        if pid in probe_ids:
            raise SchemaError(f"duplicate probe id {pid!r}")
        probe_ids.add(pid)
        did = _require_nonempty_str(pr.get("dimension"), f"probes[{idx}].dimension")
        if did not in dim_ids:
            raise SchemaError(f"probes[{idx}] ({pid}): unknown dimension {did!r}")
        owner = _require_nonempty_str(pr.get("owner"), f"probes[{idx}].owner")
        if owner not in VALID_OWNERS:
            raise SchemaError(f"probes[{idx}] ({pid}): invalid owner {owner!r}")
        sid = _require_nonempty_str(pr.get("shard"), f"probes[{idx}].shard")
        if sid not in shard_ids:
            raise SchemaError(f"probes[{idx}] ({pid}): unknown shard {sid!r}")
        extra_shards = pr.get("extra_shards") or []
        if not isinstance(extra_shards, list):
            raise SchemaError(f"probes[{idx}] ({pid}).extra_shards: expected list")
        for es in extra_shards:
            if es not in shard_ids or es == sid:
                raise SchemaError(f"probes[{idx}] ({pid}).extra_shards: invalid shard {es!r}")
        _require_number(pr.get("cap_s"), f"probes[{idx}] ({pid}).cap_s")
        hard = _require_bool(pr.get("hard"), f"probes[{idx}] ({pid}).hard")
        status = _require_nonempty_str(pr.get("status"), f"probes[{idx}] ({pid}).status")
        if status not in VALID_PROBE_STATUSES:
            raise SchemaError(f"probes[{idx}] ({pid}).status: invalid status {status!r}")
        rid = _require_nonempty_str(pr.get("route_id"), f"probes[{idx}] ({pid}).route_id")
        if rid in route_ids:
            raise SchemaError(f"duplicate route_id {rid!r}")
        route_ids.add(rid)
        channels = pr.get("required_channels")
        if not isinstance(channels, list) or not channels:
            raise SchemaError(f"probes[{idx}] ({pid}).required_channels: must be non-empty list")
        if len(channels) != len(set(channels)):
            raise SchemaError(f"probes[{idx}] ({pid}).required_channels: duplicate entries")
        for ch in channels:
            if ch not in VALID_CHANNELS:
                raise SchemaError(f"probes[{idx}] ({pid}).required_channels: invalid channel {ch!r}")
        tol = pr.get("tolerances")
        if not isinstance(tol, dict):
            raise SchemaError(f"probes[{idx}] ({pid}).tolerances: must be an object")
        for ch in tol:
            if ch not in VALID_CHANNELS:
                raise SchemaError(f"probes[{idx}] ({pid}).tolerances: unknown channel {ch!r}")

        dim_has_probe[did] += 1
        if hard:
            dim_has_hard[did] += 1

    for did in sorted(dim_ids):
        if dim_has_probe[did] == 0:
            raise SchemaError(f"dimension {did!r} has zero enrolled probes")
        if require_full_catalog and dim_has_hard[did] == 0:
            raise SchemaError(f"dimension {did!r} has zero enrolled hard probes")

    budget_report = validate_budgets(manifest)
    return {
        "ok": True,
        "catalog_version": manifest["catalog_version"],
        "dimension_count": len(dimensions),
        "probe_count": len(probes),
        "hard_probe_count": sum(dim_has_hard.values()),
        "pilot_probe_count": sum(1 for p in probes if p["status"] == "pilot_v1"),
        "budgets": budget_report,
    }


def load_manifest(path: Path | str = DEFAULT_MANIFEST_PATH, *, require_full_catalog: bool = True) -> tuple[dict[str, Any], str, dict[str, Any]]:
    doc, digest = load_json_file(path, "manifest")
    summary = validate_manifest(doc, require_full_catalog=require_full_catalog)
    return doc, digest, summary


def validate_floor(floor: dict[str, Any], manifest: dict[str, Any], manifest_sha: str | None = None) -> dict[str, Any]:
    """Validate an immutable sealed-kit floor JSON against the manifest."""
    if floor.get("schema_version") != 1:
        raise SchemaError(f"floor.schema_version: expected 1, got {floor.get('schema_version')!r}")
    _require_nonempty_str(floor.get("seal"), "floor.seal")
    cat_ver = _require_nonempty_str(floor.get("catalog_version"), "floor.catalog_version")
    if cat_ver != manifest["catalog_version"]:
        raise SchemaError(
            f"floor.catalog_version ({cat_ver}) does not match manifest.catalog_version ({manifest['catalog_version']})"
        )
    cat_sha = floor.get("catalog_sha256")
    if cat_sha is not None and not is_sha256(cat_sha):
        raise SchemaError("floor.catalog_sha256: expected SHA-256 digest")
    if manifest_sha is not None and cat_sha != manifest_sha:
        raise SchemaError("floor.catalog_sha256 does not match the manifest SHA-256")
    if not is_sha256(floor.get("index_sha256")):
        raise SchemaError("floor.index_sha256: expected SHA-256 digest")
    parse_utc(floor.get("captured_at_utc"), "floor.captured_at_utc")

    confirmed = floor.get("confirmed_runs")
    min_runs = int(manifest["budgets"]["floor_confirm_runs_min"])
    if isinstance(confirmed, bool) or not isinstance(confirmed, int) or confirmed < min_runs:
        raise SchemaError(f"floor.confirmed_runs: must be integer >= {min_runs}, got {confirmed!r}")

    probe_ids = {p["id"] for p in manifest["probes"]}
    dim_ids = {d["id"] for d in manifest["dimensions"]}

    protected = floor.get("protected_probes")
    if not isinstance(protected, list) or any(not isinstance(probe, str) for probe in protected):
        raise SchemaError("floor.protected_probes: must be a list of probe IDs")
    if len(protected) != len(set(protected)):
        raise SchemaError("floor.protected_probes: duplicate probe entries")
    unknown_probes = sorted(set(protected) - probe_ids)
    if unknown_probes:
        raise SchemaError(f"floor.protected_probes: unknown probes {unknown_probes}")

    dim_floors = floor.get("dimension_floors")
    if not isinstance(dim_floors, dict):
        raise SchemaError("floor.dimension_floors: must be an object")
    for did, score in dim_floors.items():
        if did not in dim_ids:
            raise SchemaError(f"floor.dimension_floors: unknown dimension {did!r}")
        val = _require_number(score, f"floor.dimension_floors.{did}", allow_zero=True)
        if val > 1.0:
            raise SchemaError(f"floor.dimension_floors.{did}: must be <= 1.0, got {val}")

    overall = _require_number(floor.get("overall_floor"), "floor.overall_floor", allow_zero=True)
    if overall > 1.0:
        raise SchemaError(f"floor.overall_floor: must be <= 1.0, got {overall}")

    return {
        "ok": True,
        "seal": floor["seal"],
        "protected_probe_count": len(protected),
        "dimension_floor_count": len(dim_floors),
        "overall_floor": overall,
    }


def validate_quarantine(quarantine: dict[str, Any], manifest: dict[str, Any]) -> dict[str, Any]:
    """Validate quarantine ledger structure and hard 7-day / 1-release maximum expiry window."""
    if quarantine.get("schema_version") != 1:
        raise SchemaError(f"quarantine.schema_version: expected 1, got {quarantine.get('schema_version')!r}")
    entries = quarantine.get("entries")
    if not isinstance(entries, list):
        raise SchemaError("quarantine.entries: must be a list")

    probe_ids = {p["id"] for p in manifest["probes"]}
    max_days = float(manifest["budgets"]["quarantine_max_days"])
    seen: set[str] = set()
    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise SchemaError(f"quarantine.entries[{idx}]: must be an object")
        pid = _require_nonempty_str(entry.get("probe"), f"quarantine.entries[{idx}].probe")
        if pid not in probe_ids:
            raise SchemaError(f"quarantine.entries[{idx}]: unknown probe {pid!r}")
        if pid in seen:
            raise SchemaError(f"quarantine.entries[{idx}]: duplicate quarantine entry for probe {pid!r}")
        seen.add(pid)
        owner = _require_nonempty_str(entry.get("owner"), f"quarantine.entries[{idx}].owner")
        if owner not in VALID_OWNERS:
            raise SchemaError(f"quarantine.entries[{idx}].owner: invalid owner {owner!r}")
        _require_nonempty_str(entry.get("issue"), f"quarantine.entries[{idx}].issue")
        _require_nonempty_str(entry.get("signature"), f"quarantine.entries[{idx}].signature")
        _require_nonempty_str(entry.get("receipt_path"), f"quarantine.entries[{idx}].receipt_path")
        created = parse_utc(entry.get("created_utc"), f"quarantine.entries[{idx}].created_utc")
        expires = parse_utc(entry.get("expires_utc"), f"quarantine.entries[{idx}].expires_utc")
        if expires <= created:
            raise SchemaError(f"quarantine.entries[{idx}] ({pid}): expires_utc must be after created_utc")
        span_days = (expires - created).total_seconds() / 86400.0
        if span_days > max_days + 1e-6:
            raise SchemaError(
                f"quarantine.entries[{idx}] ({pid}): expiry span {span_days:.2f}d exceeds max {max_days:.0f}d"
            )
        created_rel = _require_nonempty_str(entry.get("created_release"), f"quarantine.entries[{idx}].created_release")
        expires_rel = _require_nonempty_str(entry.get("expires_release"), f"quarantine.entries[{idx}].expires_release")
        if expires_rel == created_rel:
            raise SchemaError(
                f"quarantine.entries[{idx}] ({pid}): expires_release must be strictly after created_release"
            )

    return {"ok": True, "entry_count": len(entries)}


def merged_probe_tolerances(manifest: dict[str, Any], probe: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Return effective tolerances per channel by merging manifest defaults with probe overrides."""
    defaults = manifest.get("default_tolerances") or {}
    overrides = probe.get("tolerances") or {}
    out: dict[str, dict[str, Any]] = {}
    for ch in VALID_CHANNELS:
        merged = dict(defaults.get(ch) or {})
        merged.update(overrides.get(ch) or {})
        out[ch] = merged
    return out
