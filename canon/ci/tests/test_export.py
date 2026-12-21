"""Tests of canon/ci/export.py on a throwaway repository: the whitelist, the refusals, the fresh repository, the checks.

No private tree, no kit and no network is read. Key-shaped and e-mail-shaped strings are built at run time by joining
pieces, so this file holds nothing a secret scanner could mistake for a real one."""
import ast
import base64
import collections
import contextlib
import hashlib
import importlib.util
import io
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import tokenize
import unittest
from unittest import mock
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('export_tool', HERE.parent / 'export.py')
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)


def quiet_main(argv):
    """export.main with its report and its error text swallowed (the tests read the JSON report instead)."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return ex.main(argv)


@contextlib.contextmanager
def clean_scanners():
    """gitleaks and trufflehog stand-ins that ran and found nothing (this box may have neither): an export keeps its folder
    only when the scanner ran clean (scanner_clean), so a test that reads the folder needs them. Our own rules still run."""
    with mock.patch.object(ex, 'find_scanner', return_value=(Path('/bin/true'), None)), \
            mock.patch.object(ex, 'run_gitleaks', return_value=([], None)), \
            mock.patch.object(ex, 'run_trufflehog', return_value=([], None)):
        yield

GENV = dict({k: v for k, v in os.environ.items() if not k.startswith('GIT_')}, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_AUTHOR_NAME='t',
            GIT_AUTHOR_EMAIL='t@invalid', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@invalid')


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), env=GENV, capture_output=True, check=True).stdout


def fake_key():
    return ''.join(['gh', 'p_', 'A1b2C3d4' * 5])


def der(tag, body):
    """One DER value: tag, length, body."""
    n = len(body)
    size = bytes([n]) if n < 0x80 else bytes([0x80 | ((n.bit_length() + 7) // 8)]) + n.to_bytes((n.bit_length() + 7) // 8, 'big')
    return bytes([tag]) + size + body


def der_key(kind):
    """A made-up private key of that shape, random each call: only its structure is real, so no key text is in this file."""
    seq = lambda *parts: der(0x30, b''.join(parts))   # noqa: E731
    oid = lambda hexoid: der(0x06, bytes.fromhex(hexoid))   # noqa: E731
    return {'pkcs1-rsa': lambda: seq(der(2, b'\0'), der(2, b'\0' + os.urandom(128)), der(2, b'\1\0\1'), der(2, os.urandom(128))),
            'pkcs8': lambda: seq(der(2, b'\0'), seq(oid('2a864886f70d010101'), b'\5\0'), der(4, os.urandom(160))),
            'pkcs8-dsa': lambda: seq(der(2, b'\0'), seq(oid('2a8648ce380401'), seq(*(der(2, os.urandom(n)) for n in (128, 20, 128)))),
                                     der(4, der(2, os.urandom(20)))),
            'pkcs8-encrypted': lambda: seq(seq(oid('2a864886f70d01050d'), seq()), der(4, os.urandom(160))),
            'sec1-ec': lambda: seq(der(2, b'\1'), der(4, os.urandom(32)), der(0xa0, oid('2a8648ce3d030107'))),
            'pkcs12': lambda: seq(der(2, b'\3'), seq(oid('2a864886f70d010701'), der(0xa0, der(4, os.urandom(200)))))}[kind]()


def fake_mail():
    return ''.join(['someone', '@', 'corp-sample', '.org'])


class Fixture(unittest.TestCase):
    """A repository with a public folder, a private folder, an executable, a symlink and a word-list file. export() runs with
    clean scanner stand-ins (clean_scanners) unless a test sets self.scanners False."""
    scanners = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='export-test-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.repo = self.root / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q', '-b', 'main')
        self.write('pub/a.txt', 'hello\n')
        self.write('pub/sub/b.py', 'print(1)\n')
        self.write('pub/run.sh', '#!/bin/sh\n', mode=0o755)
        self.write('private/secret-notes.txt', 'lab notes\n')
        self.write('top.md', 'top\n')
        (self.repo / 'pub/link').symlink_to('a.txt')
        self.write('wl', '')
        self.commit('one')

    def write(self, rel, text, mode=0o644):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(text if isinstance(text, bytes) else text.encode())
        os.chmod(p, mode)

    def commit(self, msg):
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', msg)

    def words(self, kinds=None):
        p = self.root / 'words.json'
        p.write_text(json.dumps({'kinds': kinds or {'app_name': 'acmeapp'}, 'scope': [''], 'notes': ['notes/'], 'tests': ['*/tests/*']}))
        return str(p)

    def export(self, whitelist, extra=(), out='out', pr_check=False):
        wl = self.root / 'wl.txt'
        wl.write_text(whitelist)
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / out), '--whitelist', str(wl),
                '--words', self.words(), '--report-file', str(self.root / (out + '.json')), '--isolate', 'none']
        argv += [] if pr_check else ['--skip-pr-check']
        if not any(str(x).startswith('--label') for x in extra):
            argv += ['--label', 'LABEL']
        if not any(str(x).startswith('--version') for x in extra):
            argv += ['--version', '4.38.40']
        with clean_scanners() if self.scanners else contextlib.nullcontext():
            return quiet_main(argv + list(extra))


class TestWhitelist(unittest.TestCase):
    def test_rules_parse(self):
        self.assertEqual(ex.parse_whitelist('# c\n\npub/\ntop.md\npub/*.py\n'), ['pub/', 'top.md', 'pub/*.py'])

    def test_exclusion_and_widening_lines_are_refused(self):
        for bad in ('-pub/x\n', '!pub/x\n', '/etc/passwd\n', '../x\n', 'pub/../x\n', '*\n', '*.md\n', 'pub/**\n', './x\n', 'a\\b\n', '/\n'):
            with self.assertRaises(ex.Refuse, msg=bad):
                ex.parse_whitelist(bad)

    def test_repeated_line_is_refused(self):
        with self.assertRaises(ex.Refuse):
            ex.parse_whitelist('pub/\npub/\n')

    def test_cover_and_unused(self):
        rows = [('100644', 'blob', 'a' * 40, p) for p in ('pub/a.txt', 'pub/sub/b.py', 'private/x', 'top.md')]
        sel, refused, unused = ex.select(rows, ['pub/', 'top.md', 'nothere/', 'pub/*.zzz'])
        self.assertEqual(sorted(r[3] for r in sel), ['pub/a.txt', 'pub/sub/b.py', 'top.md'])
        self.assertEqual(unused, ['nothere/', 'pub/*.zzz'])
        self.assertFalse(refused)

    def test_folder_rule_does_not_match_a_sibling_prefix(self):
        self.assertFalse(ex.covers('pub/', 'public/x'))
        self.assertTrue(ex.covers('pub/', 'pub/x'))
        self.assertFalse(ex.covers('pub', 'pub/x'))


class TestExport(Fixture):
    def test_report_mode_exports_only_the_whitelist_from_the_object_store(self):
        self.write('pub/a.txt', 'EDITED IN THE WORK TREE\n')     # not committed: must not be exported
        self.write('pub/untracked.txt', 'x\n')
        rc = self.export('pub/a.txt\npub/sub/\npub/run.sh\ntop.md\n', ['--report'])
        self.assertEqual(rc, 0)
        out = self.root / 'out'
        got = sorted(p.relative_to(out).as_posix() for p in out.rglob('*') if p.is_file() and '.git' not in p.parts)
        self.assertEqual(got, ['EXPORT-MANIFEST.json', 'pub/a.txt', 'pub/run.sh', 'pub/sub/b.py', 'top.md'])
        self.assertEqual((out / 'pub/a.txt').read_text(), 'hello\n')
        self.assertTrue((out / 'pub/run.sh').stat().st_mode & stat.S_IXUSR)
        self.assertFalse((out / 'private').exists())

    def test_the_export_is_a_fresh_repository_with_no_private_object(self):
        self.assertEqual(self.export('pub/a.txt\ntop.md\n', ['--report']), 0)
        out = self.root / 'out'
        self.assertEqual(len(git(out, 'rev-list', '--all').split()), 1)
        self.assertEqual(git(out, 'remote').strip(), b'')
        self.assertNotIn(b'url', (out / '.git/config').read_bytes())
        self.assertFalse((out / '.git/objects/info/alternates').exists())
        private_commit = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        r = subprocess.run(['git', '-C', str(out), 'cat-file', '-t', private_commit], capture_output=True, env=GENV)
        self.assertNotEqual(r.returncode, 0)                      # the private commit is not in the export
        private_blob = git(self.repo, 'rev-parse', 'HEAD:private/secret-notes.txt').decode().strip()
        r = subprocess.run(['git', '-C', str(out), 'cat-file', '-t', private_blob], capture_output=True, env=GENV)
        self.assertNotEqual(r.returncode, 0)
        who = git(out, 'log', '-1', '--format=%an %ae %cn %ce').decode().strip()
        self.assertEqual(who, '%s %s %s %s' % (ex.AUTHOR + ex.AUTHOR))   # the box's git identity is not used
        rep = json.loads((self.root / 'out.json').read_text())
        self.assertEqual({c['check']: c['status'] for c in rep['checks']}['repo'], 'PASS')

    def test_suites_json_is_generated_with_only_the_public_section(self):
        both = {'_doc': 'private doc', 'public': {'suites': ['pub'], 'lint_roots': ['pub']},
                'private': {'suites': ['private/labtools'], 'lint_roots': ['private/labtools']}}
        self.write('canon/ci/suites.json', json.dumps(both))
        self.write('canon/ci/other.py', 'x = 1\n')
        self.commit('suites')
        # a folder rule covers the private file: the generated copy must replace it, not sit beside it
        self.assertEqual(self.export('canon/ci/\npub/a.txt\n', ['--report']), 0)
        out = self.root / 'out'
        got = json.loads((out / 'canon/ci/suites.json').read_text())
        self.assertEqual(got['public'], both['public'])
        self.assertNotIn('private', got)
        self.assertNotIn('private/labtools', (out / 'canon/ci/suites.json').read_text())
        self.assertTrue((out / 'canon/ci/other.py').exists())
        rep = {c['check']: c for c in json.loads((self.root / 'out.json').read_text())['checks']}
        self.assertEqual(rep['paths']['status'], 'PASS')
        self.assertEqual(rep['repo']['status'], 'PASS')
        man = json.loads((out / ex.MANIFEST).read_text())
        self.assertEqual(man['generated'], sorted([ex.MANIFEST, 'canon/ci/suites.json']))
        self.assertIn('canon/ci/suites.json', man['paths'])
        # the private blob is not in the export repository
        priv = git(self.repo, 'rev-parse', 'HEAD:canon/ci/suites.json').decode().strip()
        r = subprocess.run(['git', '-C', str(out), 'cat-file', '-t', priv], capture_output=True, env=GENV)
        self.assertNotEqual(r.returncode, 0)

    def test_a_suites_json_without_a_public_section_is_cannot_run(self):
        self.write('canon/ci/suites.json', json.dumps({'private': {'suites': [], 'lint_roots': []}}))
        self.commit('bad')
        self.assertEqual(self.export('pub/a.txt\n', ['--report']), 2)
        self.assertFalse((self.root / 'out').exists())

    def test_report_names_the_symlink_and_a_stale_rule(self):
        self.assertEqual(self.export('pub/\nnothere/\n', ['--report']), 0)
        rep = json.loads((self.root / 'out.json').read_text())
        paths = {c['check']: c for c in rep['checks']}['paths']
        self.assertEqual(paths['status'], 'FAIL')
        whats = {f['path']: f['what'] for f in paths['findings']}
        self.assertIn('nothere/', whats)
        self.assertIn('pub/link', whats)
        self.assertFalse((self.root / 'out/pub/link').exists())

    def test_strict_mode_removes_the_folder_and_exits_1(self):
        # the pr_check check cannot pass (skipped = not run), so strict mode refuses
        rc = self.export('pub/a.txt\n')
        self.assertEqual(rc, 1)
        self.assertFalse((self.root / 'out').exists())

    def test_out_folder_rules(self):
        wl = 'pub/a.txt\n'
        (self.root / 'full').mkdir()
        (self.root / 'full/x').write_text('x')
        self.assertEqual(self.export(wl, ['--report'], out='full'), 2)                       # not empty
        self.assertEqual(self.export(wl, ['--report'], out='nodir/out'), 2)                  # parent missing
        self.assertEqual(self.export(wl, ['--report'], out='repo/inside'), 2)                # inside a git work tree
        self.assertTrue((self.root / 'full/x').exists())                                     # never touched

    def test_no_whitelist_is_cannot_run(self):
        rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--version', '4.38.40', '--out', str(self.root / 'o2')])
        self.assertEqual(rc, 2)

    def test_whitelist_is_read_from_the_ref(self):
        self.write('canon/ci/export/WHITELIST', '# c\ntop.md\n')
        self.commit('wl')
        with clean_scanners():
            rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--version', '4.38.40', '--out', str(self.root / 'o3'),
                             '--report', '--words', self.words(), '--skip-pr-check', '--isolate', 'none', '--report-file',
                             str(self.root / 'o3.json')])
        self.assertEqual(rc, 0)
        self.assertTrue((self.root / 'o3/top.md').exists())
        self.assertFalse((self.root / 'o3/pub').exists())

    def test_report_file_inside_the_export_is_refused(self):
        (self.root / 'wl.txt').write_text('top.md\n')
        rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--version', '4.38.40', '--out', str(self.root / 'o4'), '--whitelist', str(self.root / 'wl.txt'),
                      '--report-file', str(self.root / 'o4/rep.json')])
        self.assertEqual(rc, 2)


class TestSeriesRecord(Fixture):
    """series-at.json, the release claim: an export of a tree that holds core_public.py holds core_public.py's own record of
    --version and the commit REF names, and of the exported series, written in the export after the scrub. No tag is read
    (the canary exports its candidate before any tag exists); an export without --version is refused."""

    # stands in for canon/darling/core_public.py (its real writer: test_core_public.py SeriesAt; the real one end to end:
    # TestClaimReachesCorePublic): it hashes the series it finds
    WRITER = ("import hashlib, json, os, sys\n"
              "a = sys.argv[1:]\n"
              "assert a[0] == 'series-at' and a[1] == '--release' and a[3] == '--private-commit', a\n"
              "d = 'canon/darling/series'\n"
              "files = {d + '/' + n: hashlib.sha256(open(d + '/' + n, 'rb').read()).hexdigest() for n in sorted(os.listdir(d))}\n"
              "open('canon/darling/series-at.json', 'w').write(json.dumps({'release': a[2], 'private_commit': a[4], 'files': files}) + '\\n')\n")

    def setUp(self):
        super().setUp()
        self.write('canon/darling/core_public.py', self.WRITER)
        self.write('canon/darling/series/0001-D01-a.patch', 'one acmeapp\n')
        self.commit('core')
        self.head = git(self.repo, 'rev-parse', 'HEAD').decode().strip()

    def checks(self):
        return {c['check']: c for c in json.loads((self.root / 'out.json').read_text())['checks']}

    def rewrite(self):
        """a word list that rewrites the fixture's scrub word, so the series file's export is clean and its folder is kept"""
        rules = self.root / 'rules.json'
        rules.write_text(json.dumps({'kinds': {'app_name': 'acmeapp'}, 'scope': [''], 'notes': [], 'tests': [],
                                     'rewrite': [{'find': 'acmeapp', 'replace': 'demoapp', 'category': 'customer-name'}]}))
        return str(rules)

    def test_an_untagged_commit_exports_with_the_claim_of_its_version_and_commit_over_the_scrubbed_bytes(self):
        """the canary's export: no tag on the commit, no origin; SEC-2864 S2: the record is written after the scrub (the scrub
        rewrites the series file the writer hashes)"""
        self.assertEqual(git(self.repo, 'tag', '--points-at', 'HEAD'), b'')
        self.assertEqual(git(self.repo, 'remote'), b'')
        self.assertEqual(self.export('canon/darling/\npub/a.txt\n', ['--report', '--words', self.rewrite(), '--version', '4.38.41']), 0)
        out = self.root / 'out'
        rec = json.loads((out / ex.SERIES_AT_PATH).read_text())
        self.assertEqual((rec['release'], rec['private_commit']), ('4.38.41', self.head))
        patch = out / 'canon/darling/series/0001-D01-a.patch'
        self.assertNotIn('acmeapp', patch.read_text())   # the fixture's scrub word, rewritten
        self.assertEqual(rec['files'], {'canon/darling/series/0001-D01-a.patch': hashlib.sha256(patch.read_bytes()).hexdigest()})
        self.assertIn(ex.SERIES_AT_PATH, json.loads((out / ex.MANIFEST).read_text())['generated'])
        rep = self.checks()
        self.assertEqual((rep['paths']['status'], rep['repo']['status']), ('PASS', 'PASS'))
        self.assertIn(ex.SERIES_AT_PATH, git(out, 'ls-files').decode().split())

    def test_an_export_without_a_version_or_with_a_bad_one_is_refused_and_writes_nothing(self):
        wl = self.root / 'wl.txt'
        wl.write_text('canon/darling/\npub/a.txt\n')
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'out'), '--whitelist', str(wl),
                '--words', self.words(), '--skip-pr-check', '--report', '--isolate', 'none']
        err = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            self.assertEqual(ex.main(argv), 2)
        self.assertIn('--version X.Y.Z is required', err.getvalue())
        self.assertFalse((self.root / 'out').exists())
        for bad in ('alpha-4.38.37', '4.38', 'v4.38.37', '4.38.37-rc1', ''):
            self.assertEqual(self.export('canon/darling/\npub/a.txt\n', ['--report', '--version', bad]), 2, bad)
            self.assertFalse((self.root / 'out').exists(), bad)
        self.assertEqual(self.export('canon/darling/\npub/a.txt\n', ['--report', '--words', self.rewrite(), '--version', '4.38.34.1']), 0)   # a patch label
        self.assertEqual(json.loads((self.root / 'out' / ex.SERIES_AT_PATH).read_text())['release'], '4.38.34.1')

    def test_the_claim_is_the_version_given_and_the_commit_the_ref_names_whatever_tags_it_carries(self):
        git(self.repo, 'tag', 'alpha-4.38.37')   # a tag is never read: the claim is --version's
        git(self.repo, 'tag', 'alpha-9.9.9')
        g = ex.gitcmd(self.repo / '.git')
        self.write('pub/a.txt', 'later\n')
        self.commit('later')
        got = json.loads(ex.series_record(g, 'alpha-4.38.37', self.repo, '4.38.42')[ex.SERIES_AT_PATH])
        self.assertEqual((got['release'], got['private_commit']), ('4.38.42', self.head))   # the tag's commit, not HEAD
        with self.assertRaisesRegex(ex.Refuse, 'nosuch is not a commit'):
            ex.series_record(g, 'nosuch', self.repo, '4.38.42')

    def test_an_export_without_the_tool_writes_no_claim(self):
        self.assertEqual(self.export('pub/a.txt\n', ['--report'], out='plain'), 0)
        self.assertTrue((self.root / 'plain/pub/a.txt').is_file())
        self.assertFalse((self.root / 'plain' / ex.SERIES_AT_PATH).exists())

    def test_a_relative_export_folder_runs_the_writer_in_it(self):
        """SEC-2864 S6: the tool and its cwd are resolved, so a relative OUT runs the export's own writer in the export"""
        out = self.root / 'rel'
        for rel in ('canon/darling/core_public.py', 'canon/darling/series/0001-D01-a.patch'):
            (out / rel).parent.mkdir(parents=True, exist_ok=True)
            (out / rel).write_bytes((self.repo / rel).read_bytes())
        here = os.getcwd()
        os.chdir(self.root)
        try:
            got = ex.series_record(ex.gitcmd(self.repo / '.git'), 'HEAD', Path('rel'), '4.38.37')
        finally:
            os.chdir(here)
        self.assertEqual(json.loads(got[ex.SERIES_AT_PATH])['release'], '4.38.37')

    def test_a_tracked_series_record_is_refused_outright(self):
        """SEC-2864 S2: a committed series-at.json the whitelist covers shipped as is"""
        self.write('canon/darling/series-at.json', '{}\n')
        self.commit('a tracked record')
        self.assertEqual(self.export('canon/darling/\npub/a.txt\n', ['--report']), 0)
        found = [f for f in self.checks()['paths'].get('findings', []) if f['path'] == ex.SERIES_AT_PATH]
        self.assertIn('a tracked series record is never exported', ' '.join(f['what'] for f in found))
        self.assertEqual(self.checks()['paths']['status'], 'FAIL')

    def test_a_writer_that_fails_is_refused(self):
        self.write('canon/darling/core_public.py', 'raise SystemExit("no series")\n')
        self.commit('broken writer')
        self.assertEqual(self.export('canon/darling/\npub/a.txt\n', ['--report']), 2)
        self.assertFalse((self.root / 'out').exists())


