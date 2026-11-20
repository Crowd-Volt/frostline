"""canon4.35.3: darlingserver starts with a raised soft RLIMIT_NOFILE (run.py darlingserver_nofile / darlingserver_nofile_argv),
the soft limit only, capped at the hard limit; DARLINGSERVER_NOFILE=<n> sets it, 0 keeps the inherited limit. The two functions
are taken from the runner's source (importing the runner itself needs the lab tree), and the prlimit form is run for real."""
import ast
import resource
import shutil
import subprocess
import unittest
from pathlib import Path
from _names import RUNNER_PY

STACK = Path(__file__).resolve().parents[2]
CANDIDATES = (STACK / 'runner/run.py',   # the generated runner (lab, kit)
              STACK.parents[1] / RUNNER_PY)   # its source in the repo
RUNNER = next((p for p in CANDIDATES if p.is_file()), None)
NAMES = ('DARLINGSERVER_NOFILE_DEFAULT', 'darlingserver_nofile', 'darlingserver_nofile_argv')
LIMITS = ['taskset', '-c', '4,5', 'prlimit', '--as=12884901888', '--', 'nice', '-n', '10']


def load():
    tree = ast.parse(RUNNER.read_text())
    keep = [n for n in tree.body if (isinstance(n, ast.FunctionDef) and n.name in NAMES)
            or (isinstance(n, ast.Assign) and any(getattr(t, 'id', None) in NAMES for t in n.targets))]
    ns = {}
    exec(compile(ast.Module(body=keep, type_ignores=[]), str(RUNNER), 'exec'), ns)
    assert all(k in ns for k in NAMES), [k for k in NAMES if k not in ns]
    return ns


@unittest.skipIf(RUNNER is None, 'no runner source')
class DarlingserverNofile(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.ns = load()
        cls.soft, cls.hard = resource.getrlimit(resource.RLIMIT_NOFILE)

    def cap(self, n):
        return n if self.hard == resource.RLIM_INFINITY else min(n, self.hard)

    def test_default_is_65536_capped(self):
        rec = self.ns['darlingserver_nofile']('')
        self.assertEqual(self.ns['DARLINGSERVER_NOFILE_DEFAULT'], 65536)
        self.assertEqual(rec['soft'], self.cap(65536))
        self.assertEqual(rec['inherited_soft'], self.soft)

    def test_zero_keeps_inherited(self):
        rec = self.ns['darlingserver_nofile']('0')
        self.assertIsNone(rec['soft'])
        self.assertIn('inherited', rec['why'])

    def test_explicit_value_and_cap(self):
        self.assertEqual(self.ns['darlingserver_nofile']('8192')['soft'], self.cap(8192))
        if self.hard != resource.RLIM_INFINITY:
            self.assertEqual(self.ns['darlingserver_nofile'](str(self.hard * 4))['soft'], self.hard)

    def test_bad_values_refuse(self):
        for bad in ('-1', 'lots', '1.5'):
            with self.assertRaises(SystemExit):
                self.ns['darlingserver_nofile'](bad)

    def test_argv_inserts_soft_only_after_prlimit(self):
        argv = LIMITS + ['/core/darlingserver', '--unprivileged-prefix', '/p']
        out = self.ns['darlingserver_nofile_argv'](argv, 65536)
        self.assertEqual(out[:5], ['taskset', '-c', '4,5', 'prlimit', '--nofile=65536:'])
        self.assertEqual(out[5:], argv[4:])
        self.assertEqual(argv, LIMITS + ['/core/darlingserver', '--unprivileged-prefix', '/p'])   # not modified in place

    @unittest.skipIf(shutil.which('prlimit') is None, 'no prlimit')
    def test_prlimit_raises_soft_keeps_hard(self):
        want = self.ns['darlingserver_nofile']('')['soft']
        argv = self.ns['darlingserver_nofile_argv'](['prlimit', '--'], want)
        out = subprocess.run(argv + ['sh', '-c', 'ulimit -Sn; ulimit -Hn'], stdout=subprocess.PIPE, check=True, text=True).stdout.split()
        self.assertEqual(int(out[0]), want)
        self.assertEqual(out[1], 'unlimited' if self.hard == resource.RLIM_INFINITY else str(self.hard))


if __name__ == '__main__':
    unittest.main()
