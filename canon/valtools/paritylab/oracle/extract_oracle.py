#!/usr/bin/env python3
"""Reduce ParityLabHarness captures to per-probe oracle receipts (data, no PNGs).

usage: extract_oracle.py OUT_DIR FLOW_CAPTURE_DIR...
Each FLOW_CAPTURE_DIR holds run1/, run2/, ... and each run holds paritylab/steps.jsonl (PARITY_OUT of one
single-launch flow run). Writes OUT_DIR/<probe>.json and OUT_DIR/summary.json.
"""
import glob
import json
import os
import sys


def main(out: str, flows: list[str]) -> None:
    os.makedirs(out, exist_ok=True)
    runs: dict[str, dict[int, list[dict]]] = {}
    for flow in flows:
        for run_dir in sorted(glob.glob(os.path.join(flow, "run*"))):
            n = int(os.path.basename(run_dir)[3:])
            path = os.path.join(run_dir, "paritylab", "steps.jsonl")
            if not os.path.exists(path):
                continue
            with open(path, encoding="utf-8") as stream:
                for line in stream:
                    r = json.loads(line)
                    pid = r.get("probe")
                    if not pid:
                        continue
                    step = {"step": r["step"], "do": r["do"], "ok": r["ok"], "step_ms": r.get("step_ms"),
                            "settle_ms": r.get("settle_ms")}
                    for key in ("why", "receipt", "receipt_mismatch", "tapped_chain"):
                        if key in r:
                            step[key] = r[key]
                    missing = sorted(k for k, v in (r.get("expect") or {}).items() if v is False)
                    if missing:
                        step["expect_false"] = missing
                    runs.setdefault(pid, {}).setdefault(n, []).append(step)
    summary = {}
    for pid, by_run in sorted(runs.items()):
        doc = {"probe": pid, "runs": []}
        for n, steps in sorted(by_run.items()):
            final = next((s["receipt"] for s in reversed(steps) if "receipt" in s), None)
            doc["runs"].append({
                "run": n,
                "pass": all(s["ok"] for s in steps),
                "total_step_ms": sum(s["step_ms"] or 0 for s in steps),
                "final_receipt": final,
                "steps": steps,
            })
        with open(os.path.join(out, pid + ".json"), "w", encoding="utf-8") as stream:
            json.dump(doc, stream, indent=1, sort_keys=True)
            stream.write("\n")
        summary[pid] = {"pass": [r["pass"] for r in doc["runs"]], "total_step_ms": [r["total_step_ms"] for r in doc["runs"]]}
    with open(os.path.join(out, "summary.json"), "w", encoding="utf-8") as stream:
        json.dump(summary, stream, indent=1, sort_keys=True)
        stream.write("\n")


if __name__ == "__main__":
    main(sys.argv[1], sys.argv[2:])
