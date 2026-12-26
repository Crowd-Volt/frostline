"""install.sh runs the incoming kit's cache prune before an update's disk check and again once the retired kits are gone.
Run: python3 -m unittest canon/stack/tools/tests/test_install_prune_caches.py"""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit/install.sh").read_text()
FUNCTION = re.search(
    r"^run_cache_prune\(\) \{.*?^\}\nprune_shared_caches\(\) \{.*?^\}\n",
    INSTALL,
    re.S | re.M,
)


class PruneSharedCaches(unittest.TestCase):
    def run_it(self, tool: str, packed: bool = False) -> str:
        assert FUNCTION is not None
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            (root / "store.a").mkdir()
            kit = root / "kit"
            (kit / "stack/tools").mkdir(parents=True)
            (kit / "stack/tools/frostline_store.py").write_text(tool)
            target = str(kit)
            if packed:
                target = str(root / "kit.tar")
                subprocess.run(
                    ["tar", "-cf", target, "-C", str(kit), "./stack"], check=True
                )
            script = (
                FUNCTION.group(0)
                .replace("/run/frostline-prune.XXXXXX", f"{root}/prune.XXXXXX")
                .replace("/etc/frostline/store", f"{root}/pointer")
            )
            (root / "pointer").write_text(f"{root}/store\n")
            done = subprocess.run(
                [
                    "bash",
                    "-c",
                    'set -eu; log(){ echo "log $*"; }; ok(){ echo "ok $*"; }; warn(){ echo "warn $*"; }\n'
                    + script
                    + 'PREFIX=/p KITS=/p-kits ACCOUNT=me STATE=/s; prune_shared_caches "$1"',
                    "_",
                    target,
                ],
                capture_output=True,
                text=True,
                check=True,
            )
            self.assertEqual(list(root.glob("prune.*")), [])
            return done.stdout

    def test_it_says_what_went(self) -> None:
        tool = 'def prune_published(): pass\nimport sys\nassert sys.argv[1] == "prune"\nprint(\'{"count": 2, "gb": 6.1}\')\n'
        for packed in (False, True):
            self.assertIn(
                "ok shared caches 2 no installed kit or running device uses removed, 6.1 GB",
                self.run_it(tool, packed),
            )

    def test_it_names_the_views_among_them(self) -> None:
        for removed, said in (
            (["a"], "5.2 GB (1 of them a view)"),
            (["a", "b"], "5.2 GB (2 of them views)"),
            ([], "5.2 GB"),
        ):
            accounts = [
                {"removed": ["c"], "views": {"removed": removed}},
                {"removed": []},
            ]
            answer = json.dumps({"count": 3, "gb": 5.2, "accounts": accounts})
            out = self.run_it(f"def prune_published(): pass\nprint({answer!r})\n")
            self.assertTrue(out.rstrip().endswith(f"removed, {said}"), out)

    def test_a_failure_never_stops_the_install(self) -> None:
        self.assertIn(
            "warn shared caches",
            self.run_it("def prune_published(): pass\nraise SystemExit(3)\n"),
        )

    def test_a_kit_from_before_prune_is_not_run(self) -> None:
        self.assertEqual(self.run_it("raise SystemExit(3)\n"), "")

    def test_it_runs_before_the_disk_check_and_after_the_retired_kits_go(self) -> None:
        first = INSTALL.index('then prune_shared_caches "$KIT"; fi')
        self.assertLess(first, INSTALL.index("free_gb=$(df --output=avail"))
        self.assertIn(
            '  prune_retired_kits "$keep"\n  prune_shared_caches',
            INSTALL,
        )


if __name__ == "__main__":
    unittest.main()
