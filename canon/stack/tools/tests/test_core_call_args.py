"""Every Python call into frostline-core names only arguments the core's verb takes (density-6 PR 3, lab 8 2026-12-14).

The core decodes a call's arguments strictly (schema/codec.go refuses any name its verb does not declare), and a Python
caller that treats a refusal as "no answer" fails open in silence: `up` sent `_admit` a `for` the verb names `for_device`,
was refused on every call, and admitted every device of a burst. So this walks every `core_call(VERB, ARGS)` in the stack and
every argument name that can reach ARGS, and checks each against the catalog (verbs.json `operations.VERB.args`, from
which the Go schema is generated). Then it drives each caller with the core replaced by the same check.

What reaches ARGS, read from the source:
  - the string keys of dict literals and the keyword names of dict(...) in the ARGS expression, and NAME["key"] = ... on a
    name ARGS is built from;
  - when ARGS is a name its function fills from its own **KWARGS: the keyword names at every call of that function in the
    module, the keys of **{...} literals there, and, for **NAME, the keys of every dict literal bound to NAME in the module.
A name the walker cannot resolve fails the test: extend the walker, never skip the call.
"""

import ast
import json
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

from _scratch import scratch_dir

TOOLS = Path(__file__).resolve().parents[1]
STACK = TOOLS.parent
sys.path.insert(0, str(TOOLS))
os.environ.setdefault("FROSTLINE_HOME", str(STACK))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-corecall-"))

OPERATIONS = json.loads((TOOLS / "verbs.json").read_text())["operations"]


def catalog_args(verb: str) -> frozenset[str]:
    return frozenset(a["name"] for a in OPERATIONS[verb]["args"] if a["name"] != "help")


def check(test: unittest.TestCase, verb: str, args: dict) -> None:
    test.assertIn(verb, OPERATIONS, f"core_call({verb!r}): no such verb in the catalog")
    test.assertEqual(
        OPERATIONS[verb]["impl"],
        "go",
        f"core_call({verb!r}): the core does not serve it",
    )
    unknown = set(args) - catalog_args(verb)
    test.assertFalse(
        unknown,
        f"core_call({verb!r}) sends {sorted(unknown)}; the verb takes {sorted(catalog_args(verb))}",
    )


def _keys_of(node: ast.AST) -> set[str] | None:
    """the string keys a dict expression can carry; None when one of its parts is not a literal"""
    if isinstance(node, ast.Dict):
        out: set[str] = set()
        for k, v in zip(node.keys, node.values, strict=True):
            if k is None:  # **x inside the literal
                sub = _keys_of(v)
                if sub is None:
                    return None
                out |= sub
            elif isinstance(k, ast.Constant) and isinstance(k.value, str):
                out.add(k.value)
            else:
                return None
        return out
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Name)
        and node.func.id == "dict"
    ):
        out = {kw.arg for kw in node.keywords if kw.arg}
        for part in [*node.args, *(kw.value for kw in node.keywords if kw.arg is None)]:
            sub = _keys_of(part)
            if sub is None:
                return None
            out |= sub
        return out
    if isinstance(node, ast.IfExp):
        a, b = _keys_of(node.body), _keys_of(node.orelse)
        return None if a is None or b is None else a | b
    if isinstance(node, ast.BoolOp):
        out = set()
        for v in node.values:
            sub = _keys_of(v)
            if sub is None:
                return None
            out |= sub
        return out
    return None


