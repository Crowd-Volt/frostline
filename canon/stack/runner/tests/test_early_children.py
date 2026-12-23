"""Which launch asks DisplayHost for early children (the app before DisplayHost's own initialization): never one with a device
host, with or without the services. The rule and the block that uses it are run.py's own, taken from its source."""

import ast
import types
import unittest
from pathlib import Path

RUN = Path(__file__).resolve().parents[4] / "runtime/app-runner/run.py"
KEY = "LINUX_DISPLAY_EARLY_CHILDREN"


def asks() -> types.CodeType:
    """`early_children` and every `if` of main() that puts KEY into the environment"""
    tree = ast.parse(RUN.read_text())
    rule = [
        n
        for n in tree.body
        if isinstance(n, ast.FunctionDef) and n.name == "early_children"
    ]
    sets = [
        n
        for n in ast.walk(tree)
        if isinstance(n, ast.If)
        and any(
            isinstance(s, ast.Assign) and ast.unparse(s.targets[0]) == f"env['{KEY}']"
            for s in n.body
        )
    ]
    assert len(sets) == 1, f"{len(sets)} places set {KEY}"
    return compile(ast.Module(body=rule + sets, type_ignores=[]), str(RUN), "exec")


class EarlyChildren(unittest.TestCase):
    def test_a_device_host_never_starts_the_app_itself(self) -> None:
        code = asks()
        seen = {}
        for provider in (False, True):
            for device_host in (False, True):
                names = {
                    "args": types.SimpleNamespace(
                        uis_initialization=provider, device_host=device_host
                    ),
                    "env": {},
                    "record": {},
                }
                exec(code, names)  # noqa: S102
                seen[provider, device_host] = names["env"].get(KEY)
                self.assertEqual(
                    "early_children" in names["record"], KEY in names["env"]
                )
        self.assertEqual(
            seen,
            {
                (False, False): None,
                (False, True): None,
                (True, False): "1",
                (True, True): None,
            },
        )


if __name__ == "__main__":
    unittest.main()
