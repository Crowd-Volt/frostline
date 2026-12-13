"""The warm pool reaches the entry point only through the namespace frostline_core builds for it (WarmPoolCLI): every `fl.NAME`
it reads must be a key there, or the call fails at run time as an internal error (12-13: `fl._learned_forget` on a --clear-state
claim). Tests that fake the namespace cannot see a missing key; this reads both sources.
Run: python3 -m unittest canon/stack/tools/tests/test_warm_pool_namespace.py"""

import re
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parents[1]


class WarmPoolNamespace(unittest.TestCase):
    def test_every_name_the_pool_reads_is_in_its_namespace(self) -> None:
        used = set(
            re.findall(
                r"\bfl\.([A-Za-z_]\w*)", (TOOLS / "frostline_warm_pool.py").read_text()
            )
        )
        core = (TOOLS / "frostline_core.py").read_text()
        start = core.index("WarmPoolCLI(lambda: dict(")
        given = set(
            re.findall(r"\b([A-Za-z_]\w*)=", core[start : core.index("))", start)])
        )
        self.assertTrue(used, "the pool reads no fl names: the pattern is stale")
        self.assertEqual(
            sorted(used - given),
            [],
            "names the warm pool reads that its namespace does not give",
        )


if __name__ == "__main__":
    unittest.main()
