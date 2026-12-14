"""Check CLI Python against the locked tools and the existing debt allowances."""

import argparse
import json
import os
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASELINE = Path("canon/ci/cli_quality_baseline.json")
ENTRYPOINT = "canon/stack/tools/frostline.py"
SERVICE_CORE = "canon/stack/tools/frostline_core.py"
TOOLS = "canon/stack/tools"
SOURCES = (TOOLS, "canon/ci/cli_quality.py")
TY_SEARCH = ("--extra-search-path", TOOLS)
UV = ("uv", "run", "--locked", "--python", "3.12", "--no-python-downloads")

type Allowances = dict[str, dict[str, int]]


def diagnostics(
    command: tuple[str, ...], sources: tuple[str, ...] = SOURCES
) -> list[dict[str, object]]:
    result = subprocess.run(
        [*UV, *command, *sources], cwd=ROOT, capture_output=True, text=True
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(
            result.stderr.strip() or f"{command[0]} exited {result.returncode}"
        )
    if result.stderr:
        print(result.stderr, end="")
    findings = json.loads(result.stdout)
    if result.returncode and not findings:
        raise RuntimeError(f"{command[0]} failed without diagnostics")
    return findings


def measure() -> Allowances:
    allowances: dict[str, Counter[str]] = defaultdict(Counter)
    for command in (
        ("ruff", "check", "--no-cache", "--output-format", "json"),
        ("ruff", "format", "--check", "--no-cache", "--output-format", "json"),
    ):
        for record in diagnostics(command):
            path = Path(str(record["filename"])).relative_to(ROOT).as_posix()
            allowances[path][f"ruff:{record['code']}"] += 1
    for record in diagnostics(
        ("ty", "check", "--output-format", "gitlab", "--error-on-warning", *TY_SEARCH)
    ):
        location = record["location"]
        if not isinstance(location, dict):
            raise ValueError("ty diagnostic has no location")
        path = Path(location["path"]).as_posix()
        allowances[path][f"ty:{record['check_name']}"] += 1
    return {path: dict(counts) for path, counts in allowances.items()}


def increased(current: Allowances, previous: Allowances) -> list[str]:
    return [
        f"{path}: {rule} found {count}, allowed {previous.get(path, {}).get(rule, 0)}"
        for path, rules in sorted(current.items())
        for rule, count in sorted(rules.items())
        if count > previous.get(path, {}).get(rule, 0)
    ]


def check() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--prune",
        action="store_true",
        help="Lower allowances to reflect fixed findings.",
    )
    args = parser.parse_args()
    allowed: Allowances = json.loads((ROOT / BASELINE).read_text())
    # a release line's base, else the main pr_check was sent against (a runner's own origin/main may have moved), else origin/main
    base = (
        os.environ.get("FROSTLINE_CLI_QUALITY_BASE")
        or os.environ.get("FROSTLINE_PR_CHECK_MAIN")
        or "origin/main"
    )
    if (ROOT / ".git").exists():
        prior = subprocess.run(
            ["git", "show", f"{base}:{BASELINE.as_posix()}"],
            cwd=ROOT,
            capture_output=True,
            text=True,
        )
        if prior.returncode == 0:
            previous: Allowances = json.loads(prior.stdout)
            # Transfer the existing service code's allowance once, when the
            # comparison base still contains it in the former entry point.
            if SERVICE_CORE in allowed and SERVICE_CORE not in previous:
                if ENTRYPOINT in previous:
                    previous[SERVICE_CORE] = previous.pop(ENTRYPOINT)
            growth = increased(allowed, previous)
            if growth:
                print("CLI quality FAIL: baseline allowances increased")
                print("\n".join(growth))
                return 1
    current = measure()
    growth = increased(current, allowed)
    if growth:
        print("CLI quality FAIL: findings exceed the baseline")
        print("\n".join(growth))
        return 1
    if args.prune:
        (ROOT / BASELINE).write_text(
            json.dumps(current, indent=2, sort_keys=True) + "\n"
        )
    counts = Counter[str]()
    for rules in current.values():
        for rule, count in rules.items():
            group = rule if rule == "ruff:unformatted" else rule.split(":")[0]
            counts[group] += count
    print(
        f"CLI quality PASS: ruff={counts['ruff']} "
        f"ty={counts['ty']} unformatted={counts['ruff:unformatted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(check())
