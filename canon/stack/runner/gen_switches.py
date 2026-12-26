#!/usr/bin/env python3
"""Write switches.json, the names of the run-time switches the runner (run.py) reads, for launch.py. Run it after a switch was added to or
removed from run.py: python3 canon/stack/runner/gen_switches.py"""
import ast
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
RUNNER = HERE.parents[2] / 'runtime/app-runner/run.py'


def listing(runner_path):
    return json.dumps(sorted(runner_switches(runner_path)), indent=1) + '\n'


def runner_switches(runner_path, unresolved=None):
    """The run-time switches the runner reads, from its source (ast): fl_switch('NAME', ...), fl_switch(var) inside
    `for var in ('NAME', ...)` (or `for var, x in (('NAME', ...), ...)`), and the 'FROSTLINE_CHILD_ENV_NAME' lookups of FROSTLINE_ /
    DARLING names (not DYLD_*: the caller's loader variables stay out). launch.py forwards a caller's plain NAME for each (the
    installed route gives run.py a fixed environment). `unresolved` (a list) collects fl_switch calls whose name this cannot see
    (the unit test keeps it empty).
    lab 3 v176: also the first element of every row of a module-level `<NAME>_SWITCHES = ((...), ...)` table (run.py's
    ROLLBACK_SWITCHES, which run.py reads through fl_switch in project_rollback_switches)."""
    tree = ast.parse(Path(runner_path).read_text(errors='replace'))
    names, seen = set(), set()
    for st in tree.body:   # lab 3 v176: module-level switch tables
        if isinstance(st, ast.Assign) and isinstance(st.value, (ast.Tuple, ast.List)) and \
                any(isinstance(t, ast.Name) and t.id.endswith('_SWITCHES') for t in st.targets):
            for e in st.value.elts:
                e = e.elts[0] if isinstance(e, ast.Tuple) and e.elts else e
                if isinstance(e, ast.Constant) and isinstance(e.value, str):
                    names.add(e.value)

    def is_switch(n):
        return isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == 'fl_switch' and n.args

    for loop in ast.walk(tree):
        if not isinstance(loop, ast.For) or not isinstance(loop.iter, (ast.Tuple, ast.List)):
            continue
        var = loop.target if isinstance(loop.target, ast.Name) else \
            (loop.target.elts[0] if isinstance(loop.target, ast.Tuple) and isinstance(loop.target.elts[0], ast.Name) else None)
        if var is None:
            continue
        calls = [c for st in loop.body for c in ast.walk(st) if is_switch(c) and isinstance(c.args[0], ast.Name) and c.args[0].id == var.id]
        if not calls:
            continue
        for e in loop.iter.elts:
            e = e.elts[0] if isinstance(e, ast.Tuple) and e.elts else e
            if isinstance(e, ast.Constant) and isinstance(e.value, str):
                names.add(e.value)
        seen.update(id(c) for c in calls)
    for n in ast.walk(tree):
        if is_switch(n):
            a = n.args[0]
            if isinstance(a, ast.Constant) and isinstance(a.value, str):
                names.add(a.value)
            elif id(n) not in seen and unresolved is not None:
                unresolved.append(getattr(n, 'lineno', 0))
        elif isinstance(n, ast.Constant) and isinstance(n.value, str) and n.value.startswith('FROSTLINE_CHILD_ENV_'):
            k = n.value[len('FROSTLINE_CHILD_ENV_'):]
            if k.startswith(('FROSTLINE_', 'DARLING')) and re.fullmatch(r'[A-Z][A-Z0-9_]+', k):
                names.add(k)
    return {k for k in names if re.fullmatch(r'[A-Z][A-Z0-9_]+', k)}


if __name__ == '__main__':
    (HERE / 'switches.json').write_text(listing(RUNNER))