class TestClaimReachesCorePublic(Fixture):
    """end to end with the real core_public.py: an untagged commit's export holds the claim, and the exported core_public.py
    reads it as a release series of --version (release_series true, series_release X.Y.Z) cut from that commit"""
    REAL = ('canon/darling/core_public.py', 'canon/darling/base_replay.py', 'canon/darling/tpidrro_rows.py', 'canon/darling/core_record.py')
    # the rest of what series-at.json pins (core_public.py PINNED), as small stand-ins (test_core_public.py TREE)
    TREE = {'canon/darling/series/0001-D01-first.patch': 'one\n',
            'canon/stack/core.json': json.dumps({'darling_tree': {'series': ['D01: first']}}) + '\n',
            'canon/darling/superseded.json': json.dumps({'superseded': {}}) + '\n', 'canon/darling/base.json': '{}\n',
            'canon/darling/base-o2-overrides.diff': '', 'runtime/arm-bootstrap/inputs.lock.json': '{}\n',
            'runtime/arm-hello/hello.lock.json': '{}\n', 'runtime/arm-workqueue/inputs.json': '{}\n'}

    def test_an_untagged_commit_s_export_is_read_as_the_release_series_of_its_version(self):
        for rel in self.REAL:
            self.write(rel, (HERE.parents[2] / rel).read_bytes())
        for rel, text in self.TREE.items():
            self.write(rel, text)
        self.commit('a candidate')
        head = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        self.assertEqual(git(self.repo, 'tag', '--points-at', 'HEAD'), b'')
        clean = ex.result('secrets', 'PASS', 'stub')   # the real sources' own-rule findings are not what this test reads
        with mock.patch.object(ex, 'check_secrets', return_value=clean):
            wl = ''.join(sorted({r.rsplit('/', 1)[0] + '/\n' for r in [*self.REAL, *self.TREE]}))
            rc = self.export(wl, ['--report', '--version', '4.38.41'])
        self.assertEqual(rc, 0, (self.root / 'out.json').read_text()[:2000])
        out = self.root / 'out'
        spec = importlib.util.spec_from_file_location('exported_core_public', out / 'canon/darling/core_public.py')
        cp = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, 'path', list(sys.path)), mock.patch.dict(sys.modules):   # its imports stay in this test
            spec.loader.exec_module(cp)
        at = cp.pinned_series(self.root / 'copy', out / ex.SERIES_AT_PATH, out)
        self.assertEqual((at['release_series'], at['release'], at['private_commit']), (True, '4.38.41', head))
        self.assertEqual(at['commit'], git(out, 'rev-parse', 'HEAD').decode().strip())   # the export's own commit


class TestChecks(Fixture):
    def result(self, name):
        rep = json.loads((self.root / 'out.json').read_text())
        return {c['check']: c for c in rep['checks']}[name]

    def test_licences_runs_the_exports_own_generator_and_fails_on_a_missing_notice(self):
        out = self.root / 'lic'
        self.assertEqual(ex.check_licences(out, dict(os.environ))['status'], 'NOT RUN')   # not exported: never a pass
        gen = out / ex.LEGAL_GEN
        gen.parent.mkdir(parents=True)
        gen.write_text('import sys\nprint("gen_legal: Go module example.org/new@v1.0.0, which ./libexec/frostline-core links, '
                       'is in no component", file=sys.stderr)\nsys.exit(1)\n')
        r = ex.check_licences(out, dict(os.environ))
        self.assertEqual(r['status'], 'FAIL')
        self.assertEqual(r['findings'], [{'path': 'THIRD-PARTY-NOTICES', 'what': 'Go module example.org/new@v1.0.0, which '
                                          './libexec/frostline-core links, is in no component'}])
        gen.write_text('import sys\nsys.exit(3)\n')
        self.assertEqual(ex.check_licences(out, dict(os.environ))['findings'][0]['path'], ex.LEGAL_GEN)   # exit with no line: still a finding
        gen.write_text('import sys, os\nsys.exit(0 if os.getcwd() == %r else 1)\n' % str(out))
        self.assertEqual(ex.check_licences(out, dict(os.environ))['status'], 'PASS')   # run in the export, on its own tree

    def test_scrub_words_in_content_and_in_a_name(self):
        self.write('pub/c.txt', 'the AcmeApp launch\n')
        self.write('pub/acmeapp-notes.txt', 'plain\n')
        self.write('notes/n.txt', 'plain\n')
        self.commit('words')
        self.export('pub/c.txt\npub/acmeapp-notes.txt\nnotes/n.txt\npub/a.txt\n', ['--report'])
        r = self.result('scrub')
        self.assertEqual(r['status'], 'FAIL')
        whats = sorted((f['path'], f['what']) for f in r['findings'])
        self.assertIn(('pub/c.txt', 'scrub words'), whats)
        self.assertIn(('pub/acmeapp-notes.txt', 'a scrub word in the file name'), whats)
        self.assertIn(('notes/n.txt', 'a file of class N (notes that must not ship) is in the export'), whats)
        self.assertNotIn('pub/a.txt', [w[0] for w in whats])

    def test_without_the_word_list_the_export_cannot_run(self):
        # the list also holds the transform's rules: without it nothing is exported, in report mode too
        self.assertEqual(self.export('pub/a.txt\n', ['--report', '--words', str(self.root / 'missing.json')]), 2)
        self.assertFalse((self.root / 'out').exists())

    def test_own_secret_rules_report_path_and_rule_but_never_a_value(self):
        key = fake_key()
        self.write('pub/k.txt', 'x\nkey = %s\n' % key)
        self.write('pub/m.txt', 'mail %s\n' % fake_mail())
        self.write('pub/ok.txt', 'nothing\n')
        self.commit('s')
        self.export('pub/k.txt\npub/m.txt\npub/ok.txt\n', ['--report'])
        r = self.result('secrets')
        self.assertEqual(r['status'], 'FAIL')
        rules = {(f['path'], f['rule']) for f in r['findings'] if f['tool'] == 'own'}
        self.assertIn(('pub/k.txt', 'github-token'), rules)
        self.assertIn(('pub/m.txt', 'email-not-reviewed'), rules)
        self.assertEqual([f['line'] for f in r['findings'] if f['path'] == 'pub/k.txt' and f['tool'] == 'own'], [2])
        self.assertNotIn(key, json.dumps(r))
        self.assertNotIn(fake_mail(), json.dumps(r))
        self.assertFalse([f for f in r['findings'] if f['path'] == 'pub/ok.txt'])

    def test_file_names_with_an_at_sign_are_not_addresses(self):
        self.write('pub/f.txt', 'icon@3x.png @rpath/libx.dylib name@2x.jpg\n')
        self.commit('f')
        self.export('pub/f.txt\n', ['--report'])
        self.assertEqual([f for f in self.result('secrets')['findings'] if f['tool'] == 'own'], [])

    def test_a_reviewed_address_and_a_reviewed_domain_pass(self):
        self.write('pub/m.txt', 'mail %s and %s\n' % (fake_mail(), 'a' + '@' + 'upstream-sample' + '.org'))
        self.commit('s')
        rev = self.root / 'rev'
        rev.write_text('# reviewed\n%s\n*@upstream-sample.org\n' % fake_mail())
        self.export('pub/m.txt\n', ['--report', '--emails', str(rev)])
        self.assertEqual([f for f in self.result('secrets')['findings'] if f['tool'] == 'own'], [])

    def test_an_old_commit_can_take_the_reviewed_lists_of_a_newer_one(self):
        # the public history's release cut is exported with today's rules, so it takes today's reviews of what they make of it
        self.write('pub/m.txt', 'mail %s\n' % fake_mail())
        self.commit('s')
        old = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        self.write('canon/ci/export/EMAILS-REVIEWED', '%s\n' % fake_mail())
        self.commit('reviewed')
        self.export('pub/m.txt\n', ['--report', '--ref', old])
        self.assertEqual([f['path'] for f in self.result('secrets')['findings'] if f['tool'] == 'own'], ['pub/m.txt'])
        self.export('pub/m.txt\n', ['--report', '--ref', old, '--reviewed-ref', 'HEAD'])
        self.assertEqual([f for f in self.result('secrets')['findings'] if f['tool'] == 'own'], [])

    def test_scanner_missing_is_not_run_and_never_a_pass(self):
        self.scanners = False
        with mock.patch.object(ex, 'find_scanner', return_value=(None, 'not here')):
            self.export('pub/a.txt\n', ['--report', '--scanners', str(self.root / 'nodir')])
        r = self.result('secrets')
        self.assertEqual(r['status'], 'NOT RUN')
        self.assertTrue(r['extra']['tools']['own']['ran'])

    def test_a_scanner_that_is_not_the_pinned_build_is_refused(self):
        d = self.root / 'bin'
        d.mkdir()
        (d / 'gitleaks').write_text('#!/bin/sh\nexit 0\n')
        os.chmod(d / 'gitleaks', 0o755)
        path, why = ex.find_scanner('gitleaks', d)
        self.assertIsNone(path)
        self.assertIn('not the pinned', why)

    def test_scanner_pins_cover_both_platforms(self):
        pins = ex.scanner_pins()
        for name in ('gitleaks', 'trufflehog'):
            for k in ('url', 'tarball_sha256', 'binary_sha256'):
                self.assertEqual(sorted(pins[name][k]), ['linux-aarch64', 'linux-x86_64'])
                for v in (pins[name][k].values() if k != 'url' else ()):
                    self.assertRegex(v, r'^[0-9a-f]{64}$')

    def test_format_check_by_leading_bytes_and_the_allowlist(self):
        self.write('pub/m.bin', b'\xcf\xfa\xed\xfe' + b'\0' * 40)
        self.write('pub/e.bin', b'\x7fELF' + b'\0' * 40)
        self.write('pub/z.dat', b'PK\x03\x04' + b'\0' * 40)
        self.write('pub/p.png', b'\x89PNG\r\n\x1a\n' + b'\0' * 40)
        self.write('pub/b.plist', b'bplist00' + b'\0' * 40)
        self.write('pub/rand.bin', b'abc\0def' * 20)
        self.write('pub/ok.txt', 'BMW and BZh and MZ words in text\n')
        self.commit('formats')
        wl = 'pub/m.bin\npub/e.bin\npub/z.dat\npub/p.png\npub/b.plist\npub/rand.bin\npub/ok.txt\n'
        self.export(wl, ['--report'])
        r = self.result('formats')
        found = {f['path']: f['what'] for f in r['findings']}
        self.assertEqual(found, {'pub/m.bin': 'mach-o', 'pub/e.bin': 'elf', 'pub/z.dat': 'zip', 'pub/p.png': 'png',
                                 'pub/b.plist': 'binary-plist', 'pub/rand.bin': 'binary-data'})
        # allowlisted by path AND sha256: a changed file is refused again
        import hashlib
        sha = hashlib.sha256((self.repo / 'pub/p.png').read_bytes()).hexdigest()
        self.write('canon/ci/export/FORMATS-ALLOWED', 'pub/p.png %s  # one fixture\n' % sha)
        self.commit('allow')
        self.export(wl, ['--report'], out='out2')
        rep = json.loads((self.root / 'out2.json').read_text())
        r2 = {c['check']: c for c in rep['checks']}['formats']
        self.assertNotIn('pub/p.png', [f['path'] for f in r2['findings']])
        self.write('pub/p.png', b'\x89PNG\r\n\x1a\n' + b'\1' * 40)
        self.commit('changed')
        self.export(wl, ['--report'], out='out3')
        rep = json.loads((self.root / 'out3.json').read_text())
        r3 = {c['check']: c for c in rep['checks']}['formats']
        self.assertIn('pub/p.png', [f['path'] for f in r3['findings']])

    def test_file_format_edge_cases(self):
        self.assertIsNone(ex.file_format(b'plain text\n'))
        self.assertIsNone(ex.file_format(b''))
        self.assertEqual(ex.file_format(b'RIFF\0\0\0\0WEBPxxxx'), 'riff-webp')
        self.assertEqual(ex.file_format(b'\0\0\0\x18ftypmp42'), 'iso-media')
        self.assertIsNone(ex.file_format('# BMP is a format\n'.encode()))

    def test_replay_cassette_is_refused_by_export_check(self):
        cassette = json.dumps({
            'format': 'frostline-http-replay-cassette',
            'version': 4,
            'upstream': 'http://127.0.0.1:1',
            'requests': {'sha256:' + '0' * 64: [{'status': 200, 'reason': 'OK', 'headers': {}, 'body_b64': ''}]},
        })
        legacy = json.dumps({
            'version': 2,
            'upstream': 'http://127.0.0.1:1',
            'requests': {'k': [{'status': 200, 'reason': 'OK', 'headers': {}, 'body_b64': ''}]},
        })
        key_doc = json.dumps({
            'format': 'frostline-http-replay-key',
            'version': 1,
            'key_b64': 'QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUE=',
        })
        self.write('pub/run.cassette.json', '{}\n')
        self.write('pub/renamed.json', cassette + '\n')
        self.write('pub/legacy.json', legacy + '\n')
        self.write('pub/lab.replay.key', '{}\n')
        self.write('pub/renamed-key.json', key_doc + '\n')
        self.write('pub/ok.json', '{"hello": "world"}\n')
        self.write('pub/login.tape.json', '{}\n')
        self.write('pub/renamed-tape.json', json.dumps({'format': 'frostline-net-tape', 'version': 1, 'entries': []}) + '\n')
        self.commit('cassette')
        self.export('pub/run.cassette.json\npub/renamed.json\npub/legacy.json\n'
                    'pub/lab.replay.key\npub/renamed-key.json\npub/ok.json\npub/login.tape.json\npub/renamed-tape.json\n',
                    ['--report'])
        r = self.result('secrets')
        self.assertEqual(r['status'], 'FAIL')
        hits = {(f['path'], f['rule']) for f in r['findings'] if f['tool'] == 'own'}
        self.assertIn(('pub/run.cassette.json', 'http-replay-cassette'), hits)
        self.assertIn(('pub/renamed.json', 'http-replay-cassette'), hits)
        self.assertIn(('pub/login.tape.json', 'http-replay-cassette'), hits)
        self.assertIn(('pub/renamed-tape.json', 'http-replay-cassette'), hits)
        self.assertIn(('pub/legacy.json', 'http-replay-cassette'), hits)
        self.assertIn(('pub/lab.replay.key', 'http-replay-cassette'), hits)
        self.assertIn(('pub/renamed-key.json', 'http-replay-cassette'), hits)
        self.assertNotIn(('pub/ok.json', 'http-replay-cassette'), hits)


