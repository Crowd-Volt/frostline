"""The kit's core record names no build lab folder, and every field a launch reads survives (make_kit412)."""
import ast
import json
import re
import unittest
from pathlib import Path

BUILDER = Path(__file__).resolve().parents[2] / 'stack/kit/make_kit412.py'
LAB = 'ios-linux-' + 'lab'   # joined at run time: this file is exported and must not carry the lab's folder name
HOME = '/home/builder/work/' + LAB
RUN = '/run/' + LAB + '-1000'


def portable():
    # The builder stages a kit at import time, so only this function is loaded.
    tree = ast.parse(BUILDER.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'portable_core_record']
    scope = {'re': re}
    exec(compile(tree, str(BUILDER), 'exec'), scope)
    return scope['portable_core_record']


class PortableCoreRecord(unittest.TestCase):
    record = {
        'kind': 'fastloop-diagnostic-incremental-core', 'passed': True, 'capabilities': ['live-time-page'],
        'diagnostic_receipt': 'a' * 64,
        'inputs': {'patches': [{'path': HOME + '/arm-workqueue/0001.patch'}]},
        'build': {'artifacts': {'bin/mldr': {'path': RUN + '/core/mldr', 'sha256': 'b' * 64}}},
        'steps': [{'argv': [HOME + '/native-build/tools/clang', '-I' + HOME + '/include', RUN + '/darling/src'],
                   'stderr': '/Users/builder/darling: ' + HOME + '/x'}],
        RUN + '/key': {'/home/builder/other': None, 'ci': '/home/runner/work'},
    }

    def test_lab_folders_become_tokens_in_keys_and_values(self):
        out = portable()(self.record)
        self.assertEqual(out['steps'][0]['argv'],
                         ['<NATIVE_BUILD>/tools/clang', '-I<LAB_WORK>/include', '<BUILD_RUN>/darling/src'])
        self.assertEqual(out['steps'][0]['stderr'], '<BUILD_HOME>/darling: <LAB_WORK>/x')
        self.assertEqual(out['<BUILD_RUN>/key'], {'<BUILD_HOME>/other': None, 'ci': '/home/runner/work'})
        self.assertEqual(out['build']['artifacts']['bin/mldr']['path'], '<BUILD_RUN>/core/mldr')
        rest = {k: v for k, v in out.items() if k != 'inputs'}
        self.assertNotIn(LAB, json.dumps(rest))
        self.assertNotIn('/home/builder', json.dumps(rest))

    def test_what_a_launch_reads_is_unchanged(self):
        out = portable()(self.record)
        for key in ('kind', 'passed', 'capabilities', 'diagnostic_receipt', 'inputs'):
            self.assertEqual(out[key], self.record[key], key)
        self.assertEqual(list(out['build']['artifacts']), ['bin/mldr'])
        self.assertEqual(out['build']['artifacts']['bin/mldr']['sha256'], 'b' * 64)

    def test_two_keys_that_would_become_one_are_refused(self):
        with self.assertRaises(AssertionError):
            portable()({RUN + '/a': 1, '<BUILD_RUN>/a': 2})

    def test_both_templates_go_through_it(self):
        text = BUILDER.read_text()
        for name in ('core.template.json', 'fastloop-build-receipt.template.json'):
            line = text[text.index("put('core/%s'" % name):]
            self.assertIn('portable_core_record(', line[:200], name)


if __name__ == '__main__':
    unittest.main()
