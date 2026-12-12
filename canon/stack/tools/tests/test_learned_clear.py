"""canon4.27 r1: `up --clear-state` forgets the app's learned services row (canon4.19 goal 4), and only that app's."""
import ast
import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent


def _load(names):
    tree = ast.parse((HERE.parent / 'frostline_core.py').read_text())
    fns = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names]
    ns = {'os': os, 'json': json, 'time': time, 'Path': Path}
    exec(compile(ast.Module(body=fns, type_ignores=[]), 'frostline.py', 'exec'), ns)
    return ns


class LearnedClearTest(unittest.TestCase):
    def setUp(self):
        self.d = Path(scratch_dir(self.addCleanup))
        self.ns = _load({'_learned_all', '_learned_forget'})
        self.ns['AGENT_ROOT'] = self.d
        self.ns['SERVICES_LEARNED'] = self.d / 'services-learned.json'

    def tearDown(self):
        shutil.rmtree(self.d)

    def test_forget_one(self):
        # the rows the core's stop learned (hostfacts learnServices writes this file)
        (self.d / 'services-learned.json').write_text(json.dumps({'com.example.a': {'state': 'on', 'why': 'x'},
                                                                 'com.example.b': {'state': 'off'}}))
        row = self.ns['_learned_forget']('com.example.a')
        self.assertEqual(row['state'], 'on')
        self.assertEqual(sorted(self.ns['_learned_all']()), ['com.example.b'])
        self.assertIsNone(self.ns['_learned_forget']('com.example.a'))
        self.assertIsNone(self.ns['_learned_forget'](''))

    def test_no_file(self):
        self.assertIsNone(self.ns['_learned_forget']('com.example.a'))
        self.assertFalse((self.d / 'services-learned.json').exists())


if __name__ == '__main__':
    unittest.main()