class TestTransform(Fixture):
    """The transform: allow literals, drops, rewrites of text and paths, and the re-pin, before the gate."""

    def rules(self, **kw):
        doc = {'kinds': {'app_name': 'acmeapp', 'lab_host': 'box-[0-9]+'}, 'scope': [''], 'notes': [], 'tests': [],
               'allow': [{'literal': 'acmeapp-public/frostline', 'why': 'the public repository'}],
               'drop': [{'glob': 'pub/customer/', 'category': 'customer-data'}],
               'rewrite': [{'find': 'box-([0-9]+)', 'replace': r'lab-\1', 'category': 'host'},
                           {'find': '(?i)acmeapp', 'replace': 'demoapp', 'category': 'customer-name'}]}
        doc.update(kw)
        p = self.root / 'rules.json'
        p.write_text(json.dumps(doc))
        return str(p)

    def run_export(self, wl, rules, out='out', extra=()):
        code = self.export(wl, ['--report', '--words', rules] + list(extra), out=out)
        rep = json.loads((self.root / (out + '.json')).read_text())
        return code, {c['check']: c for c in rep['checks']}

    def setUp(self):
        super().setUp()
        self.write('pub/AcmeApp-notes.txt', 'ran on box-7 for AcmeApp; repo acmeapp-public/frostline\n')
        self.write('pub/customer/tree.json', '{"screen": "AcmeApp home"}\n')
        (self.repo / 'pub/customer/link').symlink_to('tree.json')
        (self.repo / 'pub/link').unlink()   # the base fixture's symlink: here only the dropped one under pub/customer
        self.commit('transform fixture')

    def test_rewrites_text_and_paths_keeps_allow_literals_and_drops_files(self):
        code, r = self.run_export('pub/\n', self.rules())
        self.assertEqual(code, 0)
        self.assertEqual(r['transform']['status'], 'PASS', r['transform']['findings'])
        out = self.root / 'out'
        self.assertFalse((out / 'pub/AcmeApp-notes.txt').exists())
        self.assertEqual((out / 'pub/demoapp-notes.txt').read_text(), 'ran on lab-7 for demoapp; repo acmeapp-public/frostline\n')
        self.assertFalse((out / 'pub/customer').exists())
        for name in ('paths', 'scrub', 'repo'):
            self.assertEqual(r[name]['status'], 'PASS', (name, r[name]['findings']))
        extra = r['transform']['extra']
        self.assertEqual(extra['dropped_by_category'], {'customer-data': 1})   # the file; the dropped symlink is not refused either
        self.assertEqual(extra['renamed'], {'pub/AcmeApp-notes.txt': 'pub/demoapp-notes.txt'})

    def test_an_allow_literal_that_a_rule_writes_is_not_rewritten_by_a_later_rule(self):
        rules = self.rules(rewrite=[{'find': 'box-([0-9]+)', 'replace': r'lab-\1', 'category': 'host'},
                                    {'find': '(?i)acmeapp(?!-public)', 'replace': 'demoapp', 'category': 'customer-name'},
                                    {'find': 'repo [a-z-]+/frostline', 'replace': 'repo acmeapp-public/frostline', 'category': 'repo'},
                                    {'find': 'public', 'replace': 'open', 'category': 'repo'}])
        self.write('pub/AcmeApp-notes.txt', 'ran on box-7 for AcmeApp; repo private-one/frostline; public\n')
        self.commit('two rules in a row')
        code, r = self.run_export('pub/\n', rules)
        self.assertEqual(code, 0, r['transform']['findings'])
        self.assertEqual((self.root / 'out/pub/demoapp-notes.txt').read_text(), 'ran on lab-7 for demoapp; repo acmeapp-public/frostline; open\n')

    PATCH = ('From 1 Mon Sep 17 00:00:00 2001\nSubject: [PATCH] D1: {head}\n\n---\n a.c | 1 +\n'
             'diff --git a/a.c b/a.c\n--- a/a.c\n+++ b/a.c\n@@ -1 +1,2 @@\n+// {body}\n x\n')

    SERIES = 'canon/darling/series/0001-x.patch'
    WL = 'pub/\ncanon/darling/series/\n'

    def test_a_patch_message_is_reworded_and_its_diff_kept(self):
        self.write(self.SERIES, self.PATCH.format(head='seen on AcmeApp', body='a slot fix'))
        self.commit('a patch with a customer name in its message')
        code, r = self.run_export(self.WL, self.rules())
        self.assertEqual(code, 0, r['transform']['findings'])
        self.assertEqual((self.root / 'out' / self.SERIES).read_text(), self.PATCH.format(head='seen on demoapp', body='a slot fix'))

    def test_a_rule_that_matches_a_series_patch_diff_is_refused(self):
        self.write(self.SERIES, self.PATCH.format(head='a fix', body='seen on AcmeApp'))
        self.commit('a patch with a customer name in an added line')
        self.assertEqual(self.export(self.WL, ['--report', '--words', self.rules()]), 2)
        self.assertFalse((self.root / 'out' / self.SERIES).exists())

    def test_a_re_pin_that_reaches_a_series_patch_diff_is_refused(self):
        notes = (self.repo / 'pub/AcmeApp-notes.txt').read_bytes()
        self.write(self.SERIES, self.PATCH.format(head='a fix', body='pins ' + hashlib.sha256(notes).hexdigest()))
        self.commit('a patch whose added line pins a file the export rewrites')
        self.assertEqual(self.export(self.WL, ['--report', '--words', self.rules()]), 2)

    def test_a_patch_outside_the_series_is_rewritten_as_before(self):
        self.write('pub/other/0001-x.patch', self.PATCH.format(head='a fix', body='seen on AcmeApp'))
        self.commit('a patch outside the Darling series')
        code, r = self.run_export('pub/\n', self.rules())
        self.assertEqual(code, 0, r['transform']['findings'])
        self.assertEqual((self.root / 'out/pub/other/0001-x.patch').read_text(), self.PATCH.format(head='a fix', body='seen on demoapp'))

    def test_a_pinned_diff_exception_allows_that_change_only(self):
        p = 'canon/darling/series/0001-x.patch'
        old, new = (self.PATCH.format(head='a fix', body=b).encode() for b in ('seen on AcmeApp', 'seen on demoapp'))
        d = lambda data: data[data.index(b'---'):]
        pin = {p: (hashlib.sha256(d(old)).hexdigest(), hashlib.sha256(d(new)).hexdigest())}
        ex.patch_body_kept(p, old, new, pin)
        with self.assertRaises(ex.Refuse):
            ex.patch_body_kept(p, old, new.replace(b'demoapp', b'otherapp'), pin)
        with self.assertRaises(ex.Refuse):
            ex.patch_body_kept(p, old, new, {})

    def test_each_diff_exception_names_the_series_file_as_it_is(self):
        root = Path(__file__).resolve().parents[3]
        for path, pin in ex.DIFF_EXCEPTIONS.items():   # the private bytes, or in the public tree the exported ones
            data = (root / path).read_bytes()
            m = ex._PATCH_BODY.search(data)
            self.assertIn(hashlib.sha256(data[m.start():]).hexdigest(), pin,
                             '%s changed: reword it so the export is an identity and drop its exception' % path)

    def test_a_rewritten_copyright_or_offer_line_is_refused(self):
        for name, line in (('NOTICE', 'Copyright (C) 2026 AcmeApp Corp.'), ('pub/LICENSE.head', 'AcmeApp Corp. makes this offer.'),
                           ('pub/THIRD-PARTY-NOTICES', '(c) AcmeApp')):
            with self.subTest(path=name):
                self.write(name, 'a notice\n%s\n' % line)
                self.commit('a legal line with a customer name')
                self.assertEqual(self.export('pub/\nNOTICE\n', ['--report', '--words', self.rules()]), 2)
                self.assertFalse((self.root / 'out').exists())
                self.write(name, 'a notice\n')

    def test_other_lines_of_a_notice_and_other_files_are_rewritten_as_before(self):
        self.write('NOTICE', 'Copyright (C) 2026 The authors\nfirst run with AcmeApp\n')
        self.write('pub/notes.txt', 'Copyright (C) 2026 AcmeApp\n')
        self.commit('a customer name outside a legal line')
        code, r = self.run_export('pub/\nNOTICE\n', self.rules())
        self.assertEqual(code, 0, r['transform']['findings'])
        self.assertEqual((self.root / 'out/NOTICE').read_text(), 'Copyright (C) 2026 The authors\nfirst run with demoapp\n')
        self.assertEqual((self.root / 'out/pub/notes.txt').read_text(), 'Copyright (C) 2026 demoapp\n')

    def test_a_stale_rule_fails_the_transform(self):
        rules = self.rules(drop=[{'glob': 'pub/customer/', 'category': 'customer-data'}, {'glob': 'pub/gone/', 'category': 'x'}])
        _, r = self.run_export('pub/\n', rules)
        self.assertEqual(r['transform']['status'], 'FAIL')
        self.assertIn('stale drop rule', r['transform']['findings'][0]['what'])

    def test_a_replacement_that_the_gate_refuses_is_refused_up_front(self):
        rules = self.rules(rewrite=[{'find': 'box-7', 'replace': 'acmeapp-7', 'category': 'host'}])
        self.assertEqual(self.export('pub/\n', ['--report', '--words', rules]), 2)

    def test_a_rule_with_leading_flags_works_and_a_rule_that_cannot_combine_is_refused(self):
        rules = self.rules(rewrite=[{'find': 'box-([0-9]+)', 'replace': r'lab-\1', 'category': 'host'},
                                    {'find': '(?is)acmeapp', 'replace': 'demoapp', 'category': 'customer-name'}])
        code, r = self.run_export('pub/\n', rules)
        self.assertEqual(code, 0, r['transform']['findings'])
        self.assertEqual(r['scrub']['status'], 'PASS', r['scrub']['findings'])
        rules = self.rules(rewrite=[{'find': 'box(?i)-7', 'replace': 'lab-7', 'category': 'host'}])
        self.assertEqual(self.export('pub/\n', ['--report', '--words', rules]), 2)

    def test_what_no_rule_covers_is_still_refused_by_the_gate(self):
        rules = self.rules(rewrite=[{'find': 'box-([0-9]+)', 'replace': r'lab-\1', 'category': 'host'}])
        _, r = self.run_export('pub/\n', rules)
        self.assertEqual(r['scrub']['status'], 'FAIL')

    def test_a_comments_rule_counts_its_hits_and_is_stale_when_only_strings_match(self) -> None:
        scoped = {'find': r' ?\(SEC-[0-9]+\)', 'replace': '', 'category': 'process', 'scope': 'comments'}
        rules = self.rules(rewrite=[{'find': 'box-([0-9]+)', 'replace': r'lab-\1', 'category': 'host'},
                                    {'find': '(?i)acmeapp', 'replace': 'demoapp', 'category': 'customer-name'}, scoped])
        self.write('pub/k_test.go', 'package k\n\nvar cases = map[string]int{"a key (SEC-1)": 1}\n')
        self.commit('string only')
        _, r = self.run_export('pub/\n', rules)
        self.assertEqual(r['transform']['status'], 'FAIL')
        self.assertIn('stale rewrite rule', r['transform']['findings'][0]['what'])
        self.write('pub/k_test.go', 'package k\n\n// cases (SEC-1)\nvar cases = map[string]int{"a key (SEC-1)": 1}\n')
        self.commit('a comment too')
        _, r = self.run_export('pub/\n', rules, out='two')
        self.assertEqual(r['transform']['status'], 'PASS', r['transform']['findings'])
        self.assertEqual(r['transform']['extra']['rewrites_by_rule']['2'], 1)
        self.assertEqual((self.root / 'two/pub/k_test.go').read_text(), 'package k\n\n// cases\nvar cases = map[string]int{"a key (SEC-1)": 1}\n')

    def test_a_pin_of_a_rewritten_file_is_re_pinned(self):
        import hashlib
        before = (self.repo / 'pub/AcmeApp-notes.txt').read_bytes()
        self.write('pub/pins.json', json.dumps({'notes': hashlib.sha256(before).hexdigest()}))
        self.commit('pins')
        _, r = self.run_export('pub/\n', self.rules())
        after = (self.root / 'out/pub/demoapp-notes.txt').read_bytes()
        self.assertEqual(json.loads((self.root / 'out/pub/pins.json').read_text())['notes'], hashlib.sha256(after).hexdigest())
        self.assertEqual(r['transform']['extra']['repin_files'], 1)

    def recipe(self, doc):
        self.write('pub/core.json', json.dumps(doc, indent=2) + '\n')
        self.commit('recipe')

    def test_an_unpin_removes_the_pins_of_tracked_files_the_export_leaves_out(self):
        self.recipe({'sources': {'a.txt': 'a' * 64, 'customer/tree.json': 'b' * 64, 'lab-made.txt': 'c' * 64},
                     'notes': {'secret-notes.txt': 'd' * 64}, 'other': {'secret-notes.txt': 'e' * 64}})
        rules = self.rules(unpin=[{'file': 'pub/core.json', 'roots': {'sources': 'pub/', 'notes': 'private/'}}])
        _, r = self.run_export('pub/\n', rules)
        self.assertEqual(r['transform']['status'], 'PASS', r['transform']['findings'])
        # the dropped file and the file the whitelist leaves out lose their pins; a file REF does not track (made on a lab
        # before a seal) keeps its pin, and a key no rule names is left as it is
        self.assertEqual(json.loads((self.root / 'out/pub/core.json').read_text()),
                         {'sources': {'a.txt': 'a' * 64, 'lab-made.txt': 'c' * 64}, 'notes': {}, 'other': {'secret-notes.txt': 'e' * 64}})
        self.assertEqual(r['transform']['extra']['unpinned'], {'pub/core.json': ['private/secret-notes.txt', 'pub/customer/tree.json']})

    def test_an_unpin_that_removes_nothing_or_names_a_recipe_that_is_not_exported_is_stale(self):
        self.recipe({'sources': {'a.txt': 'a' * 64}})
        for f in ('pub/core.json', 'private/core.json'):
            _, r = self.run_export('pub/\n', self.rules(unpin=[{'file': f, 'roots': {'sources': 'pub/'}}]))
            self.assertEqual(r['transform']['status'], 'FAIL', f)
            self.assertIn('stale unpin rule', r['transform']['findings'][0]['what'])

    def test_an_unpin_refuses_a_recipe_it_could_not_write_back_in_the_same_form(self):
        self.write('pub/core.json', json.dumps({'sources': {'a.txt': 'a' * 64}}) + '\n')
        self.commit('one-line recipe')
        self.assertEqual(self.export('pub/\n', ['--report', '--words', self.rules(unpin=[{'file': 'pub/core.json', 'roots': {'sources': 'pub/'}}])]), 2)

    def test_words_inside_a_gzip_member_are_found(self):
        import gzip as gz
        self.write('pub/log.gz', gz.compress(b'crash on box-9\n', mtime=0))
        self.commit('gz')
        _, r = self.run_export('pub/\n', self.rules())
        self.assertEqual(r['scrub']['status'], 'FAIL')
        self.assertIn('pub/log.gz!gunzip', [f['path'] for f in r['scrub']['findings']])

    def test_words_inside_an_encoded_field_are_found(self):
        # SEC-history-h12 P2: base64, hex and escaped runs of 20 or more characters are read decoded, gzip inside them too;
        # a word no rule rewrites is refused
        import base64 as b64
        import gzip as gz
        for name, enc in (('b64', b64.b64encode(b'ssh zzprivate frostline mcp').decode()),
                          ('url', b64.urlsafe_b64encode(b'\xfb\xff ssh zzprivate frostline mcp').decode().rstrip('=')),
                          ('hex', b'ssh zzprivate frostline mcp'.hex()),
                          ('esc', ''.join('\\u%04x' % ord(c) for c in 'ssh zzprivate')),
                          ('pct', ''.join('%%%02X' % ord(c) for c in 'ssh zzprivate')),
                          ('gzb64', b64.b64encode(gz.compress(b'crash on zzprivate\n', mtime=0)).decode())):
            with self.subTest(name):
                self.write('pub/case.json', json.dumps({'stdout': enc}) + '\n')
                self.commit(name)
                _, r = self.run_export('pub/\n', self.rules(kinds={'people': 'zzprivate'}), out='out-' + name)
                self.assertEqual(r['scrub']['status'], 'FAIL')
                self.assertIn('pub/case.json!decoded', [f['path'] for f in r['scrub']['findings']])

    def test_an_encoded_field_gets_the_rewrites_inside_it_and_keeps_its_encoding(self):
        # SEC-history-h12 P2: an old commit's fixture hid a word in base64 and hex; the export rewrites inside the field, so the
        # export of that commit (and the public history built from it) is clean, and a clean or binary field is never touched
        import base64 as b64
        hidden = b'{"run": "/var/lib/acmeapp-launch/r/1", "host": "ssh dev@box-7"}'
        clean = b'{"run": "/var/lib/demoapp-launch/r/1", "host": "ssh dev@lab-7"}'
        png = b64.b64encode(b'\x89PNG\0' * 8).decode()
        plain = b64.b64encode(b'nothing private in this field at all').decode()
        self.write('pub/case.json', json.dumps({'a': b64.b64encode(hidden).decode(), 'b': hidden.hex().upper(),
                                                'c': b64.urlsafe_b64encode(b'\xfb' + hidden).decode().rstrip('='), 'png': png,
                                                'plain': plain}) + '\n')
        self.commit('encoded')
        _, r = self.run_export('pub/\n', self.rules())
        self.assertEqual(r['scrub']['status'], 'PASS', r['scrub']['findings'])
        self.assertEqual(r['transform']['extra']['encoded_runs_rewritten'], 3)
        got = json.loads((self.root / 'out/pub/case.json').read_text())
        self.assertEqual(b64.b64decode(got['a']), clean)
        self.assertEqual(bytes.fromhex(got['b']), clean)
        self.assertTrue(got['b'].isupper())
        self.assertEqual(b64.urlsafe_b64decode(got['c'] + '=' * (-len(got['c']) % 4)), b'\xfb' + clean)
        self.assertNotIn('=', got['c'])
        self.assertEqual((got['png'], got['plain']), (png, plain))

    def test_a_network_word_inside_an_encoded_field_becomes_a_documentation_value(self):
        import base64 as b64
        lab = '.'.join(['10', '0', '0', '5'])
        self.write('pub/case.json', json.dumps({'in': b64.b64encode(('tcp://%s:5432/app' % lab).encode()).decode()}) + '\n')
        self.commit('net')
        rules = self.rules(kinds={'app_name': 'acmeapp', 'lab_host': 'box-[0-9]+',
                                  'network': r'(?<![0-9])10\.[0-9]{1,3}\.[0-9]{1,3}\.[0-9]{1,3}(?![0-9])'})
        _, r = self.run_export('pub/\n', rules)
        self.assertEqual(r['scrub']['status'], 'PASS', r['scrub']['findings'])
        got = json.loads((self.root / 'out/pub/case.json').read_text())
        self.assertEqual(b64.b64decode(got['in']), b'tcp://192.0.2.5:5432/app')

    def test_an_allow_for_a_file_covers_what_its_encoded_fields_hide(self):
        import base64 as b64
        self.write('pub/case.json', json.dumps({'stdout': b64.b64encode(b'fixture runs on box-1 only').decode()}) + '\n')
        self.commit('allowed')
        _, r = self.run_export('pub/\n', self.rules(allow=[{'literal': 'box-1', 'why': 't', 'paths': ['pub/case.json']}]))
        self.assertEqual(r['scrub']['status'], 'PASS', r['scrub']['findings'])

    def test_text_that_only_looks_encoded_is_not_read_as_a_finding(self):
        self.write('pub/ids.txt', 'TestReviewCorpusLosesEverySecretAShapeCanName canon/go/domain/redact/testdata/review\n' + 'ab' * 40 + '\n')
        self.commit('plain')
        _, r = self.run_export('pub/\n', self.rules())
        self.assertEqual(r['scrub']['status'], 'PASS', r['scrub']['findings'])

    def test_the_same_ref_and_rules_give_the_same_commit(self):
        rules = self.rules()
        self.run_export('pub/\n', rules, out='one')
        self.run_export('pub/\n', rules, out='two')
        self.assertEqual(git(self.root / 'one', 'rev-parse', 'HEAD'), git(self.root / 'two', 'rev-parse', 'HEAD'))

    def test_author_is_a_placeholder_unless_given(self):
        self.run_export('pub/\n', self.rules(), out='one')
        self.assertEqual(git(self.root / 'one', 'log', '-1', '--format=%an <%ae>').decode().strip(), '%s <%s>' % ex.AUTHOR)
        self.run_export('pub/\n', self.rules(), out='two', extra=['--author', 'Root Name <root@frostline.invalid>'])
        self.assertEqual(git(self.root / 'two', 'log', '-1', '--format=%an <%ae>').decode().strip(), 'Root Name <root@frostline.invalid>')


