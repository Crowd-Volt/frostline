"""Check the migration grammar against the live Python parsers."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


CATALOG = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))
IO_KINDS = {
    "in-file",
    "in-dir",
    "out-file",
    "out-dir",
    "env-file",
    "app-or-path",
    "test-bundle",
    "flow-tree",
    "deferred-out-dir",
}


def python_grammar() -> dict:
    """The live Python parsers (normal and advanced) in the catalog's shape, keyed by path."""
    with tempfile.TemporaryDirectory() as state:
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                "-c",
                "import json, catalog_grammar; print(json.dumps(catalog_grammar.collect()))",
            ],
            cwd=Path(__file__).resolve().parent,
            env={
                **os.environ,
                "PYTHONPATH": str(TOOLS),
                "FROSTLINE_HOME": str(TOOLS.parent),
                "FROSTLINE_STATE": state,
            },
            capture_output=True,
            text=True,
            check=True,
        )
    return json.loads(result.stdout)


class VerbGrammar(unittest.TestCase):
    def test_python_tree_equals_the_catalog(self) -> None:
        """Every Python subparser is an operation, and each operation's args are the parser's (the subparser names ARE the paths)."""
        live = python_grammar()
        operations = CATALOG["operations"]
        uncatalogued = set(CATALOG["uncatalogued"])
        self.assertEqual(
            sorted(set(live) - {"frostline"} - uncatalogued - set(operations)), []
        )
        for path, operation in operations.items():
            with self.subTest(path=path):
                if "cli" in operation:
                    self.assertIn(path, live)
                    self.assertEqual(
                        {**operation["cli"], "arguments": operation["args"]}, live[path]
                    )
                elif operation["impl"] == "python":
                    self.assertNotIn("args", operation)
        for path in uncatalogued:
            self.assertEqual(CATALOG["uncatalogued"][path], live[path])
        root = {**CATALOG["root"]}
        self.assertEqual(root, live["frostline"])

    def test_front_arguments_are_declared_in_the_catalog_alone(self) -> None:
        """look --compare: the Go front owns its flags. No Python spec declares one; the Python parser builds them from
        verbs.json (frostline_cliux.front_args), so it lists them and takes them"""
        sys.path.insert(0, str(TOOLS))
        import argparse
        from dataclasses import fields

        import frostline_cliux
        from frostline_commands.interactive_specs import LookArgs

        look = CATALOG["operations"]["look"]["args"]
        front = {arg["name"] for arg in look if arg.get("front")}
        self.assertEqual(
            front,
            {
                "audit",
                "compare",
                "tolerance",
                "threshold",
                "mask",
                "mask_label",
                "diff_out",
            },
        )
        self.assertEqual(front & {field.name for field in fields(LookArgs)}, set())
        parser = argparse.ArgumentParser()
        verbs = parser.add_subparsers()
        verbs.add_parser("look")
        frostline_cliux.front_args(verbs)
        parsed = parser.parse_args(
            ["look", "--mask=a", "--mask=b", "--tolerance=3", "--threshold=0.5"]
        )
        self.assertFalse(parsed.audit)
        self.assertTrue(parser.parse_args(["look", "--audit"]).audit)
        self.assertEqual(
            (parsed.mask, parsed.tolerance, parsed.threshold), (["a", "b"], 3, 0.5)
        )

    def test_a_custom_typed_argument_declares_its_reach(self) -> None:
        """REVIEW-2006b H3: only a flag, a choice or a number names nothing by itself; a custom type may name a device"""
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import argparse

        import catalog_grammar

        parser = argparse.ArgumentParser()
        custom = parser.add_argument("--to-device", type=lambda value: value)
        with self.assertRaisesRegex(ValueError, "declares its reach"):
            catalog_grammar.reach_of("x", custom)
        for number in (int, float):
            plain = parser.add_argument(f"--{number.__name__}", type=number)
            self.assertEqual(catalog_grammar.reach_of("x", plain), "none")

    def test_skill_reference_is_generated_from_the_catalog(self) -> None:
        subprocess.run(
            [sys.executable, str(TOOLS / "generate_cli_reference.py"), "--check"],
            check=True,
        )

    def test_io_kinds_and_env_boundary(self) -> None:
        grammars = [
            op.get("cli") and {"arguments": op["args"]}
            for op in CATALOG["operations"].values()
        ]
        grammars += list(CATALOG["uncatalogued"].values()) + [CATALOG["root"]]
        for grammar in grammars:
            for argument in (grammar or {}).get("arguments", []):
                if kind := argument.get("io_kind"):
                    self.assertIn(kind, IO_KINDS)
        allowlist = CATALOG["env_keep"]
        self.assertEqual(len(allowlist), len(set(allowlist)))
        self.assertNotIn("FROSTLINE_GATED", allowlist)
