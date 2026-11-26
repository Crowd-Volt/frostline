"""canon/ci/suites.json: the suite list of pr_check, with a public and a private section (DESIGN-oss-export.md, section 4)."""
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

CI = Path(__file__).resolve().parents[1]
REPO = CI.parents[1]
spec = importlib.util.spec_from_file_location('pr_check_under_test', CI / 'pr_check.py')
PC = importlib.util.module_from_spec(spec)
spec.loader.exec_module(PC)


def suites_file():
    return json.loads((CI / 'suites.json').read_text())


# The private tree has lab tooling under canon/valtools and its file has both sections; an export has neither (the export
# writes the file with only `public`), and every check below says what it expects in each case.
PRIVATE_TREE = (REPO / 'canon/valtools').is_dir()
SECTIONS = ('public', 'private') if PRIVATE_TREE else ('public',)


def section(d, name):
    return d.get(name, {'suites': [], 'lint_roots': []})


class SuitesFile(unittest.TestCase):
    def test_the_sections_match_the_tree_and_pr_check_runs_them_in_order(self):
        d = suites_file()
        self.assertEqual('private' in d, PRIVATE_TREE, 'the private section is in the private tree and never in an export')
        for sec in SECTIONS:
            self.assertTrue(d[sec]['suites'] and d[sec]['lint_roots'], sec)
        self.assertEqual(PC.SUITES, section(d, 'public')['suites'] + section(d, 'private')['suites'])
        self.assertEqual(PC.LINT_ROOTS, section(d, 'public')['lint_roots'] + section(d, 'private')['lint_roots'])

    def test_every_named_folder_exists_in_this_tree(self):
        d = suites_file()
        for sec in SECTIONS:
            for s in d[sec]['suites']:
                self.assertTrue(PC.suite_tests_dir(s).is_dir(), s)
                self.assertTrue(list(PC.suite_tests_dir(s).glob('test_*.py')), s)
            for r in d[sec]['lint_roots']:
                self.assertTrue((REPO / r).exists(), r)

    def test_no_suite_is_in_both_sections_or_twice(self):
        d = suites_file()
        everything = section(d, 'public')['suites'] + section(d, 'private')['suites']
        self.assertEqual(len(everything), len(set(everything)))
        roots = section(d, 'public')['lint_roots'] + section(d, 'private')['lint_roots']
        self.assertEqual(len(roots), len(set(roots)))

    def test_the_public_section_names_nothing_that_is_lab_tooling(self):
        for p in suites_file()['public']['suites'] + suites_file()['public']['lint_roots']:
            self.assertFalse(p.startswith('canon/valtools'), p)


@unittest.skipUnless((REPO / 'runtime/ui-runtime-inputs').is_dir() and PRIVATE_TREE, 'the flat suite is listed in the private tree')
class FlatSuite(unittest.TestCase):
    """runtime/ui-runtime-inputs keeps its tests next to the code: the base-layer custody, verdict store and dyld cache tests,
    which no suite ran before"""
    SUITE = 'runtime/ui-runtime-inputs'

    def test_it_is_a_suite_whose_tests_are_the_folder_itself(self):
        self.assertIn(self.SUITE, PC.SUITES)
        self.assertEqual(PC.suite_tests_dir(self.SUITE), REPO / self.SUITE)
        self.assertEqual(PC.suite_tests_dir('canon/ci'), REPO / 'canon/ci/tests')

    def test_every_test_file_there_is_collected_and_none_is_a_script(self):
        units, scripts = PC.split_tests(PC.suite_tests_dir(self.SUITE))
        self.assertEqual(units, sorted(p.stem for p in (REPO / self.SUITE).glob('test_*.py')))
        self.assertEqual(scripts, [])
        for name in ('test_base_layer_custody', 'test_device_token', 'test_dyld_cache_device_token'):
            self.assertIn(name, units)

    def test_the_quick_check_selects_a_changed_test_and_the_tests_named_after_a_changed_module(self):
        changed = {self.SUITE + '/test_device_token.py'}
        self.assertIn((self.SUITE, 'test_device_token'), set(PC.fast_tests(changed, PC.SUITES)))
        picked = set(PC.fast_tests({self.SUITE + '/dyld_cache.py'}, PC.SUITES))
        self.assertIn((self.SUITE, 'test_dyld_cache_trie'), picked)

    def test_a_folder_without_tests_that_is_not_listed_as_flat_is_not_guessed(self):
        self.assertEqual(PC.suite_tests_dir('runtime/demoapp-launch'), REPO / 'runtime/demoapp-launch/tests')

    def test_a_flat_entry_must_also_be_a_suite_of_its_section(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'suites.json'
            f.write_text(json.dumps({'public': {'suites': ['a'], 'lint_roots': ['a'], 'flat': ['b']}}))
            with self.assertRaisesRegex(SystemExit, 'flat'):
                PC.load_flat_suites(f)


class Loader(unittest.TestCase):
    def load(self, text):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / 'suites.json'
            f.write_text(text)
            return PC.load_suites(f)

    def test_a_public_only_file_is_what_an_export_carries(self):
        self.assertEqual(self.load(json.dumps({'public': {'suites': ['a'], 'lint_roots': ['r']}})), (['a'], ['r']))

    def test_no_public_section_unreadable_or_missing_file_is_cannot_run(self):
        for text in ('{}', '{"private": {"suites": [], "lint_roots": []}}', 'not json', '{"public": {"suites": []}}'):
            with self.assertRaises(SystemExit) as e:
                self.load(text)
            self.assertIn('CANNOT RUN', str(e.exception))
        with self.assertRaises(SystemExit):
            PC.load_suites(Path('/nonexistent/suites.json'))


if __name__ == '__main__':
    unittest.main()
