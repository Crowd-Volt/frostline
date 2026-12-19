"""public_guard.py: what a lane may push or post to the public repository. Every test uses its own word list (the real one is
private and not in the public tree), git repositories in a scratch folder, and a cleared environment for every process it runs,
so nothing a caller sets changes what it asserts."""
import contextlib
import hashlib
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
OPS_URL = 'https://github.com/Example-Org/frostline-ops.git'
# the synthetic list: two kinds, one published identity, a drop and a rewrite the converge check sees
WORDLIST = {
    'kinds': {'lab_host': r'\bzorb-box[0-9]*\b', 'app_name': r'quuxcorp'},
    'published': {'names': ['Pub Name', 'GitHub'], 'emails': ['1+pubname<NOREPLY>', 'noreply@github.com'],
                  'repository': 'Example-Org/frostline', 'ops_repository': 'Example-Org/frostline-ops'},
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
            os.symlink(shutil.which(t, path='/usr/bin:/bin'), tools / t)   # never a git or python3 a caller put first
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
        # the public repository: a bare copy whose main is the start (the guard's fresh fetch reads it, never the network)
        self.pub = self.tmp / 'public.git'
        self.git('init', '-q', '--bare', '-b', 'main', str(self.pub), cwd=self.tmp)
        self.git('push', '-q', str(self.pub), 'main:refs/heads/main')
        # the guard's own lists (the install's): a pushed commit never changes them
        self.inst = self.tmp / 'inst'
        self.write_inst('canon/ci/export/WHITELIST', WHITELIST)
        self.G = load('public_guard_under_test', HERE / 'public_guard.py')

    def git(self, *args, cwd=None, inp=None, author=PUB):
        env = clean_env(GIT_AUTHOR_NAME=author[0], GIT_AUTHOR_EMAIL=author[1], GIT_COMMITTER_NAME=author[0],
                        GIT_COMMITTER_EMAIL=author[1], GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL='/dev/null')
        r = subprocess.run(['git', *args], cwd=cwd or self.repo, env=env, capture_output=True, input=inp)
        self.assertEqual(r.returncode, 0, r.stderr.decode())
        return r.stdout.decode().strip()

    def write_inst(self, path, text):
        f = self.inst / path
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(leak(text))

    def to_public(self, sha, ref='refs/heads/main'):
        self.git('push', '-q', '-f', str(self.pub), '%s:%s' % (sha, ref))

    def install(self, words=True, mark=True):
        """the guard's pinned install as install.py lays it out: a folder of its own, outside every git work tree"""
        tree = self.tmp / 'install'
        shutil.rmtree(tree, ignore_errors=True)   # a fresh folder each time: nothing a test left (a link) is written through
        for p in COPY:
            dest = tree / 'canon/ci' / p
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(HERE / p, dest)
        (tree / 'canon/ci/export/WHITELIST').write_text(WHITELIST)
        if words:
            (tree / 'canon/valtools/common').mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.words, tree / 'canon/valtools/common/scrub-words.json')
        if mark:
            self.mark(tree)
        return tree

    def mark(self, tree, **extra):
        """the install record install.py writes: each file's blob id, a rehearsal (owned by the test's user), public main here"""
        files = {str(f.relative_to(tree)): self.G.blob_id(f.read_bytes(), 40) for f in sorted(tree.rglob('*'))
                 if f.is_file() and f.name not in ('PUBLIC-GUARD-INSTALL.json', 'GUARD-CHANGES-REVIEWED')
                 and '__pycache__' not in f.parts}
        (tree / 'PUBLIC-GUARD-INSTALL.json').write_text(json.dumps(dict({'public_url': str(self.pub), 'rehearsal': True,
                                                                         'files': files}, **extra)))

    def shown(self, out):
        """OUT without the rehearsal line, which a test install prints exactly once on every run"""
        self.assertEqual(out.count(self.G.REHEARSAL + '\n'), 1, out)
        return out.replace(self.G.REHEARSAL + '\n', '')

    def run_guard(self, tree, args, cwd=None, inp=b'', **env):
        r = subprocess.run(['python3', '-I', str(tree / 'canon/ci/public_guard.py'), *args], cwd=cwd or self.repo,
                           env=clean_env(**env), input=inp, capture_output=True)
        out = r.stdout.decode() + r.stderr.decode()
        return r.returncode, self.shown(out) if self.G.REHEARSAL in out else out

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
        kw.setdefault('public_url', str(self.pub))
        return self.G.Guard(str(self.words), self.inst, kw.pop('scanners', None), git_dir=str(self.repo / '.git'), **kw)

    def classes(self, found):
        return sorted(f.cls for f in found)


