"""Check CLI Python against the locked tools and the existing debt allowances."""

import argparse
import ast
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
DOMAIN = f"{TOOLS}/frostline_domain"
DIAGRAMS = "canon/ci/core_state_diagrams.py"
SOURCES = (TOOLS, "canon/ci/cli_quality.py", DIAGRAMS)
TY_SEARCH = ("--extra-search-path", TOOLS)
STRICT_SOURCES = (
    DOMAIN,
    f"{TOOLS}/frostline_adapters",
    f"{TOOLS}/frostline_service",
    f"{TOOLS}/tests/test_core_v2_domain.py",
    f"{TOOLS}/tests/test_core_v2_machines.py",
    f"{TOOLS}/tests/test_core_v2_shadow.py",
    DIAGRAMS,
)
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


def immutable_expression(node: ast.expr) -> bool:
    if isinstance(node, (ast.Constant, ast.Name)):
        return True
    if isinstance(node, ast.Attribute):
        return immutable_expression(node.value)
    if isinstance(node, ast.Tuple):
        return all(immutable_expression(item) for item in node.elts)
    if isinstance(node, ast.BinOp) and isinstance(
        node.op, (ast.BitOr, ast.Add, ast.Sub, ast.Pow)
    ):
        return immutable_expression(node.left) and immutable_expression(node.right)
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
        return node.func.id in {
            "NewType",
            "TypeVar",
            "auto",
            "frozenset",
            "MonotonicNS",
            "index_transitions",
        } and all(
            immutable_expression(item)
            for item in (*node.args, *(keyword.value for keyword in node.keywords))
        )
    return False


PURE_IMPORTS = frozenset(
    {
        "collections",
        "dataclasses",
        "enum",
        "frostline_domain",
        "math",
        "types",
        "typing",
    }
)


def domain_violations(source: str) -> list[tuple[int, str]]:
    tree = ast.parse(source)
    findings = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Global):
            findings.append((node.lineno, "global mutation"))
        if isinstance(node, ast.Import | ast.ImportFrom):
            names = (
                (item.name for item in node.names)
                if isinstance(node, ast.Import)
                else (node.module or "",)
            )
            for name in names:
                if name.split(".", 1)[0] not in PURE_IMPORTS:
                    findings.append((node.lineno, f"non-domain import {name}"))

    scopes = [
        tree.body,
        *(node.body for node in ast.walk(tree) if isinstance(node, ast.ClassDef)),
    ]
    for body in scopes:
        for node in body:
            if isinstance(node, (ast.Assign, ast.AnnAssign)):
                targets = (
                    node.targets if isinstance(node, ast.Assign) else [node.target]
                )
                if any(not isinstance(target, ast.Name) for target in targets) or (
                    node.value is not None and not immutable_expression(node.value)
                ):
                    findings.append((node.lineno, "mutable binding"))
            elif isinstance(node, ast.FunctionDef):
                defaults = (*node.args.defaults, *node.args.kw_defaults)
                if any(
                    value is not None and not immutable_expression(value)
                    for value in defaults
                ):
                    findings.append((node.lineno, "mutable default"))
            elif not isinstance(
                node,
                (ast.ClassDef, ast.FunctionDef, ast.Import, ast.ImportFrom, ast.Pass),
            ) and not (
                isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
            ):
                findings.append((node.lineno, "dynamic binding"))
    return sorted(findings)


def mutable_domain_bindings() -> list[str]:
    return [
        f"{path.relative_to(ROOT)}:{line}: {reason}"
        for path in sorted((ROOT / DOMAIN).rglob("*.py"))
        for line, reason in domain_violations(path.read_text())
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
    base = os.environ.get("FROSTLINE_CLI_QUALITY_BASE", "origin/main")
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
    mutable = mutable_domain_bindings()
    if mutable:
        print("CLI quality FAIL: domain module has a mutable or dynamic binding")
        print("\n".join(mutable))
        return 1
    strict = diagnostics(
        ("ty", "check", "--output-format", "gitlab", "--error", "all", *TY_SEARCH),
        STRICT_SOURCES,
    )
    if strict:
        print("CLI quality FAIL: strict type diagnostics in the new service packages")
        for finding in strict:
            print(f"{finding['location']}: {finding['description']}")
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
