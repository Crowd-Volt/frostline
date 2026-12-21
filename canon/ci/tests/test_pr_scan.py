"""pr_scan.py, the pull-request scan: a scanner is used only when its tarball and binary are the pinned ones, a trufflehog result
is printed without the value it found, and the scrub step reads every file the range changed as the head holds it, plus the
commit messages and the pull request text."""

from __future__ import annotations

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
from unittest import mock

HERE = Path(__file__).resolve().parent
SPEC = importlib.util.spec_from_file_location('pr_scan', HERE.parent / 'pr_scan.py')
assert SPEC is not None and SPEC.loader is not None
S = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(S)


def tarball(name: str, data: bytes) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode='w:gz') as t:
        info = tarfile.TarInfo(name)
        info.size = len(data)
        t.addfile(info, io.BytesIO(data))
    return buf.getvalue()


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


class Pins(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.binary = b'#!/bin/sh\necho scanner\n'
        self.tar = tarball('gitleaks', self.binary)
        patcher = mock.patch.object(S, 'plat', return_value='linux-aarch64')
        patcher.start()
        self.addCleanup(patcher.stop)

    def pins(self, tar: str, binary: str) -> dict:
        return {'version': '1.0', 'tarball_sha256': {'linux-aarch64': tar}, 'binary_sha256': {'linux-aarch64': binary}}

    def test_the_pinned_tarball_and_binary_are_written(self) -> None:
        out = S.pinned_binary('gitleaks', self.pins(sha(self.tar), sha(self.binary)), self.tar, self.dir)
        self.assertEqual(out.read_bytes(), self.binary)
        self.assertTrue(os.access(out, os.X_OK))

    def test_another_tarball_or_binary_is_refused(self) -> None:
        for pins in (self.pins('0' * 64, sha(self.binary)), self.pins(sha(self.tar), '0' * 64), self.pins('', '')):
            with self.subTest(pins=pins), self.assertRaises(S.CannotRun):
                S.pinned_binary('gitleaks', pins, self.tar, self.dir)
        self.assertFalse((self.dir / 'gitleaks').exists())

    def test_the_repository_pins_name_every_platform_the_runners_use(self) -> None:
        pins = json.loads((HERE.parent / 'export/SCANNERS.json').read_text())
        for name in ('gitleaks', 'trufflehog'):
            for key in ('linux-aarch64', 'linux-x86_64'):
                with self.subTest(name=name, key=key):
                    self.assertRegex(pins[name]['tarball_sha256'][key], '^[0-9a-f]{64}$')
                    self.assertRegex(pins[name]['binary_sha256'][key], '^[0-9a-f]{64}$')
                    self.assertTrue(pins[name]['url'][key].startswith('https://github.com/'))


class TrufflehogOutput(unittest.TestCase):
    def test_a_result_is_printed_without_its_value(self) -> None:
        value = 'ghp_' + 'x' * 36
        row = {'DetectorName': 'Github', 'Raw': value, 'RawV2': value, 'Redacted': value[:8],
               'SourceMetadata': {'Data': {'Git': {'file': 'a.txt', 'line': 3, 'commit': 'abcdef0123456789'}}}}
        out = S.trufflehog_findings('{"level":"info"}\n' + json.dumps(row) + '\nnot json\n')
        self.assertEqual(out, ['Github in a.txt line 3 (commit abcdef012345)'])
        self.assertNotIn(value[:8], ''.join(out))


class ChangedTar(unittest.TestCase):
    def test_the_head_s_changed_files_messages_and_text_are_scanned(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / 'r'
            repo.mkdir()
            env = {**os.environ, 'GIT_AUTHOR_NAME': 'A', 'GIT_AUTHOR_EMAIL': 'a@example.com', 'GIT_COMMITTER_NAME': 'A',
                   'GIT_COMMITTER_EMAIL': 'a@example.com', 'GIT_CONFIG_GLOBAL': '/dev/null'}

            def run(*args: str) -> str:
                return subprocess.run(['git', *args], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout.strip()
            run('init', '-q', '-b', 'main')
            (repo / 'kept.txt').write_text('old\n')
            (repo / 'gone.txt').write_text('bye\n')
            run('add', '.')
            run('commit', '-qm', 'base')
            base = run('rev-parse', 'HEAD')
            (repo / 'kept.txt').write_text('new\n')
            (repo / 'sub dir').mkdir()
            (repo / 'sub dir' / 'added.md').write_text('added\n')
            (repo / 'gone.txt').unlink()
            run('add', '-A')
            run('commit', '-qm', 'the change says hello')
            head = run('rev-parse', 'HEAD')
            text = Path(d) / 'pr.txt'
            text.write_text('title\nbody\n')
            out = Path(d) / 'x.tar'
            cwd = os.getcwd()
            os.chdir(repo)
            try:
                n = S.changed_tar(base, head, out, text)
            finally:
                os.chdir(cwd)
            with tarfile.open(out) as t:
                got = {m.name: t.extractfile(m).read() for m in t.getmembers()}   # type: ignore[union-attr]
        self.assertEqual(n, 2)
        self.assertEqual(got['./kept.txt'], b'new\n')
        self.assertEqual(got['./sub dir/added.md'], b'added\n')
        self.assertNotIn('./gone.txt', got)
        self.assertIn(b'the change says hello', got['./.pr-scan/COMMITS.txt'])
        self.assertNotIn(b'base', got['./.pr-scan/COMMITS.txt'])
        self.assertEqual(got['./.pr-scan/PULL-REQUEST.txt'], b'title\nbody\n')

    def test_only_added_lines_are_scanned_binaries_whole_and_the_own_repo_path_masked(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            repo = Path(d) / 'r'
            repo.mkdir()
            env = {**os.environ, 'GIT_AUTHOR_NAME': 'A', 'GIT_AUTHOR_EMAIL': 'a@example.com', 'GIT_COMMITTER_NAME': 'A',
                   'GIT_COMMITTER_EMAIL': 'a@example.com', 'GIT_CONFIG_GLOBAL': '/dev/null'}

            def run(*args: str) -> str:
                return subprocess.run(['git', *args], cwd=repo, env=env, capture_output=True, text=True, check=True).stdout.strip()
            run('init', '-q', '-b', 'main')
            (repo / 'doc.md').write_text('line the base had\nunchanged\n')
            (repo / 'pic.bin').write_bytes(b'\x00\x01old')
            run('add', '.')
            run('commit', '-qm', 'base')
            base = run('rev-parse', 'HEAD')
            (repo / 'doc.md').write_text('line the base had\nunchanged\nuses: Some-Org/proj@v1 and some-org/PROJ\n')
            (repo / 'pic.bin').write_bytes(b'\x00\x01new')
            run('add', '-A')
            run('commit', '-qm', 'see Some-Org/proj')
            head = run('rev-parse', 'HEAD')
            out = Path(d) / 'x.tar'
            cwd = os.getcwd()
            os.chdir(repo)
            try:
                S.changed_tar(base, head, out, None, 'Some-Org/proj')
            finally:
                os.chdir(cwd)
            with tarfile.open(out) as t:
                got = {m.name: t.extractfile(m).read() for m in t.getmembers()}   # type: ignore[union-attr]
        self.assertEqual(got['./doc.md'], b'uses: OWNER/REPO@v1 and OWNER/REPO\n')
        self.assertEqual(got['./pic.bin'], b'\x00\x01new')
        self.assertIn(b'see OWNER/REPO', got['./.pr-scan/COMMITS.txt'])

    def test_own_repo_must_be_owner_slash_name(self) -> None:
        with self.assertRaises(S.CannotRun):
            S.own_repo_mask('no slash here')
        self.assertEqual(S.own_repo_mask(None)(b'Some-Org/proj'), b'Some-Org/proj')
        self.assertEqual(S.own_repo_mask('Some-Org/proj')(b'x some-org/proj y Some-Org other'), b'x OWNER/REPO y Some-Org other')


if __name__ == '__main__':
    unittest.main()
