"""release_cut.py, a release of the public repository from the signing box: every refusal before anything is signed (the
tools and environment, the pinned repository, the tag, the checkout, SHA256SUMS against the folder and --expect-sums, one
kit with one installer pinned to it and the sample, the kit's claim and build record against the commit), that it signs and
uploads only its own staged copy, and that it fails closed on every gh answer it cannot read. gh, git and the vault are
fakes: nothing here talks to GitHub or the vault. openssl is the real one."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('release_cut', HERE.parent / 'release_cut.py')
assert SPEC is not None and SPEC.loader is not None
R = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(R)
COMMIT = 'c' * 40
CLAIM = 'a' * 40
REPO = 'Owner/frostline'
REAL_RUN = R.run


def kit_bytes(tree: dict, mark: dict | None) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w') as t:
        files = {'./stack/core.json': {'darling_tree': tree}}
        if mark is not None:
            files['./stack/KIT-RELEASE.json'] = mark
        for name, body in files.items():
            data = json.dumps(body).encode()
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def done(rc: int = 0, out: bytes = b'', err: bytes = b'') -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess([], rc, out, err)


class Key:
    """a P-256 key pair made with openssl, standing in for the vault's"""
    def __init__(self, d: Path) -> None:
        self.key, self.pub = d / 'k.pem', d / 'release-key.pub'
        subprocess.run(['openssl', 'genpkey', '-algorithm', 'EC', '-pkeyopt', 'ec_paramgen_curve:P-256', '-out', str(self.key)],
                       check=True, capture_output=True)
        subprocess.run(['openssl', 'pkey', '-in', str(self.key), '-pubout', '-out', str(self.pub)], check=True, capture_output=True)

    def sign(self, data: bytes) -> bytes:
        return subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(self.key)], input=data, check=True,
                              capture_output=True).stdout


class FakeVault:
    class SignError(Exception):
        pass

    def __init__(self, key: Key) -> None:
        self.key, self.signed, self.fail, self.tamper = key, [], None, None

    def sign_sums(self, sums: bytes) -> bytes:
        self.signed.append(sums)
        if self.fail is not None:
            raise self.fail
        if self.tamper:
            self.tamper()
        return self.key.sign(sums)


class FakeWorld:
    """gh and git as release_cut.py runs them: a pinned public repository with no tag and no release, a clean checkout of
    COMMIT; the draft exists once `gh release create` ran, with GitHub's digest of each uploaded file"""
    def __init__(self, key: Key) -> None:
        self.key = key
        self.repo = {'id': R.REPO_ID, 'fork': False, 'visibility': 'public', 'full_name': REPO}
        self.status, self.head, self.url_config = b'', COMMIT, b''
        self.main_key: bytes | None = key.pub.read_bytes()
        self.series = {'release': '1.2.3', 'private_commit': CLAIM}
        self.tag_answer = [done(1, err=b'gh: Not Found (HTTP 404)\n')]   # one answer per call, the last repeats
        self.release_answer = done(1, err=b'release not found\n')
        self.edit_rc: dict[str, int] = {}
        self.uploaded: dict[str, str] = {}
        self.draft: dict | None = None
        self.calls: list[tuple[str, ...]] = []
        self.wrong_digest_after_publish = False

    def __call__(self, *cmd: str, check: bool = False, data: bytes | None = None) -> subprocess.CompletedProcess:
        self.calls.append(cmd)
        if cmd[0] == R.OPENSSL:
            return subprocess.run(list(cmd), input=data, capture_output=True, check=check)
        if cmd[0] == R.GIT:
            return self.git(cmd[3:])
        assert cmd[0] == R.GH, cmd
        return self.gh(cmd[1:])

    def git(self, a: tuple[str, ...]) -> subprocess.CompletedProcess:
        if a[0] in ('fetch', 'merge-base'):
            return done()
        if a[0] == 'status':
            return done(out=self.status)
        if a[0] == 'rev-parse':
            return done(out=self.head.encode() + b'\n')
        if a[0] == 'config':
            return done(1 if not self.url_config else 0, out=self.url_config)
        if a[0] == 'show' and a[1] == '%s:%s' % (R.MAIN_REF, R.RELEASE_KEY_REL):
            return done(out=self.main_key) if self.main_key is not None else done(128, err=b'no such path')
        if a[0] == 'show' and a[1].endswith(':canon/darling/series-at.json'):
            return done(out=json.dumps(self.series).encode())
        raise AssertionError(a)

    def gh(self, a: tuple[str, ...]) -> subprocess.CompletedProcess:
        if a[:2] == ('api', 'repos/%s' % REPO):
            return done(out=json.dumps(self.repo).encode())
        if a[0] == 'api' and '/git/ref/tags/' in a[1]:
            return self.tag_answer.pop(0) if len(self.tag_answer) > 1 else self.tag_answer[0]
        if a[0] == 'api' and '/commits/' in a[1]:
            return done(out=COMMIT.encode() + b'\n')
        if a[:2] == ('release', 'view'):
            if self.draft is None:
                return self.release_answer
            assets = [{'name': n, 'digest': 'sha256:' + d} for n, d in self.uploaded.items()]
            if self.wrong_digest_after_publish and not self.draft['isDraft']:
                assets[0]['digest'] = 'sha256:' + '0' * 64
            return done(out=json.dumps(dict(self.draft, assets=assets)).encode())
        if a[:2] == ('release', 'create'):
            files = [Path(p) for p in a[a.index('--notes-file') + 2:]]
            self.uploaded = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in files}
            self.draft = {'tagName': a[2], 'isDraft': True, 'isPrerelease': '--prerelease' in a}
            return done()
        if a[:2] == ('release', 'edit'):
            rc = self.edit_rc.get(a[-1], 0)
            if not rc:
                assert self.draft is not None
                self.draft['isDraft'] = a[-1] == '--draft=true'
            return done(rc, err=b'edit failed' if rc else b'')
        raise AssertionError(a)


