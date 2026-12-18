"""ALPHA-UPDATE.md names only options that exist: every `--flag` in it is one of `frostline update`'s, the installer's or
`wait`'s (the doc points at `wait --for cache-ready`). The 4.38 team warm-up text named `--warm-timeout` and an
/etc/frostline/update-warm-seconds file for months after the code behind them was gone.
Run: python3 canon/ci/pr_check.py --suite canon/stack/tools --only test_update_doc_flags"""

import re
import unittest
from pathlib import Path

CANON = Path(__file__).resolve().parents[3]
DOCS = (CANON / "docs/ALPHA-UPDATE.md",)
FLAG = re.compile(r"(?<![\w-])--[a-z][a-z0-9-]+")


def known_flags() -> set[str]:
    update = (CANON / "stack/tools/frostline_update.py").read_text()
    installer = (CANON / "stack/kit/install.sh").read_text()
    flags = set(re.findall(r"add_argument\(\s*'(--[a-z0-9-]+)'", update))
    flags |= set(re.findall(r"^\s+(--[a-z0-9-]+)\)", installer, re.M))
    # `frostline wait --for cache-ready`; `frostline down --all` before the install line again
    return flags | {"--for", "--all"}


class UpdateDocFlags(unittest.TestCase):
    def test_every_flag_in_the_update_doc_exists(self) -> None:
        known = known_flags()
        self.assertIn("--warm", known)
        self.assertIn("--box-slots", known)
        for doc in DOCS:
            for flag in sorted(set(FLAG.findall(doc.read_text()))):
                with self.subTest(doc=doc.name, flag=flag):
                    self.assertIn(
                        flag,
                        known,
                        f"{doc.relative_to(CANON)} names {flag}, which neither update nor the installer takes",
                    )

    def test_the_warm_wait_the_doc_names_is_updates_default(self) -> None:
        update = (CANON / "stack/tools/frostline_update.py").read_text()
        default = re.search(r"FROSTLINE_UPDATE_WARM_S', '(\d+)'", update)
        assert default is not None, (
            "frostline_update.py's warm bound moved: update this test"
        )
        for doc in DOCS:
            with self.subTest(doc=doc.name):
                text = " ".join(doc.read_text().split())
                self.assertIn(
                    f"up to {default.group(1)} seconds (`FROSTLINE_UPDATE_WARM_S`", text
                )

    def test_no_update_doc_names_a_host_file_the_code_never_reads(self) -> None:
        sources = (
            "".join(p.read_text() for p in (CANON / "stack/tools").glob("*.py"))
            + (CANON / "stack/kit/install.sh").read_text()
        )
        for doc in DOCS:
            for path in sorted(
                set(re.findall(r"/etc/frostline/[a-z0-9-]+", doc.read_text()))
            ):
                with self.subTest(doc=doc.name, path=path):
                    self.assertTrue(
                        path.rsplit("/", 1)[1] in sources,
                        f"{doc.relative_to(CANON)} names {path}, which no tool reads",
                    )


if __name__ == "__main__":
    unittest.main()
