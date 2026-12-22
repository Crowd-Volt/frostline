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
    """suites.json with its private section, which an overlay checkout (public tree, ops files laid in) reads from suites.ops.json"""
    return PC.suite_sections(CI / 'suites.json')


# The private tree has the lab tooling (canon/valtools/labctl) and its file has both sections; an export has no lab tooling (it
# carries only canon/valtools/paritylab/app, the sample app) and the export writes the file with only `public`. Every check below
# says what it expects in each case.
PRIVATE_TREE = (REPO / 'canon/valtools/labctl').is_dir()
SECTIONS = ('public', 'private') if PRIVATE_TREE else ('public',)


def section(d, name):
    return d.get(name, {'suites': [], 'lint_roots': []})


class SuitesFile(unittest.TestCase):
    def test_the_sections_match_the_tree_and_pr_check_runs_them_in_order(self):
        d = suites_file()
        self.assertEqual('private' in d, PRIVATE_TREE, 'the private section is in the private tree and never in an export')
        if 'private' in json.loads((CI / 'suites.json').read_text()):
            self.assertFalse((CI / 'suites.ops.json').exists(), 'the private section is in one file only')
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
        # ParityLab is the one public folder there: the fixture app, and the pull request check that runs it (paritylab.yml)
        for p in suites_file()['public']['suites'] + suites_file()['public']['lint_roots']:
            self.assertFalse(p.startswith('canon/valtools') and p != 'canon/valtools/paritylab', p)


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
