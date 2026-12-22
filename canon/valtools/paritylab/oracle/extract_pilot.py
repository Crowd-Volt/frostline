#!/usr/bin/env python3
"""Reduce the Mac's pilot captures to JSON: the frame and label of every ParityLab element at each step. No pictures.

usage: extract_pilot.py OUT_DIR PROFILE_DIR        (PROFILE_DIR holds run-1/, run-2/, ..., each with paritylab/steps.jsonl)

Writes OUT_DIR/<probe>.json in extract_oracle.py's layout. A step's `receipt` is run_device.tree_receipt of the Mac's own
accessibility snapshot, so the device's screen and the Mac's are reduced by the same code. Read the captures with python3 -I.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from paritylab.run_device import tree_receipt  # noqa: E402


def main(out: Path, profile: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    probes: dict[str, dict] = {}
    for folder in sorted(profile.glob("run-*")):
        number = int(folder.name.removeprefix("run-"))
        capture = folder / "paritylab"
        for line in (capture / "steps.jsonl").read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            if not row.get("probe") and not row["step"].split("-")[0].isdigit():
                raise SystemExit(f"{row['step']}: a step with no probe")
            if not row.get("probe"):
                continue
            nodes = json.loads((capture / f"{row['step']}.tree.json").read_text(encoding="utf-8"))["nodes"]
            step = {"step": row["step"], "do": row["do"], "ok": row["ok"], "step_ms": row["step_ms"], "receipt": tree_receipt(nodes)}
            runs = probes.setdefault(row["probe"], {})
            runs.setdefault(number, []).append(step)
    for probe, runs in sorted(probes.items()):
        doc = {"probe": probe, "runs": [{"run": n, "pass": all(s["ok"] for s in steps), "steps": steps} for n, steps in sorted(runs.items())]}
        (out / f"{probe}.json").write_text(json.dumps(doc, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"{len(probes)} probes")


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]))
