"""canon/ci/pr_check.py in an overlay checkout: a public worktree with the private ops repository's files laid into it at the same
paths (a second git directory whose core.worktree is the public worktree, as canon/valtools/fl_wt makes it).

What must hold: the suites of both sides run (the private section comes from canon/ci/suites.ops.json, never from two files); the
commit a runner gets holds both sides' files as they are on disk, and is measured against a base that holds both sides' merge bases,
so its changed paths are this change's and not every ops file; a checkout without the ops objects says so instead of sending a
tree it cannot build.

Every test runs a COPY of pr_check.py inside made-up repositories in a temporary folder; the caller's environment never decides an
answer (FROSTLINE_OPS_GIT_DIR and the git identity variables are set here)."""
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SRC = Path(__file__).resolve().parents[1] / 'pr_check.py'
CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith(('GIT_', 'FROSTLINE_'))}
IDENT = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.com', 'GIT_COMMITTER_NAME': 't',
         'GIT_COMMITTER_EMAIL': 't@example.com', 'GIT_CONFIG_GLOBAL': os.devnull, 'GIT_CONFIG_NOSYSTEM': '1'}


def git(cwd, *args, git_dir=None, inp=None):
    argv = ['git'] + (['--git-dir', str(git_dir), '--work-tree', str(cwd)] if git_dir else ['-C', str(cwd)]) + list(args)
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, input=inp, env=dict(CLEAN_ENV, **IDENT))
    if r.returncode:
        raise AssertionError('%s: %s' % (' '.join(argv), r.stderr))
    return r.stdout.strip()


def write(root, files):
    for name, text in files.items():
        p = Path(root) / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)


