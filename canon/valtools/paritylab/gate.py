#!/usr/bin/env python3
"""The ParityLab check: run the probes on a device, compare them with Apple's Simulator, fail when one gets worse.

  gate.py check --app ParityLab.app --device par1 --out OUT        run the gated probes, then judge them (what the PR job runs)
  gate.py score --run RUN [--floor FLOOR]                          judge a finished run_device.py run
  gate.py floor --run RUN --run RUN ... --label KIT --out FLOOR    write the floor from repeated runs of one kit

What is compared. oracle/ holds what the app reported on Apple's Simulator, three runs per probe. A field counts when all
three Mac runs gave the same value; one the Mac itself varies is noise and is never compared. A match is equality: there is
no tolerance to widen.

The floor (floor.json) is what is true today. A `gated` probe passes its steps, and every counted field matches the Mac except
its listed `gaps`. A probe is gated only when every floor run agreed about it: one that differs between runs of the same kit
cannot be a gate. `ungated` probes carry the reason. The check fails when a gated probe stops passing or a field outside its
gaps stops matching. An old gap does not fail it; a gap that closed is printed so the floor can be tightened.

A probe that regressed runs once more in a fresh app on the same device. It fails the check only if it regresses again; if not, the output says
RERUN-PASSED with its name. When more than 8 regress at once that is no noise, and they fail without a second run.

Exit codes: 0 pass, 1 a regression, 2 the check could not run.
"""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from paritylab.receipt_scorer import MISSING, classify
from paritylab.run_device import Device, Runner, StepError, load_probes, record, started
from paritylab.schema import SchemaError, load_json_file

HERE = Path(__file__).resolve().parent
FLOOR = HERE / "floor.json"
STEPS = [HERE / "steps" / name for name in ("pilot_v1.json", "wave2_v1.json", "wave3_v1.json", "wave3_p1_v1.json")]
ORACLES = [HERE / "oracle" / name for name in ("mac-ios26.5-pilot", "mac-ios26.5", "mac-ios26.5-wave3/p0", "mac-ios26.5-wave3/p1")]

RERUN_MAX = 8  # more regressions than this at once are not noise: they fail without a second run

Fields = dict[str, dict[str, Any]]  # step -> field -> value


def load_mac(oracles: list[Path] | None = None) -> dict[str, dict]:
    """Per probe: did every Mac run pass, and the values all Mac runs agree on. A probe's `fixed` recording replaces its
    `as-built` one, and the first oracle that has a probe is its oracle."""
    mac: dict[str, dict] = {}
    for oracle in ORACLES if oracles is None else oracles:
        for source in sorted((oracle / "as-built").glob("*.json")):
            if source.stem == "summary" or source.stem in mac:
                continue
            fixed = oracle / "fixed" / source.name
            document, _ = load_json_file(fixed if fixed.exists() else source, "Mac recording")
            runs = [{step["step"]: step for step in run["steps"]} for run in document["runs"]]
            if len(runs) < 2:
                raise SchemaError(f"{source.stem}: one Mac run cannot show what the Mac varies")
            fields: Fields = {}
            for step in runs[0]:
                receipts = [run.get(step, {}).get("receipt", {}) for run in runs]
                for key in receipts[0]:
                    values = [receipt.get(key, MISSING) for receipt in receipts]
                    if classify(values, values, 0) == "exact":
                        fields.setdefault(step, {})[key] = values[0]
            mac[source.stem] = {"pass": all(run["pass"] for run in document["runs"]), "fields": fields}
    if not mac:
        raise SchemaError("no Mac recordings")
    return mac


def load_run(run: Path) -> tuple[dict[str, dict], dict[str, str]]:
    """run_device.py's rows per probe, and the probes it could not drive with the reason."""
    summary, _ = load_json_file(run / "run.json", "run summary")
    probes: dict[str, dict] = {}
    for line in (run / "paritylab" / "steps.jsonl").read_text(encoding="utf-8").splitlines():
        row = json.loads(line)
        probe = probes.setdefault(row["probe"], {"steps": {}, "seconds": summary["probes"].get(row["probe"], {}).get("seconds", 0)})
        probe["steps"][row["step"]] = row
    return probes, {name: item["why"] for name, item in summary["probes"].items() if item["outcome"] == "not_driven"}


def failures(probe: dict) -> list[str]:
    return [f"{name}: {row.get('why', 'failed')}" for name, row in probe["steps"].items() if not row["ok"]]


