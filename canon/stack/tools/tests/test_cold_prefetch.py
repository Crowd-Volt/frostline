"""canon4.33 goal 3: the runner's parallel cold-cache prefetch walks its roots without following links, honours its budget and
its kill switch, and never raises."""
import ast
import os
from pathlib import Path
import stat
import tempfile
import threading
import time
import unittest

from _names import RUNNER_PY

HERE = Path(__file__).resolve()
RUNNER = next((p for p in (HERE.parents[4] / RUNNER_PY, HERE.parents[3] / 'frostline' / RUNNER_PY) if p.is_file()), None)


def load(env):
    src = RUNNER.read_text()
    fn = next(n for n in ast.parse(src).body if isinstance(n, ast.FunctionDef) and n.name == 'cold_prefetch')
    ns = {'os': os, 'stat': stat, 'threading': threading, 'time': time, 'fl_switch': lambda n, d='1': env.get(n, d)}
    exec(compile(ast.Module(body=[fn], type_ignores=[]), str(RUNNER), 'exec'), ns)
    return ns['cold_prefetch']


def finish(s):
    for _ in range(200):
        if s['seconds'] is not None:
            return s
        time.sleep(0.02)
    raise AssertionError('prefetch did not finish')


@unittest.skipIf(RUNNER is None, 'runner source not present')
class ColdPrefetchTest(unittest.TestCase):
    def tree(self, d):
        for i in range(5):
            (Path(d) / ('a%d' % i) / 'b').mkdir(parents=True)
            (Path(d) / ('a%d' % i) / 'b' / 'f').write_bytes(b'x' * 100)
        os.symlink('/', Path(d) / 'loop')   # never followed

    def test_walks_and_advises(self):
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            s = finish(load({})([(d, True), (d + '/missing', False)]))
            self.assertEqual(s['entries'], 16)
            self.assertEqual(s['dirs'], 11)
            self.assertEqual(s['advised_bytes'], 500)
            self.assertEqual(s['errors'], 1)
            self.assertFalse(s['truncated'])

    def test_budget_and_switch(self):
        with tempfile.TemporaryDirectory() as d:
            self.tree(d)
            s = finish(load({})([(d, True)], max_entries=3, max_advise=150))
            self.assertTrue(s['truncated'])
            self.assertLessEqual(s['advised_bytes'], 150)
            self.assertTrue(load({'FROSTLINE_COLD_PREFETCH': '0'})([(d, False)])['off'])


if __name__ == '__main__':
    unittest.main()
