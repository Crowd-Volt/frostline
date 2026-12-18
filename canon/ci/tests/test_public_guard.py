"""public_guard.py: what a lane may push or post to the public repository. Every test uses its own word list (the real one is
private and not in the public tree), git repositories in a scratch folder, and a cleared environment for every process it runs,
so nothing a caller sets changes what it asserts."""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parents[1]
REPO = HERE.parents[1]
COPY = ('public_guard.py', 'export.py', 'scrub_check.py', 'export_changed_scan.py', 'export/SCANNERS.json', 'hooks/pre-push')
HEADER = '-----BEGIN ' + 'PRIVATE KEY-----'   # split, so this file is never a finding of the scan it tests
PUBLIC_URL = 'https://github.com/Example-Org/frostline.git'
# the synthetic list: two kinds, one published identity, a drop and a rewrite the converge check sees
WORDLIST = {
    'kinds': {'lab_host': r'\bzorb-box[0-9]*\b', 'app_name': r'quuxcorp'},
    'published': {'names': ['Pub Name', 'GitHub'], 'emails': ['1+pubname<NOREPLY>', 'noreply@github.com'],
                  'repository': 'Example-Org/frostline'},
    'scope': [''],
    'allow': [],
    'drop': [{'glob': 'docs/dropped/', 'category': 'test', 'why': 'a drop rule'}],
    'rewrite': [{'find': 'oldname', 'replace': 'newname', 'category': 'test', 'why': 'a rewrite rule'}],
}
WHITELIST = 'docs/\n.github/workflows/\ncanon/ci/export/WHITELIST\n'


def leak(text):
    """TEXT with its markers spelt out: <SEC> and <REV> the review id prefixes, <INBOX> the notes folder, <NOREPLY> GitHub's noreply
    domain, <CORP> a real domain. This file holds none of them as they are, so pushing it passes the guard it tests."""
    for mark, real in (('<SEC>', 'SE' + 'C-'), ('<REV>', 'RE' + 'V-'), ('<INBOX>', 'inb' + 'ox/'),
                       ('<NOREPLY>', '@users.noreply.' + 'github.com'), ('<CORP>', '@corp.' + 'dev')):
        text = text.replace(mark, real)
    return text


PUB = ('Pub Name', leak('1+pubname<NOREPLY>'))


