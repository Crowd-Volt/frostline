"""canon/darling/pack_source.py: the source archive of a release's core. A small core folder, made here with a real git
repository, is packed: what the archive holds, that packing twice gives the same bytes, that the core's SOURCE-OFFER.json
names it, that release_checks reads it, and every refusal. The checkout's own patches and scripts are the real ones."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_fixtures as F  # noqa: E402

S = F.load('pack_source', '../darling/pack_source.py')
C = F.load('release_checks_pack', 'release_checks.py')
cp = S.cp


class PackSource(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.core, self.assets = self.tmp / 'core', self.tmp / 'assets'
        self.assets.mkdir()
        repo = self.core / 'series'
        repo.mkdir(parents=True)
        cp.git('init', '-q', cwd=repo)
        for name in ('base', 'series'):
            (repo / 'x.c').write_text(name + '\n')
            cp.git('add', '-A', cwd=repo)
            cp.git('commit', '-q', '-m', name, cwd=repo)
        self.head = cp.git('rev-parse', 'HEAD', cwd=repo)
        for rel in S.COMPILED:
            d = self.core / 'src' / rel
            (d / '.git').mkdir(parents=True)
            (d / '.git/config').write_text('[core]\n')
            (d / 'as-built.c').write_text(rel + '\n')
        seed, added = cp.series_order(cp.CORE_JSON, cp.SERIES)
        self.order = [f.name for f in seed + added]
        files = {'canon/darling/base.json': cp.sha(cp.REPO / 'canon/darling/base.json')}
        self.tree = {'head': self.head, 'series_files': files,
                     'series_digest': {'order': self.order, 'files': {f.name: cp.sha(f) for f in seed + added}}}
        self.record()

    def record(self, **change) -> None:
        (self.core / 'core.json').write_text(json.dumps({'darling_tree': dict(self.tree, **change)}))

    def refused(self, why: str) -> None:
        with self.assertRaisesRegex(cp.Refused, why):
            S.pack(self.core, self.assets)
        self.assertEqual(os.listdir(self.assets), [], 'a refusal leaves nothing behind')
        self.assertFalse((self.core / cp.OFFER).exists())

    def test_the_archive_holds_the_source_and_the_offer_names_it(self) -> None:
        out = S.pack(self.core, self.assets)
        self.assertEqual(out.name, 'frostline-darling-source-%s.tar.xz' % self.head[:12])
        self.assertRegex(out.name, C.SOURCE_RE)
        self.assertEqual(os.listdir(self.assets), [out.name])
        offer = json.loads((self.core / cp.OFFER).read_text())
        self.assertEqual((offer['tarball'], offer['sha256'], offer['bytes'], offer['darling_head']),
                         (out.name, hashlib.sha256(out.read_bytes()).hexdigest(), out.stat().st_size, self.head))
        with tarfile.open(out) as t:
            names = set(t.getnames())
            source = json.loads(t.extractfile('./SOURCE.json').read())
            self.assertEqual(t.extractfile('./darling/x.c').read(), b'series\n')
            for m in t:
                self.assertEqual((m.uid, m.gid, m.uname, m.gname, m.mtime), (0, 0, '', '', 0), m.name)
        self.assertEqual((source['darling_commit'], source['series_order']), (self.head, self.order))
        self.assertNotEqual(source['darling_base_commit'], self.head)
        self.assertLessEqual({'./darling-compiled/%s/as-built.c' % rel for rel in S.COMPILED} | {'./build/' + n for n in S.BUILD}, names)
        self.assertEqual({n.rsplit('/', 1)[1] for n in names if n.startswith('./build/series/')}, set(cp.series_entries(cp.SERIES)))
        self.assertFalse([n for n in names if '/.git' in n], 'no .git of the trees as built')

    def test_the_same_core_gives_the_same_bytes(self) -> None:
        first = hashlib.sha256(S.pack(self.core, self.assets).read_bytes()).hexdigest()
        other = self.tmp / 'again'
        other.mkdir()
        for p in self.core.rglob('as-built.c'):
            os.utime(p, (1, 1))
            p.chmod(0o600)
        old = os.umask(0o077)
        try:
            with patch.dict(os.environ, {'XZ_OPT': '--check=crc32', 'XZ_DEFAULTS': '--check=crc32', 'TAR_OPTIONS': '--exclude=x.c'}):
                again = S.pack(self.core, other)
        finally:
            os.umask(old)
        self.assertEqual(hashlib.sha256(again.read_bytes()).hexdigest(), first)

    def test_a_core_of_another_checkout_is_refused(self) -> None:
        self.record(series_files={'canon/darling/base.json': '0' * 64})
        self.refused('not the one the core was built from')
        self.record(series_files={'canon/darling/gone.json': '0' * 64})
        self.refused('not the one the core was built from')
        self.record(series_digest={'order': self.order[:-1], 'files': {}})
        self.refused("patches are not the ones")
        self.record(head='1' * 40)
        self.refused('not a clean checkout')
        self.record()
        (self.core / 'series/x.c').write_text('edited\n')
        self.refused('not a clean checkout')

    def test_a_core_that_is_not_recorded_or_was_cleaned_is_refused(self) -> None:
        (self.core / 'core.json').unlink()
        self.refused('run core_public.py record first')
        self.record()
        (self.core / 'src' / S.COMPILED[0]).rename(self.tmp / 'moved')
        self.refused('before the core folder is cleaned')

    def test_an_archive_is_packed_once(self) -> None:
        out = S.pack(self.core, self.assets)
        before = out.read_bytes()
        with self.assertRaisesRegex(cp.Refused, 'packed once'):
            S.pack(self.core, self.assets)
        self.assertEqual(out.read_bytes(), before)

    def test_the_readme_names_every_file_of_build(self) -> None:
        readme = (cp.HERE / 'README-SOURCE.md').read_text()
        self.assertEqual([n for n in S.BUILD if n != 'README-SOURCE.md' and '`build/%s`' % n not in readme], [])
        self.assertEqual([rel for rel in S.COMPILED if '`darling-compiled/%s`' % rel not in readme], [])

    def test_the_command_says_why_it_refuses(self) -> None:
        p = subprocess.run([sys.executable, '-B', str(cp.HERE / 'pack_source.py'), '--core', str(self.tmp), '--assets', str(self.assets)],
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 1, p.stderr)
        self.assertIn('refused', p.stderr)


if __name__ == '__main__':
    unittest.main()
