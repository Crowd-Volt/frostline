"""Load real warm-pool functions with fake CLI state and host operations."""

from __future__ import annotations

import ast
from functools import partial
from importlib import import_module
from pathlib import Path
from typing import Any


class CLI:
    def __init__(self, namespace: dict[str, Any]) -> None:
        self.namespace = namespace

    def __getattr__(self, name: str) -> object:
        try:
            return self.namespace[name]
        except KeyError as error:
            raise AttributeError(name) from error


def _takes_the_cli(node: ast.FunctionDef) -> bool:
    """a warm-pool function that reads the CLI's names takes it first, as `fl`"""
    return bool(node.args.args) and node.args.args[0].arg == "fl"


def load(
    source: Path, names: set[str], constants: set[str], namespace: dict[str, Any]
) -> dict[str, Any]:
    for name in (
        "contextlib",
        "fcntl",
        "hashlib",
        "json",
        "math",
        "os",
        "re",
        "stat",
        "subprocess",
        "sys",
        "time",
    ):
        namespace.setdefault(name, import_module(name))
    namespace.setdefault("Path", Path)
    namespace.setdefault("SS", import_module("frostline_sessions"))
    namespace.setdefault("ERR", import_module("frostline_errors"))
    for name in ("G", "GUARD"):  # as frostline_core and frostline_warm_pool import it
        namespace.setdefault(name, import_module("frostline_guard"))
    # the member cap is test_member_devices' subject: a claim here holds no lock
    namespace.setdefault(
        "_member_cap_held", lambda _dev: import_module("contextlib").nullcontext()
    )
    namespace.setdefault("DEFAULT_UI_TIMEOUT", 300)
    # the core's word that the session's record changed: test_launch_news' subject. Here every look finds it as it is
    namespace.setdefault(
        "_session_change", lambda rev, _wait_s: import_module("time").sleep(0.01) or rev
    )
    # no `net fake` waits for the start: test_net_fakes' subject
    namespace.setdefault("_net_fakes_waiting", lambda: None)
    # the host's show of a claim's app and saved data to the standby's tree: test_mount_show's and test_warm_pool_claim's subject
    namespace.setdefault("claim_shown", lambda *_a: [])
    namespace.setdefault("show_to_tree", lambda *_a: [])
    namespace.setdefault("hide_from_tree", lambda *_a: None)
    namespace.setdefault("shown_for_its_app", lambda *_a: [])
    namespace.setdefault("__file__", str(source))
    # the way of an `up`'s secrets to the standby: test_standby_secrets' subject, and part of what every claim looks at
    names = names | {
        "_claim_asked",
        "_claim_secrets_refused",
        "_standby_secrets_drop",
        "_standby_secrets_id",
        "_standby_stop_now",
    }
    for path in (source, source.with_name("frostline_warm_pool.py")):
        tree = ast.parse(path.read_text())
        keep: list[ast.stmt] = [
            n
            for n in tree.body
            if (isinstance(n, (ast.FunctionDef, ast.ClassDef)) and n.name in names)
            or (
                isinstance(n, ast.Assign)
                and any(
                    isinstance(t, ast.Name) and t.id in constants for t in n.targets
                )
            )
        ]
        exec(
            compile(ast.Module(body=keep, type_ignores=[]), str(path), "exec"),
            namespace,
        )
        if path != source:
            cli = CLI(namespace)
            for node in keep:
                if isinstance(node, ast.FunctionDef) and _takes_the_cli(node):
                    namespace[node.name] = partial(namespace[node.name], cli)
    return namespace
