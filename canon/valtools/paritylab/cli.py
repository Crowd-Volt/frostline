#!/usr/bin/env python3
"""ParityLab CLI: validate catalog & wall budgets, inspect shard plan, and score runs with release ratchet.

Exit codes:
  0  pass (assertions/floor/quarantine checks green, zero invalid evidence)
  1  assertion failure, false pass, floor regression, or expired quarantine
  2  invalid input, schema/budget violation, infrastructure error, or missing/invalid evidence
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from paritylab import EXIT_INVALID
    from paritylab.adapter import adapt_harness
    from paritylab.schema import (
        DEFAULT_MANIFEST_PATH,
        document_sha256,
        SchemaError,
        load_json_file,
        load_manifest,
        parse_utc,
        validate_floor,
        validate_quarantine,
    )
    from paritylab.receipt_scorer import score_receipts
    from paritylab.run_frostline import proof_products
    from paritylab.scorer import score_run
else:
    from . import EXIT_INVALID
    from .adapter import adapt_harness
    from .schema import (
        DEFAULT_MANIFEST_PATH,
        document_sha256,
        SchemaError,
        load_json_file,
        load_manifest,
        parse_utc,
        validate_floor,
        validate_quarantine,
    )
    from .receipt_scorer import score_receipts
    from .run_frostline import proof_products
    from .scorer import score_run


def _emit(doc: dict, out_path: str | None) -> None:
    text = json.dumps(doc, indent=2, sort_keys=True, allow_nan=False) + "\n"
    if out_path:
        p = Path(out_path)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")
    sys.stdout.write(text)


def cmd_validate(args: argparse.Namespace) -> int:
    manifest, msha, summary = load_manifest(args.manifest, require_full_catalog=not args.allow_partial)
    result = {"ok": True, "manifest_sha256": msha, "manifest": summary}
    if args.floor:
        floor_doc, _ = load_json_file(args.floor, "floor")
        result["floor_sha256"] = document_sha256(floor_doc)
        result["floor"] = validate_floor(floor_doc, manifest, manifest_sha=msha if floor_doc.get("catalog_sha256") else None)
    if args.quarantine:
        q_doc, qsha = load_json_file(args.quarantine, "quarantine")
        result["quarantine_sha256"] = qsha
        result["quarantine"] = validate_quarantine(q_doc, manifest)
    _emit(result, args.out)
    return 0


def cmd_plan(args: argparse.Namespace) -> int:
    manifest, msha, summary = load_manifest(args.manifest, require_full_catalog=not args.allow_partial)
    probes = manifest["probes"]
    if args.dimension:
        probes = [p for p in probes if p["dimension"] == args.dimension]
    if args.probe:
        probes = [p for p in probes if p["id"] == args.probe]
    if args.pilot_only:
        probes = [p for p in probes if p["status"] == "pilot_v1"]
    doc = {
        "catalog_version": manifest["catalog_version"],
        "manifest_sha256": msha,
        "budgets": summary["budgets"],
        "selected_probe_count": len(probes),
        "selected_probes": [
            {
                "id": p["id"],
                "dimension": p["dimension"],
                "shard": p["shard"],
                "cap_s": p["cap_s"],
                "hard": p["hard"],
                "status": p["status"],
                "route_id": p["route_id"],
                "rerun_command": f"frostline parity --dimension {p['dimension']} --probe {p['id']}",
            }
            for p in probes
        ],
    }
    _emit(doc, args.out)
    return 0


def cmd_score(args: argparse.Namespace) -> int:
    if args.gate and (args.allow_partial or args.dimension is not None or args.probe is not None):
        raise SchemaError("gate_mode forbids subsets (--dimension, --probe, --allow-partial)")
    manifest, msha, _ = load_manifest(args.manifest, require_full_catalog=not args.allow_partial)
    oracle_doc, _ = load_json_file(args.oracle, "oracle")
    cand_doc, _ = load_json_file(args.candidate, "candidate")
    floor_doc, _ = (load_json_file(args.floor, "floor") if args.floor else (None, None))
    q_doc, qsha = (load_json_file(args.quarantine, "quarantine") if args.quarantine else (None, None))
    now_utc = parse_utc(args.now_utc, "--now-utc") if args.now_utc and not args.gate else None

    receipt = score_run(
        manifest,
        oracle_doc,
        cand_doc,
        manifest_sha=msha,
        floor=floor_doc,
        floor_sha=document_sha256(floor_doc) if floor_doc is not None else None,
        expected_floor_sha=args.floor_sha256,
        quarantine=q_doc,
        quarantine_sha=qsha,
        dimension_filter=args.dimension,
        probe_filter=args.probe,
        gate_mode=args.gate,
        now_utc=now_utc,
        current_release=args.release,
        oracle_root=Path(args.oracle).resolve().parent,
        candidate_root=Path(args.candidate).resolve().parent,
        require_full_catalog=not args.allow_partial,
    )
    _emit(receipt, args.out)
    return int(receipt["exit_code"])


def cmd_score_receipts(args: argparse.Namespace) -> int:
    tolerances, _ = load_json_file(args.tolerances, "receipt tolerances") if args.tolerances else ({}, None)
    result = score_receipts(Path(args.oracle), Path(args.candidate), tolerances)
    _emit(result, args.out)
    return 0


def cmd_adapt_harness(args: argparse.Namespace) -> int:
    manifest, _, _ = load_manifest(args.manifest)
    steps, _ = load_json_file(args.steps, "harness flow")
    observations, _ = load_json_file(args.observations, "observer evidence") if args.observations else ({}, None)
    doc = adapt_harness(
        Path(args.capture),
        steps,
        manifest,
        shard=args.shard,
        output_root=Path(args.out).resolve().parent,
        observations=observations,
        oracle=args.oracle,
    )
    _emit(doc, args.out)
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="paritylab", description="ParityLab catalog validator, planner, and strict scorer.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    v = sub.add_parser("validate", help="Validate manifest, wall budgets, and optional floor/quarantine schemas.")
    v.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    v.add_argument("--floor")
    v.add_argument("--quarantine")
    v.add_argument("--allow-partial", action="store_true")
    v.add_argument("--out")
    v.set_defaults(func=cmd_validate)

    pl = sub.add_parser("plan", help="Emit shard plan, wall-budget breakdown, and rerun commands.")
    pl.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    pl.add_argument("--dimension")
    pl.add_argument("--probe")
    pl.add_argument("--pilot-only", action="store_true")
    pl.add_argument("--allow-partial", action="store_true")
    pl.add_argument("--out")
    pl.set_defaults(func=cmd_plan)

    sc = sub.add_parser("score", help="Score candidate evidence against Apple oracle and sealed floor.")
    sc.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    sc.add_argument("--oracle", required=True, help="Apple oracle run JSON")
    sc.add_argument("--candidate", required=True, help="Candidate Frostline run JSON")
    sc.add_argument("--floor", help="Immutable sealed-kit floor JSON")
    sc.add_argument("--floor-sha256", help="Expected canonical floor digest from the trusted release plan")
    sc.add_argument("--quarantine", help="Quarantine ledger JSON")
    sc.add_argument("--dimension", help="Score a single dimension (forbidden in --gate mode)")
    sc.add_argument("--probe", help="Score a single probe (forbidden in --gate mode)")
    sc.add_argument("--gate", action="store_true", help="Release gate mode (refuses subsets)")
    sc.add_argument("--now-utc", help="Override UTC clock (ISO-8601) for deterministic quarantine expiry checks")
    sc.add_argument("--release", help="Current release tag for 1-release quarantine expiry checks")
    sc.add_argument("--allow-partial", action="store_true")
    sc.add_argument("--out")
    sc.set_defaults(func=cmd_score)

    rc = sub.add_parser("score-receipts", help="Compare repeated harness receipt values with the Mac oracle.")
    rc.add_argument("--oracle", required=True, help="Mac oracle directory containing as-built/ and fixed/")
    rc.add_argument("--candidate", required=True, help="Directory produced by oracle/extract_oracle.py")
    rc.add_argument("--tolerances", help="Optional absolute allowances keyed by probe, checkpoint and field")
    rc.add_argument("--out")
    rc.set_defaults(func=cmd_score_receipts)

    ad = sub.add_parser("adapt-harness", help="Convert one XCUITest harness shard into scorer evidence.")
    ad.add_argument("--manifest", default=str(DEFAULT_MANIFEST_PATH))
    ad.add_argument("--capture", required=True, help="Capture directory containing steps.jsonl")
    ad.add_argument("--steps", required=True, help="The flow used to capture this shard")
    ad.add_argument("--shard", help="Verified shard ID. Omit for an unsharded diagnostic capture.")
    ad.add_argument("--observations", help="Observer evidence keyed by harness step name")
    ad.add_argument("--oracle", action="store_true", help="Include content digests for oracle evidence")
    ad.add_argument("--out", required=True)
    ad.set_defaults(func=cmd_adapt_harness)

    pp = sub.add_parser("proof-products", help="Copy built products so `frostline test xctest` runs one flow strictly (canary proofs).")
    pp.add_argument("--products", required=True, help="The flb Products directory (one .xctestrun)")
    pp.add_argument("--flow", required=True, help="The flow, e.g. steps/landscape_keys_v1.json")
    pp.add_argument("--out", required=True, help="A new directory: the proof's products fixture")
    pp.set_defaults(func=cmd_proof_products)

    return ap


def cmd_proof_products(args: argparse.Namespace) -> int:
    out = proof_products(Path(args.products), Path(args.flow), Path(args.out))
    sys.stdout.write(json.dumps({"products": str(out), "flow": args.flow}) + "\n")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except SchemaError as exc:
        err = {"verdict": "INVALID", "exit_code": EXIT_INVALID, "error": str(exc)}
        sys.stderr.write(json.dumps(err, indent=2) + "\n")
        return EXIT_INVALID


if __name__ == "__main__":
    raise SystemExit(main())