class _Module:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.tree = ast.parse(path.read_text(), str(path))
        self.parents: dict[ast.AST, ast.AST] = {}
        for parent in ast.walk(self.tree):
            for child in ast.iter_child_nodes(parent):
                self.parents[child] = parent

    def function_of(self, node: ast.AST) -> ast.FunctionDef | None:
        while node in self.parents:
            node = self.parents[node]
            if isinstance(node, ast.FunctionDef):
                return node
        return None

    def bound_dicts(self, name: str, scope: ast.AST) -> list[ast.AST]:
        """every value assigned to NAME in SCOPE (the module: every function of it)"""
        out = []
        for n in ast.walk(scope):
            if isinstance(n, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in n.targets
            ):
                out.append(n.value)
            elif (
                isinstance(n, ast.AnnAssign)
                and isinstance(n.target, ast.Name)
                and n.target.id == name
                and n.value
            ):
                out.append(n.value)
        return out

    def name_keys(self, name: str, scope: ast.AST) -> set[str] | None:
        """the keys a dict bound to NAME in SCOPE carries; None when NAME is bound to something not read as a literal"""
        values = self.bound_dicts(name, scope)
        if not values:
            return None
        out: set[str] = set()
        for v in values:
            sub = _keys_of(v)
            if sub is None:
                return None
            out |= sub
        for n in ast.walk(scope):  # NAME["key"] = ...
            if isinstance(n, ast.Assign):
                for t in n.targets:
                    if (
                        isinstance(t, ast.Subscript)
                        and isinstance(t.value, ast.Name)
                        and t.value.id == name
                    ):
                        if not (
                            isinstance(t.slice, ast.Constant)
                            and isinstance(t.slice.value, str)
                        ):
                            return None
                        out.add(t.slice.value)
        return out

    def forwarded(self, fn: ast.FunctionDef) -> set[str] | None:
        """the keyword names every call of FN in this module passes into its **KWARGS"""
        out: set[str] = set()
        for n in ast.walk(self.tree):
            if not (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Name)
                and n.func.id == fn.name
            ):
                continue
            for kw in n.keywords:
                if kw.arg is not None:
                    out.add(kw.arg)
                    continue
                sub = _keys_of(kw.value)
                if sub is None and isinstance(kw.value, ast.Name):
                    sub = self.name_keys(kw.value.id, self.tree)
                if sub is None:
                    return None
                out |= sub
        return out

    def args_keys(self, call: ast.Call) -> set[str] | None:
        """every argument name that can reach the ARGS of this core_call; None: not resolved"""
        expr = call.args[1]
        keys = _keys_of(expr)
        if keys is not None:
            return keys
        fn = self.function_of(call)
        if not (isinstance(expr, ast.Name) and fn is not None):
            return None
        keys = self.name_keys(expr.id, fn)
        if keys is None:
            return None
        for n in ast.walk(
            fn
        ):  # NAME.update({... for k in KWARGS.items()}): the function's **KWARGS reach it
            if (
                isinstance(n, ast.Call)
                and isinstance(n.func, ast.Attribute)
                and n.func.attr == "update"
                and isinstance(n.func.value, ast.Name)
                and n.func.value.id == expr.id
            ):
                if fn.args.kwarg is None or fn.args.kwarg.arg not in {
                    x.id for x in ast.walk(n) if isinstance(x, ast.Name)
                }:
                    return None
                more = self.forwarded(fn)
                if more is None:
                    return None
                keys |= more
        # a positional parameter put under a key: NAME["device"] = device is read above; the parameters are its values
        return keys


def core_calls() -> list[tuple[_Module, ast.Call]]:
    out = []
    for path in sorted(STACK.rglob("*.py")):
        if "tests" in path.relative_to(
            STACK
        ).parts or "core_call(" not in path.read_text(errors="replace"):
            continue
        mod = _Module(path)
        for n in ast.walk(mod.tree):
            if isinstance(n, ast.Call):
                f = n.func
                name = (
                    f.attr
                    if isinstance(f, ast.Attribute)
                    else f.id
                    if isinstance(f, ast.Name)
                    else None
                )
                if name == "core_call":
                    out.append((mod, n))
    return out


