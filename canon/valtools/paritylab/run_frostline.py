#!/usr/bin/env python3
"""Run the implemented ParityLab probes on a Linux Frostline kit."""

from __future__ import annotations

import argparse
import json
import os
import plistlib
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from paritylab.adapter import adapt_harness, expected_receipts
from paritylab.schema import DEFAULT_MANIFEST_PATH, SchemaError, load_json_file, load_manifest
from paritylab.scorer import _verify_gate_oracle, score_probe

PILOT_FLOW = Path(__file__).resolve().parent / "steps/pilot_v1.json"
TARGET = "ParityLabHarness"


def write_json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def select_flow(flow, manifest, dimension, probe_id):
    catalog = {probe["id"]: probe for probe in manifest["probes"]}
    ids = {step["probe"] for step in flow["steps"] if step.get("probe")}
    selected = [probe for key, probe in catalog.items() if key in ids
                and (not dimension or probe["dimension"] == dimension) and (not probe_id or key == probe_id)]
    if not selected or ids - catalog.keys():
        raise SchemaError("selected flow has no implemented probes or contains an unknown probe")
    keep = {probe["id"] for probe in selected}
    return {**flow, "steps": [step for step in flow["steps"] if step.get("probe") in keep or not step.get("probe")]}, selected


def harness_target(doc, source):
    """The one enabled ParityLabHarness target of an .xctestrun, without Xcode's diagnostic injection."""
    targets = doc.get("TestConfigurations")
    if targets is None:
        matches = [doc[TARGET]] if TARGET in doc else []
    else:
        matches = [target for config in targets if config.get("IsEnabled", True)
                   for target in config.get("TestTargets", []) if target.get("BlueprintName") == TARGET]
    if len(matches) != 1:
        raise SchemaError(f"expected one enabled {TARGET} in {source}")
    target = matches[0]
    testing = target.setdefault("TestingEnvironmentVariables", {})
    # Xcode's diagnostic injection is unavailable on a derived Frostline runtime.
    if testing.get("DYLD_INSERT_LIBRARIES"):
        paths = testing["DYLD_INSERT_LIBRARIES"].split(":")
        testing["DYLD_INSERT_LIBRARIES"] = ":".join(p for p in paths if not p.endswith("/libMainThreadChecker.dylib"))
    return target


def configure_xctestrun(source, output, flow_path, capture_root):
    doc = plistlib.loads(source.read_bytes())
    harness_target(doc, source).setdefault("EnvironmentVariables", {}).update(
        PARITY_STEPS=str(flow_path), PARITY_OUT=str(capture_root), PARITY_DISPLAYHOST="1", OS_ACTIVITY_MODE="disable"
    )
    with output.open("xb") as stream:
        plistlib.dump(doc, stream)


def proof_products(products, flow_path, out):
    """A copy of PRODUCTS whose .xctestrun runs FLOW strictly, for a canary proof (`frostline test xctest OUT`).

    The flow travels inside the .xctestrun (PARITY_STEPS_JSON), so the test needs no folder shared with the host, and every
    step that is not ok fails the test (PARITY_STRICT=1), so the XCTest pass/fail counts are the verdict."""
    runs = sorted(Path(products).glob("*.xctestrun"))
    if len(runs) != 1:
        raise SchemaError(f"expected one .xctestrun in {products}")
    flow, _ = load_json_file(flow_path, "harness flow")
    out = Path(out)
    if out.exists():
        raise SchemaError(f"{out} already exists")
    doc = plistlib.loads(runs[0].read_bytes())
    harness_target(doc, runs[0]).setdefault("EnvironmentVariables", {}).update(
        PARITY_STEPS_JSON=json.dumps(flow, separators=(",", ":"), sort_keys=True), PARITY_STRICT="1",
        OS_ACTIVITY_MODE="disable",
    )
    shutil.copytree(products, out, symlinks=True)
    (out / runs[0].name).write_bytes(plistlib.dumps(doc))
    return out