class CannotRun(Fixture):
    def test_git_is_usr_bin_git_never_one_from_path(self):
        bad = self.tmp / 'badbin'
        bad.mkdir()
        (bad / 'git').write_text('#!/bin/sh\necho "a git from PATH ran" >&2\nexit 97\n')
        (bad / 'git').chmod(0o755)
        tree = self.install()
        with mock.patch.dict(os.environ, {'PATH': '%s:%s' % (bad, os.environ['PATH'])}):
            self.assertEqual(self.G.Git(self.repo / '.git').out('rev-parse', 'HEAD').strip(), self.base)
            self.G.require_install(tree)
            self.assertEqual(Path(self.G.git_dir_of(self.repo)), self.repo / '.git')

    def test_no_word_list_is_cannot_run_never_a_pass(self):
        with self.assertRaises(self.G.CannotRun):
            self.G.Guard(str(self.tmp / 'absent.json'), self.repo, None, git_dir=str(self.repo / '.git'))
        rc, out = self.run_guard(self.install(words=False), ['text'], inp=b'clean\n')
        self.assertEqual(rc, 2, out)
        self.assertIn('PUBLIC GUARD CANNOT RUN', out)
        self.assertNotIn('PASS', out)

    def test_outside_its_install_the_guard_never_runs(self):
        rc, out = self.run_guard(self.install(mark=False), ['text'], inp=b'clean\n')
        self.assertEqual(rc, 2, out)
        self.assertIn('pinned install', out)
        tree = self.install()
        self.assertEqual(self.run_guard(tree, ['text'], inp=b'clean\n'), (0, 'PUBLIC GUARD PASS\n'))
        self.git('init', '-q', str(self.tmp), cwd=self.tmp)   # the same files inside a work tree: never
        rc, out = self.run_guard(tree, ['text'], inp=b'clean\n')
        self.assertEqual(rc, 2, out)
        # in the source tree, which is a work tree, main() refuses before it reads anything
        with contextlib.redirect_stdout(io.StringIO()) as got:
            self.assertEqual(self.G.main(['--words', str(self.words), 'branch', 'x']), 2)
        self.assertIn('pinned install', got.getvalue())

    def test_an_installed_file_that_differs_from_the_record_never_runs(self):
        # an agent that "fixes" a false positive by editing the install gets CANNOT RUN, never its edit
        for rel, edit in (('canon/ci/public_guard.py', b'\n# edited\n'), ('canon/valtools/common/scrub-words.json', b' ')):
            with self.subTest(file=rel):
                tree = self.install()
                with open(tree / rel, 'ab') as f:
                    f.write(edit)
                rc, out = self.run_guard(tree, ['text'], inp=b'clean\n')
                self.assertEqual(rc, 2, out)
                self.assertIn('installed file %s differs from the install record' % rel, out)
        tree = self.install()
        (tree / 'canon/ci/export.py').unlink()
        rc, out = self.run_guard(tree, ['text'], inp=b'clean\n')
        self.assertEqual(rc, 2, out)
        self.assertIn('installed file canon/ci/export.py is missing', out)
        tree = self.install()
        os.rename(tree / 'canon/ci/export.py', self.tmp / 'export.py')
        os.symlink(self.tmp / 'export.py', tree / 'canon/ci/export.py')   # the same bytes, through a link: refused
        rc, out = self.run_guard(tree, ['text'], inp=b'clean\n')
        self.assertEqual(rc, 2, out)
        self.assertIn('installed file canon/ci/export.py is missing or not a regular file', out)
        tree = self.install()
        good = self.G.blob_id((tree / 'canon/ci/export.py').read_bytes(), 40)
        for files, why in (({}, 'lists no files'), (None, 'lists no files'), ({'../x': 'a' * 40}, 'malformed'),
                           ({'canon/ci/export.py': 'zz'}, 'malformed'), ({'/etc/passwd': 'a' * 40}, 'malformed'),
                           # the right bytes reached by a way out of the install and back in, or by an absolute path
                           ({'../install/canon/ci/export.py': good}, 'malformed'),
                           ({str(tree / 'canon/ci/export.py'): good}, 'malformed'),
                           ({'canon//ci/export.py': good}, 'malformed'), ({'./canon/ci/export.py': good}, 'malformed')):
            with self.subTest(files=files):
                tree = self.install()
                self.mark(tree, files=files)
                rc, out = self.run_guard(tree, ['text'], inp=b'clean\n')
                self.assertEqual(rc, 2, out)
                self.assertIn(why, out)

    def test_a_live_install_is_owned_by_root_and_writable_by_no_one_else(self):
        tree = self.install()
        self.mark(tree, rehearsal=False)
        real = os.lstat

        def lstat(p):   # above the install, a root-owned 0755 folder (the test cannot be root: its own uid stands for root)
            st = real(p)
            if Path(p) in tree.parents:
                return os.stat_result((0o40755, *st[1:4], self.G.ROOT_UID, *st[5:]))
            return st
        for p in [tree, *tree.rglob('*')]:
            p.chmod(0o755 if p.is_dir() else 0o644)
        with mock.patch.object(self.G, 'ROOT_UID', os.getuid()), mock.patch.object(self.G.os, 'lstat', lstat):
            self.assertEqual(self.G.require_install(tree)['rehearsal'], False)
            for p, mode in ((tree / 'canon/ci/public_guard.py', 0o664), (tree / 'canon/ci', 0o775),
                            (tree / 'PUBLIC-GUARD-INSTALL.json', 0o646), (tree, 0o757)):
                with self.subTest(path=str(p.relative_to(tree.parent)), mode=oct(mode)):
                    old = p.stat().st_mode & 0o777
                    p.chmod(mode)
                    with self.assertRaisesRegex(self.G.CannotRun, 'can be changed by someone other than root'):
                        self.G.require_install(tree)
                    p.chmod(old)
            (tree / 'GUARD-CHANGES-REVIEWED').write_text('')
            (tree / 'GUARD-CHANGES-REVIEWED').chmod(0o666)   # root's review lines are part of what judges
            with self.assertRaises(self.G.CannotRun):
                self.G.require_install(tree)
            (tree / 'GUARD-CHANGES-REVIEWED').chmod(0o644)
            self.G.require_install(tree)
            for odd in ('yes', 1, None):   # only `true` itself makes a rehearsal: any other value is read as live
                with self.subTest(rehearsal=odd):
                    self.mark(tree, rehearsal=odd)
                    for p in [tree, *tree.rglob('*')]:
                        p.chmod(0o755 if p.is_dir() else 0o644)
                    (tree / 'canon/ci').chmod(0o777)
                    with self.assertRaisesRegex(self.G.CannotRun, 'can be changed by someone other than root'):
                        self.G.require_install(tree)
                    (tree / 'canon/ci').chmod(0o755)
            self.mark(tree, rehearsal=False)
            (tree / 'PUBLIC-GUARD-INSTALL.json').chmod(0o644)
        with mock.patch.object(self.G, 'ROOT_UID', os.getuid() + 1), mock.patch.object(self.G.os, 'lstat', lstat):
            with self.assertRaisesRegex(self.G.CannotRun, 'can be changed by someone other than root'):
                self.G.require_install(tree)   # owned by the lanes' user, not root
        with self.assertRaises(self.G.CannotRun):
            self.G.require_install(tree)   # the real folders above the test install are not root-only

    def test_a_rehearsal_says_so_on_every_run(self):
        tree = self.install()
        r = subprocess.run(['python3', '-I', str(tree / 'canon/ci/public_guard.py'), 'text'], cwd=self.repo, env=clean_env(),
                           input=b'clean\n', capture_output=True)
        self.assertEqual((r.returncode, r.stdout.decode(), r.stderr.decode()), (0, 'PUBLIC GUARD PASS\n', self.G.REHEARSAL + '\n'))
        for info, want in (({'rehearsal': True}, True), ({}, True), ({'rehearsal': False}, False),
                           ({'rehearsal': False, 'public_url': PUBLIC_URL}, False),
                           ({'rehearsal': False, 'public_url': str(self.pub)}, True),
                           ({'rehearsal': 'no', 'public_url': PUBLIC_URL}, True)):
            with self.subTest(info=info):
                self.assertEqual(self.G.is_rehearsal(info), want)

    def test_an_internal_error_is_cannot_run_and_prints_only_its_type(self):
        with contextlib.redirect_stdout(io.StringIO()) as got, \
                mock.patch.object(self.G, 'require_install', lambda tree: {'rehearsal': False}), \
                mock.patch.object(self.G.Guard, 'branch', side_effect=IndexError(leak('zorb-box2 <SEC>9'))):
            rc = self.G.main(['--words', str(self.words), '--archive-git', str(self.repo / '.git'), 'branch', 'x'])
        self.assertEqual(rc, 2)
        self.assertEqual(got.getvalue(), 'PUBLIC GUARD CANNOT RUN: internal error IndexError\n')

    def test_a_list_without_published_identities_is_cannot_run(self):
        self.words.write_text(json.dumps({k: v for k, v in WORDLIST.items() if k != 'published'}))
        with self.assertRaises(self.G.CannotRun):
            self.guard()
        for key, bad in (('names', []), ('emails', []), ('repository', ''), ('repository', 'no-owner'), ('names', 'Pub Name'),
                         ('emails', [1]), ('repository', ['a/b']), ('ops_repository', 'no-owner'), ('ops_repository', 3)):
            with self.subTest(key=key, value=bad):
                self.words.write_text(leak(json.dumps(dict(WORDLIST, published=dict(WORDLIST['published'], **{key: bad})))))
                with self.assertRaises(self.G.CannotRun):
                    self.guard()
        for bad in ([], 'x', None):
            with self.subTest(published=bad):
                self.words.write_text(json.dumps(dict(WORDLIST, published=bad)))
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
        secret_bits = (leak('<SEC>12'), 'zorb-box2', leak('<INBOX>'), 'lane4')
        rc, out = self.run_guard(self.install(), ['--text', '--what', 'PR body'],
                                 inp=leak('<SEC>12 zorb-box2 <INBOX>x\nCo-authored-by: lane4 <lane4@example.org>\n').encode())
        self.assertEqual(rc, 1, out)
        for bit in secret_bits:
            self.assertNotIn(bit, out)
        self.assertIn('PUBLIC GUARD FINDING word:lab_host PR body line 1', out)

    def test_the_text_verb_reads_a_title_and_files(self):
        body = self.tmp / 'body.md'
        body.write_text(leak('fine\nper <REV>2\n'))
        rc, out = self.run_guard(self.install(), ['text', '--what', 'PR', '--title', 'fix zorb-box1', str(body), '-'],
                                 inp=b'clean\n')
        self.assertEqual(rc, 1, out)
        self.assertIn('PUBLIC GUARD FINDING word:lab_host PR title line 1', out)
        self.assertIn('PUBLIC GUARD FINDING private-id:rev PR 1 line 2', out)
        self.assertNotIn('PR 2', out)

    def test_a_word_before_the_at_of_a_reserved_or_noreply_address_is_read(self):
        g = self.guard()
        for addr in ('zorb-box2@example.com', '7+zorb-box2<NOREPLY>', 'ops@zorb-box2.example.com'):
            with self.subTest(addr=addr):
                self.assertEqual(self.classes(g.text(leak('mail %s\n' % addr), 'b')), ['word:lab_host'])
        self.assertEqual(g.text(leak('Co-authored-by: Pub Name <1+pubname<NOREPLY>>\n'), 'b'), [])