class EveryCoreCallNamesTheVerbsArguments(unittest.TestCase):
    def test_every_core_call_in_the_stack_sends_only_its_verbs_arguments(self) -> None:
        sites = core_calls()
        self.assertGreaterEqual(len(sites), 3)  # _admit, _session, _ps on 2026-12-14
        verbs = set()
        for mod, call in sites:
            where = f"{mod.path.relative_to(STACK)}:{call.lineno}"
            with self.subTest(where):
                verb = call.args[0]
                if not (isinstance(verb, ast.Constant) and isinstance(verb.value, str)):
                    self.fail(f"{where}: the verb is not a literal")
                keys = mod.args_keys(call)
                self.assertIsNotNone(
                    keys,
                    f"{where}: the arguments are not read from the source; extend the walker",
                )
                check(self, verb.value, dict.fromkeys(keys or ()))
                verbs.add(verb.value)
        self.assertEqual(
            verbs,
            set(DRIVEN),
            "a new verb is called from Python: drive it in CallersDrivenThroughTheCheck",
        )

    def test_the_walker_sees_a_misnamed_argument(self) -> None:
        """red before: the 2026-12-14 _admit call, as it was"""
        src = (
            "def _admit(app=None, hold=False):\n"
            "    args = dict({'for': DEVICE, **({'hold': True} if hold else {})}, **({'bundle': 1, 'build': 2} if app else {}))\n"
            "    return CC.core_call('_admit', args, 'the load reader', 'admit')\n"
        )
        mod = _Module.__new__(_Module)
        mod.path, mod.tree = Path("x.py"), ast.parse(src)
        mod.parents = {
            c: p for p in ast.walk(mod.tree) for c in ast.iter_child_nodes(p)
        }
        call = next(
            n
            for n in ast.walk(mod.tree)
            if isinstance(n, ast.Call) and getattr(n.func, "attr", "") == "core_call"
        )
        self.assertEqual(mod.args_keys(call), {"for", "hold", "bundle", "build"})
        with self.assertRaises(AssertionError):
            check(self, "_admit", dict.fromkeys(mod.args_keys(call) or ()))


DRIVEN = ("_admit", "_session", "_ps")


class CallersDrivenThroughTheCheck(unittest.TestCase):
    """each Python caller run with the core replaced by the catalog check (what the source walk cannot see: values)"""

    def setUp(self) -> None:
        import frostline_corecall as CC

        self.sent: list[str] = []

        def core(verb: str, args: dict, _store: str, _what: str, *_wait: float) -> dict:
            check(self, verb, args)
            self.sent.append(
                verb if verb != "_session" else "_session:" + args["action"]
            )
            return {
                "ok": True,
                "admit": True,
                "doc": {},
                "wrote": True,
                "runs": [],
                "apps": {},
                "sessions": [],
            }

        patch = mock.patch.object(CC, "core_call", core)
        patch.start()
        self.addCleanup(patch.stop)

    def test_the_session_store(self) -> None:
        import frostline_sessions as SS

        SS.read("d1")
        SS.write("d1", {"state": "booting"})
        SS.merge(
            "d1", {"id": "s1", "state": "ready"}, ["state"], expect={"state": "booting"}
        )
        SS.supervisor_merge("d1", "s1", {"state": "ready"})
        SS.list_all(live=True)
        SS.run_session("r1")
        SS.recent_runs(5)
        SS.app_records()
        SS.run_copies()
        SS.app_launch_write("e1", {"k": 1})
        SS.boot_write("r1", {"k": 1})
        self.assertEqual(
            self.sent,
            [
                "_session:" + a
                for a in (
                    "get",
                    "put",
                    "merge",
                    "merge",
                    "live",
                    "run-get",
                    "run-recent",
                    "app-list",
                    "run-copies",
                    "app-launch-put",
                    "boot-put",
                )
            ],
        )

    def test_the_process_query(self) -> None:
        import frostline_sessions as SS

        SS.ps()
        self.assertEqual(self.sent, ["_ps"])

    def test_admission(self) -> None:
        import frostline_core as FL

        with (
            mock.patch.object(FL, "DEVICE", "d1"),
            mock.patch.object(FL.FC, "team_box", lambda unreadable=True: False),
        ):
            FL._admit({"bundle_id": "b", "receipt_sha256": "a" * 64}, hold=True)
        self.assertEqual(self.sent, ["_admit"])


if __name__ == "__main__":
    unittest.main()