def mismatches(mac: dict, probe: dict) -> Fields:
    """step -> field -> [device value, Mac value] for every counted field that is not the Mac's."""
    out: Fields = {}
    for step, fields in mac["fields"].items():
        receipt = probe["steps"].get(step, {}).get("receipt", {})
        for key, want in fields.items():
            have = receipt.get(key, MISSING)
            if classify([want], [have], 0) != "exact":
                out.setdefault(step, {})[key] = [None if have is MISSING else have, want]
    return out


def judge(floor: dict, mac: dict[str, dict], run: dict[str, dict]) -> dict[str, dict]:
    """Every gated probe's verdict: its regressions, and the gaps that closed."""
    out = {}
    for name, entry in floor["gated"].items():
        gaps = {step: set(keys) for step, keys in entry.get("gaps", {}).items()}
        if name not in run:
            out[name] = {"regressions": ["did not run"], "closed": [], "seconds": 0}
            continue
        wrong = mismatches(mac[name], run[name])
        bad = failures(run[name])
        for step, fields in wrong.items():
            bad += [f"{step}: {key} is {json.dumps(have)}, the Mac has {json.dumps(want)}"
                    for key, (have, want) in fields.items() if key not in gaps.get(step, set())]
        closed = [f"{step}: {key}" for step, keys in gaps.items() for key in sorted(keys) if key not in wrong.get(step, {})]
        closed = [what for what in closed if what not in entry.get("noisy", [])]  # a noisy field that matched once closed nothing
        out[name] = {"regressions": bad, "closed": closed, "seconds": run[name]["seconds"]}
    return out


def make_floor(mac: dict[str, dict], runs: list[tuple[dict, dict]], label: str, budget: float,
               left_out: dict[str, str] | None = None, first: tuple[str, ...] = ()) -> dict:
    """The floor from repeated runs of one kit. Any disagreement between the runs takes the probe out of the gate. Of the
    probes that hold, FIRST and then the quickest are gated until their time adds up to BUDGET seconds: a pull request waits
    for all of them."""
    if len(runs) < 2:
        raise SchemaError("a floor needs at least two runs of the same kit: one run cannot show what is noise")
    gated: dict[str, dict] = {}
    ungated: dict[str, str] = {}
    seconds: dict[str, float] = {}
    for name in sorted(mac):
        if name in (left_out or {}):
            ungated[name] = left_out[name]
            continue
        skipped = next((why[name] for _, why in runs if name in why), None)
        took = [run[name] for run, _ in runs if name in run]
        if skipped or len(took) < 2:
            ungated[name] = f"not driven: run_device.py has no counterpart for {skipped}" if skipped else "not in two runs"
            continue
        failed = [failures(probe) for probe in took]
        wrong = [mismatches(mac[name], probe) for probe in took]
        keys = [{(step, key) for step, fields in item.items() for key in fields} for item in wrong]
        if not mac[name]["pass"]:
            ungated[name] = "the Mac itself does not pass it"
        elif all(failed):
            ungated[name] = "known failure: " + failed[0][0][:240]
        elif any(failed):
            ungated[name] = f"differs between runs of the same kit: failed {sum(map(bool, failed))} of {len(failed)}: " + next(f for f in failed if f)[0][:200]
        else:
            # a field that matched in one run and not in another is noise: it is listed as a gap, so it is never compared
            gaps: dict[str, list[str]] = {}
            for step, key in sorted(set().union(*keys)):
                gaps.setdefault(step, []).append(key)
            gated[name] = {"fields": sum(map(len, mac[name]["fields"].values())) - len(set().union(*keys))}
            if gaps:
                gated[name]["gaps"] = gaps
            noisy = sorted(f"{step}: {key}" for step, key in set().union(*keys) - set.intersection(*keys))
            if noisy:
                gated[name]["noisy"] = noisy
            seconds[name] = statistics.median(probe["seconds"] for probe in took)
    spent = 0.0
    for name in sorted(gated, key=lambda key: (key not in first, seconds[key], key)):
        spent += seconds[name]
        if spent > budget:
            del gated[name]
            ungated[name] = f"holds, left out for time: {seconds[name]:.0f} s"
    return {"_doc": "What ParityLab matches of Apple's Simulator today. Written by gate.py floor; see gate.py for the rules.",
            "label": label, "runs": len(runs), "gated": gated, "ungated": ungated}