class PrivateShas(Fixture):
    def setUp(self):
        super().setUp()
        self.private = self.commit('docs: private', empty=True)

    def test_a_sha_of_public_main_is_public_and_one_only_the_archive_holds_is_private(self):
        g = self.guard()
        found = g.text('fixed in %s, public %s, and deadbee1 is nothing\n' % (self.private[:9], self.base[:12]), 'body')
        self.assertEqual([(f.cls, f.where) for f in found], [('private-sha', 'body line 1')])

    def test_a_stale_tracking_ref_of_the_public_remote_never_makes_a_commit_public(self):
        self.git('remote', 'add', 'origin', PUBLIC_URL)
        self.git('update-ref', 'refs/remotes/origin/old-branch', self.private)
        self.git('update-ref', 'refs/remotes/origin/main', self.private)
        self.assertEqual(self.classes(self.guard().text('at %s\n' % self.private[:10], 'b')), ['private-sha'])
        self.to_public(self.private)   # once public main holds it, it is public
        self.assertEqual(self.guard().text('at %s\n' % self.private[:10], 'b'), [])

    def test_a_separate_public_store_is_read_for_presence(self):
        public = self.tmp / 'mirror.git'
        self.git('clone', '-q', '--mirror', str(self.pub), str(public), cwd=self.tmp)
        g = self.guard(archive_git=str(self.repo / '.git'), public_git=str(public))
        found = g.text('%s\n%s\n' % (self.private[:10], self.base[:10]), 'b')
        self.assertEqual([(f.cls, f.where) for f in found], [('private-sha', 'b line 1')])

    def test_a_fetch_that_fails_or_a_rewritten_url_is_cannot_run(self):
        with self.assertRaises(self.G.CannotRun):
            self.guard(public_url=str(self.tmp / 'absent.git')).text('at %s\n' % self.private[:10], 'b')
        self.git('config', 'url.%s.insteadOf' % self.pub, 'https://example.invalid/public.git')
        with self.assertRaises(self.G.CannotRun) as e:
            self.guard(public_url='https://example.invalid/public.git').text('at %s\n' % self.private[:10], 'b')
        self.assertIn('rewrites', str(e.exception))

    def test_a_blob_sha_is_private_even_when_the_store_holds_public_main(self):
        blob = self.git('rev-parse', 'main:docs/a.md')
        self.assertEqual(self.classes(self.guard().text('blob %s\n' % blob[:10], 'b')), ['private-sha'])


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



