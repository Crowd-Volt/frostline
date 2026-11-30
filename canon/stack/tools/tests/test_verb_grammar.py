"""Check the migration grammar against the live Python parsers."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]
VERBS = TOOLS / "verbs"


class VerbGrammar(unittest.TestCase):
    def test_export_matches_live_normal_and_advanced_parsers(self) -> None:
        with tempfile.TemporaryDirectory() as state:
            subprocess.run(
                [sys.executable, str(VERBS / "export_grammar.py"), "--check"],
                env={
                    **os.environ,
                    "FROSTLINE_HOME": str(TOOLS.parent),
                    "FROSTLINE_STATE": state,
                },
                check=True,
            )

    def test_catalog_is_generated_from_per_verb_sources(self) -> None:
        subprocess.run(
            [sys.executable, str(TOOLS / "generate_cli_reference.py"), "--check"],
            check=True,
        )

    def test_io_kinds_and_env_boundary(self) -> None:
        for path in VERBS.glob("*.json"):
            data = json.loads(path.read_text())
            if not isinstance(data, dict):
                continue
            grammars = [data.get("grammar")] + list(
                data.get("uncatalogued", {}).values()
            )
            if path.name == "root.json":
                grammars.append(data)
            for argument in (
                argument
                for grammar in grammars
                for argument in (grammar or {}).get("arguments", [])
            ):
                if kind := argument.get("io_kind"):
                    self.assertIn(
                        kind,
                        {
                            "in-file",
                            "in-dir",
                            "out-file",
                            "out-dir",
                            "env-file",
                            "app-or-path",
                            "test-bundle",
                            "flow-tree",
                            "deferred-out-dir",
                        },
                    )
        allowlist = json.loads((VERBS / "env_keep.json").read_text())
        self.assertEqual(len(allowlist), len(set(allowlist)))
        self.assertNotIn("FROSTLINE_GATED", allowlist)