def run_capture(args, flow, manifest, attempt):
    started = time.monotonic()
    attempt.mkdir()
    flow_path = attempt / "flow.json"
    write_json(flow_path, flow)
    run_id = "paritylab-" + uuid.uuid4().hex
    health = {}
    try:
        # The installed CLI stages positional products and explicit path
        # arguments separately. Put the only test spec beside its products so
        # __TESTROOT__ still resolves after staging.
        with tempfile.TemporaryDirectory(dir=attempt.parent) as scratch:
            products = Path(scratch) / "products"
            shutil.copytree(args.products, products, ignore=shutil.ignore_patterns("*.xctestrun"))
            configure_xctestrun(args.xctestrun, products / "ParityLab.xctestrun", flow_path, attempt)
            command = [
                args.frostline, "test", "xctest", str(products), "--target", TARGET, "--name", run_id,
                "--same-path", str(attempt), "--clear-state", "--language", "en-US", "--locale", "en_US",
                "--variant", args.variant, "--max-iterations", "1", "--no-progress-retries", "0",
                "--minutes", str(args.minutes), "--test-hang", str(args.test_hang), "--json",
            ]
            with (attempt / "frostline.stderr").open("w", encoding="utf-8") as err:
                result = subprocess.run(command, stdout=subprocess.PIPE, stderr=err, text=True, check=False,
                                        env={**os.environ, "OS_ACTIVITY_MODE": "disable"})
        (attempt / "frostline.stdout").write_text(result.stdout, encoding="utf-8")
        try:
            receipt = json.loads(result.stdout)
        except ValueError:
            receipt = {}
        if not isinstance(receipt, dict):
            receipt = {}
        health = {"returncode": result.returncode, "receipt": receipt}
        if result.returncode or receipt.get("ok") is not True or receipt.get("finished") is not True:
            detail = receipt.get("failure_text") or receipt.get("message") or f"exit {result.returncode}"
            kind = "runner_failure"
            if "hang" in detail.lower() or receipt.get("error") == "timeout":
                kind = "hang"
            elif receipt.get("crashed"):
                kind = "crash"
            health["error"] = f"{kind}:{detail}"
    except (OSError, ValueError, plistlib.InvalidFileException, SchemaError) as exc:
        health["error"] = f"runner_failure:{exc}"
    capture = attempt / flow["app"]
    try:
        doc = adapt_harness(capture, flow, manifest, shard=None, output_root=attempt)
        write_json(attempt / "candidate.json", doc)
        health["shards"] = doc["shards"]
    except (OSError, SchemaError) as exc:
        health["capture_error"] = str(exc)
        doc = {"probes": {}}
    health["seconds"] = round(time.monotonic() - started, 3)
    write_json(attempt / "health.json", health)
    return doc, health


def flow_reasons(probe, steps, evidence):
    """Check flow completeness independently of what the oracle happens to contain."""
    checkpoints = evidence.get("checkpoints", []) if isinstance(evidence, dict) else []
    if not isinstance(checkpoints, list) or any(not isinstance(cp, dict) for cp in checkpoints):
        return ["malformed_checkpoints"]
    expected = [step for step in steps if step.get("probe") == probe["id"] and step.get("capture", True)]
    if [cp.get("id") for cp in checkpoints] != [step["name"] for step in expected]:
        return ["checkpoint_sequence_mismatch"]
    reasons = []
    for step, cp in zip(expected, checkpoints):
        expected_channels = step.get("channels", probe["required_channels"])
        if cp.get("channels", probe["required_channels"]) != expected_channels:
            reasons.append(f"{step['name']}:checkpoint_channels_mismatch")
        receipts = cp.get("action_receipts")
        if not isinstance(receipts, dict):
            receipts = {}
        missing = [key for key in expected_receipts(step) if receipts.get(key) is not True]
        if missing:
            reasons.append(f"{step['name']}:missing_receipt:{','.join(missing)}")
        if cp.get("action_ok") is not True:
            reasons.append(f"{step['name']}:action_failed:{cp.get('why') or 'missing outcome'}")
    return reasons