class TestAllowScope(unittest.TestCase):
    """SEC-3163 folds 4 and 5: an allow literal with `paths` lets the gate through only in those files (the transform still
    masks it everywhere, so no rewrite changes it), and where two literals start at one byte the longer one is taken."""

    def test_an_allow_with_paths_is_masked_for_the_gate_only_there(self) -> None:
        spec = ex.Spec({'allow': [{'literal': 'acme/repo', 'paths': ['README.md', 'docs/']}]}, None)
        self.assertNotIn(b'acme/repo', spec.mask(b'see acme/repo', 'README.md'))
        self.assertNotIn(b'acme/repo', spec.mask(b'see acme/repo', 'docs/a.md'))
        self.assertIn(b'acme/repo', spec.mask(b'see acme/repo', 'src/a.py'))
        self.assertNotIn(b'acme/repo', spec.mask(b'see acme/repo'))   # the transform: every literal, every file
        self.assertEqual(spec.unmask(spec.mask(b'see acme/repo')), b'see acme/repo')

    def test_the_longer_literal_is_masked_first(self) -> None:
        spec = ex.Spec({'allow': [{'literal': 'acme'}, {'literal': 'acme/repo-docs'}]}, None)
        self.assertNotIn(b'repo-docs', spec.mask(b'acme/repo-docs'))   # one token, not 'acme' and a bare '/repo-docs'
        self.assertEqual(spec.unmask(spec.mask(b'acme/repo-docs and acme')), b'acme/repo-docs and acme')

    def test_a_path_rule_is_the_whitelist_s(self) -> None:
        with self.assertRaises(ex.Refuse):
            ex.Spec({'allow': [{'literal': 'acme/repo', 'paths': ['../x']}]}, None)

    def test_kit_paths_hold_for_the_kit_gate_only(self) -> None:
        # 12-19: the kit ships canon/stack/legal/LICENSE as ./LICENSE; the repository's own LICENSE (plain GPL) stays refused
        sc = ex.load_scrub()
        cfg = {'allow': [{'literal': 'acme corp', 'paths': ['legal/LICENSE'], 'kit_paths': ['LICENSE']}]}
        for kit, path, held in ((True, 'LICENSE', True), (True, 'legal/LICENSE', True), (True, 'x/LICENSE', False),
                                (False, 'LICENSE', False), (False, 'legal/LICENSE', True)):
            with self.subTest(kit=kit, path=path):
                rx = sc.allow_for(sc.allow_rules(cfg, kit=kit), path, {})
                self.assertEqual(bool(rx and rx.search(b'by acme corp.')), held)
        self.assertNotIn('kit_paths', str(ex.Spec(cfg, None).allow))   # the export reads paths only
        for bad in ([''], ['stack/'], ['/LICENSE'], ['*'], ['../LICENSE'], [3]):
            with self.subTest(bad=bad), self.assertRaises(sc.CannotRun):
                sc.allow_rules({'allow': [{'literal': 'acme corp', 'paths': ['a'], 'kit_paths': bad}]}, kit=True)
        with self.assertRaises(sc.CannotRun):   # an allow for every file needs no member names: one is a mistake
            sc.allow_rules({'allow': [{'literal': 'acme corp', 'kit_paths': ['LICENSE']}]})

    @unittest.skipUnless((HERE.parent.parent / 'valtools/common/scrub-words.json').is_file(),
                         'the scrub word list is private: no public checkout has it')
    def test_the_kit_licence_passes_the_gate_and_the_holder_elsewhere_does_not(self) -> None:
        import tarfile
        holder = 'Copyright (C) 2026 ' + 'Crowd' + 'Volt Corp. and the Frostline contributors\n'
        offer = 'Crowd' + 'Volt Corp. makes this offer.\n'
        with tempfile.TemporaryDirectory() as d:
            for member, rc in (('LICENSE', 0), ('README.md', 1), ('stack/LICENSE', 1)):
                with self.subTest(member=member):
                    kit = Path(d) / 'k.tar'
                    with tarfile.open(kit, 'w') as t:
                        data = (holder + 'GPL text\n' + offer).encode()
                        info = tarfile.TarInfo('./' + member)
                        info.size = len(data)
                        t.addfile(info, io.BytesIO(data))
                    run = subprocess.run([sys.executable, '-B', str(HERE.parent / 'scrub_check.py'), '--gate', '--kit', str(kit),
                                          '--words', str(HERE.parent.parent / 'valtools/common/scrub-words.json')],
                                         capture_output=True, text=True, timeout=120, env=GENV)
                    self.assertEqual(run.returncode, rc, run.stdout[-2000:] + run.stderr[-2000:])


class TestMaskSkipsAbsentLiterals(unittest.TestCase):
    """An allow literal that is not in the data runs no pattern: each pattern holds its literal as it is, so it cannot match,
    and one that starts with a look-behind gets no fast literal search (4.38.47's export spent 784 s of 1385 s in them, #3238).
    What mask writes is what running every pattern writes."""

    LITERALS = [{'literal': 'acme'}, {'literal': 'acme/repo-docs'}, {'literal': 'owner/repo', 'edge': r'\.git'},
                {'literal': 'build.example', 'paths': ['docs/']}, {'literal': '.'.join(['10', '1', '2', '3'])}]

    class Seen:
        def __init__(self, rx, seen):
            self.rx, self.seen = rx, seen

        def sub(self, *a):
            self.seen.append(self.rx.pattern)
            return self.rx.sub(*a)

        def finditer(self, *a):
            self.seen.append(self.rx.pattern)
            return self.rx.finditer(*a)

    def watched(self):
        spec, seen = ex.Spec({'allow': self.LITERALS}, None), []
        spec.allow = [(lit, why, paths, self.Seen(rx, seen)) for lit, why, paths, rx in spec.allow]
        return spec, seen

    def test_a_literal_not_in_the_data_runs_no_pattern(self) -> None:
        spec, seen = self.watched()
        self.assertEqual(spec.mask(b'nothing allowed here'), b'nothing allowed here')
        self.assertEqual(seen, [])
        spec.mask(b'see acme')
        self.assertEqual(len(seen), 1)
        seen.clear()
        data = b'# a comment with foo\nx = 1\n'
        self.assertEqual(ex._rewrite_comments(spec, 'a.py', spec.mask(data), re.compile(b'foo'), b'bar')[1], 1)
        self.assertEqual(seen, [])

    def test_the_same_bytes_as_every_pattern(self) -> None:
        spec = ex.Spec({'allow': self.LITERALS}, None)

        def every(data, path=None):
            for i, (_, _, paths, rx) in enumerate(spec.allow):
                if path is None or not paths or any(ex.covers(g, ex.source_path(path)) for g in paths):
                    data = rx.sub(lambda _m, t=b'\0%d\0' % i: t, data)
            return data
        ip = '.'.join(['10', '1', '2', '3'])
        for text in ('acme/repo-docs and acme', 'owner/repo.git, owner/repos', 'build.example at %s, %s.5' % (ip, ip),
                     'acmes xacme acme-x', '', 'no literal'):
            for path in (None, 'docs/a.md', 'src/a.py'):
                with self.subTest(text=text, path=path):
                    self.assertEqual(spec.mask(text.encode(), path), every(text.encode(), path))