class Cut(unittest.TestCase):
    """release_cut.main end to end, gh, git and the vault faked; openssl real"""
    @classmethod
    def setUpClass(cls) -> None:
        cls.keydir = tempfile.TemporaryDirectory()
        cls.key = Key(Path(cls.keydir.name))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.keydir.cleanup()

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.dir = self.tmp / 'ASSETS'
        self.dir.mkdir()
        self.tree = {'release_series': True, 'series_release': '1.2.3', 'series_private_commit': CLAIM, 'series_at': COMMIT}
        self.mark = {'release': 'canon1.2.3', 'build_commit': COMMIT, 'build_tree_clean': True}
        self.write_kit()
        (self.dir / 'frostline-sample-paritylab-1.2.3.tar.gz').write_bytes(b'sample')
        self.write_sums()
        self.notes = self.tmp / 'NOTES.md'
        self.notes.write_text('notes\n')
        self.words = self.tmp / 'WORDS.json'
        self.words.write_text('[]')
        self.world = FakeWorld(self.key)
        self.vault = FakeVault(self.key)
        self.scrubbed: list[Path] = []
        for name, value in (('run', self.world), ('signer', lambda: self.vault), ('RELEASE_KEY', self.key.pub),
                            ('scrub', lambda assets, rows, notes, title, words, work: self.scrubbed.append(assets))):
            p = patch.object(R, name, value)
            p.start()
            self.addCleanup(p.stop)
        env = patch.dict(os.environ, {R.UNLOCK: '1'})
        env.start()
        self.addCleanup(env.stop)
        for name in ('GH_HOST', 'GH_REPO'):
            os.environ.pop(name, None)

    def write_kit(self, tree: dict | None = None, mark: dict | None | str = 'default') -> None:
        kit = self.dir / 'frostline-kit-1.2.3.tar'
        kit.write_bytes(kit_bytes(self.tree if tree is None else tree, self.mark if mark == 'default' else mark))
        installer = self.dir / 'install-1.2.3.sh'
        installer.write_text('#!/bin/bash\nKIT_PIN_NAME=""\nKIT_PIN_SHA256=""\n')
        with contextlib.redirect_stdout(io.StringIO()):
            R.load('pin_kit_t', R.ROOT / 'canon/stack/kit/pin_kit.py').pin(installer, kit)

    def write_sums(self) -> str:
        rows = sorted(p for p in self.dir.iterdir() if p.name not in ('SHA256SUMS', R.SIGNATURE))
        sums = ''.join('%s  %s\n' % (hashlib.sha256(p.read_bytes()).hexdigest(), p.name) for p in rows).encode()
        (self.dir / 'SHA256SUMS').write_bytes(sums)
        self.sums = hashlib.sha256(sums).hexdigest()
        return self.sums

    def cut(self, *extra: str, go: bool = True, expect: str | None = 'default') -> tuple[int, str]:
        argv = ['--repo', REPO, '--tag', 'v1.2.3', '--commit', COMMIT, '--assets', str(self.dir), '--notes', str(self.notes),
                '--words', str(self.words), *extra]
        if expect is not None:
            argv += ['--expect-sums', self.sums if expect == 'default' else expect]
        if go:
            argv.append('--go')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = R.main(argv)
        return rc, out.getvalue().strip().splitlines()[-1]

    def refused(self, why: str, **kw) -> None:
        rc, line = self.cut(**kw)
        self.assertEqual(rc, 1, line)
        self.assertTrue(line.startswith('RELEASE-CUT REFUSE'), line)
        self.assertIn(why, line)
        self.assertEqual(self.vault.signed, [], 'nothing is signed after a refusal')
        self.assertIsNone(self.world.draft, 'nothing is uploaded after a refusal')

    # the whole cut

    def test_a_release_is_signed_published_and_read_back(self) -> None:
        rc, line = self.cut()
        self.assertEqual(rc, 0, line)
        self.assertTrue(line.startswith('RELEASE-CUT PUBLISHED v1.2.3'), line)
        self.assertEqual(self.vault.signed, [(self.dir / 'SHA256SUMS').read_bytes()])
        self.assertFalse(self.world.draft['isDraft'])
        self.assertIn(R.SIGNATURE, self.world.uploaded)
        self.assertFalse((self.dir / R.SIGNATURE).exists(), 'the signature is written into the staged copy, not DIR')

    def test_a_dry_run_signs_nothing_and_prints_the_sums_digest(self) -> None:
        rc, line = self.cut(go=False, expect=None)
        self.assertEqual(rc, 0, line)
        self.assertIn('DRY RUN', line)
        self.assertIn(self.sums, line)
        self.assertEqual(self.vault.signed, [])
        self.assertFalse(any(c[:3] == (R.GH, 'release', 'create') for c in self.world.calls))

    # F3: --go is locked, and needs --expect-sums

    def test_go_is_locked_without_the_unlock(self) -> None:
        os.environ.pop(R.UNLOCK)
        self.refused('--go is locked')
        self.assertEqual(self.world.calls, [], 'the lock refuses before anything runs')
        os.environ[R.UNLOCK] = 'yes'
        self.refused('--go is locked')

    def test_go_needs_expect_sums_and_it_must_be_the_sums(self) -> None:
        self.refused('--go needs --expect-sums', expect=None)
        self.refused('--expect-sums is a sha256', expect='ABC')
        self.refused('not --expect-sums', expect='0' * 64)
        rc, line = self.cut(go=False, expect='0' * 64)
        self.assertEqual(rc, 1, line)

    # F8 and F4: the tools, the environment and the pinned repository

    def test_gh_host_or_repo_in_the_environment_is_refused(self) -> None:
        for name in ('GH_HOST', 'GH_REPO'):
            with self.subTest(name=name), patch.dict(os.environ, {name: 'elsewhere'}):
                self.refused('%s is set' % name)

    def test_a_missing_tool_is_refused(self) -> None:
        with patch.object(R, 'GH', str(self.tmp / 'no-gh')):
            self.refused('missing or not executable')

    def test_a_relative_tool_is_never_run(self) -> None:
        for tool in ('gh', 'openssl', 'git'):
            with self.subTest(tool=tool), self.assertRaises(R.Refused):
                REAL_RUN(tool, '--version')

    def test_the_tools_get_a_scrubbed_environment(self) -> None:
        with patch.dict(os.environ, {'GH_HOST': 'x', 'GIT_DIR': '/x', 'https_proxy': 'http://p', 'HTTPS_PROXY': 'http://p',
                                     'ALL_PROXY': 'x', 'GH_TOKEN': 'kept'}):
            env = R.clean_env()
        for name in ('GH_HOST', 'GIT_DIR', 'https_proxy', 'HTTPS_PROXY', 'ALL_PROXY'):
            self.assertNotIn(name, env)
        self.assertEqual(env['GH_TOKEN'], 'kept')
        self.assertEqual(env['GIT_CONFIG_NOSYSTEM'], '1')

    def test_only_the_pinned_public_repository(self) -> None:
        for change in ({'id': R.REPO_ID + 1}, {'fork': True}, {'visibility': 'private'}, {'fork': None}):
            with self.subTest(change=change):
                self.world.repo = dict(self.world.repo, **change)
                self.refused('not the pinned public repository')
                self.world.repo = dict(self.world.repo, id=R.REPO_ID, fork=False, visibility='public')

    # F7: the tag, fail closed

    def test_an_existing_tag_or_release_is_refused(self) -> None:
        self.world.tag_answer = [done(0, out=b'{}')]
        self.refused('the tag v1.2.3 exists')
        self.world.tag_answer = [done(1, err=b'gh: Not Found (HTTP 404)\n')]
        self.world.release_answer = done(0, out=b'{"tagName":"v1.2.3"}')
        self.refused('a release v1.2.3 exists')

    def test_any_gh_error_but_not_found_refuses(self) -> None:
        self.world.tag_answer = [done(1, err=b'gh: Bad credentials (HTTP 401)\n')]
        self.refused('could not tell whether the tag')
        self.world.tag_answer = [done(1, err=b'error connecting to api.github.com\n')]
        self.refused('could not tell whether the tag')
        self.world.tag_answer = [done(1, err=b'gh: Not Found (HTTP 404)\n')]
        self.world.release_answer = done(1, err=b'HTTP 502: Bad Gateway\n')
        self.refused('could not tell whether a release')

    def test_a_tag_made_after_the_draft_stops_the_publish(self) -> None:
        free = done(1, err=b'gh: Not Found (HTTP 404)\n')
        self.world.tag_answer = [free, done(0, out=b'{}')]
        rc, line = self.cut()
        self.assertEqual(rc, 1, line)
        self.assertIn('the tag v1.2.3 exists', line)
        self.assertTrue(self.world.draft['isDraft'], 'it stays a draft')
        self.assertFalse(any(c[-1] == '--draft=false' for c in self.world.calls))

    def test_a_wrong_read_back_moves_it_back_to_draft(self) -> None:
        self.world.wrong_digest_after_publish = True
        rc, line = self.cut()
        self.assertEqual(rc, 1, line)
        self.assertIn('moved back to draft', line)
        self.assertTrue(self.world.draft['isDraft'])

    def test_a_failed_move_back_to_draft_is_loud(self) -> None:
        self.world.wrong_digest_after_publish = True
        self.world.edit_rc['--draft=true'] = 1
        rc, line = self.cut()
        self.assertEqual(rc, 2, line)
        self.assertIn('could not be moved back to draft: it is PUBLIC', line)

    def test_a_vault_or_os_error_is_a_release_cut_line(self) -> None:
        self.vault.fail = FakeVault.SignError('the vault answered 403')
        rc, line = self.cut()
        self.assertEqual((rc, line.split(':')[0]), (2, 'RELEASE-CUT ERROR'), line)
        self.vault.fail = OSError('disk')
        rc, line = self.cut()
        self.assertEqual((rc, line.split(':')[0]), (2, 'RELEASE-CUT ERROR'), line)

    # F6: the checkout

    def test_a_dirty_or_other_checkout_is_refused(self) -> None:
        self.world.status = b'?? stray.py\n'
        self.refused('not clean')
        self.world.status = b''
        self.world.head = 'd' * 40
        self.refused('not %s' % COMMIT[:12])
        self.world.head = COMMIT
        self.world.url_config = b'url.https://elsewhere/.insteadof https://github.com/\n'
        self.refused('rewrites URLs')

    def test_the_release_key_must_be_main_s(self) -> None:
        self.world.main_key = b'-----BEGIN PUBLIC KEY-----\nother\n-----END PUBLIC KEY-----\n'
        self.refused('is not the one main has')
        self.world.main_key = None
        self.refused('is not the one main has')

    def test_the_status_check_counts_untracked_files(self) -> None:
        self.cut(go=False, expect=None)
        status = [c for c in self.world.calls if c[0] == R.GIT and c[3] == 'status']
        self.assertEqual(status, [(R.GIT, '-C', str(R.ROOT), 'status', '--porcelain', '--untracked-files=all')])

    # F5: sign exactly the checked bytes, from the staged copy

    def test_assets_changed_after_staging_are_not_what_is_uploaded(self) -> None:
        kit = self.dir / 'frostline-kit-1.2.3.tar'

        def swap() -> None:   # while the vault signs, DIR's kit and SHA256SUMS change
            kit.write_bytes(b'evil')
            (self.dir / 'SHA256SUMS').write_bytes(b'evil')
        self.vault.tamper = swap
        good = hashlib.sha256(kit_bytes(self.tree, self.mark)).hexdigest()
        rc, line = self.cut()
        self.assertEqual(rc, 0, line)
        self.assertEqual(self.world.uploaded['frostline-kit-1.2.3.tar'], good)
        self.assertEqual(self.world.uploaded['SHA256SUMS'], self.sums)

    def test_publish_refuses_sums_that_are_not_the_checked_bytes(self) -> None:
        stage = self.tmp / 'stage'
        stage.mkdir(mode=0o700)
        copy = R.stage(self.dir, stage)
        rows, sums = R.read_sums(copy)
        (copy / 'SHA256SUMS').write_bytes(sums + b'\n')
        with self.assertRaises(R.Refused):
            R.publish('v1.2.3', COMMIT, copy, rows, sums, self.sums, self.notes, 't')
        with self.assertRaises(R.Refused):
            R.publish('v1.2.3', COMMIT, copy, rows, sums + b'x', self.sums, self.notes, 't')
        self.assertEqual(self.vault.signed, [])

    def test_staging_takes_regular_files_only_into_a_0700_folder(self) -> None:
        (self.dir / 'link').symlink_to(self.notes)
        self.refused('cannot be read as a file')
        (self.dir / 'link').unlink()
        (self.dir / 'sub').mkdir()
        self.refused('not a regular file')
        (self.dir / 'sub').rmdir()
        loose = self.tmp / 'loose'
        loose.mkdir(mode=0o755)
        os.chmod(loose, 0o755)
        with self.assertRaises(R.Refused):
            R.stage(self.dir, loose)

    def test_read_sums_returns_the_bytes_it_parsed(self) -> None:
        rows, sums = R.read_sums(self.dir)
        self.assertEqual(sums, (self.dir / 'SHA256SUMS').read_bytes())
        self.assertEqual(set(rows), {'frostline-kit-1.2.3.tar', 'install-1.2.3.sh', 'frostline-sample-paritylab-1.2.3.tar.gz'})

    def test_sums_must_be_the_folder(self) -> None:
        (self.dir / 'extra.txt').write_text('x')
        self.refused('SHA256SUMS and the folder differ')
        self.write_sums()
        (self.dir / 'extra.txt').write_text('changed')
        self.refused('not the bytes SHA256SUMS lists')

    # F2: the kit is bound to the commit

    def test_the_kit_must_be_built_from_the_commit_clean(self) -> None:
        for tree, mark, why in ((dict(self.tree, series_at='d' * 40), self.mark, 'series_at'),
                                ({k: v for k, v in self.tree.items() if k != 'series_at'}, self.mark, 'series_at'),
                                (self.tree, dict(self.mark, build_commit='d' * 40), 'build_commit'),
                                (self.tree, {'release': 'canon1.2.3', 'build_tree_clean': True}, 'build_commit'),
                                (self.tree, dict(self.mark, build_tree_clean=False), 'build_tree_clean'),
                                (self.tree, dict(self.mark, build_tree_clean='true'), 'build_tree_clean'),
                                (self.tree, None, 'has no stack/KIT-RELEASE.json')):
            with self.subTest(why=why, tree=tree, mark=mark):
                self.write_kit(tree, mark)
                self.write_sums()
                self.refused(why)

    def test_the_claim_must_be_the_release_and_the_commit_s_series(self) -> None:
        at = {'release': '1.2.3', 'private_commit': CLAIM}
        self.assertIsNone(R.claim_refusal(self.tree, self.mark, '1.2.3', at, COMMIT))
        for tree, at_ in ((dict(self.tree, release_series=False), at), (dict(self.tree, series_release='1.2.4'), at),
                          (self.tree, dict(at, private_commit='d' * 40)), (self.tree, dict(at, release='1.2.4')),
                          (dict(self.tree, series_private_commit=None), {'release': '1.2.3'})):
            with self.subTest(tree=tree, at=at_):
                self.assertIsNotNone(R.claim_refusal(tree, self.mark, '1.2.3', at_, COMMIT))

    def test_the_kit_label_is_the_release_exactly_and_uncompressed(self) -> None:
        for name in ('frostline-kit-1.2.3-extra.tar', 'frostline-kit-x1.2.3.tar', 'frostline-kit-1.2.3.tar.zst'):
            with self.subTest(name=name):
                os.rename(next(self.dir.glob('frostline-kit-*')), self.dir / name)
                self.write_sums()
                with self.assertRaises(R.Refused):
                    R.kit_and_installer(self.dir, R.read_sums(self.dir)[0], '1.2.3')

    def test_an_installer_not_pinned_to_the_kit_or_no_sample_is_refused(self) -> None:
        (self.dir / 'install-1.2.3.sh').write_text('#!/bin/bash\nKIT_PIN_NAME=""\nKIT_PIN_SHA256=""\n')
        self.write_sums()
        self.refused('is not pinned to')
        self.write_kit()
        (self.dir / 'frostline-sample-paritylab-1.2.3.tar.gz').unlink()
        self.write_sums()
        self.refused('lists no frostline-sample-paritylab-1.2.3.tar.gz')

    def test_a_tag_is_vxyz(self) -> None:
        self.assertEqual(R.release_of('v1.2.3'), '1.2.3')
        for bad in ('1.2.3', 'v1.2', 'alpha-1.2.3', 'v1.2.3-rc1'):
            with self.subTest(bad=bad), self.assertRaises(R.Refused):
                R.release_of(bad)

    def test_the_scrub_gate_reads_the_staged_copy(self) -> None:
        self.cut(go=False, expect=None)
        self.assertEqual(len(self.scrubbed), 1)
        self.assertNotEqual(self.scrubbed[0], self.dir)