def score_captures(manifest, flow, probes, reference, reference_root, candidate, candidate_root, health):
    run_errors = []
    for arm, receipt in health.items():
        run_errors.extend(f"{arm}:{receipt[key]}" for key in ("error", "capture_error") if receipt.get(key))
        run_errors.extend(f"{arm}:{item['reason']}" for item in receipt.get("shards", {}).values() if item.get("ok") is False)
    rows = []
    for probe in probes:
        ref = reference["probes"].get(probe["id"])
        cand = candidate["probes"].get(probe["id"])
        reasons = list(run_errors)
        for arm, data in (("reference", ref), ("candidate", cand)):
            reasons.extend(f"{arm}:{reason}" for reason in flow_reasons(probe, flow["steps"], data))
        score = score_probe(probe, manifest, ref, cand, oracle_root=reference_root, candidate_root=candidate_root)
        if score["reason"]:
            reasons.append(score["reason"])
        rows.append({
            "probe": probe["id"], "dimension": probe["dimension"],
            "verdict": "PASS" if score["status"] == "pass" and not reasons else "FAIL",
            "reasons": reasons, "score": score,
        })
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--products", type=Path, required=True, help="Directory containing test products")
    parser.add_argument("--xctestrun", type=Path, help="Test spec, defaults to the sole .xctestrun in --products")
    parser.add_argument("--out", type=Path, required=True, help="Fresh run directory writable by the Frostline service")
    parser.add_argument("--mode", choices=("strict", "frostline-only"), default="strict")
    parser.add_argument("--oracle", type=Path, help="Indexed Mac capture; required in strict mode")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST_PATH)
    parser.add_argument("--steps", type=Path, default=PILOT_FLOW)
    parser.add_argument("--dimension")
    parser.add_argument("--probe")
    parser.add_argument("--frostline", default="frostline")
    parser.add_argument("--variant", default="screenscale.3+viewsvc")
    parser.add_argument("--minutes", type=int, default=6)
    parser.add_argument("--test-hang", type=int, default=240)
    args = parser.parse_args(argv)
    if (args.mode == "strict") != bool(args.oracle):
        parser.error("strict mode requires --oracle and frostline-only compares two independent Frostline runs")
    try:
        return run(args)
    except (OSError, SchemaError) as exc:
        print(f"ParityLab FAIL: {exc}", file=sys.stderr)
        return 2


def run(args):
    args.products, args.out = args.products.resolve(), args.out.resolve()
    if args.out.is_relative_to(args.products):
        raise SchemaError("--out must be outside the input products")
    if args.xctestrun is None:
        matches = sorted(path for path in args.products.glob("*.xctestrun") if not path.name.startswith("._"))
        if len(matches) != 1:
            raise SchemaError("expected one .xctestrun in --products, or pass --xctestrun")
        args.xctestrun = matches[0]
    if args.xctestrun.resolve().parent != args.products:
        raise SchemaError("--xctestrun must be inside --products for test root resolution")
    args.xctestrun = args.xctestrun.resolve()
    manifest, manifest_sha, _ = load_manifest(args.manifest)
    flow, _ = load_json_file(args.steps, "harness flow")
    flow, selected = select_flow(flow, manifest, args.dimension, args.probe)
    health = {}
    if args.oracle:
        reference, _ = load_json_file(args.oracle, "Mac oracle")
        reference_root = args.oracle.resolve().parent
        if not isinstance(reference.get("probes"), dict):
            raise SchemaError("Mac oracle is missing probes")
        _verify_gate_oracle(reference, reference.get("index_sha256"), reference_root)
    args.out.mkdir()
    started = time.monotonic()
    if args.mode == "frostline-only":
        reference_root = args.out / "reference"
        reference, health["reference"] = run_capture(args, flow, manifest, reference_root)
    candidate_root = args.out / "candidate"
    candidate, health["candidate"] = run_capture(args, flow, manifest, candidate_root)
    rows = score_captures(manifest, flow, selected, reference, reference_root, candidate, candidate_root, health)
    passed = sum(row["verdict"] == "PASS" for row in rows)
    result = {
        "mode": args.mode, "verdict": "PASS" if passed == len(rows) else "FAIL",
        "manifest_sha256": manifest_sha, "variant": args.variant, "health": health, "probes": rows,
        "seconds": round(time.monotonic() - started, 3), "passed": passed, "total": len(rows),
    }
    write_json(args.out / "score.json", result)
    print(f"{'Dimension':27} {'Probe':20} Result")
    for row in rows:
        print(f"{row['dimension']:27} {row['probe']:20} {row['verdict']}")
        for reason in row["reasons"]:
            print(f"  {reason}")
    print(f"{result['verdict']}  {passed}/{len(rows)} probes in {result['seconds']:.1f}s  [{args.mode}]")
    return 0 if result["verdict"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
