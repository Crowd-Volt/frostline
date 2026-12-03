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

GENV = dict(os.environ, GIT_CONFIG_GLOBAL='/dev/null', GIT_CONFIG_SYSTEM='/dev/null', GIT_AUTHOR_NAME='t',
            GIT_AUTHOR_EMAIL='t@invalid', GIT_COMMITTER_NAME='t', GIT_COMMITTER_EMAIL='t@invalid')


def git(repo, *args):
    return subprocess.run(['git', '-C', str(repo)] + list(args), env=GENV, capture_output=True, check=True).stdout


def fake_key():
    return ''.join(['gh', 'p_', 'A1b2C3d4' * 5])


def fake_mail():
    return ''.join(['someone', '@', 'corp-sample', '.org'])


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
        if not any(str(x).startswith('--label') for x in extra):
            argv += ['--label', 'LABEL']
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
        self.write('pub/m.txt', 'mail %s and %s\n' % (fake_mail(), 'a' + '@' + 'upstream-sample' + '.org'))
        self.commit('s')
        rev = self.root / 'rev'
        rev.write_text('# reviewed\n%s\n*@upstream-sample.org\n' % fake_mail())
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


class TestLabel(Fixture):
    def manifest(self, out='out'):
        return json.loads((self.root / out / ex.MANIFEST).read_text())

    def test_report_mode_defaults_to_the_word_report_and_never_to_the_ref(self):
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'o'), '--whitelist', str(self.root / 'wl.txt'),
                '--words', self.words(), '--skip-pr-check', '--isolate', 'none', '--report', '--report-file', str(self.root / 'o.json')]
        (self.root / 'wl.txt').write_text('top.md\n')
        self.assertEqual(quiet_main(argv), 0)
        self.assertEqual(self.manifest('o')['source'], 'report')
        self.assertEqual(git(self.root / 'o', 'log', '-1', '--format=%s').decode().strip(), 'export of report')

    def test_strict_mode_requires_a_label(self):
        (self.root / 'wl.txt').write_text('top.md\n')
        argv = ['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'o'), '--whitelist', str(self.root / 'wl.txt'),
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
        with mock.patch.object(ex, 'check_secrets', ok('secrets')), mock.patch.object(ex, 'check_pr_check', ok('pr_check')):
            wl = self.root / 'wl.txt'
            wl.write_text('pub/a.txt\ntop.md\n')
            rc = quiet_main(['--git-dir', str(self.repo / '.git'), '--ref', 'HEAD', '--out', str(self.root / 'out'), '--whitelist', str(wl),
                             '--words', self.words(), '--isolate', 'none', '--label', 'LABEL', '--report-file', str(self.root / 'out.json')])
        self.assertEqual(rc, 0)
        out = self.root / 'out'
        self.assertEqual(len(git(out, 'rev-list', '--all').split()), 1)
        self.assertEqual(git(out, 'fsck', '--unreachable', '--no-reflogs').decode().strip(), '')      # no amended commit, no stray manifest blob
        committed = git(out, 'show', 'HEAD:' + ex.MANIFEST).decode()
        self.assertEqual(committed, (out / ex.MANIFEST).read_text())                                    # the manifest in the commit is the final one
        man = json.loads(committed)
        self.assertEqual(man['checks'], {n: 'PASS' for n in ('paths', 'scrub', 'secrets', 'formats', 'workflows', 'pr_check')})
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
    def secrets(self, files, reviewed=None, emails=''):
        e = self.root / 'emails'
        e.write_text(emails)
        return ex.check_secrets(self.root, files, str(e), str(self.root / 'no-scanners'), reviewed)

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


if __name__ == '__main__':
    unittest.main()