class TestAllowToken(unittest.TestCase):
    """SEC-history-export F3: an allow literal masks a whole value, never the start of a longer one (an allowed address hid a
    lab address it began); what may not touch it is what would extend a value of its kind. Addresses are joined at run time,
    so this file holds none for the export's own scrub to read."""

    def masked(self, lit, text):
        spec = ex.Spec({'allow': [{'literal': lit}]}, None)
        out = spec.mask(text.encode())
        self.assertEqual(spec.unmask(out), text.encode())
        return lit.encode() not in out

    def test_an_address_literal_is_one_address(self) -> None:
        lit = '.'.join(['10', '1', '2', '3'])
        for text in ('at %s', '(%s)', '%s:7400', '%s/8', '"%s"', 'dial %s.', '\\n%s\\n', 'A-%s queued', 'x%sA'):
            with self.subTest(text):
                self.assertTrue(self.masked(lit, text % lit))
        for text in ('dogfood@%s4', '%s.5', '1.%s', '1%s', '%s9:80'):
            with self.subTest(text):
                self.assertFalse(self.masked(lit, text % lit))

    def test_an_ipv6_literal_is_one_address(self) -> None:
        lit = ':'.join(['fd7a', '115c', 'a1e0', '', '5'])
        for text in ('[%s]:7401', '%s/128', 'x %s.'):
            with self.subTest(text):
                self.assertTrue(self.masked(lit, text % lit))
        for text in ('%s3', '%s:1a2b', '%sf', 'a%s'):
            with self.subTest(text):
                self.assertFalse(self.masked(lit, text % lit))

    def test_a_host_literal_is_one_name(self) -> None:
        self.assertTrue(self.masked('tail.example', 'box.tail.example:443'))
        self.assertTrue(self.masked('tail.example', 'vm-1.tail.example'))
        for text in ('tail.example.attacker', 'tail.examples', 'my-tail.example', 'mytail.example'):
            with self.subTest(text):
                self.assertFalse(self.masked('tail.example', text))

    def test_a_literal_ending_in_punctuation_keeps_that_end_open(self) -> None:
        self.assertTrue(self.masked('AF_INET, "10.2.', 'AF_INET, "10.2.3.4"'))

    def test_the_gate_reads_the_same_values(self) -> None:
        sc = ex.load_scrub()
        lit = '.'.join(['10', '1', '2', '3'])
        rx = sc.allow_for(sc.allow_rules({'allow': [{'literal': lit}]}), 'a.py', {})
        self.assertIsNone(rx.search(('dogfood@%s4' % lit).encode()))
        self.assertTrue(rx.search(('dogfood@%s ' % lit).encode()))


class TestAllowEdge(unittest.TestCase):
    """SEC-3165 fold 1: the public repository's path is allowed, and the private one rewritten to it, only where a boundary
    follows: never `owner/repo-private`, `owner/repox` or `owner/repo/../x`."""

    EDGE = '(?:\\.git)?(?:\\Z|[\\s\'"`]|[)#](?![^\\s\'"`]*(?:\\.\\.|%2[eE]|%25|\\\\))|@(?:v|alpha-)\\d(?![^\\s\'"`]*(?:\\.\\.|%2[eE]|%25|\\\\))|/(?![^\\s\'"`]*(?:\\.\\.|%2[eE]|%25|\\\\))[^./\\s])'
    # SEC-3165 delta-2's sets, as what follows the path
    GOOD = tuple('acme/repo' + end for end in ('', '@v0.1.0', '@alpha-4.38.43', '`', '.git', '.git)', '/blob/main/README.md', '#x', ' now', '"'))
    BAD = tuple('acme/repo' + end for end in ('@evil', '@v', '.git/../', '.git.x', '/%2e%2e/', '/x/../../', '/x\\..\\..\\', '-private', 'x',
                                              '/../', '.github', '/.', '/x/%2E./', '@main', '@<sha>', '/.hidden', '.gitx',
                                              '/blob\\main', '/x)/../../', '/x#/../../', '/%252e%252e/',   # SEC-oss-repo LOW-1
                                              ')/../../', '#/../../', '.git)/../../', '@v1/../../',
                                              '@alpha-', '@alphax1', '@alpha-1/../../'))   # and its delta read

    def test_an_allow_with_an_edge_is_masked_only_before_it(self) -> None:
        spec = ex.Spec({'allow': [{'literal': 'acme/repo', 'edge': self.EDGE}]}, None)
        for text in self.GOOD:
            with self.subTest(text):
                self.assertNotIn(b'acme/repo', spec.mask(text.encode(), 'README.md'))
                self.assertEqual(spec.unmask(spec.mask(text.encode())), text.encode())
        for text in self.BAD:
            with self.subTest(text):
                self.assertIn(b'acme/repo', spec.mask(text.encode(), 'README.md'))

    @unittest.skipUnless((HERE.parents[2] / 'canon/valtools/common/scrub-words.json').is_file(),
                         'the public tree holds no private part: the private word list')
    def test_the_real_rewrite_and_allow_end_at_a_boundary(self) -> None:
        # both names come from the word list: this file is exported and scrubbed too, and holds neither
        words = json.loads((HERE.parents[2] / 'canon/valtools/common/scrub-words.json').read_text())
        allow, rule = next((a, r) for r in words['rewrite'] for a in words['allow'] if a['literal'] == r['replace'])
        old, new = re.split(r'\(\?[=:]', rule['find'].removeprefix('(?i)'))[0], allow['literal']
        for text in self.GOOD:
            with self.subTest(text):
                self.assertEqual(re.sub(rule['find'], rule['replace'], text.replace('acme/repo', old)), text.replace('acme/repo', new))
                self.assertRegex(text.replace('acme/repo', new), re.escape(new) + '(?=%s)' % allow['edge'])
        for text in self.BAD:
            with self.subTest(text):
                self.assertEqual(re.sub(rule['find'], rule['replace'], text.replace('acme/repo', old)), text.replace('acme/repo', old))
                self.assertNotRegex(text.replace('acme/repo', new), re.escape(new) + '(?=%s)' % allow['edge'])


class TestAllowLookBehind(unittest.TestCase):
    """Only an address literal refuses a digit before it: a Go symbol table stores a module path right after a length byte,
    which is often an ASCII digit (the 4.38.46 kit read `\\x000github.com/...` as a hit). The export's mask and the scrub
    gate read an allow literal with one function; CASES pins that they agree."""

    CASES = (('github.com/acme/mod', b'\x000github.com/acme/mod/x', True),   # Go symbol table shape
             ('github.com/acme/mod', b'7github.com/acme/mod', True),
             ('github.com/acme/mod', b'xgithub.com/acme/mod', False),   # a letter before still makes a longer name
             ('github.com/acme/mod', b'-github.com/acme/mod', False),
             ('example.com', b'lab1example.com', False),   # SEC-3369 M1: a digit after a name's letters
             ('example.com', b'x-1example.com', False),
             ('example.com', b'\x0012example.com', False),   # two digits
             ('example.com', b' 1example.com', True),
             ('acme-host', b'zacme-host', False),
             ('acme-host', b'1acme-host', True),
             ('192.0.2.4', b'1192.0.2.4', False),   # a digit before an address makes a longer address
             ('192.0.2.4', b'7.192.0.2.4', False),
             ('192.0.2.4', b'x192.0.2.4', True),
             ('198.51.100.0/24', b'2198.51.100.0/24', False),
             ('198.51.100.0/24', b' 198.51.100.0/24', True))

    def gate_masks(self, lit: str, text: bytes) -> bool:
        sc = ex.load_scrub()
        allow = sc.allow_for(sc.allow_rules({'allow': [{'literal': lit}]}), 'x.txt', {})
        return lit.encode() not in allow.sub(lambda m: b'\0' * len(m.group(0)), text)

    def test_a_digit_before_refuses_only_an_address(self) -> None:
        for lit, text, masked in self.CASES:
            with self.subTest(lit=lit, text=text):
                spec = ex.Spec({'allow': [{'literal': lit}]}, None)
                self.assertEqual(lit.encode() not in spec.mask(text, 'x.txt'), masked)
                self.assertEqual(self.gate_masks(lit, text), masked)


class TestCommentScope(unittest.TestCase):
    """A rewrite rule with "scope": "comments" changes comment text only: a string literal, data and code stay byte for byte."""

    RULES = [{'find': r' ?\((?:SEC|REV)-[^()\n]*\)', 'replace': '', 'category': 'process', 'scope': 'comments'},
             {'find': r'inbox/root/[A-Za-z0-9_.-]+\.md', 'replace': 'a private note', 'category': 'process', 'scope': 'comments'}]

    def spec(self, rules: list | None = None, allow: tuple = ()) -> ex.Spec:
        return ex.Spec({'allow': [{'literal': a} for a in allow], 'rewrite': self.RULES if rules is None else rules}, None)

    def rewrite(self, path: str, text: str, spec: ex.Spec | None = None) -> tuple[str, int]:
        hits = collections.Counter()
        out = ex._rewrite(spec or self.spec(), path, text.encode(), hits)
        return out.decode(), sum(hits.values())

    def test_go_comments_change_and_a_map_key_does_not(self) -> None:
        src = ('package redact\n\n// keys inside keys (SEC-2527 F3), see inbox/root/X.md\nvar cases = map[string]string{\n'
               '\t"a key inside a key (SEC-2527 F3)": "v", /* a block (REV-1 M2) */\n'
               '\t`raw (SEC-9) // not a comment`: \'(\',\n}\n')
        out, n = self.rewrite('canon/go/domain/redact/mixed_test.go', src)
        self.assertEqual(n, 3)
        self.assertIn('// keys inside keys, see a private note\n', out)
        self.assertIn('"a key inside a key (SEC-2527 F3)": "v", /* a block */', out)
        self.assertIn('`raw (SEC-9) // not a comment`', out)

    def test_a_python_comment_after_code_is_kept_for_the_formatter(self) -> None:
        # ruff format lays out a line by the length of the comment it carries: only whole-line comments change
        src = 'GRACE_S = 60.0  # past its bound (SEC-1 F1)\n# whole line (REV-2 N2)\nx = 1\n'
        out, n = self.rewrite('canon/stack/tools/x.py', src)
        self.assertEqual(n, 1)
        self.assertEqual(out, 'GRACE_S = 60.0  # past its bound (SEC-1 F1)\n# whole line\nx = 1\n')

    def test_c_and_objc_strings_and_char_literals_are_kept(self) -> None:
        src = ('/* header (SEC-1 L1) */\nconst char *s = "a \\" (SEC-2) // still a string";\n'
               "char q = '\"'; // after a quote char (REV-3)\nNSString *n = @\"(SEC-4)\";\n")
        for path in ('x.c', 'x.h', 'x.m', 'x.mm'):
            out, n = self.rewrite(path, src)
            self.assertEqual(n, 2, path)
            self.assertIn('/* header */', out)
            self.assertIn('"a \\" (SEC-2) // still a string"', out)
            self.assertIn("// after a quote char\n", out)
            self.assertIn('@"(SEC-4)"', out)

    def test_python_comments_and_docstrings_change_and_strings_do_not(self) -> None:
        src = ('"""Module doc (SEC-1 F1)."""\nimport re\n\n\ndef f(x):\n    """f\'s doc, inbox/root/A.md."""\n'
               '    y = "a string (SEC-2)"  # a comment (REV-3)\n    z = f"an f-string (SEC-{x})"\n'
               '    f"a bare f-string (SEC-{x})"\n    "bare" " joined (SEC-5)"\n    return {"case (SEC-6)": y + z}\n')
        out, n = self.rewrite('t.py', src)
        self.assertEqual(n, 3)
        self.assertTrue(out.startswith('"""Module doc."""\n'))
        self.assertIn('"""f\'s doc, a private note."""', out)
        self.assertIn('y = "a string (SEC-2)"  # a comment (REV-3)\n', out)   # after code: kept
        self.assertIn('z = f"an f-string (SEC-{x})"', out)
        self.assertIn('f"a bare f-string (SEC-{x})"', out)
        self.assertIn('"bare" " joined"', out)
        self.assertIn('{"case (SEC-6)": y + z}', out)

    def test_python_that_does_not_tokenize_is_left_as_it_is(self) -> None:
        self.assertEqual(self.rewrite('t.py', '# a comment (SEC-1)\nx = """open\n'), ('# a comment (SEC-1)\nx = """open\n', 0))

    def test_shell_and_yaml_comments_change_and_strings_and_here_documents_do_not(self) -> None:
        src = ('#!/bin/sh (SEC-0)\n# a comment (SEC-1)\necho "in quotes # (SEC-2)" \'# (SEC-3)\' a#b(SEC-4)  # tail (REV-5)\n'
               'cat > f <<\'EOF\'\n# generated file (SEC-6)\nEOF\nx=$((1 << 30))  # a shift, then a comment (SEC-7)\n'
               'echo ${#x} "two\nlines # (SEC-8)"\n')
        out, n = self.rewrite('t.sh', src)
        self.assertEqual(n, 3)
        self.assertEqual(out, src.replace(' (SEC-1)', '').replace(' (REV-5)', '').replace(' (SEC-7)', ''))
        yml = 'on: push  # trigger (SEC-1)\nrun: |\n  # a script line (SEC-2)\n  echo "#(SEC-3)"\nname: \'it\'\'s # (SEC-4)\'\n'
        out, n = self.rewrite('w.yml', yml)
        self.assertEqual((out, n), (yml.replace(' (SEC-1)', ''), 1))

    def test_a_unit_file_comment_is_a_whole_line(self) -> None:
        src = '# a unit (SEC-1)\n[Service]\nExecStart=/bin/x --flag #y (SEC-2)\n'
        self.assertEqual(self.rewrite('a.service', src), (src.replace(' (SEC-1)', ''), 1))

    def test_a_patch_changes_its_commit_message_and_never_a_hunk(self) -> None:
        src = ('From 1 Mon Sep 17 00:00:00 2001\nSubject: [PATCH] D1 (SEC-1 F1): a fix\n\nWhy (REV-2).\n---\n a.c | 1 +\n'
               'diff --git a/a.c b/a.c\n--- a/a.c\n+++ b/a.c\n@@ -1 +1,2 @@\n+// added (SEC-3)\n x\n')
        out, n = self.rewrite('canon/darling/series/0001-x.patch', src)
        self.assertEqual((out, n), (src.replace(' (SEC-1 F1)', '').replace(' (REV-2)', ''), 2))

    def test_markdown_is_all_text_and_other_types_and_paths_are_not_touched(self) -> None:
        self.assertEqual(self.rewrite('a.md', 'see inbox/root/A.md (SEC-1)\n'), ('see a private note\n', 2))
        for path in ('a.json', 'a.txt', 'Makefile'):
            self.assertEqual(self.rewrite(path, '{"x": "(SEC-1)"}\n'), ('{"x": "(SEC-1)"}\n', 0))
        hits = collections.Counter()
        self.assertEqual(ex._rewrite(self.spec(), 'inbox/root/A.md', b'inbox/root/A.md', hits, name=True), b'inbox/root/A.md')

    def test_an_allow_literal_and_an_unscoped_rule_keep_their_order(self) -> None:
        rules = [{'find': 'box-7', 'replace': 'lab-7', 'category': 'host'}] + self.RULES
        spec = self.spec(rules, allow=['(SEC-keep)'])
        out, n = self.rewrite('a.go', '// on box-7 (SEC-keep) (SEC-1)\nvar s = "box-7 (SEC-2)"\n', spec)
        self.assertEqual((out, n), ('// on lab-7 (SEC-keep)\nvar s = "lab-7 (SEC-2)"\n', 3))

    def test_a_rule_that_would_change_code_is_refused_and_a_bad_scope_too(self) -> None:
        bad = [{'find': r'\(SEC-1\)', 'replace': '*/ x = 1; /*', 'category': 'process', 'scope': 'comments'}]
        with self.assertRaises(ex.Refuse):
            self.rewrite('a.c', '/* (SEC-1) */\n', self.spec(bad))
        with self.assertRaises(ex.Refuse):
            self.spec([{'find': 'x', 'replace': '', 'category': 'process', 'scope': 'strings'}])

    def test_property_code_outside_comments_is_unchanged(self) -> None:
        def py_code(text: str) -> list:
            toks = [t for t in tokenize.generate_tokens(io.StringIO(text).readline) if t.type not in (tokenize.COMMENT, tokenize.NL)]
            # a docstring is a STRING token right after a statement's start and right before its NEWLINE
            return [(t.type, t.string) for i, t in enumerate(toks)
                    if not (t.type == tokenize.STRING and i < len(toks) - 1 and toks[i + 1].type == tokenize.NEWLINE
                            and (i == 0 or toks[i - 1].type in (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)))]

        py = ('"""doc (SEC-1)"""\n# c (SEC-2)\nclass A:\n    """d (REV-3)"""\n    x = "s (SEC-4)"  # t (SEC-5)\n'
              '    y = (\n        "in parens (SEC-6)"  # in parens (SEC-7)\n    )\n')
        out, n = self.rewrite('p.py', py)
        self.assertEqual(n, 3)   # the two comments after code stay
        self.assertNotEqual(out, py)
        self.assertEqual(py_code(out), py_code(py))
        src = ('/* (SEC-1) */ int a = 1; // (SEC-2)\nchar *b = "/* (SEC-3) */";\nchar c = \'"\'; /* "(REV-4)" */\n'
               'x := `// (SEC-5)`\n')
        for path in ('a.go', 'a.c'):
            out, n = self.rewrite(path, src)
            self.assertGreater(n, 0)
            self.assertEqual(ex._code(path, out.encode()), ex._code(path, src.encode()))
            self.assertIn('"/* (SEC-3) */"', out)