class CoAuthors(Fixture):
    """an outside contributor may be a co-author under a GitHub noreply with its account id, or under an address a public
    commit already carries; every other `-by:` key keeps to the published and model identities"""
    OUTSIDE = ('Out Side', leak('Outside<CORP>').replace('dev', 'Dev'))   # a real-looking domain, mixed case as git keeps it

    def trailers(self, g, line):
        return self.classes(g.text(leak('feat: b\n\n' + line + '\n'), 'b'))

    def outside_commit(self):
        """a commit by the outside contributor, in a clone of its own"""
        fork = self.tmp / 'fork'
        self.git('clone', '-q', str(self.pub), str(fork), cwd=self.tmp)
        (fork / 'p.md').write_text('outside\n')
        self.git('add', '-A', cwd=fork)
        self.git('commit', '-q', '-m', 'docs: outside', cwd=fork, author=self.OUTSIDE)
        self.git('fetch', '-q', str(fork), 'HEAD:refs/outside')
        return self.git('rev-parse', 'refs/outside')

    def test_a_noreply_with_an_account_id_passes_and_one_without_is_refused(self):
        g = self.guard()
        self.assertEqual(self.trailers(g, 'Co-authored-by: Out Side <4242+out-side<NOREPLY>>'), [])
        self.assertEqual(self.trailers(g, 'co-authored-by : Out Side <4242+out-side<NOREPLY>>'), [])
        self.assertEqual(self.trailers(g, 'Co-authored-by: Out Side <out-side<NOREPLY>>'), ['trailer'])
        self.assertIn('trailer', self.trailers(g, 'Co-authored-by: Out Side <x4242+out-side<NOREPLY>>'))
        self.assertEqual(self.trailers(g, 'Co-authored-by: Out Side <4242+out-side<NOREPLY>> (lane 4)'), ['trailer'])

    def test_other_by_keys_never_take_an_outside_address(self):
        g = self.guard()
        for key in ('Signed-off-by', 'Reviewed-by', 'Helped-by'):
            with self.subTest(key=key):
                self.assertEqual(self.trailers(g, key + ': Out Side <4242+out-side<NOREPLY>>'), ['trailer'])

    def test_an_address_unknown_to_the_public_repository_is_refused(self):
        g = self.guard()
        self.assertIn('trailer', self.trailers(g, 'Co-authored-by: Out Side <outside<CORP>>'))

    def test_an_address_of_a_commit_of_a_public_pull_request_passes(self):
        self.to_public(self.outside_commit(), 'refs/pull/7/head')
        self.assertEqual(self.trailers(self.guard(), 'Co-authored-by: Out Side <outside<CORP>>'), [])

    def test_an_address_only_the_lane_s_store_holds_is_refused(self):
        c = self.outside_commit()
        self.git('remote', 'add', 'origin', PUBLIC_URL)
        self.git('update-ref', 'refs/remotes/origin/pr/7', c)   # stale or made up: not a fresh fetch of public
        self.git('update-ref', 'refs/heads/outside', c)
        self.assertIn('trailer', self.trailers(self.guard(), 'Co-authored-by: Out Side <outside<CORP>>'))

    def test_an_address_of_a_commit_in_the_public_store_passes(self):
        self.to_public(self.outside_commit(), 'refs/pull/7/head')
        public = self.tmp / 'mirror.git'
        self.git('clone', '-q', '--mirror', str(self.pub), str(public), cwd=self.tmp)
        g = self.guard(archive_git=str(self.repo / '.git'), public_git=str(public))
        self.assertEqual(self.trailers(g, 'Co-authored-by: Out Side <outside<CORP>>'), [])
        self.assertEqual(self.trailers(g, 'Signed-off-by: Out Side <outside<CORP>>'), ['trailer'])
        self.assertIn('trailer', self.trailers(g, 'Co-authored-by: Else <else@example.net>'))

    def test_a_commit_trailer_from_a_reauthored_outside_pr(self):
        self.to_public(self.outside_commit(), 'refs/pull/7/head')
        ok = self.commit('feat: outside fix\n\nCo-authored-by: Out Side <outside<CORP>>\n'
                         'Co-authored-by: Other <9+other<NOREPLY>>\n', empty=True)
        bad = self.commit('feat: outside fix\n\nCo-authored-by: Else <else@example.net>\n', empty=True)
        g = self.guard()
        self.assertEqual(g.commit(ok), [])
        self.assertIn('trailer', self.classes(g.commit(bad)))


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
        (self.inst / 'canon/ci/export/WHITELIST').unlink()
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

    def test_a_recipe_the_unpin_covers_is_judged_against_the_whole_export(self):
        # the transform runs on one file at a time: the standing unpin must still see every other exported file as exported,
        # or a recipe that pins them (canon/stack/core.json) is called not converged on every push
        words = json.loads(self.words.read_text())
        words['unpin'] = [{'file': 'docs/recipe.json', 'roots': {'pins': 'docs/'}, 'why': 'a recipe'}]
        self.words.write_text(json.dumps(words))
        self.write('docs/dropped/z.md', 'z\n')   # tracked, and left out by the drop rule
        self.commit('docs: a dropped file')

        def recipe(**pins):
            return json.dumps({'pins': {k.replace('__', '/'): hashlib.sha256(v.encode()).hexdigest() for k, v in pins.items()}},
                              indent=2) + '\n'
        self.assertEqual(self.push(('docs/b.md', 'b\n'), ('docs/recipe.json', recipe(**{'a.md': 'clean text\n', 'b.md': 'b\n'}))),
                         [])
        # a pin of the file the export leaves out: the export removes it, so this recipe is not what the public tree holds
        found = self.push(('docs/recipe.json', recipe(**{'a.md': 'clean text\n', 'b.md': 'b\n', 'dropped__z.md': 'z\n'})))
        self.assertEqual([f.cls for f in found], ['transform:text'])
        # a pin of a file no tree tracks (made before a seal) stays, as in the export
        self.assertEqual(self.push(('docs/recipe.json', recipe(**{'a.md': 'clean text\n', 'new.md': 'n\n'}))), [])

    def test_added_lines_with_private_ids_and_shas(self):
        self.write('docs/c.md', 'old <SEC>1 line kept\n')
        private = self.commit('docs: c')
        found = self.push(('docs/c.md', 'old <SEC>1 line kept\nnew <REV>9 line\nfixed in %s\n' % private[:9]))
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

    def test_a_review_line_in_the_same_push_clears_nothing_and_one_in_the_install_does(self):
        review = 'gitleaks generic-api-key %s a reviewed example\n' % ('0' * 64)
        g = self.guard()
        self.scanner_found.append({'path': 'docs/e.md', 'line': 1, 'rule': 'generic-api-key', 'sha256': '0' * 64})
        self.write('docs/e.md', 'e\n')
        self.write('canon/ci/export/FINDINGS-REVIEWED', review)
        head = self.commit('docs: e')
        self.assertEqual(self.classes(g.files([head], head)), ['file:generic-api-key', 'guard-input', 'ops-path'])
        self.write_inst('canon/ci/export/FINDINGS-REVIEWED', review)
        g = self.guard()
        self.scanner_found.append({'path': 'docs/e.md', 'line': 1, 'rule': 'generic-api-key', 'sha256': '0' * 64})
        self.assertEqual(self.classes(g.files([head], head)), ['guard-input', 'ops-path'])

    def test_a_whitelist_line_in_the_same_push_makes_nothing_public(self):
        found = self.push(('notes/x.md', 'x\n'), ('canon/ci/export/WHITELIST', WHITELIST + 'notes/\n'))
        self.assertEqual([(f.cls, f.where) for f in found], [('guard-input', 'canon/ci/export/WHITELIST'), ('ops-path', 'notes/x.md')])

    def test_a_change_to_what_the_guard_runs_on_waits_for_root_s_read(self):
        self.write('canon/ci/export/WHITELIST', WHITELIST + 'more/\n')
        head = self.commit('ci: whitelist')
        self.assertEqual(self.classes(self.guard().files([head], head)), ['guard-input'])
        blob = self.git('rev-parse', head + ':canon/ci/export/WHITELIST')
        self.write_inst('GUARD-CHANGES-REVIEWED', '# path blob\ncanon/ci/export/WHITELIST %s\n' % blob)
        self.assertEqual(self.guard().files([head], head), [])
        for path in ('canon/ci/hooks/pre-push', 'canon/valtools/public-guard/gh', 'canon/ci/public_guard.py'):
            with self.subTest(path=path):
                self.assertIn('guard-input', self.classes(self.push((path, 'x\n'))))

    def test_a_binary_needs_its_format_pinned_and_is_read_for_ids_and_shas(self):
        png = b'\x89PNG\r\n\x1a\n' + b'\0' * 8 + b'image'
        (self.repo / 'docs/p.png').write_bytes(png)
        head = self.commit('docs: p')
        self.assertEqual([(f.cls, f.where) for f in self.guard().files([head], head)], [('file:format:png', 'docs/p.png')])
        self.write_inst('canon/ci/export/FORMATS-ALLOWED', 'docs/p.png %s\n' % hashlib.sha256(png).hexdigest())
        self.assertEqual(self.guard().files([head], head), [])
        (self.repo / 'docs/b.bin').write_bytes(b'\0\1 ' + leak('<SEC>4 ').encode() + head.encode() + b' \0')
        head = self.commit('docs: b')
        self.assertEqual(self.classes(self.guard().files([head], head)), ['file:format:binary-data', 'private-id:sec', 'private-sha'])

    def test_a_utf16_file_is_read_for_words_ids_and_shas(self):
        private = self.commit('docs: private', empty=True)
        for enc in ('utf-16', 'utf-16-le'):
            with self.subTest(enc=enc):
                (self.repo / 'docs/u.txt').write_bytes(leak('host zorb-box2\nsee <SEC>5 at %s\n' % private).encode(enc))
                head = self.commit('docs: u ' + enc)
                self.assertEqual(self.classes(self.guard().files([head], head)),
                                 ['file:format:binary-data', 'private-id:sec', 'private-sha', 'word:lab_host'])

    def test_a_symlink_is_refused(self):
        os.symlink('a.md', self.repo / 'docs/l.md')
        head = self.commit('docs: l')
        self.assertEqual([(f.cls, f.where) for f in self.guard().files([head], head)], [('file:link-or-submodule', 'docs/l.md')])

    def test_a_rename_is_read_at_its_new_path(self):
        (self.repo / 'tools').mkdir()
        self.git('mv', 'docs/a.md', 'tools/a.md')
        head = self.commit('docs: move')
        self.assertEqual([(f.cls, f.where) for f in self.guard().files([head], head)], [('ops-path', 'tools/a.md')])

    def test_a_path_holding_an_id_or_a_sha_is_not_printed(self):
        for path in ('docs/<SEC>7-notes.md', 'docs/at-%s.md' % self.base[:10]):
            with self.subTest(path=path):
                found = self.push((path, 'per <REV>1\n'))
                self.assertTrue(found)
                self.assertTrue(all(leak('<SEC>7') not in f.where and self.base[:10] not in f.where for f in found), found)


