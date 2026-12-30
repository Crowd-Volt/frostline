"""lab 2 C173 (t63, ported to canon 4.34 and extended in t64): frostline test --max-tests-per-session: the session chunks (fixed N
and auto sizing) and the relaunch rules inside a split run (class skip, no-progress retries, drop)."""
import argparse
import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path

from _scratch import scratch_dir

HERE = Path(__file__).resolve().parent.parent
os.environ.setdefault('FROSTLINE_HOME', str(HERE.parent))   # as the other CLI tests (a buildkit/CI copy has no installed kit)
os.environ.setdefault('FROSTLINE_STATE', scratch_dir(prefix='fl-sessions-'))
spec = importlib.util.spec_from_file_location('fl', HERE / 'frostline_core.py')
fl = importlib.util.module_from_spec(spec)
sys.argv = ['frostline']
spec.loader.exec_module(fl)
import frostline_test as ft  # noqa: E402


class FakeFT:
    def __init__(self, tests, swift_testing=False):
        self.tests, self.swift_testing = tests, swift_testing

    def list_tests(self, xr: Path, target: str | None, named: list[str] | None = None) -> dict[str, object]:
        return {'selected': list(self.tests), 'swift_testing': self.swift_testing}


def plan(want, tests, minutes=60, swift_testing=False):
    a = argparse.Namespace(max_tests_per_session=want, target_name=None, minutes=minutes)
    return fl._test_session_plan(a, FakeFT(tests, swift_testing), Path('x.xctestrun'), {}, None, lambda m: None)


class Sessions(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.skip = Path(self.d.name) / 'skip.txt'
        self.skip.write_text('')

    def tearDown(self):
        self.d.cleanup()

    def test_unset_is_one_session(self):
        self.assertIsNone(plan(None, ['A/t1']))

    def test_fixed_chunks_skip_started(self):
        tests = ['A/t%d' % i for i in range(10)]
        p = plan('4', tests)
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), tests[:4])
        self.skip.write_text('A/t0\nA/t1\nA/t2\n')   # t3 never started (the session died): it leads the next chunk
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), tests[3:7])

    def test_module_qualified_skip_entries(self):
        tests = ['ArticleControlsUITests/t%d' % i for i in range(4)]
        p = plan('2', tests)
        self.skip.write_text('WikipediaUITests.ArticleControlsUITests/t0\nWikipediaUITests.ArticleControlsUITests/t1\n')
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), tests[2:4])

    def test_dropped_and_class_skips(self):
        tests = ['A/t1', 'B/t1', 'B/t2', 'C/t1']
        p = plan('2', tests)
        p['dropped'] = ['A/t1']
        self.skip.write_text('B\n')
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), ['C/t1'])

    def test_auto_sizes_from_measured_time(self):
        tests = ['A/t%d' % i for i in range(60)]
        p = plan('auto', tests)
        self.assertEqual(len(fl._test_session_chunk(p, self.skip, lambda m: None)), 7)
        p['measured'].append((7, 7 * 300.0))   # 300 s per test: 0.75 * 3570 / 300 = 8
        self.assertEqual(p['size'], 7)
        self.assertEqual(len(fl._test_session_chunk(p, self.skip, lambda m: None)), 8)
        p['measured'] = [(10, 100.0)]   # fast tests: capped at double the last size
        self.assertEqual(len(fl._test_session_chunk(p, self.skip, lambda m: None)), 16)

    def test_swift_testing_only_bundle_is_one_session(self):
        self.assertIsNone(plan('auto', [], swift_testing=True))
        with self.assertRaises(fl.Fail):
            plan('auto', [])

    def test_mixed_bundle_reports_swift_testing_not_split(self):
        self.assertTrue(plan('2', ['A/t1'], swift_testing=True)['swift_testing'])
        self.assertFalse(plan('2', ['A/t1'])['swift_testing'])

    def test_after_progress_resets_retries(self):
        p = plan('2', ['A/t1', 'A/t2', 'A/t3'])
        self.assertEqual(ft.test_session_after(p, ['A/t1', 'A/t2'], ['A/t1'], set(), None, set(), 0, 2, 120.0), ('next', 2))
        self.assertEqual(p['measured'], [(1, 120.0)])
        # Swift Testing progress alone is progress too (L3-0337)
        self.assertEqual(ft.test_session_after(p, ['A/t2'], [], {'x()'}, None, set(), 1, 2), ('next', 2))

    def test_after_class_died_outside_a_test_is_skipped_not_dropped(self):
        tests = ['A/t1', 'B/t1', 'B/t2', 'C/t1']
        p = plan('3', tests)
        act = ft.test_session_after(p, tests[:3], [], set(), 'Mod.A', set(), 2, 2)
        self.assertEqual(act, ('skip-class', 2))
        self.assertEqual(p['dropped'], [])
        self.skip.write_text('Mod.A\n')   # cmd_test writes the class to the skip list: the next chunk starts after it
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), ['B/t1', 'B/t2', 'C/t1'])
        # the same class again (already skipped) is not a new skip: a retry
        self.assertEqual(ft.test_session_after(p, ['B/t1'], [], set(), 'Mod.A', {'Mod.A'}, 2, 2), ('retry', 1))

    def test_after_no_progress_retries_then_drops(self):
        tests = ['A/t1', 'A/t2', 'A/t3']
        p = plan('2', tests)
        self.assertEqual(ft.test_session_after(p, tests[:2], [], set(), None, set(), 1, 2), ('retry', 0))
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), tests[:2])   # the same chunk again
        self.assertEqual(ft.test_session_after(p, tests[:2], [], set(), None, set(), 0, 2), ('drop', 0))
        self.assertEqual(fl._test_session_chunk(p, self.skip, lambda m: None), ['A/t3'])

    def test_bad_value(self):
        with self.assertRaises(fl.Fail):
            plan('0', ['A/t1'])
        with self.assertRaises(fl.Fail):
            plan('many', ['A/t1'])


if __name__ == '__main__':
    unittest.main()