class TestInlineMarkersIgnored(unittest.TestCase):
    """SEC-history-export F6: a `gitleaks:allow` or `trufflehog:ignore` comment in an exported file hides nothing from the
    export's own scans (both scanners are run with their flag that reports such lines too)."""

    def argv(self, fn):
        seen = []
        def fake(argv, **kw):
            seen.append((argv, kw.get('env') or {}))
            return subprocess.CompletedProcess(argv, 0, b'', b'')
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ex, 'run', fake), \
                mock.patch.dict(os.environ, {'GITLEAKS_CONFIG': '/x.toml', 'GITLEAKS_CONFIG_TOML': 'x'}):
            fn(Path('/bin/true'), d, d)
        return seen[0]

    def test_gitleaks_reports_allow_marked_lines_with_its_default_rules(self) -> None:
        argv, env = self.argv(ex.run_gitleaks)
        self.assertIn('--ignore-gitleaks-allow', argv)
        self.assertIn('--config', argv)
        self.assertFalse([k for k in env if k.startswith('GITLEAKS_CONFIG')])

    def test_trufflehog_reports_ignore_tagged_lines(self) -> None:
        argv, _ = self.argv(ex.run_trufflehog)
        self.assertIn('--no-ignore-tag', argv)


class TestFolderKeptOnlyOnACleanScan(Fixture):
    """an export keeps its folder only when the word and secret scanner (checks 2 and 3) ran and found nothing, in report mode
    as in strict mode; a hit or a scanner that did not run removes it. --skip-pr-check leaves out the test suites, not the
    scanner: a report run with it keeps a clean folder, and in strict mode its NOT RUN removes the folder as before."""

    def report(self, out='out'):
        return {c['check']: c['status'] for c in json.loads((self.root / (out + '.json')).read_text())['checks']}

    def test_a_clean_scan_keeps_the_folder_of_a_report_run_with_skip_pr_check(self):
        self.assertEqual(self.export('pub/a.txt\ntop.md\n', ['--report']), 0)
        got = self.report()
        self.assertEqual((got['scrub'], got['secrets'], got['pr_check']), ('PASS', 'PASS', 'NOT RUN'))
        self.assertTrue((self.root / 'out/pub/a.txt').is_file())

    def test_a_scrub_hit_removes_the_folder_in_report_mode(self):
        self.write('pub/c.txt', 'the acmeapp launch\n')
        self.commit('a word')
        self.assertEqual(self.export('pub/c.txt\n', ['--report']), 0)   # report mode: the report is written, exit 0
        self.assertEqual(self.report()['scrub'], 'FAIL')
        self.assertFalse((self.root / 'out').exists())
        self.assertTrue((self.root / 'out.json').is_file())

    def test_a_replace_ref_never_stands_in_for_an_exported_file(self):
        # a refs/replace/* twin is not what a push sends, so the export reads the object itself
        self.write('pub/c.txt', 'the acmeapp launch\n')
        self.commit('a word')
        (self.root / 'twin').write_text('a clean line\n')
        twin = git(self.repo, 'hash-object', '-w', str(self.root / 'twin')).decode().strip()
        git(self.repo, 'replace', git(self.repo, 'rev-parse', 'HEAD:pub/c.txt').decode().strip(), twin)
        self.assertEqual(git(self.repo, 'show', 'HEAD:pub/c.txt'), b'a clean line\n')   # what a plain git reads
        self.assertEqual(self.export('pub/c.txt\n', ['--report']), 0)
        self.assertEqual(self.report()['scrub'], 'FAIL')

    def test_a_secret_hit_removes_the_folder_in_report_mode(self):
        self.write('pub/k.txt', 'key = %s\n' % fake_key())
        self.commit('a key')
        self.assertEqual(self.export('pub/k.txt\n', ['--report']), 0)
        self.assertEqual(self.report()['secrets'], 'FAIL')
        self.assertFalse((self.root / 'out').exists())

    def test_a_secret_scanner_that_did_not_run_removes_the_folder_in_report_mode(self):
        self.scanners = False
        with mock.patch.object(ex, 'find_scanner', return_value=(None, 'not here')):
            self.assertEqual(self.export('pub/a.txt\n', ['--report']), 0)
        self.assertEqual(self.report()['secrets'], 'NOT RUN')
        self.assertFalse((self.root / 'out').exists())

    def test_a_word_scan_that_did_not_run_removes_the_folder_in_report_mode(self):
        with mock.patch.object(ex, 'check_scrub', return_value=ex.result('scrub', 'NOT RUN', 'no word list')):
            self.assertEqual(self.export('pub/a.txt\n', ['--report']), 0)
        self.assertEqual(self.report()['scrub'], 'NOT RUN')
        self.assertFalse((self.root / 'out').exists())

    def test_strict_mode_keeps_a_clean_folder_and_removes_one_with_a_hit_or_a_skipped_pr_check(self):
        ok = lambda name: (lambda *a, **k: ex.result(name, 'PASS', 'stub'))   # noqa: E731
        with mock.patch.object(ex, 'check_pr_check', ok('pr_check')), mock.patch.object(ex, 'check_licences', ok('licences')):
            self.assertEqual(self.export('top.md\n', [], out='clean', pr_check=True), 0)
        self.assertTrue((self.root / 'clean/top.md').is_file())
        self.assertEqual(self.export('top.md\n', [], out='skipped'), 1)   # --skip-pr-check: NOT RUN fails strict mode
        self.assertEqual(self.report('skipped')['pr_check'], 'NOT RUN')
        self.assertFalse((self.root / 'skipped').exists())
        self.write('pub/k.txt', 'key = %s\n' % fake_key())
        self.commit('a key')
        with mock.patch.object(ex, 'check_pr_check', ok('pr_check')):
            self.assertEqual(self.export('pub/k.txt\n', [], out='hit', pr_check=True), 1)
        self.assertEqual(self.report('hit')['secrets'], 'FAIL')
        self.assertFalse((self.root / 'hit').exists())

    def test_scanner_clean_needs_both_checks_and_both_pass(self):
        r = lambda c, s: ex.result(c, s, '')   # noqa: E731
        self.assertTrue(ex.scanner_clean([r('scrub', 'PASS'), r('secrets', 'PASS'), r('pr_check', 'NOT RUN')]))
        for bad in ([r('scrub', 'PASS')], [r('secrets', 'PASS')], [], [r('scrub', 'PASS'), r('secrets', 'NOT RUN')],
                    [r('scrub', 'FAIL'), r('secrets', 'PASS')], [r('scrub', 'PASS'), r('secrets', 'PASS'), r('secrets', 'FAIL')]):
            self.assertFalse(ex.scanner_clean(bad), bad)


class TestLabel(Fixture):
    def manifest(self, out='out'):
        return json.loads((self.root / out / ex.MANIFEST).read_text())

    def test_report_mode_defaults_to_the_word_report_and_never_to_the_ref(self):
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--version', '4.38.40', '--out', str(self.root / 'o'), '--whitelist', str(self.root / 'wl.txt'),
                '--words', self.words(), '--skip-pr-check', '--isolate', 'none', '--report', '--report-file', str(self.root / 'o.json')]
        (self.root / 'wl.txt').write_text('top.md\n')
        with clean_scanners():
            self.assertEqual(quiet_main(argv), 0)
        self.assertEqual(self.manifest('o')['source'], 'report')
        self.assertEqual(git(self.root / 'o', 'log', '-1', '--format=%s').decode().strip(), 'export of report')

    def test_strict_mode_requires_a_label(self):
        (self.root / 'wl.txt').write_text('top.md\n')
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--version', '4.38.40', '--out', str(self.root / 'o'), '--whitelist', str(self.root / 'wl.txt'),
                '--words', self.words(), '--skip-pr-check', '--isolate', 'none']
        self.assertEqual(quiet_main(argv), 2)
        self.assertFalse((self.root / 'o').exists())

    def test_a_bad_label_is_refused_and_nothing_is_written(self):
        head = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        for bad in (head, head[:7], 'ABCDEF1234', 'release/1', 'refs/heads/x', 'has space', '-lead', '', 'x' * 65, 'acmeapp-1'):
            rc = self.export('top.md\n', ['--report', '--label=' + bad])
            self.assertEqual(rc, 2, bad)
            self.assertFalse((self.root / 'out').exists(), bad)
        for good in ('LABEL', 'v0', 'a.b_c-d+e', 'release1'):
            import shutil
            rc = self.export('top.md\n', ['--report', '--label=' + good], out='ok-' + good)
            self.assertEqual(rc, 0, good)
            self.assertEqual(self.manifest('ok-' + good)['source'], good)
            self.assertEqual(git(self.root / ('ok-' + good), 'log', '-1', '--format=%s').decode().strip(), 'export of ' + good)

    def test_the_private_commit_id_is_in_neither_the_manifest_nor_the_message(self):
        self.assertEqual(self.export('top.md\n', ['--report']), 0)
        head = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        out = self.root / 'out'
        self.assertNotIn(head, (out / ex.MANIFEST).read_text())
        self.assertNotIn(head, git(out, 'log', '-1', '--format=%B').decode())


class TestStrictFinish(Fixture):
    def test_strict_mode_makes_one_commit_with_the_final_manifest_and_checks_the_repository_last(self):
        import unittest.mock as mock
        ok = lambda name: (lambda *a, **k: ex.result(name, 'PASS', 'stub'))
        with mock.patch.object(ex, 'check_secrets', ok('secrets')), mock.patch.object(ex, 'check_pr_check', ok('pr_check')), \
                mock.patch.object(ex, 'check_licences', ok('licences')):
            wl = self.root / 'wl.txt'
            wl.write_text('pub/a.txt\ntop.md\n')
            rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--version', '4.38.40', '--out', str(self.root / 'out'), '--whitelist', str(wl),
                             '--words', self.words(), '--isolate', 'none', '--label', 'LABEL', '--report-file', str(self.root / 'out.json')])
        self.assertEqual(rc, 0)
        out = self.root / 'out'
        self.assertEqual(len(git(out, 'rev-list', '--all').split()), 1)
        self.assertEqual(git(out, 'fsck', '--unreachable', '--no-reflogs').decode().strip(), '')      # no amended commit, no stray manifest blob
        committed = git(out, 'show', 'HEAD:' + ex.MANIFEST).decode()
        self.assertEqual(committed, (out / ex.MANIFEST).read_text())                                    # the manifest in the commit is the final one
        man = json.loads(committed)
        self.assertEqual(man['checks'], {n: 'PASS' for n in ('transform', 'paths', 'scrub', 'secrets', 'formats', 'workflows', 'licences', 'pr_check')})
        rep = json.loads((self.root / 'out.json').read_text())
        self.assertEqual([c['check'] for c in rep['checks']][-1], 'repo')                                 # the repository check ran last
        self.assertTrue(rep['passed'])
        self.assertEqual(git(out, 'status', '--porcelain').decode().strip(), '')

    def test_an_unreachable_object_is_a_repository_finding(self):
        self.assertEqual(self.export('top.md\n', ['--report']), 0)
        out = self.root / 'out'
        env = dict(GENV)
        subprocess.run(['git', '-C', str(out), 'hash-object', '-w', '--stdin'], input=b'left behind\n', env=env, capture_output=True, check=True)
        r = ex.check_repo(out, [], env)
        self.assertEqual(r['status'], 'FAIL')
        self.assertTrue(any('unreachable' in f['what'] for f in r['findings']))


