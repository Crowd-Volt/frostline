#!/usr/bin/env python3
"""Run a kit build and record every path it reads or names outside the tree and its declared inputs.

  inputs_audit.py --inputs INPUTS.json --log LOG.jsonl [--allow DIR ...] -- COMMAND ...
  inputs_audit.py --check-kit KIT                     # the built kit carries the tree's own capabilities record

The kit build may read only the tree it runs from and the folders its inputs file names (runtime, sdk, derived, core,
cache, work, download), plus what it is told to write (--allow: the output folder) and the system's own files (Python's
library, /usr, /etc, /proc, /sys, /dev, the temporary folder). Anything else is a lab path creeping back.

Every Python process of the build is watched: a sitecustomize.py on PYTHONPATH installs an audit hook (PEP 578) in each one,
which records the paths of `open`, `os.listdir`, `os.scandir` and `os.chdir`, and every absolute path argument of a
`subprocess.Popen` (git -C, tar -C, a shell script's arguments). A Python child started with -I or -E ignores PYTHONPATH:
its start is recorded as `unwatched`. What a shell script reads by itself is not seen; tests/test_kit_inputs_inventory.py
holds those scripts to having no path defaults.

LOG gets one JSON line per path outside the allowed roots (pid, event, path). Exit: the command's status if nothing was
found, else 3, after printing the first findings.

--check-kit: every additions receipt of the built kit (derive/additions*/files/receipt.json) has the capabilities row of the
tree's own record (canon/stack/derive-spec/spec.json `ours`): the same origin, and the committed file's sha256 and size; the
bytes the kit carries for it hash the same. A kit with any other record (the old modified device-type plist f5f13a9f) is
never published. Exit 0, else 1 with one line per problem.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import site
import subprocess
import sys
import sysconfig
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
INPUT_KEYS = ("runtime", "sdk", "derived", "core", "cache", "work", "download")
SYSTEM = ("/usr", "/etc", "/proc", "/sys", "/dev", "/lib", "/bin", "/sbin", "/run/user")

HOOK = r"""
import json, os, sys
_LOG = os.environ.get("FROSTLINE_INPUTS_AUDIT_LOG")
_ROOTS = tuple(json.loads(os.environ.get("FROSTLINE_INPUTS_AUDIT_ROOTS") or "[]"))
_SEEN = set()


def _out(event, path):
    try:
        p = os.fsdecode(path) if event == "unwatched" else os.path.abspath(os.fsdecode(path))
    except (TypeError, ValueError):
        return
    if event != "unwatched" and any(p == r or p.startswith(r.rstrip("/") + "/") for r in _ROOTS) or (event, p) in _SEEN:
        return
    _SEEN.add((event, p))
    with open(_LOG, "a", opener=lambda f, fl: os.open(f, fl, 0o600), encoding="utf-8") as f:
        f.write(json.dumps({"pid": os.getpid(), "event": event, "path": p}) + "\n")


def _hook(event, args):
    if event in ("open", "os.listdir", "os.scandir", "os.chdir") and args and isinstance(args[0], (str, bytes, os.PathLike)):
        _out(event, args[0])
    elif event == "subprocess.Popen":
        argv = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
        argv = [os.fsdecode(a) for a in argv if isinstance(a, (str, bytes, os.PathLike))]
        if argv and os.path.basename(argv[0]).startswith("python") and any(a in ("-I", "-E") or (a.startswith("-") and not a.startswith("--") and ("I" in a or "E" in a)) for a in argv[1:3]):
            _out("unwatched", " ".join(argv[:3]))
        for a in argv:
            for part in a.split("="):
                if part.startswith("/"):
                    _out("subprocess.Popen", part)


if _LOG:
    sys.addaudithook(_hook)
"""


def roots(inputs: dict, allow: list[Path]) -> list[str]:
    """The paths the build may touch: the tree, the declared inputs, the allowed folders, the system's own."""
    out = [str(REPO)]
    for key in INPUT_KEYS:
        v = inputs.get(key)
        if isinstance(v, str) and v.startswith("/"):
            out.append(os.path.realpath(v))
            out.append(v)
    out += [os.path.realpath(p) for p in allow]
    out += [
        sysconfig.get_paths()[k] for k in ("stdlib", "platstdlib", "purelib", "platlib")
    ]
    out += [
        sys.base_prefix,
        sys.prefix,
        site.getusersitepackages(),
        tempfile.gettempdir(),
        *SYSTEM,
    ]
    return sorted(set(out))


