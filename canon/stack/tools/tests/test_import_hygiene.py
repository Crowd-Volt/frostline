"""Importing a module of the tools leaves the process as it was: its environment, working folder, sys.path, signal handlers and
umask. A module that sets them at import leaks into every module imported after it in the same process (12-13: the core's
FROSTLINE_GATED made a later copy of the core take itself for a child, #2819); a command sets what its children inherit in its
entry point."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent.parent

# Files run only by path, whose body needs their command line (run.sh starts monitor.py with its arguments): not modules.
SCRIPTS = frozenset({"monitor"})

PROBE = r"""
import importlib, json, os, signal, sys
tools, names = sys.argv[1], json.loads(sys.argv[2])
sys.path.insert(0, tools)
sys.argv = ["frostline"]
sigs = [s for s in signal.Signals if s not in (signal.SIGKILL, signal.SIGSTOP)]


def state():
    mask = os.umask(0)
    os.umask(mask)
    return {"env": dict(os.environ), "cwd": os.getcwd(), "sys.path": sorted(set(sys.path)), "umask": mask,
            "signals": {s.name: repr(signal.getsignal(s)) for s in sigs}}


out = {}
for name in names:
    before = state()
    try:
        importlib.import_module(name)
    except BaseException as e:  # a script, not a module
        out[name] = ["import failed: %s: %s" % (type(e).__name__, str(e)[:200])]
        continue
    after = state()
    changed = []
    for what in before:
        b, a = before[what], after[what]
        if b == a:
            continue
        if isinstance(b, dict):
            changed.append("%s %s" % (what, sorted(k for k in a.keys() | b.keys() if a.get(k) != b.get(k))))
        elif isinstance(b, list):
            changed.append("%s +%s -%s" % (what, sorted(set(a) - set(b)), sorted(set(b) - set(a))))
        else:
            changed.append("%s %r -> %r" % (what, b, a))
    if changed:
        out[name] = changed
print(json.dumps(out))
"""


def modules() -> list[str]:
    names = [p.stem for p in TOOLS.glob("*.py") if p.stem not in SCRIPTS]
    names += [
        "frostline_commands." + p.stem
        for p in (TOOLS / "frostline_commands").glob("*.py")
        if p.stem != "__init__"
    ]
    return sorted(names)


class ImportHygiene(unittest.TestCase):
    def test_importing_a_module_changes_nothing_in_the_process(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            # the kit's layout (HOME/stack/tools) and nothing of the caller's environment
            env = {
                "HOME": state,
                "PATH": "/usr/bin:/bin",
                "FROSTLINE_HOME": str(TOOLS.parents[1]),
                "FROSTLINE_STATE": state,
            }
            p = subprocess.run(
                [
                    sys.executable,
                    "-I",
                    "-B",
                    "-c",
                    PROBE,
                    str(TOOLS),
                    json.dumps(modules()),
                ],
                env=env,
                cwd=state,
                capture_output=True,
                text=True,
                timeout=120,
                check=False,
            )
        self.assertEqual(p.returncode, 0, p.stderr[-4000:])
        found = json.loads(p.stdout.splitlines()[-1])
        self.assertEqual(
            found,
            {},
            "\n".join(f"{m}: {'; '.join(c)}" for m, c in sorted(found.items())),
        )


if __name__ == "__main__":
    unittest.main()