class TestFindingsAndEmails(Fixture):
    def secrets(self, files, reviewed=None, emails='', key_material=None):
        e = self.root / 'emails'
        e.write_text(emails)
        return ex.check_secrets(self.root, files, str(e), str(self.root / 'no-scanners'), reviewed, key_material)

    def test_reserved_names_need_no_entry_and_real_looking_ones_do(self):
        body = b' '.join(a.encode() for a in ('a@example.com', 'b@sub.example.org', 'c@x.example.net', 'd@host.invalid', 'e@a.b.test',
                                              'f@thing.example', 'g@localhost', fake_mail()))
        r = self.secrets({'f.txt': body})
        mails = [f for f in r['findings'] if f['rule'] == 'email-not-reviewed']
        self.assertEqual(len(mails), 1)                                   # only the real-looking address is a finding
        self.assertTrue(ex.is_reserved('X.Example.COM') and not ex.is_reserved('example.com.evil.org') and not ex.is_reserved('corp-sample.org'))

    def test_a_finding_is_accepted_only_by_the_hash_of_its_value(self):
        key = fake_key()
        r = self.secrets({'k.txt': ('x\nkey = %s\n' % key).encode()})
        f = next(f for f in r['findings'] if f['rule'] == 'github-token')
        self.assertEqual(f['sha256'], __import__('hashlib').sha256(key.encode()).hexdigest())
        self.assertNotIn(key, json.dumps(r))
        reviewed = ex.load_reviewed('# a comment\nown github-token %s a test fixture, joined at run time\n' % f['sha256'])
        r2 = self.secrets({'k.txt': ('x\nkey = %s\n' % key).encode()}, reviewed)
        self.assertFalse([x for x in r2['findings'] if x['rule'] == 'github-token'])
        self.assertEqual(r2['extra']['reviewed'], 1)
        # the same line moved to another file or line is still accepted (it is the value that is reviewed) ...
        r3 = self.secrets({'elsewhere/z.txt': ('\n\n%s' % key).encode()}, reviewed)
        self.assertFalse([x for x in r3['findings'] if x['rule'] == 'github-token'])
        # ... and a changed value is refused again
        other = ''.join(['gh', 'p_', 'Z9y8X7w6' * 5])
        r4 = self.secrets({'k.txt': other.encode()}, reviewed)
        self.assertTrue([x for x in r4['findings'] if x['rule'] == 'github-token'])

    def test_a_stale_review_line_is_a_finding_for_a_tool_that_ran(self):
        reviewed = ex.load_reviewed('own github-token %s nothing has this value any more\n' % ('0' * 64))
        r = self.secrets({'f.txt': b'nothing\n'}, reviewed)
        self.assertTrue([f for f in r['findings'] if f['rule'] == 'stale-review'])
        # a line for a scanner that did not run cannot be judged stale
        reviewed = ex.load_reviewed('gitleaks generic-api-key %s a hash\n' % ('1' * 64))
        with mock.patch.object(ex, 'find_scanner', return_value=(None, 'not here')):
            r = self.secrets({'f.txt': b'nothing\n'}, reviewed)
        self.assertFalse([f for f in r['findings'] if f['rule'] == 'stale-review'])

    def test_embedded_private_keys_are_found_however_they_are_wrapped_and_public_der_is_not(self):
        keys = {'pkcs1-rsa': der_key('pkcs1-rsa'), 'pkcs8': der_key('pkcs8'), 'pkcs8-encrypted': der_key('pkcs8-encrypted'),
                'sec1-ec': der_key('sec1-ec'), 'pkcs12': der_key('pkcs12')}
        self.assertEqual([k for _, k, _ in ex.embedded_keys(base64.b64encode(der_key('pkcs8-dsa')))], ['pkcs8'])
        for kind, key in keys.items():
            b64 = base64.b64encode(key).decode()
            lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
            wrapped = {'raw': key, 'swift': ('let k = """\n%s\n"""\n' % '\n'.join(lines)).encode(),
                       'json': json.dumps({'k': '\n'.join(lines)}).encode(), 'one line': ('k = "%s"' % b64).encode()}
            for how, data in wrapped.items():
                with self.subTest(kind=kind, how=how):
                    self.assertEqual([k for _, k, _ in ex.embedded_keys(data)], [kind])
        # the escapes and joins writers use, a word before the key, BER's indefinite length, PKCS#8 version 2
        b64 = base64.b64encode(keys['pkcs8']).decode()
        lines = [b64[i:i + 64] for i in range(0, len(b64), 64)]
        for how, text in {'crlf escapes': '{"k": "%s"}' % '\\r\\n'.join(lines),
                          'slash escapes': '{"k": "%s"}' % '\\n'.join(lines).replace('/', '\\/'),
                          'unicode escapes': '{"k": "%s"}' % '\\n'.join(lines).replace('=', '\\u003d').replace('+', '\\u002b'),
                          'joined literals': 'let k = "%s"' % '" +\n    "'.join(lines),
                          'adjacent literals': 'k = ("%s")' % '"\n     "'.join(lines),
                          'a word before it': '# Mock key\n%s\n' % '\n'.join(lines),
                          'after an equals sign': 'KEY=%s\n' % b64,
                          'objc literals': 'NSString *k = @"%s";' % '"\n    @"'.join(lines),
                          'bytes literals': 'k = (b"%s")' % '"\n     b"'.join(lines),
                          'backslash continuations': 'k="%s"' % '\\\n'.join(lines),
                          'continued literals': 'k = "%s"' % '" \\\n    "'.join(lines),
                          'prefixed literals': 'k = (rb"%s")' % '"\n     rb"'.join(lines)}.items():
            with self.subTest(how=how):
                self.assertEqual([k for _, k, _ in ex.embedded_keys(text.encode())], ['pkcs8'])
        two = 'KEY1=%s\nKEY2=%s\n' % (b64, base64.b64encode(keys['sec1-ec']).decode())   # one run, two keys
        self.assertEqual([k for _, k, _ in ex.embedded_keys(two.encode())], ['pkcs8', 'sec1-ec'])
        tsq = der(0x30, der(2, b'\1') + der(0x30, der(0x30, der(0x06, bytes.fromhex('608648016503040201'))) + der(4, os.urandom(32))))
        self.assertEqual(ex.embedded_keys(tsq), [])     # an RFC 3161 TimeStampReq: version 1, then a SEQUENCE that is no key's
        store = keys['pkcs12']
        ber = b'\x30\x80' + store[2 + (store[1] & 0x7f if store[1] > 0x80 else 0):] + b'\0\0'   # the same store, outer length indefinite
        self.assertEqual([k for _, k, _ in ex.embedded_keys(ber)], ['pkcs12'])
        self.assertEqual([k for _, k, _ in ex.embedded_keys(base64.b64encode(ber))], ['pkcs12'])
        v2 = der(0x30, der(2, b'\1') + der(0x30, der(0x06, bytes.fromhex('2b6570'))) + der(4, os.urandom(34)) + der(0x81, os.urandom(33)))
        self.assertEqual([k for _, k, _ in ex.embedded_keys(base64.b64encode(v2))], ['pkcs8'])
        cert = der(0x30, der(0x30, der(0xa0, b'\x02\x01\x02') + der(0x02, b'\x01') + os.urandom(120)) + os.urandom(64))
        stub = keys['pkcs1-rsa'][:60]            # a header that promises more than is there ("MIIEowIBAAKCAQEAxxxx...")
        for data in (cert, base64.b64encode(cert), base64.b64encode(stub)):
            self.assertEqual(ex.embedded_keys(data), [])

    def test_the_key_scan_is_linear_on_long_blank_runs_after_a_quote(self):
        import time
        start = time.monotonic()
        ex.embedded_keys(b'a"' + b'\n' * 400_000 + b'x')
        ex.embedded_keys((b'a" ' + b' ' * 50 + b'+\n') * 20_000)
        self.assertLess(time.monotonic() - start, 5)    # with a quadratic join the first alone took about 18 minutes

    def test_an_embedded_key_ships_only_by_its_exact_path_and_hash(self):
        text = b'let k = "%s"\n' % base64.b64encode(der_key('pkcs12'))
        (_, _, digest), = ex.embedded_keys(text)
        allow = {('app/Fixture.swift', digest): 'a test-only loopback identity'}
        r = self.secrets({'app/Fixture.swift': text}, key_material=allow)
        self.assertEqual(r['findings'], [])
        self.assertNotIn(base64.b64encode(der_key('pkcs12')).decode()[:40], json.dumps(r))
        # the same key in another file, or another key in that file, is refused
        r = self.secrets({'app/Fixture.swift': text, 'app/Other.swift': text}, key_material=allow)
        self.assertEqual([(f['path'], f['rule']) for f in r['findings']], [('app/Other.swift', 'embedded-key')])
        other = b'let k = "%s"\n' % base64.b64encode(der_key('pkcs12'))
        r = self.secrets({'app/Fixture.swift': other}, key_material=allow)
        self.assertEqual(sorted(f['rule'] for f in r['findings']), ['embedded-key', 'stale-key-material'])
        # a FINDINGS-REVIEWED line by value does not accept a key, and is itself reported as matching nothing
        reviewed = ex.load_reviewed('own embedded-key %s reviewed by value\n' % digest)
        r = self.secrets({'app/Fixture.swift': text}, reviewed)
        self.assertEqual(sorted(f['rule'] for f in r['findings']), ['embedded-key', 'stale-review'])

    def test_a_reviewed_bare_header_does_not_cover_a_key_written_with_json_escapes(self):
        header, end = b'-----BEGIN ' + b'PRIVATE KEY-----', '-----END ' + 'PRIVATE KEY-----'   # in pieces: no scanner pairs them here
        (bare,) = [f for f in self.secrets({'h.txt': header + b'\n'})['findings'] if f['rule'] == 'private-key-header']
        reviewed = ex.load_reviewed('own private-key-header %s a bare header in a redaction test\n' % bare['sha256'])
        body = base64.b64encode(der_key('pkcs8')).decode()
        escaped = '\\n'.join(body[i:i + 64] for i in range(0, len(body), 64))
        account = ('{"type": "service_account", "private_key": "%s\\n%s\\n%s\\n"}' % (header.decode(), escaped, end)).encode()
        rules = sorted(f['rule'] for f in self.secrets({'sa.json': account, 'h.txt': header + b'\n'}, reviewed)['findings'])
        self.assertEqual(rules, ['embedded-key', 'private-key-header'])
        # a bare header is reviewed for its file only: the same header in another file is a finding again
        rules = [f['rule'] for f in self.secrets({'h.txt': header + b'\n' + header + b'\n'}, reviewed)['findings']]
        self.assertEqual(sorted(rules), ['private-key-header', 'private-key-header', 'stale-review'])   # one header more
        found = self.secrets({'other.txt': header + b'\n'}, reviewed)['findings']
        self.assertEqual(sorted((f['path'], f['rule']) for f in found),
                         [('canon/ci/export/FINDINGS-REVIEWED', 'stale-review'), ('other.txt', 'private-key-header')])

    def test_a_key_material_rule_needs_an_exact_path_a_hash_and_a_why(self):
        good = {'path': 'app/Fixture.swift', 'sha256': '0' * 64, 'why': 'test only'}
        self.assertEqual(ex.Spec({'key_material': [good]}, None).key_material, {('app/Fixture.swift', '0' * 64): 'test only'})
        for bad in (dict(good, path='app/*.swift'), dict(good, path='app/'), dict(good, sha256='abc'), dict(good, why=' '), {}):
            with self.subTest(bad=bad), self.assertRaises(ex.Refuse):
                ex.Spec({'key_material': [bad]}, None)

    def test_a_malformed_review_line_is_refused(self):
        for bad in ('own rule nothex reason\n', 'own rule\n', 'own github-token %s\n' % ('0' * 64)):
            with self.assertRaises(ex.Refuse):
                ex.load_reviewed(bad)


class TestWaiting(Fixture):
    def test_findings_are_annotated_with_who_clears_them_and_the_rest_is_actionable(self):
        self.write('pub/c.txt', 'the AcmeApp launch\n')
        self.write('pub/d.txt', 'AcmeApp again\n')
        self.write('canon/ci/export/WAITING', '# owner | glob | reason\nrename | pub/c.txt | the runner rename\nheaders | nothing/* | matches nothing\n')
        self.commit('w')
        self.assertEqual(self.export('pub/c.txt\npub/d.txt\n', ['--report']), 0)
        rep = json.loads((self.root / 'out.json').read_text())
        scrub = {c['check']: c for c in rep['checks']}['scrub']
        by = {f['path']: f.get('waiting') for f in scrub['findings']}
        self.assertEqual(by, {'pub/c.txt': 'rename', 'pub/d.txt': None})
        self.assertEqual(rep['waiting'], {'scrub:rename': 1})
        self.assertEqual(rep['actionable_now'], {'scrub': 1})
        self.assertEqual(rep['waiting_entries_matching_nothing'], [['headers', 'nothing/*', 'matches nothing']])
        self.assertFalse(rep['passed'])                                   # waiting is information: it never turns a finding into a pass

    def test_a_waiting_line_needs_a_known_owner(self):
        for bad in ('someone | a/ | why\n', 'rename | | why\n', 'rename only two\n'):
            with self.assertRaises(ex.Refuse):
                ex.load_waiting(bad)
        self.assertEqual(ex.load_waiting('founder | LICENSE | the licence is the founder\'s\n'), [('founder', 'LICENSE', "the licence is the founder's")])


class TestKitByBlob(Fixture):
    def test_every_kit_file_is_compared_by_content_with_every_tree_blob(self):
        import tarfile
        kit = self.root / 'kit.tar'
        with tarfile.open(kit, 'w') as t:
            for name, data in (('frostline/runtime/moved-copy.txt', b'hello\n'), ('infra/notes.txt', b'lab notes\n'), ('prebuilt/x/obj.o', b'built\n'),
                               ('stack/core.json', b'{}'), ('KIT-MANIFEST.sha256', b'x')):
                info = tarfile.TarInfo('./' + name)
                info.size = len(data)
                t.addfile(info, __import__('io').BytesIO(data))
        rows = ex.ls_tree(['git', '-C', str(self.repo)], 'HEAD')
        selected, _, _ = ex.select(rows, ['pub/a.txt'])
        files = {'pub/a.txt': b'hello\n'}
        r = ex.check_kit(str(kit), rows, selected, files)
        self.assertEqual(r['extra']['counts'], {'equal to an exported tree file': 1, 'equal to a tree file that is NOT exported': 1,
                                                'equal to no tree file': 1, 'generated by the kit builder': 2})
        self.assertEqual([f['path'] for f in r['findings']], ['private/secret-notes.txt'])
        self.assertEqual(r['extra']['not_in_tree_by_group'], {'prebuilt/x': 1})


GOOD_WF = """name: PR check
on:
  pull_request:
  workflow_dispatch:
permissions:
  contents: read
jobs:
  check:
    runs-on: ubuntu-24.04
    steps:
      - run: echo hi   # a comment that says self-hosted and pull_request_target is not a finding
"""


class TestWorkflows(Fixture):
    def check(self, text, path='.github/workflows/w.yml'):
        return ex.check_workflows({path: text.encode(), 'README.md': b'x'})

    def whats(self, text):
        return [f['what'] for f in self.check(text)['findings']]

    def test_a_plain_hosted_read_only_pull_request_workflow_passes(self):
        r = self.check(GOOD_WF)
        self.assertEqual((r['status'], r['findings']), ('PASS', []))
        self.assertIn('workflow files=1', r['summary'])
        self.assertEqual(ex.check_workflows({'README.md': b'x'})['status'], 'PASS')      # no workflow at all is fine

    def test_self_hosted_in_every_spelling_is_refused(self):
        for runs in ('runs-on: [self-hosted, linux, arm64]', 'runs-on: self-hosted', 'runs-on: my-arm-runner',
                     'runs-on: ${{ matrix.os }}', 'runs-on:\n      group: big-runners', 'runs-on:\n      - ubuntu-24.04\n      - gpu',
                     'runs-on: [ubuntu-24.04, custom-label]'):
            wf = GOOD_WF.replace('runs-on: ubuntu-24.04', runs)
            self.assertTrue([w for w in self.whats(wf) if 'runs-on' in w or 'self-hosted' in w], runs)
        for ok in ('ubuntu-latest', 'ubuntu-24.04-arm', 'macos-14', 'windows-2022', '[ubuntu-24.04]'):
            self.assertEqual(self.whats(GOOD_WF.replace('runs-on: ubuntu-24.04', 'runs-on: ' + ok)), [], ok)

    def test_the_dangerous_triggers_are_refused(self):
        for trig in ('pull_request_target', 'workflow_run'):
            wf = GOOD_WF.replace('  pull_request:\n', '  %s:\n' % trig)
            self.assertTrue([w for w in self.whats(wf) if trig in w], trig)

    def test_permissions_must_be_declared_and_no_broader_than_read(self):
        self.assertTrue([w for w in self.whats(GOOD_WF.replace('permissions:\n  contents: read\n', '')) if 'no workflow-level' in w])
        for bad in ('permissions: write-all', 'permissions: read-all', 'permissions:\n  contents: write', 'permissions:\n  contents: read\n  id-token: write',
                    'permissions:\n  contents: read\n  actions: read', 'permissions:\n  pull-requests: write'):
            self.assertTrue([w for w in self.whats(GOOD_WF.replace('permissions:\n  contents: read', bad)) if 'permission' in w], bad)
        for ok in ('permissions:\n  contents: read\n  pull-requests: read', 'permissions: {}', 'permissions:\n  contents: none'):
            self.assertEqual(self.whats(GOOD_WF.replace('permissions:\n  contents: read', ok)), [], ok)
        # a job-level grant is found too
        job = GOOD_WF.replace('    runs-on: ubuntu-24.04\n', '    runs-on: ubuntu-24.04\n    permissions:\n      contents: write\n')
        self.assertTrue([w for w in self.whats(job) if 'contents: write' in w])

    def test_only_workflow_and_action_yaml_files_are_read(self):
        r = ex.check_workflows({'docs/notes.yml': b'runs-on: self-hosted', '.github/workflows/readme.md': b'self-hosted'})
        self.assertEqual(r['status'], 'PASS')
        r = ex.check_workflows({'.github/actions/x/action.yaml': b'runs-on: self-hosted\npermissions:\n  contents: read\n'})
        self.assertEqual(r['status'], 'FAIL')

    def test_an_export_with_a_dangerous_workflow_fails_check_6_and_is_removed_in_strict_mode(self):
        self.write('.github/workflows/bad.yml', GOOD_WF.replace('ubuntu-24.04', 'self-hosted'))
        self.write('.github/workflows/good.yml', GOOD_WF)
        self.commit('wf')
        self.assertEqual(self.export('.github/workflows/bad.yml\n.github/workflows/good.yml\n', ['--report']), 0)
        rep = {c['check']: c for c in json.loads((self.root / 'out.json').read_text())['checks']}
        self.assertEqual(rep['workflows']['status'], 'FAIL')
        self.assertEqual({f['path'] for f in rep['workflows']['findings']}, {'.github/workflows/bad.yml'})
        self.assertFalse(json.loads((self.root / 'out.json').read_text())['passed'])


