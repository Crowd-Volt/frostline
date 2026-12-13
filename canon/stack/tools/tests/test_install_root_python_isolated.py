"""install.sh runs as root from wherever the admin ran sudo: its inline Python must not import from the current
directory (-I), and the default kit is looked for only beside the script."""

import re
import unittest
from pathlib import Path

INSTALL = (Path(__file__).resolve().parents[2] / "kit" / "install.sh").read_text()
# python3, python3.N or python, with -c, -, or nothing but flags before a pipe, heredoc or the end of the line
CALL = re.compile(r"\bpython(?:3(?:\.\d+)?)?\s+(-\S+\s+)*(-c\b|-(?=\s|$)|(?=[|<;)]|$))")


class RootPythonTest(unittest.TestCase):
    def test_every_inline_python_is_isolated(self) -> None:
        bare = []
        for number, line in enumerate(INSTALL.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for m in CALL.finditer(line):
                flags = m.group(0)
                if not re.search(r"\s-[A-Za-z]*I", flags):
                    bare.append(f"{number}: {line.strip()[:90]}")
        self.assertEqual(bare, [])

    def test_default_kit_is_only_beside_the_script(self) -> None:
        m = re.search(r"^\s*KIT=\$\(ls -t -- (.*?) 2>/dev/null", INSTALL, re.M)
        if m is None:
            self.fail("install.sh has no default kit lookup")
        self.assertEqual(m.group(1), '"$(dirname "$0")"/frostline-kit-*.tar{,.zst}')


if __name__ == "__main__":
    unittest.main()
