"""Every name the warm-pool module reads from the CLI is one the real entry point passes it.

The other warm-pool tests build their own CLI with their own fakes, so a name missing from frostline_core._warm_cli() passed
them and failed on a box (`internal AttributeError _member_cap_held` on a claim). Nothing here is faked.
Run: python3 -m unittest canon/stack/tools/tests/test_warm_cli_contract.py"""

from __future__ import annotations

import ast
import os
import sys
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HERE))
os.environ.setdefault("FROSTLINE_HOME", str(HERE.parent))
os.environ.setdefault("FROSTLINE_STATE", scratch_dir(prefix="fl-warmcli-"))
_argv = sys.argv
sys.argv = ["frostline"]
sys.dont_write_bytecode = True
import frostline_core as F  # noqa: E402

sys.argv = _argv


class WarmCliContract(unittest.TestCase):
    def setUp(self) -> None:
        self.tree = ast.parse((HERE / "frostline_warm_pool.py").read_text())

    def reads(self) -> list[ast.Attribute]:
        return [
            n
            for n in ast.walk(self.tree)
            if isinstance(n, ast.Attribute)
            and isinstance(n.value, ast.Name)
            and n.value.id == "fl"
        ]

    def test_the_scan_sees_every_use_of_the_cli(self) -> None:
        """`fl` is only ever read as fl.NAME: a getattr(fl, ...) or a handed-on `fl` would escape the contract below"""
        seen = {id(n.value) for n in self.reads()}
        other = [
            n.lineno
            for n in ast.walk(self.tree)
            if isinstance(n, ast.Name) and n.id == "fl" and id(n) not in seen
        ]
        self.assertEqual(other, [])

    def test_the_real_cli_has_every_name_the_warm_pool_reads(self) -> None:
        names = {n.attr for n in self.reads()}
        self.assertIn("_member_cap_held", names)
        cli = F._warm_cli()
        self.assertEqual(sorted(n for n in names if not hasattr(cli, n)), [])

    def test_a_claim_takes_the_real_member_cap_lock(self) -> None:
        self.assertIs(F._warm_cli()._member_cap_held, F._member_cap_held)


if __name__ == "__main__":
    unittest.main()
