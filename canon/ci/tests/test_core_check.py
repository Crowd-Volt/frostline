"""canon/darling/core_check.py: a release's core against a second build of it and against the last release's. Small made-up cores
and a reader that takes the symbols from the files' text; the real llvm-nm reader is only checked for failing closed."""
from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import shutil
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

DARLING = Path(__file__).resolve().parents[2] / 'darling'


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


cc = load('core_check_under_test', DARLING / 'core_check.py')
cp = cc.cp
DIGEST = {'order': ['0001-D01-one.patch'], 'files': {'0001-D01-one.patch': '1' * 64}}
REASON = 'the new receive path calls it'


def text(exports: str, imports: str, build: str = '') -> bytes:
    return json.dumps({'e': exports.split(), 'i': imports.split(), 'build': build}).encode()


def read(p: Path) -> tuple[frozenset[str], frozenset[str]]:
    data = json.loads(p.read_text())
    return frozenset(data['e']), frozenset(data['i'])


def make_kit(path: Path, files: dict[str, bytes]) -> str:
    """a published kit holding FILES as its core. -> its sha256"""
    with tarfile.open(path, 'w') as t:
        for name, data in files.items():
            info = tarfile.TarInfo('./core/artifacts/' + name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return hashlib.sha256(path.read_bytes()).hexdigest()


class CoreCheck(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.core, self.again, self.kit = self.tmp / 'core', self.tmp / 'again', self.tmp / 'kit.tar'
        self.files = {n: text('_a _b', '_c') for n in cp.ARTIFACTS}
        self.make(self.core, self.files, 8)
        self.make(self.again, self.files, 3)
        (self.core / 'core.json').write_text(json.dumps({'darling_tree': {
            'series_digest': DIGEST, 'release_series': True, 'series_release': '4.5.6'}}))
        self.changes = {'release': '4.5.6', 'last': {'release': '4.5.5', 'kit_sha256': make_kit(self.kit, self.files)}, 'changes': []}

    def make(self, folder: Path, files: dict[str, bytes], jobs: int, **composed) -> None:
        shutil.rmtree(folder, ignore_errors=True)
        (folder / 'artifacts').mkdir(parents=True)
        for name, data in files.items():
            (folder / 'artifacts' / name).write_bytes(data)
        (folder / 'compose.json').write_text(json.dumps(dict({
            'base_tree': 'b', 'head_tree': 'h', 'series_digest': DIGEST, 'input_pins': {'x': 'y'}}, **composed)))
        self.built(folder, jobs=jobs, prefix_roots={'out': str(folder)},
                   artifacts={n: {'sha256': cp.sha(folder / 'artifacts' / n)} for n in files})

    def built(self, folder: Path, **change) -> None:
        path = folder / 'build.json'
        path.write_text(json.dumps(dict(json.loads(path.read_text()) if path.exists() else {}, **change)))

    def run_it(self, reader=read) -> tuple[int, str, dict | None]:
        changes, out = self.tmp / 'changes.json', self.tmp / 'report.json'
        changes.write_text(json.dumps(self.changes))
        out.unlink(missing_ok=True)
        said = io.StringIO()
        with contextlib.redirect_stdout(said), contextlib.redirect_stderr(said):
            rc = cc.main(['--core', str(self.core), '--again', str(self.again), '--last-kit', str(self.kit), '--changes', str(changes),
                          '--out', str(out)], read=reader)
        return rc, said.getvalue(), json.loads(out.read_text()) if out.exists() else None

    def missing(self, why: str) -> None:
        rc, said, rep = self.run_it()
        self.assertEqual((rc, rep), (2, None), said)
        self.assertIn(why, said)

    def test_two_equal_builds_and_no_change_since_the_last_release_pass(self) -> None:
        rc, said, rep = self.run_it()
        self.assertEqual(rc, 0, said)
        self.assertTrue(rep['passed'])
        self.assertEqual((rep['release'], rep['twice']['jobs'], rep['last']['release']), ('4.5.6', [8, 3], '4.5.5'))
        self.assertEqual(rep['series_digest_sha256'], hashlib.sha256(json.dumps(DIGEST, sort_keys=True, separators=(',', ':')).encode()).hexdigest())
        self.assertEqual(rep['artifacts'], {n: hashlib.sha256(d).hexdigest() for n, d in self.files.items()})
        self.assertEqual(sorted(rep['twice']['same_bytes']), sorted(cp.ARTIFACTS))
        self.assertNotIn(str(self.tmp), json.dumps(rep), 'the report goes into the kit: it names no folder of the build machine')

    def test_other_bytes_with_the_same_symbols_pass_and_are_said(self) -> None:
        self.make(self.again, dict(self.files, mldr=text('_a _b', '_c', 'second')), 3)
        rc, said, rep = self.run_it()
        self.assertEqual(rc, 0, said)
        self.assertNotIn('mldr', rep['twice']['same_bytes'])
        self.assertIn('6 of 7 files are the same bytes', said)

    def test_two_builds_that_differ_are_refused_whatever_the_changes_name(self) -> None:
        for e, i, change, symbol in (('_a _b _n', '_c', 'export added', '_n'), ('_a', '_c', 'export removed', '_b'),
                                     ('_a _b', '_c _n', 'import added', '_n'), ('_a _b', '', 'import removed', '_c')):
            with self.subTest(change=change):
                self.make(self.again, dict(self.files, dyld=text(e, i)), 3)
                self.changes['changes'] = [{'artifact': 'dyld', 'change': change, 'symbol': symbol, 'reason': REASON}]
                rc, said, rep = self.run_it()
                self.assertEqual((rc, rep['passed']), (1, False), said)
                self.assertEqual(rep['twice']['differences'], [{'artifact': 'dyld', 'change': change, 'symbol': symbol}])

    def test_a_change_since_the_last_release_needs_its_name_and_reason(self) -> None:
        files = dict(self.files, mldr=text('_a _n', '_c _m'))
        self.make(self.core, files, 8)
        (self.core / 'core.json').write_text(json.dumps({'darling_tree': {'series_digest': DIGEST}}))
        self.make(self.again, files, 3)
        rc, said, rep = self.run_it()
        self.assertEqual(rc, 1, said)
        found = [('export added', '_n'), ('export removed', '_b'), ('import added', '_m')]
        self.assertEqual([(c['change'], c['symbol']) for c in rep['last']['unnamed']], found)
        self.assertIn('not named: mldr: export removed _b', said)
        self.changes['changes'] = [{'artifact': 'mldr', 'change': c, 'symbol': s, 'reason': REASON} for c, s in found]
        rc, said, rep = self.run_it()
        self.assertEqual(rc, 0, said)
        self.assertEqual(len(rep['last']['changes']), 3)
        self.assertEqual(rep['last']['changes'][0]['reason'], REASON)
        # the same symbol in another file, or the other way round, is not the named change
        for wrong in ({'artifact': 'dyld'}, {'change': 'export removed'}):
            with self.subTest(wrong=wrong):
                self.changes['changes'][0].update(wrong)
                self.assertEqual(self.run_it()[0], 1)
                self.changes['changes'][0].update(artifact='mldr', change='export added')

    def test_a_named_change_that_did_not_happen_is_refused(self) -> None:
        self.changes['changes'] = [{'artifact': 'mldr', 'change': 'export added', 'symbol': '_n', 'reason': REASON}]
        rc, said, rep = self.run_it()
        self.assertEqual((rc, len(rep['last']['unused'])), (1, 1), said)
        self.assertIn('named but not there', said)

    def test_the_second_build_must_be_a_second_build_of_the_same_source(self) -> None:
        shutil.copy(self.core / 'build.json', self.again / 'build.json')
        self.missing('both cores were built in the folder')
        self.built(self.again, prefix_roots={'out': str(self.again)})
        self.missing('both cores were built with 8 jobs')
        self.built(self.again, jobs=None)
        self.missing('both cores were built with')
        for key in ('base_tree', 'head_tree', 'series_digest', 'input_pins'):
            with self.subTest(key=key):
                self.make(self.again, self.files, 3, **{key: 'other'})
                self.missing('differ in ' + key)
        self.make(self.again, self.files, 3)
        (self.again / 'artifacts/mldr').write_bytes(text('_a _b', '_c', 'swapped'))
        self.missing('are not the files its build.json names')
        (self.again / 'artifacts/mldr').unlink()
        self.missing('has no mldr')
        self.again = self.core
        self.missing('the same folder')

    def test_the_last_kit_must_be_the_published_one(self) -> None:
        make_kit(self.kit, dict(self.files, mldr=text('_z', '')))
        self.missing('is not the kit core-changes.json names')
        self.changes['last']['kit_sha256'] = make_kit(self.kit, {n: d for n, d in self.files.items() if n != 'dyld'})
        self.missing('has no core/artifacts/dyld')

    def test_the_changes_file_is_for_this_release_and_whole(self) -> None:
        self.changes['release'] = '4.5.7'
        self.missing('core-changes.json is for 4.5.7, this core is of 4.5.6')
        self.changes['release'] = '4.5.6'
        row = {'artifact': 'mldr', 'change': 'export added', 'symbol': '_n', 'reason': REASON}
        for rows, why in (([dict(row, reason='')], 'a reason in words'), ([dict(row, reason='see PR')], 'a reason in words'),
                          ([dict(row, change='added')], 'a reason in words'), ([dict(row, artifact='x')], 'a reason in words'),
                          ([{k: v for k, v in row.items() if k != 'reason'}], 'a reason in words'), ([row, row], 'twice'), ({}, 'is not {release')):
            with self.subTest(why=why, rows=rows):
                self.changes['changes'] = rows
                self.missing(why)
        self.changes = {'release': '4.5.6', 'changes': []}
        self.missing('is not {release')

    def test_a_reader_that_reads_nothing_never_makes_two_cores_equal(self) -> None:
        """a missing or failing llvm-nm prints nothing, and two empty lists are equal"""
        rc, said, rep = self.run_it(cc.nm_reader('/bin/false'))
        self.assertEqual((rc, rep), (2, None), said)
        self.assertIn('no exports could be read', said)

    def test_the_record_must_be_this_core_s(self) -> None:
        (self.core / 'core.json').write_text(json.dumps({'darling_tree': {'series_digest': dict(DIGEST, order=[])}}))
        self.missing('is not the record of the core composed there')
        (self.core / 'core.json').unlink()
        self.missing('core.json cannot be read')

    def test_the_committed_changes_file_is_read(self) -> None:
        committed = cc.changes_file(cc.CHANGES)
        self.assertLess(*(tuple(int(x) for x in r.split('.')) for r in (committed['last']['release'], committed['release'])))
        self.assertRegex(committed['last']['kit_sha256'], '^[0-9a-f]{64}$')


if __name__ == '__main__':
    sys.exit(unittest.main())