class Cli(Fixture):
    def test_files_and_commits_from_a_linked_worktree_read_that_tree_s_head(self):
        """a linked worktree's HEAD is not the clone's: read from the clone's common dir, the range would be empty and pass"""
        tree = self.tmp / 'linked'
        self.git('worktree', 'add', '-q', '-b', 'topic', str(tree))
        (tree / 'docs/x.md').write_text(leak('per <REV>6\n'))
        self.git('add', '-A', cwd=tree)
        self.git('commit', '-q', '-m', leak('docs: x\n\n<REV>7'), cwd=tree)
        inst = self.install()
        for cmd in (['commits', 'main..HEAD'], ['--scanners', str(self.tmp / 'none'), 'files', '--base', 'main']):
            with self.subTest(cmd=cmd[-3:]):
                rc, out = self.run_guard(inst, cmd, cwd=tree, GIT_DIR=str(self.repo / '.git'))
                self.assertNotEqual(rc, 0, out)
                self.assertIn('private-id:rev', out)


class Hook(Fixture):
    """the pre-push hook as git runs it: a copy of the guard's files in a tree of their own, PATH holding git and python3 only,
    and the variables a caller might have set pointing elsewhere"""

    def run_hook(self, url, lines, words=True):
        self.tree = self.install(words=words)
        hostile = dict(GIT_DIR=str(self.tmp / 'nowhere'), GIT_INDEX_FILE=str(self.tmp / 'nowhere'), PYTHONPATH=str(self.tmp),
                       FROSTLINE_EXPORT_SCANNERS=str(self.tmp / 'no-scanners'), XDG_CACHE_HOME=str(self.tmp / 'cache'))
        r = subprocess.run([str(self.tree / 'canon/ci/hooks/pre-push'), 'origin', url], cwd=self.repo, env=clean_env(**hostile),
                           input=''.join(ln + '\n' for ln in lines).encode(), capture_output=True)
        out = r.stdout.decode() + r.stderr.decode()
        return r.returncode, self.shown(out) if self.G.REHEARSAL in out else out

    def line(self, sha, branch='feat/x'):
        return 'refs/heads/%s %s refs/heads/%s %s' % (branch, sha, branch, '0' * 40)

    def test_no_word_list_refuses_the_push(self):
        rc, out = self.run_hook(PUBLIC_URL, [self.line(self.base)], words=False)
        self.assertEqual(rc, 2, out)
        self.assertIn('CANNOT RUN', out)

    def test_a_push_to_the_ops_repository_passes_untouched(self):
        bad = self.commit('fix: x\n\nsee <SEC>41\n', empty=True)
        ssh = 'git' + '@github.com'   # spelt apart: an ssh user reads as an address to the scan of this file
        for url in (OPS_URL, ssh + ':Example-Org/frostline-ops.git', 'ssh://%s/example-org/frostline-ops' % ssh):
            with self.subTest(url=url):
                rc, out = self.run_hook(url, [self.line(bad)])
                self.assertEqual((rc, out.strip()), (0, 'PUBLIC GUARD PASS (a push to the ops repository)'))

    def test_only_the_exact_ops_repository_passes(self):
        bad = self.commit('fix: x\n\nsee <SEC>41\n', empty=True)
        folder = self.tmp / 'frostline-ops'
        os.symlink(self.pub, folder)
        for url in ('https://github.com/someone/frostline-ops.git', 'https://gitlab.com/Example-Org/frostline-ops.git',
                    str(folder), 'file://%s' % folder, OPS_URL + '/../frostline'):
            with self.subTest(url=url):
                rc, out = self.run_hook(url, [self.line(bad)])
                self.assertEqual(rc, 1, out)
        self.words.write_text(leak(json.dumps(dict(WORDLIST, published={k: v for k, v in WORDLIST['published'].items()
                                                                       if k != 'ops_repository'}))))
        rc, out = self.run_hook(OPS_URL, [self.line(bad)])   # no ops repository named yet: every push is read
        self.assertEqual(rc, 1, out)

    def test_the_public_repository_is_named_exactly(self):
        g = self.guard()
        ssh = 'git' + '@github.com'
        for url in (PUBLIC_URL, ssh + ':example-org/frostline.git', 'ssh://%s/Example-Org/frostline' % ssh):
            with self.subTest(url=url):
                self.assertTrue(g.is_public_url(url))
        for url in (OPS_URL, 'Example-Org/frostline-ops', 'https://gitlab.com/Example-Org/frostline.git',
                    'https://github.com/someone/Example-Org/frostline', 'my-Example-Org/frostline'):
            with self.subTest(url=url):
                self.assertFalse(g.is_public_url(url))

    def test_a_message_finding_refuses_and_never_prints_the_text(self):
        bad = self.commit('fix: x\n\nsee <SEC>41 on zorb-box7\n', empty=True)
        rc, out = self.run_hook(PUBLIC_URL, [self.line(bad, 'sec/fix')])
        self.assertEqual(rc, 1, out)
        for bit in (leak('<SEC>41'), 'zorb-box7', 'sec/fix'):
            self.assertNotIn(bit, out)
        self.assertIn('PUBLIC GUARD FINDING branch:security pushed ref 1 segment 1', out)
        self.assertIn('PUBLIC GUARD FINDING private-id:sec commit %s message line 3' % bad[:12], out)

    def test_only_commits_public_main_lacks_are_read(self):
        old = self.commit('fix: x\n\nsee <SEC>41\n', empty=True)
        self.to_public(old)
        new = self.commit('fix: y', empty=True)
        rc, out = self.run_hook(PUBLIC_URL, [self.line(new)])
        self.assertEqual((rc, out.strip()), (0, 'PUBLIC GUARD PASS'))

    def test_a_stale_ref_of_the_public_remote_is_not_public(self):
        old = self.commit('fix: x\n\nsee <SEC>41\n', empty=True)
        self.git('remote', 'add', 'origin', PUBLIC_URL)
        self.git('update-ref', 'refs/remotes/origin/old-archive-branch', old)
        self.git('update-ref', 'refs/remotes/origin/main', old)
        new = self.commit('fix: y', empty=True)
        line = 'refs/heads/feat/x %s refs/heads/feat/x %s' % (new, old)   # even what the remote says it holds under the name
        rc, out = self.run_hook(PUBLIC_URL, [line])
        self.assertEqual(rc, 1, out)
        self.assertIn('private-id:sec commit %s' % old[:12], out)

    def test_a_replace_ref_never_stands_in_for_what_is_pushed(self):
        # pack transfer sends the object itself, never its refs/replace/* twin, so the guard reads the object
        bad = self.commit('fix: x\n\nsee <SEC>4242\n', empty=True)
        self.git('reset', '-q', '--hard', self.base)
        twin = self.commit('fix: x\n\nclean\n', empty=True)
        self.git('replace', bad, twin)
        self.assertEqual(self.git('log', '-1', '--format=%B', bad).strip(), 'fix: x\n\nclean')   # what a plain git shows
        rc, out = self.run_hook(PUBLIC_URL, [self.line(bad)])
        self.assertEqual(rc, 1, out)
        self.assertIn('PUBLIC GUARD FINDING private-id:sec commit %s message line 3' % bad[:12], out)
        # a whitelisted file's blob, replaced by a clean one
        self.git('replace', '-d', bad)
        self.git('reset', '-q', '--hard', self.base)
        self.write('docs/readme.md', 'see <SEC>55\n')
        dirty = self.commit('docs: readme')
        clean = self.git('hash-object', '-w', '--stdin', inp=b'clean\n')
        self.git('replace', self.git('rev-parse', dirty + ':docs/readme.md'), clean)
        self.assertEqual(self.git('show', dirty + ':docs/readme.md'), 'clean')
        rc, out = self.run_hook(PUBLIC_URL, [self.line(dirty)])
        self.assertIn('PUBLIC GUARD FINDING private-id:sec docs/readme.md line 1', out)
        self.assertNotEqual(rc, 0, out)

    def test_a_graft_never_hides_a_commit_the_push_sends(self):
        # an info/grafts line that sits a clean commit straight on public main hides its real, private parent from a git
        # that honours grafts; the guard's git reads none, so it walks the history the objects hold
        bad = self.commit('fix: x\n\nsee <SEC>4343\n', empty=True)
        clean = self.commit('fix: y\n\nclean\n', empty=True)
        (self.repo / '.git/info').mkdir(exist_ok=True)
        (self.repo / '.git/info/grafts').write_text('%s %s\n' % (clean, self.base))
        self.assertEqual(self.git('rev-list', '%s..%s' % (self.base, clean)), clean)   # what a plain git walks
        rc, out = self.run_hook(PUBLIC_URL, [self.line(clean)])
        self.assertEqual(rc, 1, out)
        self.assertIn('PUBLIC GUARD FINDING private-id:sec commit %s message line 3' % bad[:12], out)

    def test_a_malformed_line_or_a_missing_object_is_cannot_run(self):
        for lines in (['refs/heads/x %s refs/heads/x' % self.base], ['refs/heads/x zz refs/heads/x %s' % ('0' * 40)],
                      [self.line('1' * 40)], [],
                      # four fields, but a sha field that is a name git would resolve: never read as one
                      ['refs/heads/x HEAD refs/heads/x %s' % ('0' * 40)], ['refs/heads/x %s refs/heads/x main' % self.base]):
            with self.subTest(lines=lines):
                rc, out = self.run_hook(PUBLIC_URL, lines)
                self.assertEqual(rc, 2, out)
                self.assertIn('CANNOT RUN', out)

    def test_a_changed_file_without_the_pinned_scanners_refuses_and_still_names_what_it_found(self):
        self.write('docs/new.md', 'x\n')
        c = self.commit('docs: new\n\n<REV>5\n')
        rc, out = self.run_hook(PUBLIC_URL, [self.line(c)])
        self.assertEqual(rc, 2, out)
        self.assertIn('PUBLIC GUARD FINDING private-id:rev commit %s message line 3' % c[:12], out)
        self.assertIn('PUBLIC GUARD CANNOT RUN: gitleaks and trufflehog not run', out)
        self.assertNotIn('PASS', out)

    def test_a_tag_s_message_and_tagger_are_read(self):
        bad = self.commit('docs: y', empty=True)
        self.to_public(bad)
        self.git('tag', '-a', 'v9', '-m', leak('release notes: zorb-box2 <SEC>8'), bad,
                 author=('Private Person', leak('private<CORP>')))
        tag = self.git('rev-parse', 'refs/tags/v9')
        rc, out = self.run_hook(PUBLIC_URL, ['refs/tags/v9 %s refs/tags/v9 %s' % (tag, '0' * 40)])
        self.assertEqual(rc, 1, out)
        for cls in ('identity:tagger-name', 'identity:tagger-email', 'word:lab_host', 'private-id:sec'):
            self.assertIn('PUBLIC GUARD FINDING %s tag %s' % (cls, tag[:12]), out)
        self.assertNotIn('zorb-box2', out)

    def test_a_ref_to_a_blob_or_a_tree_is_refused(self):
        blob = self.git('hash-object', '-w', '--stdin', inp=leak('zorb-box2 <SEC>8\n').encode())
        tree = self.git('rev-parse', 'main^{tree}')
        tag_of_blob = self.git('mktag', inp=('object %s\ntype blob\ntag b\ntagger Pub Name <%s> 0 +0000\n\nb\n' % (
            blob, PUB[1])).encode())
        for sha in (blob, tree, tag_of_blob):
            with self.subTest(sha=sha):
                rc, out = self.run_hook(PUBLIC_URL, ['refs/tags/x %s refs/tags/x %s' % (sha, '0' * 40)])
                self.assertEqual(rc, 1, out)
                self.assertIn('PUBLIC GUARD FINDING ref:not-a-commit pushed ref 1', out)

    def test_a_history_past_the_cap_is_cannot_run(self):
        for i in range(3):
            self.commit('docs: %d' % i, empty=True)
        g = self.guard()
        with mock.patch.object(self.G, 'MAX_COMMITS', 2), self.assertRaises(self.G.CannotRun):
            g.push('origin', PUBLIC_URL, [self.line(self.git('rev-parse', 'HEAD'))])

    def test_a_delete_passes(self):
        rc, out = self.run_hook(PUBLIC_URL, ['(delete) %s refs/heads/sec/old %s' % ('0' * 40, self.base)])
        self.assertEqual((rc, out.strip()), (0, 'PUBLIC GUARD PASS'))


if __name__ == '__main__':
    unittest.main()