def load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def clean_env(**extra):
    """an environment with nothing from the caller but a PATH that holds git and python3 only (the tools the scripts may look
    for, gitleaks and trufflehog among them, are hidden), and the hostile values a caller might have set"""
    return dict({'PATH': os.environ['TOOLS'], 'HOME': os.environ['FAKE_HOME'], 'LANG': 'C.UTF-8'}, **extra)


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix='public-guard-test-')
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        tools = self.tmp / 'tools'
        tools.mkdir()
        for t in ('git', 'python3'):
            os.symlink(shutil.which(t), tools / t)
        home = self.tmp / 'home'
        home.mkdir()
        env = mock.patch.dict(os.environ, {'TOOLS': str(tools), 'FAKE_HOME': str(home)})
        env.start()
        self.addCleanup(env.stop)
        self.words = self.tmp / 'words.json'
        self.words.write_text(leak(json.dumps(WORDLIST)))
        self.repo = self.tmp / 'repo'
        self.git('init', '-q', '-b', 'main', str(self.repo), cwd=self.tmp)
        self.write('canon/ci/export/WHITELIST', WHITELIST)
        self.write('docs/a.md', 'clean text\n')
        self.base = self.commit('docs: start')
        self.G = load('public_guard_under_test', HERE / 'public_guard.py')

    def git(self, *args, cwd=None, inp=None, author=PUB):
        env = clean_env(GIT_AUTHOR_NAME=author[0], GIT_AUTHOR_EMAIL=author[1], GIT_COMMITTER_NAME=author[0],
                        GIT_COMMITTER_EMAIL=author[1], GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
        r = subprocess.run(['git', *args], cwd=cwd or self.repo, env=env, capture_output=True, input=inp)
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        return r.stdout.decode().strip()

    def write(self, path, text, mode=None):
        f = self.repo / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(leak(text))
        if mode:
            f.chmod(mode)

    def commit(self, msg, author=PUB, empty=False):
        self.git('add', '-A', author=author)
        self.git('commit', '-q', '-m', leak(msg), *(['--allow-empty'] if empty else []), author=author)
        return self.git('rev-parse', 'HEAD')

    def guard(self, **kw):
        return self.G.Guard(str(self.words), self.repo, kw.pop('scanners', None), git_dir=str(self.repo / '.git'), **kw)

    def classes(self, found):
        return sorted(f.cls for f in found)


class CannotRun(Fixture):
    def test_no_word_list_is_cannot_run_never_a_pass(self):
        with self.assertRaises(self.G.CannotRun):
            self.G.Guard(str(self.tmp / 'absent.json'), self.repo, None, git_dir=str(self.repo / '.git'))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch('sys.stdin', io.TextIOWrapper(io.BytesIO(b'clean\n'))):
            rc = self.G.main(['--words', str(self.tmp / 'absent.json'), 'text'])
        self.assertEqual(rc, 2)
        self.assertIn('PUBLIC GUARD CANNOT RUN', out.getvalue())
        self.assertNotIn('PASS', out.getvalue())

    def test_a_list_without_published_identities_is_cannot_run(self):
        self.words.write_text(json.dumps({k: v for k, v in WORDLIST.items() if k != 'published'}))
        with self.assertRaises(self.G.CannotRun):
            self.guard()
        for key, bad in (('names', []), ('emails', []), ('repository', ''), ('repository', 'no-owner')):
            with self.subTest(key=key, value=bad):
                self.words.write_text(leak(json.dumps(dict(WORDLIST, published=dict(WORDLIST['published'], **{key: bad})))))
                with self.assertRaises(self.G.CannotRun):
                    self.guard()


class Text(Fixture):
    def test_each_class_is_found_and_named_by_line(self):
        g = self.guard()
        text = leak('fix: a thing\n\nsee <SEC>12 and <REV>3\nnotes in <INBOX>root/X.md\nthe zorb-box2 runner\n'
                    'mail someone<CORP>\nCo-authored-by: lane4 <lane4@example.org>\nCo-authored by: lane5\n')
        found = g.text(text, 'body')
        self.assertEqual(self.classes(found), ['private-id:inbox', 'private-id:rev', 'private-id:sec', 'secret:email-not-reviewed',
                                               'trailer', 'trailer-word', 'word:lab_host'])
        where = {f.cls: f.where for f in found}
        self.assertEqual(where['private-id:sec'], 'body line 3')
        self.assertEqual(where['word:lab_host'], 'body line 5')
        self.assertEqual(where['trailer'], 'body line 7')

    def test_model_and_published_trailers_and_noreply_addresses_pass(self):
        g = self.guard()
        text = leak('feat: b\n\nthanks 9+someone<NOREPLY>, see a@example.com\n\n'
                    'Co-authored-by: Claude Opus 5.5 <noreply@anthropic.com>\nCo-authored-by: Pub Name <1+pubname<NOREPLY>>\n')
        self.assertEqual(g.text(text, 'body'), [])

    def test_a_model_name_with_more_in_it_is_a_trailer_finding(self):
        g = self.guard()
        self.assertEqual(self.classes(g.text('x\n\nCo-authored-by: Claude on zorbs <noreply@anthropic.com>\n', 'b')), ['trailer'])

    def test_the_output_never_holds_the_matched_text(self):
        out = io.StringIO()
        secret_bits = (leak('<SEC>12'), 'zorb-box2', leak('<INBOX>'), 'lane4')
        with contextlib.redirect_stdout(out), mock.patch('sys.stdin', io.TextIOWrapper(io.BytesIO(
                leak('<SEC>12 zorb-box2 <INBOX>x\nCo-authored-by: lane4 <lane4@example.org>\n').encode()))):
            rc = self.G.main(['--words', str(self.words), '--archive-git', str(self.repo / '.git'), 'text', '--what', 'PR body'])
        self.assertEqual(rc, 1)
        for bit in secret_bits:
            self.assertNotIn(bit, out.getvalue())
        self.assertIn('PUBLIC GUARD FINDING word:lab_host PR body line 1', out.getvalue())


class PrivateShas(Fixture):
    def setUp(self):
        super().setUp()
        self.public = self.tmp / 'public'
        self.git('init', '-q', '-b', 'main', str(self.public), cwd=self.tmp)
        (self.public / 'p.md').write_text('public\n')
        self.git('add', '-A', cwd=self.public)
        self.git('commit', '-q', '-m', 'public', cwd=self.public)
        self.pub_sha = self.git('rev-parse', 'HEAD', cwd=self.public)

    def test_a_sha_of_the_archive_only_is_private_one_of_public_is_not(self):
        g = self.guard(archive_git=str(self.repo / '.git'), public_git=str(self.public / '.git'))
        found = g.text('fixed in %s, public %s, and deadbee1 is nothing\n' % (self.base[:9], self.pub_sha[:12]), 'body')
        self.assertEqual([(f.cls, f.where) for f in found], [('private-sha', 'body line 1')])

    def test_a_public_commit_the_archive_also_holds_is_public(self):
        self.git('fetch', '-q', str(self.public), 'main:refs/heads/copy-of-public')
        g = self.guard(archive_git=str(self.repo / '.git'), public_git=str(self.public / '.git'))
        self.assertEqual(g.text('at %s\n' % self.pub_sha[:10], 'b'), [])

    def test_a_commit_on_a_remote_that_is_not_the_public_repository_is_private(self):
        self.git('remote', 'add', 'archive', 'https://github.com/Example-Org/frostline-archive.git')
        self.git('update-ref', 'refs/remotes/archive/main', self.base)
        self.assertEqual(self.classes(self.guard().text('at %s\n' % self.base[:10], 'b')), ['private-sha'])

    def test_one_store_holding_both_a_commit_on_a_public_remote_is_public(self):
        self.git('fetch', '-q', str(self.public), 'main:refs/remotes/pub/main')
        self.git('remote', 'add', 'pub', PUBLIC_URL)
        g = self.guard()
        self.assertEqual(g.text('at %s\n' % self.pub_sha[:10], 'b'), [])
        self.assertEqual(self.classes(g.text('at %s\n' % self.base[:10], 'b')), ['private-sha'])

    def test_with_no_public_remote_every_object_of_the_store_is_private(self):
        g = self.guard()
        self.assertEqual(self.classes(g.text('at %s\n' % self.base, 'b')), ['private-sha'])


class Branches(Fixture):
    def test_security_segments_words_ids_and_shapes(self):
        g = self.guard()
        cases = {'sec/paritylab-tls': ['branch:security'], 'fix/cve-2026-1': ['branch:security'], 'tsec/x': ['branch:security'],
                 'feat/stream-poc': ['branch:security'], 'docs/GHSA-abcd': ['branch:security'], 'leak-fix': ['branch:security'],
                 'a1b2c3d4': ['branch:commit-id'], 'fix/zorb-box1-timer': ['word:lab_host'], 'x/-bad': ['branch:shape'],
                 leak('fix/<SEC>3415-bounds'): ['branch:security', 'private-id:sec'], 'refs/heads/fix/stream-bounds': [],
                 'feat/secure-boot': [], 'lab3/iridium-0055': [], 'release/v1.2.3': []}
        for name, want in cases.items():
            with self.subTest(name=name):
                self.assertEqual(self.classes(g.branch(name)), want)


class Commits(Fixture):
    def test_author_and_committer_must_be_published(self):
        bad = self.commit('docs: x', author=('A Person', leak('person<CORP>')), empty=True)
        good = self.commit('docs: y', empty=True)
        g = self.guard()
        self.assertEqual(self.classes(g.commit(bad)), ['identity:author-email', 'identity:author-name',
                                                       'identity:committer-email', 'identity:committer-name'])
        self.assertEqual(g.commit(good), [])

    def test_a_model_noreply_is_a_published_address(self):
        c = self.commit('docs: z', author=('Pub Name', 'noreply@anthropic.com'), empty=True)
        self.assertEqual(self.guard().commit(c), [])

    def test_the_message_is_checked(self):
        c = self.commit('fix: x\n\nper <SEC>77\n', empty=True)
        self.assertEqual([(f.cls, f.where) for f in self.guard().commit(c)], [('private-id:sec', 'commit %s message line 3' % c[:12])])


class Files(Fixture):
    def guard(self, **kw):
        g = super().guard(scanners=str(self.tmp / 'scanners'), **kw)
        found = []
        # the pinned scanners are not here: they stand in as clean (their own wiring is export_changed_scan's to test)
        p1 = mock.patch.object(g.X, 'find_scanner', lambda name, d: (Path('/bin/true'), None))
        p2 = mock.patch.object(g.X, 'run_gitleaks', lambda b, out, s: (list(found), None))
        p3 = mock.patch.object(g.X, 'run_trufflehog', lambda b, out, s: ([], None))
        for p in (p1, p2, p3):
            p.start()
            self.addCleanup(p.stop)
        self.scanner_found = found
        return g

    def push(self, *paths_and_text, msg='docs: change'):
        for path, text in paths_and_text:
            self.write(path, text)
        head = self.commit(msg)
        return self.guard().files([head], head)

    def test_a_clean_public_file_passes(self):
        self.assertEqual(self.push(('docs/b.md', 'nothing to see\n')), [])

    def test_ops_paths(self):
        found = self.push(('canon/valtools/x.py', 'x = 1\n'), ('tools/y.py', 'y = 1\n'), ('docs/dropped/z.md', 'z\n'))
        self.assertEqual([(f.cls, f.where) for f in found], [('ops-path', 'canon/valtools/x.py'), ('ops-path', 'docs/dropped/z.md'),
                                                            ('ops-path', 'tools/y.py')])

    def test_with_no_whitelist_ops_folders_stay_ops_and_the_rest_is_public(self):
        (self.repo / 'canon/ci/export/WHITELIST').unlink()
        found = self.push(('canon/valtools/x.py', 'x = 1\n'), ('tools/y.py', 'y = 1\n'))
        self.assertEqual([(f.cls, f.where) for f in found], [('ops-path', 'canon/valtools/x.py')])

    def test_files_the_export_writes_are_public_and_may_name_its_commit(self):
        found = self.push(('EXPORT-MANIFEST.json', '{"commit": "%s"}\n' % self.base), ('canon/ci/suites.json', '{}\n'),
                          ('canon/darling/series-at.json', '{"private_commit": "%s"}\n' % self.base))
        self.assertEqual(found, [])

    def test_a_path_of_the_ops_repository_is_ops(self):
        ops = self.tmp / 'ops'
        self.git('init', '-q', '-b', 'main', str(ops), cwd=self.tmp)
        (ops / 'docs').mkdir()
        (ops / 'docs/private.md').write_text('p\n')
        self.git('add', '-A', cwd=ops)
        self.git('commit', '-q', '-m', 'ops', cwd=ops)
        self.write('docs/private.md', 'p\n')
        head = self.commit('docs: p')
        self.assertEqual(self.classes(self.guard(ops_git=str(ops / '.git')).files([head], head)), ['ops-path'])

    def test_a_file_the_transform_would_change_is_a_converge_finding(self):
        found = self.push(('docs/b.md', 'line one\nthe oldname here\n'))
        self.assertEqual([(f.cls, f.where) for f in found], [('transform:text', 'docs/b.md line 2')])

    def test_a_path_the_transform_renames_is_named_without_its_word(self):
        found = self.push(('docs/oldname.md', 'x\n'))
        self.assertEqual([f.cls for f in found], ['transform:path'])
        found = self.push(('docs/quuxcorp-notes.md', 'x\n'))
        self.assertTrue(found and all('quuxcorp' not in f.where for f in found))

    def test_added_lines_with_private_ids_and_shas(self):
        self.write('docs/c.md', 'old <SEC>1 line kept\n')
        self.commit('docs: c')
        found = self.push(('docs/c.md', 'old <SEC>1 line kept\nnew <REV>9 line\nfixed in %s\n' % self.base[:9]))
        self.assertEqual([(f.cls, f.where) for f in found], [('private-id:rev', 'docs/c.md line 2'), ('private-sha', 'docs/c.md line 3')])

    def test_a_workflow_check_six_refuses(self):
        found = self.push(('.github/workflows/x.yml', 'on: pull_request_target\njobs:\n  a:\n    runs-on: self-hosted\n'))
        self.assertEqual(sorted({f.cls for f in found}), ['workflow:permission', 'workflow:pull-request-target', 'workflow:runs-on',
                                                         'workflow:self-hosted'])
        self.assertTrue(all('self-hosted' not in f.where for f in found))

    def test_the_export_scan_reads_every_version_a_push_brings(self):
        self.write('docs/k.md', 'key = "%s\\nMIIB"\n' % HEADER)
        first = self.commit('docs: k')
        self.write('docs/k.md', 'clean now\n')
        second = self.commit('docs: k gone')
        found = self.guard().files([first, second], second)
        self.assertEqual([(f.cls, f.where) for f in found], [('file:private-key-header', 'docs/k.md line 1')])

    def test_a_scrub_word_in_a_file(self):
        self.assertEqual(self.classes(self.push(('docs/d.md', 'runs on zorb-box3\n'))), ['file:scrub-lab_host'])

    def test_a_scanner_finding_not_reviewed(self):
        g = self.guard()
        self.scanner_found.append({'path': 'docs/e.md', 'line': 1, 'rule': 'generic-api-key', 'sha256': '0' * 64})
        self.write('docs/e.md', 'e\n')
        head = self.commit('docs: e')
        self.assertEqual([(f.cls, f.where) for f in g.files([head], head)], [('file:generic-api-key', 'docs/e.md line 1')])


class Cli(Fixture):
    def test_files_and_commits_from_a_linked_worktree_read_that_tree_s_head(self):
        """a linked worktree's HEAD is not the clone's: read from the clone's common dir, the range would be empty and pass"""
        tree = self.tmp / 'linked'
        self.git('worktree', 'add', '-q', '-b', 'topic', str(tree))
        (tree / 'docs/x.md').write_text(leak('per <REV>6\n'))
        self.git('add', '-A', cwd=tree)
        self.git('commit', '-q', '-m', leak('docs: x\n\n<REV>7'), cwd=tree)
        for cmd in (['commits', 'main..HEAD'], ['--scanners', str(self.tmp / 'none'), 'files', '--base', 'main']):
            with self.subTest(cmd=cmd[-3:]):
                r = subprocess.run(['python3', str(HERE / 'public_guard.py'), '--words', str(self.words), *cmd], cwd=tree,
                                   env=clean_env(GIT_DIR=str(self.repo / '.git')), capture_output=True, text=True)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertIn('private-id:rev', r.stdout)


class Hook(Fixture):
    """the pre-push hook as git runs it: a copy of the guard's files in a tree of their own, PATH holding git and python3 only,
    and the variables a caller might have set pointing elsewhere"""

    def setUp(self):
        super().setUp()
        self.tree = self.tmp / 'tree'
        for p in COPY:
            dest = self.tree / 'canon/ci' / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(HERE / p, dest)

    def run_hook(self, url, lines, words=True):
        target = self.tree / 'canon/valtools/common/scrub-words.json'
        if words:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.words, target)
        hostile = dict(GIT_DIR=str(self.tmp / 'nowhere'), GIT_INDEX_FILE=str(self.tmp / 'nowhere'), PYTHONPATH=str(self.tmp),
                       FROSTLINE_EXPORT_SCANNERS=str(self.tmp / 'no-scanners'), XDG_CACHE_HOME=str(self.tmp / 'cache'))
        r = subprocess.run([str(self.tree / 'canon/ci/hooks/pre-push'), 'origin', url], cwd=self.repo, env=clean_env(**hostile),
                           input=''.join(ln + '\n' for ln in lines).encode(), capture_output=True)
        return r.returncode, r.stdout.decode() + r.stderr.decode()

    def line(self, sha, branch='feat/x'):
        return 'refs/heads/%s %s refs/heads/%s %s' % (branch, sha, branch, '0' * 40)

    def test_no_word_list_refuses_the_push(self):
        rc, out = self.run_hook(PUBLIC_URL, [self.line(self.base)], words=False)
        self.assertEqual(rc, 2, out)
        self.assertIn('CANNOT RUN', out)

    def test_a_push_to_the_ops_repository_passes_untouched(self):
        rc, out = self.run_hook('https://github.com/Example-Org/frostline-ops.git', [self.line(self.base)], words=False)
        self.assertEqual((rc, out.strip()), (0, 'PUBLIC GUARD PASS (a push to the ops repository)'))

    def test_a_message_finding_refuses_and_never_prints_the_text(self):
        self.git('update-ref', 'refs/remotes/origin/main', self.base)
        self.git('remote', 'add', 'origin', PUBLIC_URL)
        bad = self.commit('fix: x\n\nsee <SEC>41 on zorb-box7\n', empty=True)
        rc, out = self.run_hook(PUBLIC_URL, [self.line(bad, 'sec/fix')])
        self.assertEqual(rc, 1, out)
        for bit in (leak('<SEC>41'), 'zorb-box7', 'sec/fix'):
            self.assertNotIn(bit, out)
        self.assertIn('PUBLIC GUARD FINDING branch:security pushed ref 1 segment 1', out)
        self.assertIn('PUBLIC GUARD FINDING private-id:sec commit %s message line 3' % bad[:12], out)

    def test_only_commits_the_remote_lacks_are_read(self):
        old = self.commit('fix: x\n\nsee <SEC>41\n', empty=True)
        self.git('update-ref', 'refs/remotes/origin/main', old)
        self.git('remote', 'add', 'origin', PUBLIC_URL)
        new = self.commit('fix: y', empty=True)
        rc, out = self.run_hook(PUBLIC_URL, [self.line(new)])
        self.assertEqual((rc, out.strip()), (0, 'PUBLIC GUARD PASS'))

    def test_a_changed_file_without_the_pinned_scanners_refuses_and_still_names_what_it_found(self):
        self.write('docs/new.md', 'x\n')
        c = self.commit('docs: new\n\n<REV>5\n')
        rc, out = self.run_hook(PUBLIC_URL, [self.line(c)])
        self.assertEqual(rc, 2, out)
        self.assertIn('PUBLIC GUARD FINDING private-id:rev commit %s message line 3' % c[:12], out)
        self.assertIn('PUBLIC GUARD CANNOT RUN: gitleaks and trufflehog not run', out)
        self.assertNotIn('PASS', out)

    def test_a_delete_passes(self):
        rc, out = self.run_hook(PUBLIC_URL, ['(delete) %s refs/heads/sec/old %s' % ('0' * 40, self.base)])
        self.assertEqual((rc, out.strip()), (0, 'PUBLIC GUARD PASS'))


if __name__ == '__main__':
    unittest.main()