def drive(args: argparse.Namespace, floor: dict, mac: dict[str, dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """The gated probes on one device, and those that regressed once more in a fresh app on it: (verdicts, rerun verdicts).

    The second run is not on a second device: a hosted runner has no memory for one while its shared cache is being built."""
    runner = Runner(Device(args.device, args.frostline), args.app, ["--minutes", "30", *args.up_arg])
    with started(runner):
        record(runner, load_probes(STEPS, sorted(floor["gated"])), args.out / "run1")
        verdicts = judge(floor, mac, load_run(args.out / "run1")[0])
        again = [name for name, verdict in verdicts.items() if verdict["regressions"]]
        if not 0 < len(again) <= RERUN_MAX:
            return verdicts, {}
        print(f"again, in a fresh app: {', '.join(again)}", flush=True)
        try:
            runner.again()
            record(runner, load_probes(STEPS, again), args.out / "run2")
        except StepError as exc:
            print(f"the second run could not finish, so the first one stands: {exc}", flush=True)
            return verdicts, {}
        return verdicts, judge({**floor, "gated": {name: floor["gated"][name] for name in again}}, mac, load_run(args.out / "run2")[0])


def report(floor: dict, verdicts: dict[str, dict], reruns: dict[str, dict]) -> tuple[bool, list[str]]:
    """The verdict and its lines: regressions first."""
    lines, failed = [], []
    for name, verdict in verdicts.items():
        if not verdict["regressions"]:
            continue
        again = reruns.get(name)
        if again is not None and not again["regressions"]:
            lines.append(f"RERUN-PASSED {name}: first run: {verdict['regressions'][0][:300]}")
            continue
        failed.append(name)
        lines += [f"FAIL {name}: {why[:400]}" for why in (again or verdict)["regressions"][:6]]
    closed = [f"{name}: {what}" for name, verdict in verdicts.items() for what in verdict["closed"]]
    if closed:
        lines.append(f"{len(closed)} known gaps match the Mac now; take them out of floor.json: " + "; ".join(closed[:8]))
    fields = sum(entry["fields"] for name, entry in floor["gated"].items() if name not in failed)
    count = len(verdicts) - len(failed)
    lines.append(f"PARITYLAB {'FAIL' if failed else 'PASS'} {count} of {len(verdicts)} gated probes hold ({fields} fields in them "
                 f"equal the Mac's); {len(floor['ungated'])} probes are not gated (floor {floor['label']})")
    return not failed, lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="run the gated probes and judge them")
    check.add_argument("--app", required=True)
    check.add_argument("--device", required=True)
    check.add_argument("--out", type=Path, required=True, help="a new folder")
    check.add_argument("--floor", type=Path, default=FLOOR)
    check.add_argument("--frostline", default="frostline")
    check.add_argument("--up-arg", action="append", default=[])
    score = commands.add_parser("score", help="judge a finished run")
    score.add_argument("--run", type=Path, required=True)
    score.add_argument("--floor", type=Path, default=FLOOR)
    make = commands.add_parser("floor", help="write the floor from repeated runs of one kit")
    make.add_argument("--run", type=Path, action="append", required=True)
    make.add_argument("--label", required=True, help="the kit the runs used")
    make.add_argument("--budget", type=float, default=120, help="seconds of probes a pull request may cost, measured by the runs")
    make.add_argument("--first", action="append", default=[], metavar="PROBE", help="spend the budget on this probe before the quicker ones")
    make.add_argument("--leave-out", action="append", default=[], metavar="PROBE=WHY", help="never gate this probe, and say why")
    make.add_argument("--out", type=Path, default=FLOOR)
    args = parser.parse_args(argv)
    try:
        mac = load_mac()
        if args.command == "floor":
            left_out = dict(item.split("=", 1) for item in args.leave_out)
            unknown = (left_out.keys() | set(args.first)) - mac.keys()
            if unknown:
                raise SchemaError(f"--leave-out or --first names no probe: {sorted(unknown)}")
            floor = make_floor(mac, [load_run(run) for run in args.run], args.label, args.budget, left_out, tuple(args.first))
            args.out.write_text(json.dumps(floor, indent=1, sort_keys=True) + "\n", encoding="utf-8")
            print(f"{args.out}: {len(floor['gated'])} gated, {len(floor['ungated'])} not")
            return 0
        floor, _ = load_json_file(args.floor, "floor")
        unknown = floor["gated"].keys() - mac.keys()
        if not floor["gated"] or unknown:
            raise SchemaError(f"the floor gates nothing, or probes with no Mac recording: {sorted(unknown)}")
        reruns: dict[str, dict] = {}
        if args.command == "score":
            verdicts = judge(floor, mac, load_run(args.run)[0])
        else:
            args.out.mkdir(parents=True)
            verdicts, reruns = drive(args, floor, mac)
        passed, lines = report(floor, verdicts, reruns)
    except (OSError, SchemaError, StepError, KeyError, ValueError) as exc:
        print(f"PARITYLAB CANNOT RUN: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as stream:
            stream.write("### ParityLab against Apple's Simulator\n\n```text\n" + "\n".join(lines) + "\n```\n")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