class TestPrCheck(unittest.TestCase):
    def test_counts_are_read_from_pr_check_lines(self):
        text = ('PR-CHECK tests PASS suite=canon/stack/tools unittest=1693 scripts=4 215s\n'
                'PR-CHECK tests FAIL suite=canon/stack/runner unittest=29 scripts=0 12s: x\n')
        self.assertEqual(ex.parse_counts(text), {'canon/stack/tools': (1693, 4, 'PASS'), 'canon/stack/runner': (29, 0, 'FAIL')})

    def test_suites_are_read_without_running_the_file(self):
        s, l = ex.read_suites("SUITES = ['a/b', 'c']\nLINT_ROOTS = ['a']\nraise SystemExit(9)\n")
        self.assertEqual((s, l), (['a/b', 'c'], ['a']))

    def make_export(self, tests):
        """A folder with a stand-in pr_check.py that runs fixed suites and prints pr_check's own line shape."""
        d = tempfile.TemporaryDirectory(prefix='export-prcheck-')
        self.addCleanup(d.cleanup)
        out = Path(d.name)
        (out / 'canon/ci').mkdir(parents=True)
        (out / 'canon/ci/pr_check.py').write_text(
            "import sys\nSUITES = ['s/one', 's/two']\nLINT_ROOTS = ['s']\n"
            "def lint(env): return 0\n"
            "if __name__ == '__main__':\n"
            "    suite = sys.argv[sys.argv.index('--suite') + 1]\n"
            "    print('PR-CHECK tests PASS suite=%s unittest=%d scripts=0 1s' % (suite, " + repr(tests) + "[suite]))\n")
        for s in ('s/one',):
            (out / s / 'tests').mkdir(parents=True)
        return out, d

    def test_fewer_tests_than_the_private_run_fails_and_absent_suites_are_listed(self):
        out, _ = self.make_export({'s/one': 8})
        with tempfile.TemporaryDirectory() as logs:
            r = ex.check_pr_check(out, {'s/one': (10, 0, 'PASS'), 's/two': (5, 0, 'PASS')}, 'none', logs, slot=False)
        self.assertEqual(r['status'], 'FAIL')
        whats = [f['what'] for f in r['findings']]
        self.assertTrue(any('fewer tests' in w for w in whats))
        self.assertTrue(any('not in the export' in w for w in whats))
        self.assertEqual(r['extra']['private_only_suites'], [{'suite': 's/two', 'private_unittest': 5, 'private_scripts': 0}])

    def test_a_failure_that_only_happens_in_the_sandbox_is_listed_apart(self):
        probe = subprocess.run(['bwrap', '--ro-bind', '/', '/', '--tmpfs', '/home', 'true'], capture_output=True) \
            if __import__('shutil').which('bwrap') else None
        if probe is None or probe.returncode:
            self.skipTest('bwrap cannot run here')
        marker = tempfile.NamedTemporaryFile(prefix='export-marker-')   # in /tmp: visible outside the sandbox, hidden inside
        self.addCleanup(marker.close)
        out, _ = self.make_export({'s/one': 8})
        pr = out / 'canon/ci/pr_check.py'
        pr.write_text(pr.read_text().replace("['s/one', 's/two']", "['s/one']").replace(
            "    print('PR-CHECK tests PASS", "    import os\n    if not os.path.exists(%r):\n"
            "        print('FAIL: test_reads_a_private_path (m.T)'); print('PR-CHECK tests FAIL suite=%%s unittest=3 scripts=0 1s' %% suite); sys.exit(1)\n"
            "    print('PR-CHECK tests PASS" % marker.name))
        with tempfile.TemporaryDirectory() as logs:
            r = ex.check_pr_check(out, {'s/one': (8, 0, 'PASS')}, 'bwrap', logs, slot=False)
        self.assertEqual(r['status'], 'PASS')
        self.assertEqual(r['extra']['sandbox_only'], {'s/one': ['test_reads_a_private_path']})

    SEEN_PR_CHECK = (
        "import os, sys, fcntl\nSUITES = ['s/one']\nLINT_ROOTS = ['s']\ndef lint(env): return 0\n"
        "if __name__ == '__main__':\n"
        "    d = os.environ.get('FROSTLINE_PR_CHECK_SLOT_DIR'); locked = 0\n"
        "    for i in range(5):\n"
        "        f = open(os.path.join(d, 'slot-%d' % i), 'a+')\n"
        "        try:\n            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB); fcntl.flock(f, fcntl.LOCK_UN)\n"
        "        except OSError:\n            locked += 1\n"
        "    print('SEEN held=%s dir=%s locked=%d' % (os.environ.get('FROSTLINE_PR_CHECK_SLOT_HELD'), d, locked))\n"
        "    print('PR-CHECK tests PASS suite=s/one unittest=1 scripts=0 1s')\n")

    def run_seen(self, isolate, env_extra=None, drop=()):
        import unittest.mock as mock
        out, _ = self.make_export({'s/one': 1})
        (out / 'canon/ci/pr_check.py').write_text(self.SEEN_PR_CHECK)
        slots = tempfile.mkdtemp(prefix='export-slots-')
        self.addCleanup(__import__('shutil').rmtree, slots, True)
        env = dict(env_extra or {}, FROSTLINE_PR_CHECK_SLOT_DIR=slots)
        with mock.patch.dict(os.environ, env), tempfile.TemporaryDirectory() as logs:
            for k in drop:
                os.environ.pop(k, None)
            r = ex.check_pr_check(out, {'s/one': (1, 0, 'PASS')}, isolate, logs)
            seen = (Path(logs) / 'pr_check-export-s_one.log').read_text()
        return r, seen, slots

    def test_the_inner_check_holds_one_machine_slot_and_the_others_cannot_take_it(self):
        r, seen, slots = self.run_seen('none', drop=('FROSTLINE_PR_CHECK_SLOT_HELD',))
        self.assertIn('held=1', seen)
        self.assertIn('dir=' + slots, seen)
        self.assertIn('locked=1', seen)                       # one of the five slots is held while the inner run executes
        self.assertIn('slot ', r['extra']['slot'])
        self.assertEqual(r['status'], 'PASS')
        # and it is let go afterwards: every slot can be locked again
        import fcntl
        for i in range(5):
            f = open(os.path.join(slots, 'slot-%d' % i), 'a+')
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            f.close()

    def test_the_slot_folder_is_visible_inside_the_sandbox(self):
        probe = subprocess.run(['bwrap', '--ro-bind', '/', '/', '--tmpfs', '/home', 'true'], capture_output=True) \
            if __import__('shutil').which('bwrap') else None
        if probe is None or probe.returncode:
            self.skipTest('bwrap cannot run here')
        r, seen, slots = self.run_seen('bwrap', drop=('FROSTLINE_PR_CHECK_SLOT_HELD',))
        self.assertIn('locked=1', seen)                       # the sandboxed run sees the machine's slot folder, not an empty /tmp
        self.assertIn('dir=' + slots, seen)

    def test_inside_a_check_that_holds_a_slot_no_second_slot_is_taken(self):
        r, seen, slots = self.run_seen('none', env_extra={'FROSTLINE_PR_CHECK_SLOT_HELD': '1'})
        self.assertIn('held=1', seen)
        self.assertIn('locked=0', seen)
        self.assertIn('inside a check', r['extra']['slot'])

    def test_no_slot_in_time_is_cannot_run_and_an_old_pr_check_without_slots_is_noted(self):
        import unittest.mock as mock

        class Full:
            SLOT_WAIT = 1
            take_slot = staticmethod(lambda wait, note=None: None)

        class Old:
            pass
        with mock.patch.dict(os.environ, clear=False):
            os.environ.pop('FROSTLINE_PR_CHECK_SLOT_HELD', None)
            with mock.patch.object(ex, 'load_own_pr_check', lambda: Full):
                with self.assertRaises(ex.Refuse):
                    ex.take_machine_slot()
            with mock.patch.object(ex, 'load_own_pr_check', lambda: Old):
                self.assertEqual(ex.take_machine_slot(), (None, 'this pr_check has no slots'))

    def test_without_a_private_log_a_clean_run_is_not_run(self):
        out, _ = self.make_export({'s/one': 8})
        (out / 'canon/ci/pr_check.py').write_text((out / 'canon/ci/pr_check.py').read_text().replace("['s/one', 's/two']", "['s/one']"))
        with tempfile.TemporaryDirectory() as logs:
            r = ex.check_pr_check(out, None, 'none', logs, slot=False)
        self.assertEqual(r['status'], 'NOT RUN')


class TestCanaryRefs(Fixture):
    """canary_dispatch.sh pushes refs/canary/build-green/SHA to the private origin (12-13). The public export carries none: it
    never pushes, and its folder is a fresh repository whose one ref is its own commit (check_repo refuses any other)."""

    def test_export_py_has_no_push_of_its_own(self):
        tree = ast.parse((HERE.parent / 'export.py').read_text())
        words = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        # a publish step that pushes must refuse refs/canary/* first, and this test must then check that refusal
        self.assertEqual(words & {'push', 'send-pack', '--mirror', 'refs/canary/'}, set())

    def test_the_private_canary_refs_never_reach_the_export(self):
        sha = git(self.repo, 'rev-parse', 'HEAD').decode().strip()
        git(self.repo, 'update-ref', 'refs/canary/build-green/' + sha, sha)
        self.assertEqual(self.export('pub/a.txt\ntop.md\n', ['--report']), 0)
        out = self.root / 'out'
        refs = git(out, 'for-each-ref', '--format=%(refname)').decode().split()
        self.assertEqual(len(refs), 1, refs)
        self.assertFalse([r for r in refs if r.startswith('refs/canary/')], refs)
        rep = json.loads((self.root / 'out.json').read_text())
        self.assertEqual({c['check']: c['status'] for c in rep['checks']}['repo'], 'PASS')
        # a canary ref added to the export folder fails the repo check
        git(out, 'update-ref', 'refs/canary/build-green/x', 'HEAD')
        got = ex.check_repo(out, ex.ls_tree(['git', '-C', str(out)], 'HEAD'), GENV)
        self.assertEqual(got['status'], 'FAIL')
        self.assertIn('more than one ref', [f['what'] for f in got['findings']])


def ours_sources():
    path = HERE.parent.parent / 'stack' / 'kit' / 'ours_sources.py'
    s = importlib.util.spec_from_file_location('ours_sources_for_export', path)
    m = importlib.util.module_from_spec(s)
    s.loader.exec_module(m)
    return m


def uncovered(rules, paths):
    return [p for p in paths if not any(ex.covers(r, p) for r in rules)]


class TestOursInputsExported(unittest.TestCase):
    """Every file our dylibs are built and checked from (ours_sources.repo_inputs: its digest inputs and what they include)
    is named by the export's WHITELIST: else the public tree cannot build them (12-14: #2895's fl_qc_scope.h was left out)."""

    def test_this_trees_dylib_inputs_are_exported(self):
        repo = HERE.parent.parent.parent
        rules = ex.parse_whitelist((repo / 'canon/ci/export/WHITELIST').read_text())
        self.assertEqual(uncovered(rules, ours_sources().repo_inputs(repo)), [],
                         'name these in canon/ci/export/WHITELIST: our dylibs are built from them')

    def test_this_trees_lavapipe_inputs_are_exported(self):
        """build_ours.py lavapipe reads its lock and every patch of the lock's folder"""
        repo = HERE.parent.parent.parent
        rules = ex.parse_whitelist((repo / 'canon/ci/export/WHITELIST').read_text())
        folder = json.loads((repo / 'canon/stack/kit/lavapipe.lock.json').read_text())['patches']
        paths = ['canon/stack/kit/lavapipe.lock.json'] + sorted(f'{folder}/{p.name}' for p in (repo / folder).iterdir())
        self.assertEqual(uncovered(rules, paths), [], 'name these in canon/ci/export/WHITELIST: lavapipe is built from them')

    def test_an_included_file_the_rules_leave_out_is_named(self):
        with tempfile.TemporaryDirectory() as t:
            repo = Path(t)
            files = {
                'canon/stack/kit/ours.lock.json': json.dumps({'dylibs': {'libA.dylib': {'kind': 'indium'}},
                                                              'indium': {'patches': 'runtime/indium-metal/indium-patches'}}),
                'canon/stack/kit/ours-sources.json': '{}', 'canon/stack/derive-spec/spec.json': '{}',
                'runtime/indium-metal/FLIndiumMetal.mm': '#include <stdio.h>\n#import "../shared/common.h"\n'
                                                         '/* gone:\n#include "../shared/commented.h"\n*/\n#include "fl_new.h"\n',
                'runtime/indium-metal/fl_new.h': '#pragma once\n',
                'runtime/indium-metal/fl_elfcalls.c': '#include "../../../outside.h"\n',
                'runtime/indium-metal/build.sh': '#!/bin/sh\n',
                'runtime/indium-metal/indium-patches/0001-a.patch': 'diff --git a/x b/x\n',
                'runtime/shared/common.h': '#  include "deep.h"\n', 'runtime/shared/deep.h': '\n',
                'runtime/shared/commented.h': '\n', 'outside.h': '\n',
            }
            for p, text in files.items():
                (repo / p).parent.mkdir(parents=True, exist_ok=True)
                (repo / p).write_text(text)
            got = ours_sources().repo_inputs(repo)
            self.assertIn('runtime/shared/deep.h', got)  # an include of an include is followed
            self.assertNotIn('runtime/shared/commented.h', got)
            self.assertFalse([p for p in got if 'outside' in p])  # above the repository: not ours to export
            rules = ['canon/stack/kit/', 'canon/stack/derive-spec/', 'runtime/indium-metal/FLIndiumMetal.mm',
                     'runtime/indium-metal/fl_elfcalls.c', 'runtime/indium-metal/build.sh', 'runtime/indium-metal/indium-patches/',
                     'runtime/shared/common.h']
            self.assertEqual(uncovered(rules, got), ['runtime/indium-metal/fl_new.h', 'runtime/shared/deep.h'])


if __name__ == '__main__':
    unittest.main()
