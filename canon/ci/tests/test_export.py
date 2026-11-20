"""Tests of canon/ci/export.py on a throwaway repository: the whitelist, the refusals, the fresh repository, the checks.

No private tree, no kit and no network is read. Key-shaped and e-mail-shaped strings are built at run time by joining
pieces, so this file holds nothing a secret scanner could mistake for a real one."""
import contextlib
import importlib.util
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('export_tool', HERE.parent / 'export.py')
ex = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ex)


def quiet_main(argv):
    """export.main with its report and its error text swallowed (the tests read the JSON report instead)."""
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        return ex.main(argv)

GENV = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_AUTHOR_NAME='t',
            GIT_AUTHOR_EMAIL='t@invalid', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@invalid')


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), env=GENV, capture_output=True, check=True).stdout


def fake_key():
    return ''.join(['gh', 'p_', 'A1b2C3d4' * 5])


def fake_mail():
    return ''.join(['someone', '@', 'corp', '.example'])


class Fixture(unittest.TestCase):
    """A repository with a public folder, a private folder, an executable, a symlink and a word-list file."""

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

    def export(self, whitelist, extra=(), out='out'):
        wl = self.root / 'wl.txt'
        wl.write_text(whitelist)
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / out), '--whitelist', str(wl),
                '--words', self.words(), '--skip-pr-check', '--report-file', str(self.root / (out + '.json')), '--isolate', 'none']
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
        self.assertEqual(who, 'export export@invalid export export@invalid')   # the box's git identity is not used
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
        rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'o2')])
        self.assertEqual(rc, 2)

    def test_whitelist_is_read_from_the_ref(self):
        self.write('canon/ci/export/WHITELIST', '# c\ntop.md\n')
        self.commit('wl')
        rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'o3'), '--report',
                      '--words', self.words(), '--skip-pr-check', '--isolate', 'none', '--report-file', str(self.root / 'o3.json')])
        self.assertEqual(rc, 0)
        self.assertTrue((self.root / 'o3/top.md').exists())
        self.assertFalse((self.root / 'o3/pub').exists())

    def test_report_file_inside_the_export_is_refused(self):
        (self.root / 'wl.txt').write_text('top.md\n')
        rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'o4'), '--whitelist', str(self.root / 'wl.txt'),
                      '--report-file', str(self.root / 'o4/rep.json')])
        self.assertEqual(rc, 2)


class TestChecks(Fixture):
    def result(self, name):
        rep = json.loads((self.root / 'out.json').read_text())
        return {c['check']: c for c in rep['checks']}[name]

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

    def test_scrub_without_a_list_is_not_run_not_a_pass(self):
        self.export('pub/a.txt\n', ['--report', '--words', str(self.root / 'missing.json')])
        self.assertEqual(self.result('scrub')['status'], 'NOT RUN')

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
        self.write('pub/m.txt', 'mail %s and %s\n' % (fake_mail(), 'a' + '@' + 'upstream' + '.example'))
        self.commit('s')
        rev = self.root / 'rev'
        rev.write_text('# reviewed\n%s\n*@upstream.example\n' % fake_mail())
        self.export('pub/m.txt\n', ['--report', '--emails', str(rev)])
        self.assertEqual([f for f in self.result('secrets')['findings'] if f['tool'] == 'own'], [])

    def test_scanner_missing_is_not_run_and_never_a_pass(self):
        self.export('pub/a.txt\n', ['--report', '--scanners', str(self.root / 'nodir')])
        r = self.result('secrets')
        if not (ex.find_scanner('gitleaks', None)[0] and ex.find_scanner('trufflehog', None)[0]):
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
        "    for i in range(2):\n"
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
        self.assertIn('locked=1', seen)                       # one of the two slots is held while the inner run executes
        self.assertIn('slot ', r['extra']['slot'])
        self.assertEqual(r['status'], 'PASS')
        # and it is let go afterwards: both slots can be locked again
        import fcntl
        for i in range(2):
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


if __name__ == '__main__':
    unittest.main()
