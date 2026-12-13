"""Code Mode parity: every CLI operation is a d.* method, or the catalog says why a script may not have it.

The catalog is canon/stack/tools/verbs.json. An operation with an `agent` block is a d.* method (exposure core or namespace);
every other operation is `exposure: cli-only` and carries `cli_only`, the one-line reason a script cannot call it (an installer,
credentials, the caller's scope or the jail). Adding a verb without either fails here, so the CLI and Code Mode cannot drift.
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
CATALOG = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))
OPERATIONS = CATALOG["operations"]
EXAMPLES = TOOLS / "examples/run"
ROUTES = {
    name: route
    for operation in OPERATIONS.values()
    for name, route in operation.get("routes", {}).items()
}

# the stock strings the catalog carried before each reason was written: they say nothing about why a script may not call a verb
NOT_A_REASON = frozenset(
    (
        "Use code mode for typed device operations.",
        "This route has no dedicated tool in the current MCP surface.",
        "MCP uses the code-mode surface.",
        "Runtime or local installation entry point.",
        "Use the typed d.frame methods in code mode.",
        "Use d.record in execute.",
        "Use frostline net probe to check a declared or observed backend.",
        "MCP resources and fl.artifacts use the same bounded store.",
    )
)


class CodeModeParity(unittest.TestCase):
    def test_every_operation_is_a_method_or_says_why_not(self) -> None:
        for path, operation in OPERATIONS.items():
            with self.subTest(path=path):
                if "agent" in operation:
                    self.assertIn(operation["exposure"], ("core", "namespace"))
                    self.assertNotIn(
                        "cli_only",
                        operation,
                        "a d.* method needs no cli_only reason: remove it",
                    )
                    continue
                self.assertEqual(operation["exposure"], "cli-only")
                reason = operation.get("cli_only")
                self.assertIsInstance(
                    reason,
                    str,
                    f"{path}: add a d.* method (an agent block) or a cli_only reason",
                )
                self.assertTrue(
                    reason.strip(),
                    f"{path}: add a d.* method (an agent block) or a cli_only reason",
                )
                self.assertNotIn(
                    reason, NOT_A_REASON, f"{path}: say why a script may not call it"
                )

    def test_a_route_bound_method_names_a_route(self) -> None:
        for path, operation in OPERATIONS.items():
            agent = operation.get("agent") or {}
            if "route" in agent:
                with self.subTest(path=path):
                    self.assertIn(agent["route"], ROUTES)

    def test_every_namespace_is_described(self) -> None:
        namespaces = CATALOG["code_mode"]["surface"]["namespaces"]
        used = {
            op["agent"]["path"].split(".")[0]
            for op in OPERATIONS.values()
            if op.get("exposure") == "namespace"
        }
        self.assertEqual(used, set(namespaces))


@unittest.skipUnless(
    os.environ.get("FROSTLINE_TEST_DEVICE") and shutil.which("frostline"),
    "needs a device that is up: FROSTLINE_TEST_DEVICE=NAME and the installed frostline",
)
class OnADevice(unittest.TestCase):
    """The examples that exercise each method a parity PR added, run end to end on a real device (a lab sets the device)."""

    # each example a parity PR added, and what its answer must hold
    EXAMPLES = {
        "box-reads.js": (
            "default_type",
            "release",
            "health",
            "fps",
            "unknown_capability",
        ),
    }

    def test_the_parity_examples(self) -> None:
        for name, keys in self.EXAMPLES.items():
            with self.subTest(example=name):
                done = subprocess.run(
                    [
                        "frostline",
                        "--device",
                        os.environ["FROSTLINE_TEST_DEVICE"],
                        "--json",
                        "run",
                        str(EXAMPLES / name),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                )
                out = json.loads(done.stdout.strip().splitlines()[-1])
                self.assertTrue(out.get("ok"), out)
                text = json.dumps(out)
                for key in keys:
                    self.assertIn(key, text)


if __name__ == "__main__":
    unittest.main()