CAPABILITIES = "resources/Library/Frostline/DeviceTypes/iPhone-17/capabilities.plist"


def capabilities_problems(kit: Path, repo: Path = REPO) -> list[str]:
    """Why the kit's capabilities rows are not the tree's own record: [] when every additions receipt carries it."""
    want = json.loads((repo / "canon/stack/derive-spec/spec.json").read_text())["ours"][CAPABILITIES]
    data = (repo / want["tree"]).read_bytes()
    sha, size = hashlib.sha256(data).hexdigest(), len(data)
    relative = CAPABILITIES.removeprefix("resources/")
    receipts = sorted(kit.glob("derive/additions*/files/receipt.json"))
    if not receipts:
        return [f"{kit}: no derive/additions*/files/receipt.json: not a built kit"]
    problems = []
    for r in receipts:
        name = r.relative_to(kit).as_posix()
        rows = [x for x in json.loads(r.read_text()).get("resources", []) if x.get("relative") == relative]
        if len(rows) != 1:
            problems.append(f"{name}: {len(rows)} capabilities rows, want 1")
            continue
        row = rows[0]
        if row.get("origin") != want["origin"]:
            problems.append(f"{name}: the capabilities origin is not the tree's record ({want['tree']}): {row.get('origin')!r:.90}")
        if (row.get("sha256"), row.get("size")) != (sha, size):
            problems.append(f"{name}: capabilities {row.get('sha256')} ({row.get('size')} B), the committed file is {sha} ({size} B)")
        carried = r.parent / CAPABILITIES
        if carried.exists() and hashlib.sha256(carried.read_bytes()).hexdigest() != sha:
            problems.append(f"{carried.relative_to(kit).as_posix()}: the carried bytes are not the committed file's")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check-kit", type=Path, help="check a built kit's capabilities record instead of running a build")
    ap.add_argument("--inputs", type=Path)
    ap.add_argument("--log", type=Path)
    ap.add_argument("--allow", type=Path, action="append", default=[])
    ap.add_argument("command", nargs=argparse.REMAINDER)
    a = ap.parse_args(argv)
    if a.check_kit:
        problems = capabilities_problems(a.check_kit)
        for p in problems:
            print(f"inputs audit: {p}", file=sys.stderr)
        if not problems:
            print("inputs audit: the kit carries the tree's own capabilities record")
        return 1 if problems else 0
    if a.inputs is None or a.log is None:
        ap.error("--inputs and --log are required to audit a build")
    cmd = a.command[1:] if a.command[:1] == ["--"] else a.command
    if not cmd:
        ap.error("no command after --")
    inputs = json.loads(a.inputs.read_text())
    a.log.parent.mkdir(parents=True, exist_ok=True)
    a.log.write_text("")
    with tempfile.TemporaryDirectory(prefix="fl-inputs-audit.") as t:
        (Path(t) / "sitecustomize.py").write_text(HOOK)
        allowed = roots(inputs, [*a.allow, a.log.parent, Path(t)])
        env = dict(
            os.environ,
            FROSTLINE_INPUTS_AUDIT_LOG=str(a.log.resolve()),
            FROSTLINE_INPUTS_AUDIT_ROOTS=json.dumps(allowed),
        )
        env["PYTHONPATH"] = os.pathsep.join(
            p for p in (t, os.environ.get("PYTHONPATH")) if p
        )
        rc = subprocess.run(cmd, env=env).returncode
    found = [
        json.loads(line) for line in a.log.read_text().splitlines() if line.strip()
    ]
    if not found:
        print(
            f"inputs audit: nothing outside the tree and the declared inputs (command exit {rc})"
        )
        return rc
    print(
        f"inputs audit: {len(found)} path(s) outside the tree and the declared inputs; first:",
        file=sys.stderr,
    )
    for f in found[:10]:
        print(f"  {f['event']}: {f['path']}", file=sys.stderr)
    return 3


if __name__ == "__main__":
    sys.exit(main())
