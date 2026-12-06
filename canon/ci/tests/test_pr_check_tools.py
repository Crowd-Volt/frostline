"""Nothing is skipped quietly: the tools the tests need come with the check or the check cannot run, and a skip whose reason
canon/ci/expected_skips.json does not list fails the check on a runner."""
import importlib.util
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

CI = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(f'{name}_under_tools_test', CI / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


PC, TOOLS = load('pr_check'), load('test_tools')


class Skips(unittest.TestCase):
    def report(self, skipped, enforce):
        out = io.StringIO()
        with redirect_stdout(out):
            rc = PC.skip_report(skipped, enforce)
        return rc, out.getvalue()

    def test_a_listed_reason_is_counted_and_passes(self):
        rc, out = self.report({('s', 't.A.test_a'): 'needs root (the privileges are real)'}, True)
        self.assertEqual(rc, 0, out)
        self.assertIn('1 x needs root', out)

    def test_an_unlisted_reason_fails_on_a_runner_and_warns_elsewhere(self):
        skipped = {('s', 't.A.test_a'): 'no Go toolchain'}
        rc, out = self.report(skipped, True)
        self.assertEqual(rc, 1)
        self.assertIn('PR-CHECK tests FAIL skips: 1 tests', out)
        self.assertIn('s: t.A.test_a: no Go toolchain', out)
        rc, out = self.report(skipped, False)
        self.assertEqual(rc, 0)
        self.assertIn('PR-CHECK WARNING 1 tests', out)

    def test_one_more_test_behind_a_listed_reason_fails_on_a_runner(self):
        reason = 'needs root and the installer\'s account'
        allowed = next(r['max'] for r in json.loads(PC.EXPECTED_SKIPS.read_text())['skips'] if r['reason'] == reason)
        skipped = {('s', f't.A.test_{n}'): reason for n in range(allowed)}
        self.assertEqual(self.report(skipped, True)[0], 0)
        skipped[('s', 't.A.test_new')] = reason
        rc, out = self.report(skipped, True)
        self.assertEqual(rc, 1)
        self.assertIn('t.A.test_new', out)
        self.assertIn(f'more than the {allowed} the list allows', out)

    def test_every_listed_reason_says_why(self):
        rows = json.loads(PC.EXPECTED_SKIPS.read_text())['skips']
        self.assertTrue(rows)
        for row in rows:
            self.assertTrue(row['reason'] and row['why'] and row['max'] > 0, row)
        for tool in ('Go toolchain', 'node', 'goru', 'clang'):   # the check or the runner has these: skipping for them is never expected
            self.assertFalse([r for r in rows if tool in r['reason']], tool)

    def test_a_skip_is_recorded_with_its_reason(self):
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / 'test_one_skip.py').write_text(
                'import unittest\nclass A(unittest.TestCase):\n    def test_a(self):\n        self.skipTest("no such tool")\n')
            env = dict(PC.os.environ, TMPDIR=tmp)
            _out, rc, rec = PC.units_process(['test_one_skip'], base=tmp, env=dict(env, FROSTLINE_PR_CHECK_BASE=tmp),
                                             result=Path(tmp) / 'r.json')
        self.assertEqual((rc, rec['skipped']), (0, [['test_one_skip.A.test_a', 'no such tool']]))


class Tools(unittest.TestCase):
    def test_a_tool_that_cannot_be_had_stops_the_check_by_name(self):
        class Gate:
            def cache_dir(self, env):
                return Path('/nowhere')

            def toolchain(self, cache):
                raise OSError('no network')
        with mock.patch.object(TOOLS, 'go_gate', return_value=Gate()), self.assertRaisesRegex(TOOLS.Missing, 'tool Go: no network'):
            TOOLS.provide({})

    def test_a_nested_check_inherits_the_tools(self):
        env = {TOOLS.PROVIDED: '1', 'PATH': '/x'}
        with mock.patch.object(TOOLS, 'go_gate', side_effect=AssertionError('fetched again')):
            self.assertIs(TOOLS.provide(env), env)


if __name__ == '__main__':
    unittest.main()