class Overlay(unittest.TestCase):
    def setUp(self):
        self.t = tempfile.TemporaryDirectory()
        root = Path(self.t.name)
        # the two "remotes", each with one commit on main
        for name, files in (('pubsrc', {'canon/ci/suites.json': json.dumps({'public': {'suites': [], 'lint_roots': []}}),
                                        'canon/ci/keep.py': 'k\n', 'canon/stack/kit.py': 'kit\n'}),
                            ('opssrc', {'canon/ci/suites.ops.json': json.dumps({'private': {'suites': [], 'lint_roots': []}}),
                                        'canon/ci/release.py': 'r\n', 'canon/valtools/labctl/main.go': 'package main\n'})):
            src = root / name
            src.mkdir()
            git(src, 'init', '-q', '-b', 'main')
            write(src, files)
            git(src, 'add', '-A')
            git(src, 'commit', '-qm', 'init')
        self.pub, self.ops = root / 'pub', root / 'ops'
        subprocess.run(['git', 'clone', '-q', str(root / 'pubsrc'), str(self.pub)], check=True, env=dict(CLEAN_ENV, **IDENT))
        subprocess.run(['git', 'clone', '-q', '--no-checkout', str(root / 'opssrc'), str(self.ops)], check=True,
                       env=dict(CLEAN_ENV, **IDENT))
        shutil.copy(SRC, self.pub / 'canon/ci/pr_check.py')
        git(self.pub, 'add', 'canon/ci/pr_check.py')
        git(self.pub, 'commit', '-qm', 'the check under test')
        git(self.pub, 'update-ref', 'refs/remotes/origin/main', 'HEAD')   # the check itself is on main here
        git(self.pub, 'commit', '-q', '--allow-empty', '-m', 'a branch')    # and the lane's branch is one commit past it
        self.og = self.ops / '.git'
        git(self.ops, 'config', 'core.worktree', str(self.pub))
        git(self.ops, 'config', 'status.showUntrackedFiles', 'no')
        git(self.pub, 'read-tree', '-u', '--reset', 'HEAD', git_dir=self.og)       # the ops files land in the public worktree
        ops_files = git(self.pub, 'ls-files', git_dir=self.og).split('\n')
        (self.pub / '.git/info/exclude').write_text('__pycache__/\n/canon/valtools/\n' + ''.join('/%s\n' % f for f in ops_files))
        (self.pub / '.git/objects/info/alternates').write_text(str(self.og / 'objects') + '\n')
        self.env = mock.patch.dict(os.environ, dict(CLEAN_ENV, FROSTLINE_OPS_GIT_DIR=str(self.og), **IDENT), clear=True)
        self.env.start()
        spec = importlib.util.spec_from_file_location('pr_check_overlay_under_test', self.pub / 'canon/ci/pr_check.py')
        self.pc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.pc)
        self.pc.say = lambda *a, **k: None

    def tearDown(self):
        self.env.stop()
        self.t.cleanup()

    def tree_files(self, commit):
        return dict(line.split('\t', 1)[::-1] for line in git(self.pub, 'ls-tree', '-r', '--format=%(objectname)\t%(path)',
                                                                commit).splitlines())

    def blob(self, commit, path):
        return git(self.pub, 'show', '%s:%s' % (commit, path))

    def test_the_public_tree_ignores_the_ops_files(self):
        self.assertEqual(git(self.pub, 'status', '--porcelain'), '')
        self.assertEqual(self.pc.ops_git_dir(), self.og)

    def test_the_private_section_comes_from_the_ops_file_and_never_from_both(self):
        d = self.pc.suite_sections(self.pub / 'canon/ci/suites.json')
        self.assertIn('private', d)
        write(self.pub, {'canon/ci/suites.json': json.dumps({'public': {'suites': [], 'lint_roots': []},
                                                            'private': {'suites': [], 'lint_roots': []}})})
        with self.assertRaises(SystemExit) as e:
            self.pc.suite_sections(self.pub / 'canon/ci/suites.json')
        self.assertIn('CANNOT RUN', str(e.exception))
        write(self.pub, {'canon/ci/suites.json': json.dumps({'public': {'suites': [], 'lint_roots': []}}),
                         'canon/ci/suites.ops.json': json.dumps({'public': {'suites': ['x'], 'lint_roots': []}})})
        with self.assertRaises(SystemExit):   # the ops file may only add the private section, never change the public one
            self.pc.suite_sections(self.pub / 'canon/ci/suites.json')

    def test_a_clean_overlay_holds_both_sides_on_a_base_on_the_public_merge_base(self):
        sha, base = self.pc.overlay_snapshot(self.og)
        self.assertEqual(sha, base)          # the branch's one commit is empty: nothing differs from the base
        files = self.tree_files(sha)
        for f in ('canon/ci/keep.py', 'canon/stack/kit.py', 'canon/ci/release.py', 'canon/valtools/labctl/main.go',
                  'canon/ci/suites.ops.json', 'canon/ci/pr_check.py'):
            self.assertIn(f, files)
        self.assertEqual(git(self.pub, 'rev-parse', base + '^'), git(self.pub, 'rev-parse', 'origin/main'))

    def test_the_change_against_the_base_is_this_change_only(self):
        write(self.pub, {'canon/stack/kit.py': 'kit 2\n', 'canon/ci/release.py': 'r 2\n',          # edited, not committed
                         'canon/valtools/labctl/new.go': 'package main // new\n',                  # a new ops file, added
                         'canon/valtools/labctl/scratch.txt': 'not added anywhere\n'})
        git(self.pub, 'add', 'canon/valtools/labctl/new.go', git_dir=self.og)
        self.assertEqual(git(self.pub, 'status', '--porcelain'), 'M canon/stack/kit.py')   # the public side sees only its own
        sha, base = self.pc.overlay_snapshot(self.og)
        self.assertNotEqual(sha, base)
        changed = git(self.pub, 'diff', '--name-only', base, sha).split('\n')
        self.assertEqual(sorted(changed), ['canon/ci/release.py', 'canon/stack/kit.py', 'canon/valtools/labctl/new.go'])
        self.assertEqual(self.blob(sha, 'canon/ci/release.py'), 'r 2')
        self.assertEqual(self.blob(base, 'canon/ci/release.py'), 'r')
        self.assertNotIn('canon/valtools/labctl/scratch.txt', self.tree_files(sha))
        with mock.patch.object(self.pc, 'merge_base', return_value=git(self.pub, 'rev-parse', 'origin/main')):
            self.assertEqual(self.pc.changed_paths(),
                             ['canon/ci/release.py', 'canon/stack/kit.py', 'canon/valtools/labctl/new.go'])

    def test_an_ops_file_deleted_on_disk_is_left_out_not_an_error(self):
        (self.pub / 'canon/ci/release.py').unlink()
        sha, base = self.pc.overlay_snapshot(self.og)
        self.assertIn('canon/ci/release.py', self.tree_files(base))
        self.assertNotIn('canon/ci/release.py', self.tree_files(sha))

    def test_without_the_ops_objects_nothing_is_sent(self):
        (self.pub / '.git/objects/info/alternates').unlink()
        said = []
        self.pc.say = said.append
        self.assertIsNone(self.pc.overlay_snapshot(self.og))
        self.assertTrue(any('fl-wt check' in s for s in said), said)

    def test_a_plain_checkout_has_no_ops_side(self):
        os.environ.pop('FROSTLINE_OPS_GIT_DIR')
        self.assertIsNone(self.pc.ops_git_dir())


if __name__ == '__main__':
    unittest.main()
