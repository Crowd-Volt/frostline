"""A device tree cannot ask who its account is where the answer comes over a socket in /run (systemd-homed, LDAP, Active Directory): the tree
sees none of them (frostline_nsd.show_tree_places), and the runner has no HOME. Nothing the runner loads may end for want of the answer."""
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from _names import RUNNER_PY  # noqa: E402

ROOT = Path(__file__).resolve().parents[4]
RUNNER = ROOT / RUNNER_PY
LOAD = """
import importlib.util, pwd, sys
def nobody(*_): raise KeyError("uid not found")
pwd.getpwuid = pwd.getpwnam = nobody
spec = importlib.util.spec_from_file_location("m", sys.argv[1]); m = importlib.util.module_from_spec(spec); sys.modules["m"] = m
spec.loader.exec_module(m)
"""


class AccountUnknown(unittest.TestCase):
    def test_the_runner_and_what_it_loads_do_not_need_a_home(self):
        # the files run.py loads by path: load(NAME, INFRA|SRC|source_root / 'FILE')
        loaded = set(re.findall(r"\bload\('[a-z_]+', (?:INFRA|SRC|source_root) / '([^']+)'\)", RUNNER.read_text()))
        self.assertIn('arm-cpu-query/workspace.py', loaded)
        files = [RUNNER, *(ROOT / 'runtime' / name for name in sorted(loaded))]
        with tempfile.TemporaryDirectory() as cwd:
            jobs = [(f, subprocess.Popen([sys.executable, '-B', '-c', LOAD, str(f)], env={'PATH': '/usr/bin:/bin', 'LANG': 'C'}, cwd=cwd,
                                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)) for f in files]
            for f, p in jobs:
                with self.subTest(file=str(f.relative_to(ROOT))):
                    err = p.communicate(timeout=60)[1]
                    self.assertEqual(p.returncode, 0, err[-600:])

    def test_no_file_of_the_runtime_ends_for_want_of_a_home(self):
        """The runner loads more files than its own text names, some of them late in a start. Path's expanduser raises without a home and
        os.path's does not."""
        asks = [str(f.relative_to(ROOT)) for f in sorted((ROOT / 'runtime').rglob('*.py'))
                if re.search(r"\.expanduser\(\)|\bPath\.home\(|\bpwd\.getpwuid\(os\.", f.read_text())]
        self.assertEqual(asks, [])


if __name__ == '__main__':
    unittest.main()
