"""canon/ci/suites.json: the suite list of pr_check, with a public and a private section (DESIGN-oss-export.md, section 4)."""
import importlib.util
import json
import subprocess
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


def run_nowhere(paths, d):
    """Those of PATHS that are tests by their name (PC.TEST_FILE) and run nowhere by D, the sections of suites.json: no suite has them, and
    `elsewhere` does not say what runs them or why nothing does. A test_*.py file is what a suite is for: a line of `elsewhere` for its
    folder does not cover it, only one for the file itself."""
    folders = {s if s in sec.get('flat', []) else s + '/tests' for sec in (section(d, n) for n in SECTIONS) for s in sec['suites']}
    elsewhere = d['public'].get('elsewhere', {})
    out = []
    for p in filter(PC.TEST_FILE.search, paths):
        folder, _, name = p.rpartition('/')
        python = name.startswith('test_') and name.endswith('.py')
        if not (p in elsewhere or (folder in folders if python else any(p.startswith(e + '/') for e in elsewhere))):
            out.append(p)
    return out


def tree_files():
    r = subprocess.run(['git', '-C', str(REPO), 'ls-files', '-co', '--exclude-standard'], capture_output=True, text=True)
    if r.returncode == 0 and r.stdout:
        return r.stdout.splitlines()
    return [p.relative_to(REPO).as_posix() for p in REPO.rglob('*') if p.is_file()]   # an export that is no repository yet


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

    def test_every_test_file_of_the_tree_runs_here_or_says_what_runs_it(self):
        """Until 2026-12-23 99 test files of the public tree were in no list, and every pull request's check was green without them."""
        self.assertEqual(run_nowhere(tree_files(), suites_file()), [],
                         'these test files run nowhere: put their folder under `suites` in canon/ci/suites.json (and under `flat` when they lie '
                         'beside the code), or under `elsewhere` with what runs them or why nothing here can')

    def test_a_test_in_a_folder_nobody_named_is_found(self):
        d = {'public': {'suites': ['a', 'b'], 'flat': ['b'], 'lint_roots': [], 'elsewhere': {'c': 'x.sh', 'a/tool_test.c': 'a/tests/test_x.py'}}}
        fine = ['a/tests/test_x.py', 'b/test_y.py', 'c/d/run_z_test.sh', 'c/z_test.go', 'a/tool_test.c', 'n/latest.py', 'n/test_x.txt', 'n/contest.py']
        lost = ['n/tests/test_x.py', 'n/test_x.py', 'a/test_x.py', 'a/tests/deep/test_x.py', 'b/tests/test_y.py', 'c/test_z.py',   # (a suite's own
                'n/x_test.go', 'n/run_x_test.sh', 'n/x_test.c', 'n/x.test.ts', 'n/x.test.mjs', 'test_x.py']                     # folder only)
        self.assertEqual(run_nowhere([*fine, *lost], d), lost)

    def test_every_line_of_elsewhere_still_covers_a_test_and_says_something(self):
        files = [p for p in tree_files() if PC.TEST_FILE.search(p)]
        for name, why in suites_file()['public'].get('elsewhere', {}).items():
            self.assertTrue(any(p == name or p.startswith(name + '/') for p in files), f'{name}: no test there any more')
            self.assertGreater(len(why), 20, name)

    def test_no_suite_is_in_both_sections_or_twice(self):
        d = suites_file()
        everything = section(d, 'public')['suites'] + section(d, 'private')['suites']
        self.assertEqual(len(everything), len(set(everything)))
        roots = section(d, 'public')['lint_roots'] + section(d, 'private')['lint_roots']
        self.assertEqual(len(roots), len(set(roots)))

    def test_the_public_section_names_nothing_that_is_lab_tooling(self):
        for p in suites_file()['public']['suites'] + suites_file()['public']['lint_roots']:
            self.assertFalse(p.startswith('canon/valtools'), p)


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