class Signature(unittest.TestCase):
    def test_only_a_signature_of_these_bytes_under_the_key_passes(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            key = Key(Path(d))
            sums = b'%s  a\n' % (b'0' * 64)
            sig = key.sign(sums)
            R.check_signature(sums, sig, key.pub)
            with self.assertRaises(R.Refused):
                R.check_signature(sums + b'x', sig, key.pub)


class MakeKitBuildRecord(unittest.TestCase):
    def test_only_a_release_kit_built_clean_at_its_head_says_clean(self) -> None:
        import ast
        text = (R.ROOT / 'canon/stack/kit/make_kit412.py').read_text()
        node = next(n for n in ast.parse(text).body if isinstance(n, ast.FunctionDef) and n.name == 'build_fields')
        ns: dict = {}
        exec(compile(ast.Module([node], []), 'make_kit412.py', 'exec'), ns)
        build_fields = ns['build_fields']
        release = {'release': '1.2.3'}
        self.assertEqual(build_fields(release, COMMIT, COMMIT), {'build_commit': COMMIT, 'build_tree_clean': True})
        self.assertEqual(build_fields(release, COMMIT, 'd' * 40), {'build_commit': COMMIT, 'build_tree_clean': False})
        self.assertEqual(build_fields(release, COMMIT, None), {'build_commit': COMMIT, 'build_tree_clean': False})
        self.assertEqual(build_fields({'not_a_release': 'x'}, COMMIT, COMMIT), {})
        self.assertEqual(build_fields(None, COMMIT, COMMIT), {})

    def test_build_sh_release_refuses_a_dirty_tree(self) -> None:
        text = (R.ROOT / 'canon/stack/kit/build.sh').read_text()
        branch = text[text.index('if [ -n "$RELEASE" ]; then\n'):text.index('claim=(--release "$RELEASE")')]
        self.assertIn('status --porcelain --untracked-files=all', branch)
        self.assertIn('exit 3', branch)
        self.assertIn('export FROSTLINE_KIT_TREE_CLEAN', branch)


if __name__ == '__main__':
    unittest.main()
