"""canon/darling/core_record.py, the one writer of a core's records, and `core_public.py record`, its public caller: the
three records with matching hashes and no host path, the lab and public routes giving the same shared fields from the same
inputs, `passed` only from gates run in the same call on the hashed bytes (no flag, environment variable or earlier file
sets it; a failing gate or one that changes an artifact writes nothing), and seal.py's core_problems refusing a tampered
artifact, receipt or core-public.json and a core whose inputs are not the tree's. Synthetic files only: the gates are stand-in
commands, the artifacts random bytes."""

from __future__ import annotations

import ast
import contextlib
import hashlib
import importlib.util
import io
import json
import re
import os
import shutil
import subprocess
import tarfile
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
DARLING = REPO / 'canon/darling'


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


cp = load('core_public_record_under_test', DARLING / 'core_public.py')
cr = sys.modules['core_record']   # the module core_public imported: the one its record calls
seal = load('seal_record_under_test', REPO / 'canon/stack/seal.py')
rd = load('route_drift_record_under_test', DARLING / 'route_drift.py')
cc = load('core_check_record_under_test', DARLING / 'core_check.py')

def make_kit_function(name: str):
    """one function of make_kit412.py, which stages a kit at import time"""
    path = REPO / 'canon/stack/kit/make_kit412.py'
    tree = ast.parse(path.read_text())
    tree.body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == name]
    scope: dict = {}
    exec(compile(tree, str(path), 'exec'), scope)
    return scope[name]


PASS = (sys.executable, '-c', 'import sys; sys.exit(0)')
FAIL = (sys.executable, '-c', 'import sys; sys.exit(3)')
# a gate that changes the darlingserver it was given (its last argument) and still exits 0
TAMPER = (sys.executable, '-c', 'import sys; open(sys.argv[-1], "ab").write(b"x")')
# a guest-probes gate that writes the argv it was given to the file named by RECORD_ARGV
RECORD_ARGV = (sys.executable, '-c', 'import json, os, sys; open(os.environ["RECORD_ARGV"], "w").write(json.dumps(sys.argv[1:]))')
LANE = json.loads((REPO / 'runtime/arm-hello/hello.lock.json').read_text())['compiler']


def sha(p: Path) -> str:
    return hashlib.sha256(p.read_bytes()).hexdigest()


def git(cwd: Path, *a: str) -> str:
    env = dict(os.environ, GIT_AUTHOR_NAME='t', GIT_AUTHOR_EMAIL='t@t.invalid', GIT_COMMITTER_NAME='t',
               GIT_COMMITTER_EMAIL='t@t.invalid')
    for k in [k for k in env if k in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE')]:
        del env[k]
    return subprocess.run(('git', *a), cwd=cwd, env=env, check=True, capture_output=True, text=True).stdout.strip()


def darling_tree(root: Path) -> None:
    """a tree whose sources give every capability core_record greps for"""
    for needs in cr.CAPABILITIES.values():
        for rel, text in needs:
            f = root / rel
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text((f.read_text() if f.exists() else '') + text + '\n')


class Gates:
    def gates(self, guest=PASS, safety=PASS, one_thread=PASS):
        return mock.patch.multiple(cr, GUEST_PROBES=guest, DSERVER_SAFETY=safety, DSERVER_ONE_THREAD=one_thread)


class PublicFixture(unittest.TestCase, Gates):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='core-record-'))
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.tmp)])
        self.out = self.tmp / 'out'
        out = self.out
        series = out / 'series'
        series.mkdir(parents=True)
        (series / 'a.c').write_text('base\n')
        git(series, 'init', '-q')
        git(series, 'add', '-A')
        git(series, 'commit', '-q', '-m', 'base')
        base_tree = git(series, 'rev-parse', 'HEAD^{tree}')
        (series / 'a.c').write_text('series\n')
        git(series, 'commit', '-q', '-am', 'D01: one change')
        darling_tree(out / 'src/canon')
        self.link = self.tmp / 'RuntimeRoot'
        (self.link / 'usr/lib').mkdir(parents=True)
        (self.link / 'usr/lib/libSystem.B.dylib').write_bytes(os.urandom(64))
        platform = out / 'build/canon' / cp.PLATFORM
        platform.parent.mkdir(parents=True)
        platform.write_bytes(os.urandom(64))
        (out / 'artifacts').mkdir()
        built = {}
        for name, (which, rel) in cp.ARTIFACTS.items():
            (out / 'artifacts' / name).write_bytes(os.urandom(256))
            built[name] = {'from': which + '/' + rel, 'sha256': sha(out / 'artifacts' / name), 'size': 256}
        # the tree the seal seals: the series compose applied, its seed order and superseded list (the code is this one's)
        self.tree = self.tmp / 'tree'
        self.series_dir = self.tree / 'canon/darling/series'
        self.series_dir.mkdir(parents=True)
        for name in ('0001-D01-one.patch', '0002-D02-two.patch', '0003-D03-old.patch'):
            (self.series_dir / name).write_bytes(os.urandom(32))
        (self.tree / 'canon/stack').mkdir(parents=True)
        (self.tree / 'canon/stack/core.json').write_text(json.dumps({'darling_tree': {'series': ['D02: two']}}))
        (self.tree / 'canon/darling/superseded.json').write_text(json.dumps({'superseded': {'0003-D03-old.patch': 'x'}}))
        for code in ('core_public.py', 'base_replay.py', 'tpidrro_rows.py', 'core_record.py', 'route_drift.py', 'core_check.py'):
            os.symlink(DARLING / code, self.tree / 'canon/darling' / code)
        names = ['0002-D02-two.patch', '0001-D01-one.patch']
        (out / 'compose.json').write_text(json.dumps({
            'base_tree': base_tree, 'replayed_base': base_tree, 'head_tree': git(series, 'rev-parse', 'HEAD^{tree}'),
            'series_at': 'c' * 40, 'release_series': False, 'series_release': None, 'series_source': 'git HEAD', 'seed': 1,
            'series_digest': {'order': names, 'files': {n: sha(self.series_dir / n) for n in names}},
            'private_source': str(self.tmp / 'private-source'),
            'source': {'commit': 'a' * 40, 'tree': 'b' * 40, 'checkouts': 3},
            'input_pins': {rel: 'e' * 64 for rel in cp.PINS},
            'fork': {'url': 'https://example.invalid/darling.git', 'commit': 'a' * 40, 'tree': 'b' * 40}}))
        (out / 'build.json').write_text(json.dumps({
            'jobs': 2, 'flags': list(cp.O2_FLAGS), 'steps': [], 'artifacts': built,
            'prefix_roots': {k: str(self.tmp / ('root-' + k)) for k in cp.PREFIX_PLACEHOLDERS},
            'prefix_map': sorted(set(cp.PREFIX_PLACEHOLDERS.values())),
            'toolchain': {'archive_sha256': 'f' * 64, 'entries': 10, 'deps': 'deps', 'packages': 2},
            'host_tools': {'cmake': 'cmake version 3.28.3', 'ninja': '1.11.1'},
            'pins': {'libsystem_pthread.dylib': {'now': {'sha256': 'd' * 64, 'uuid': 'e' * 32}}},
            'link_root': {'libSystem_sha256': sha(self.link / 'usr/lib/libSystem.B.dylib')}}))
        self.inputs = self.tmp / 'inputs.json'
        self.inputs.write_text(json.dumps({'patches': [{'name': '0001', 'sha256': 'f' * 64}]}))
        # the native-build folder the caller names: the lock's clang, ld and SDK under it
        self.native = self.tmp / 'native'
        for key in ('clang', 'ld', 'sdk'):
            (self.native / LANE[key]).parent.mkdir(parents=True, exist_ok=True)
            (self.native / LANE[key]).write_bytes(b'')
        patcher = mock.patch.object(cp, 'check_rows', lambda art: None)   # Mach-O rows have their own tests
        patcher.start()
        self.addCleanup(patcher.stop)

    def record(self):
        return cp.record(self.out, self.link, self.native, self.inputs)

    def entry(self, release=None, not_a_release=False):
        return seal.core_entry(self.out / 'core.json', release, not_a_release, self.tree)

    def drift(self, core: Path, differ: bool = False) -> dict:
        """route_drift.py's report on the core folder CORE's series digest (its core.json, as the lab runs it), written where the
        seal reads it; DIFFER: the lab route's mldr exports one symbol more. Stand-in artifacts and symbol reader."""
        sides = self.tmp / 'drift'
        for side in ('lab', 'public'):
            (sides / side / 'artifacts').mkdir(parents=True, exist_ok=True)
            for name in cp.ARTIFACTS:
                (sides / side / 'artifacts' / name).write_bytes(b'')

        def read(p: Path) -> tuple[list[str], list[str]]:
            extra = ['_only_on_lab'] if differ and p.name == 'mldr' and p.parents[1].name == 'lab' else []
            return ['_a', '_b'] + extra, ['_c']
        with contextlib.redirect_stdout(io.StringIO()):
            rc = rd.main(['--lab', str(sides / 'lab'), '--public', str(sides / 'public'), '--series-digest',
                          str(core / 'core.json'), '--run', 'lab3-test', '--out', str(core / seal.ROUTE_DRIFT)], read=read)
        self.assertEqual(rc, 1 if differ else 0)
        return json.loads((core / seal.ROUTE_DRIFT).read_text())

    def check(self, differ: bool = False, changes: list | None = None) -> dict:
        """core_check.py's report on this core as release 9.9.9, written where the seal reads it, made with a second build and a
        last kit of the same files; DIFFER: the second build's mldr exports one symbol more. CHANGES: core-changes.json's"""
        again, kit = self.tmp / 'again', self.tmp / 'last-kit.tar'
        shutil.rmtree(again, ignore_errors=True)
        shutil.copytree(self.out / 'artifacts', again / 'artifacts')
        shutil.copy(self.out / 'compose.json', again)
        built = json.loads((self.out / 'build.json').read_text())
        built.update(jobs=3, prefix_roots=dict(built['prefix_roots'], out=str(again)))
        (again / 'build.json').write_text(json.dumps(built))
        with tarfile.open(kit, 'w') as t:
            for name in cp.ARTIFACTS:
                t.add(self.out / 'artifacts' / name, './core/artifacts/' + name)
        file = self.tree / 'canon/darling/core-changes.json'
        file.write_text(json.dumps({'release': '9.9.9', 'last': {'release': '9.9.8', 'kit_sha256': sha(kit)}, 'changes': changes or []}))

        def read(p: Path) -> tuple[dict, dict]:
            return dict.fromkeys(['_a', '_b'] + (['_twice'] if differ and p.is_relative_to(again) else []), 'T'), {'_c': 'U'}
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cc.main(['--core', str(self.out), '--again', str(again), '--last-kit', str(kit), '--changes', str(file),
                          '--out', str(self.out / seal.CORE_CHECK)], read=read)
        self.assertEqual(rc, 1 if differ else 0)
        return json.loads((self.out / seal.CORE_CHECK).read_text())

    def series(self, **fields) -> None:
        """compose.json's series account, before record"""
        composed = json.loads((self.out / 'compose.json').read_text())
        composed.update(fields)
        (self.out / 'compose.json').write_text(json.dumps(composed))

    def written(self) -> list[str]:
        return [n for n in cp.RECORDS if (self.out / n).exists()]


class Record(PublicFixture):
    def test_writes_all_three_with_matching_hashes(self) -> None:
        with self.gates():
            core = self.record()
        self.assertEqual(self.written(), list(cp.RECORDS))
        on_disk = json.loads((self.out / 'core.json').read_text())
        self.assertEqual(on_disk, core)
        self.assertEqual(core['diagnostic_receipt'], sha(self.out / cr.RECEIPT))
        self.assertEqual(core['core_public'], sha(self.out / 'core-public.json'))
        receipt = json.loads((self.out / cr.RECEIPT).read_text())
        self.assertEqual((core['kind'], receipt['kind']), (cr.KIND, cr.KIND))
        self.assertIs(core['passed'], True)
        self.assertIs(receipt['passed'], True)
        self.assertEqual([g['name'] for g in receipt['gates']], ['guest-probes', 'dserver-safety', 'dserver-one-thread'])
        self.assertEqual(receipt['artifacts'], core['build']['artifacts'])
        self.assertEqual(core['build']['route'], 'public')
        self.assertEqual(len(core['build']['artifacts']), len(cp.ARTIFACTS))
        for rel, art in core['build']['artifacts'].items():
            self.assertFalse(Path(art['path']).is_absolute(), rel)
            self.assertEqual(art['sha256'], sha(self.out / art['path']), rel)
            self.assertEqual(art['bytes'], (self.out / art['path']).stat().st_size)
        public = json.loads((self.out / 'core-public.json').read_text())
        self.assertEqual(public['kind'], 'frostline-core-public')
        self.assertEqual(public['series_head_tree'], core['darling_tree']['series_head_tree'])
        for key in ('release_series', 'series_release', 'series_source', 'series_at', 'series_digest', 'source', 'input_pins'):
            self.assertEqual(core['darling_tree'][key], json.loads((self.out / 'compose.json').read_text())[key], key)
            if key in ('release_series', 'series_release', 'series_source', 'series_at'):
                self.assertEqual(public[key], core['darling_tree'][key], key)
        self.assertNotIn('private_source', public['compose'])
        self.assertEqual(public['compose']['series_digest'], core['darling_tree']['series_digest'])
        receipt = json.loads((self.out / cr.RECEIPT).read_text())
        self.assertEqual((receipt['toolchain']['entries'], receipt['host_tools']['cmake']), (10, 'cmake version 3.28.3'))
        self.assertEqual(core['inputs'], json.loads(self.inputs.read_text()))
        self.assertLessEqual(set(cp.REQUIRED_CAPABILITIES), set(core['capabilities']))
        self.assertEqual(core['system_link_inputs']['runtime_root'], '<LINK_ROOT>')

    def test_no_host_path_in_any_record(self) -> None:
        with self.gates():
            self.record()
        for name in cp.RECORDS:
            text = (self.out / name).read_text()
            self.assertNotIn(str(self.tmp), text, name)
            self.assertNotIn('"owner"', text, name)

    def test_an_artifact_naming_a_build_folder_or_any_home_is_refused(self) -> None:
        """the leak gate (SCRUB-GATE group 6): a synthetic darlingserver carrying /home/, a prefix-mapped folder (as recorded or
        resolved through a link) refuses the record before any gate runs; the control with the placeholders passes"""
        server = self.out / 'artifacts/darlingserver'
        clean = server.read_bytes()
        roots = json.loads((self.out / 'build.json').read_text())['prefix_roots']
        (self.tmp / 'linked').symlink_to(self.tmp)
        built = json.loads((self.out / 'build.json').read_text())
        built['prefix_roots']['toolchain'] = str(self.tmp / 'linked/tc')
        resolved_tc = str(self.tmp / 'tc')
        for what, needle, build_json in (('/home/', b'/home/builder/work/x.c', None),
                                         ('the work folder', roots['work'].encode() + b'/src/a.c', None),
                                         ('the toolchain folder', resolved_tc.encode() + b'/lib/clang/include/stddef.h', built)):
            with self.subTest(what=what):
                if build_json is not None:
                    (self.out / 'build.json').write_text(json.dumps(build_json))
                server.write_bytes(clean + b'\0DW_AT_name ' + needle + b'\0')
                self.rehash('darlingserver')
                with self.gates(), self.assertRaisesRegex(cp.Refused, 'darlingserver names ' + re.escape(what)):
                    self.record()
                self.assertEqual(self.written(), [])
        server.write_bytes(clean + b'\0' + 'frostline/core/build/canon/a.c'.encode() + b'\0')
        self.rehash('darlingserver')
        with self.gates():
            self.record()
        self.assertEqual(self.written(), list(cp.RECORDS))
        public = json.loads((self.out / 'core-public.json').read_text())
        self.assertEqual(public['prefix_map'], sorted(set(cp.PREFIX_PLACEHOLDERS.values())))

    def test_a_build_without_prefix_mapped_folders_is_refused(self) -> None:
        built = json.loads((self.out / 'build.json').read_text())
        del built['prefix_roots']
        (self.out / 'build.json').write_text(json.dumps(built))
        with self.gates(), self.assertRaisesRegex(cp.Refused, 'names no prefix-mapped folders'):
            self.record()
        self.assertEqual(self.written(), [])

    def rehash(self, name: str) -> None:
        built = json.loads((self.out / 'build.json').read_text())
        built['artifacts'][name]['sha256'] = sha(self.out / 'artifacts' / name)
        (self.out / 'build.json').write_text(json.dumps(built))

    def test_the_inputs_are_the_tree_file_read_at_record_time(self) -> None:
        self.inputs.write_text(json.dumps({'patches': [], 'newer': True}))
        with self.gates():
            core = self.record()
        self.assertEqual(core['inputs'], {'patches': [], 'newer': True})

    def test_a_build_without_the_launch_capabilities_is_refused(self) -> None:
        (self.out / 'src/canon/src/startup/mldr/elfcalls/tpidrro.c').write_text('nothing\n')
        with self.gates(), self.assertRaisesRegex(cp.Refused, 'tpidrro-shared-cache'):
            self.record()
        self.assertEqual(self.written(), [])

    def test_another_link_runtime_is_refused(self) -> None:
        (self.link / 'usr/lib/libSystem.B.dylib').write_bytes(b'other')
        with self.gates(), self.assertRaisesRegex(cp.Refused, 'not the runtime'):
            self.record()
        self.assertEqual(self.written(), [])

    def test_an_artifact_build_did_not_make_is_refused(self) -> None:
        (self.out / 'artifacts/mldr').write_bytes(b'swapped')
        with self.gates(), self.assertRaisesRegex(cp.Refused, 'not the file build made'):
            self.record()
        self.assertEqual(self.written(), [])


class Inputs(unittest.TestCase):
    """the inputs compose and build check before they are used: --source at the fork pin and clean, the toolchain the
    pinned archive's bytes"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='core-inputs-'))
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.tmp)])

    def source(self) -> tuple[Path, dict]:
        sub = self.tmp / 'sub-origin'
        sub.mkdir()
        git(sub, 'init', '-q')
        (sub / 'lib.c').write_text('int x;\n')
        git(sub, 'add', '-A')
        git(sub, 'commit', '-q', '-m', 'sub')
        top = self.tmp / 'source'
        top.mkdir()
        git(top, 'init', '-q')
        (top / 'README').write_text('fork\n')
        (top / '.gitignore').write_text('*.o\n')
        git(top, 'add', '-A')
        git(top, 'update-index', '--add', '--cacheinfo', '160000,%s,ext/sub' % git(sub, 'rev-parse', 'HEAD'))
        git(top, 'commit', '-q', '-m', 'fork')
        (top / 'ext').mkdir()
        git(top / 'ext', 'clone', '-q', str(sub), 'sub')   # as core_build.py source clones each gitlink
        lock = {'commit': git(top, 'rev-parse', 'HEAD'), 'tree': git(top, 'rev-parse', 'HEAD^{tree}'),
                'submodules_required': ['ext/sub']}
        return top, lock

    def test_the_pinned_clean_source_passes(self) -> None:
        top, lock = self.source()
        self.assertEqual(cp.check_source(top, lock), {'commit': lock['commit'], 'tree': lock['tree'], 'checkouts': 2})

    def test_a_source_that_is_not_the_pin_or_not_clean_is_refused(self) -> None:
        top, lock = self.source()
        cases = (
            ('tree', dict(lock, tree='0' * 40), lambda: None),
            ('is not at', dict(lock, commit='0' * 40), lambda: None),
            ('lacks the required', dict(lock, submodules_required=['ext/other']), lambda: None),
            ('has changes', lock, lambda: (top / 'README').write_text('changed\n')),
            ('has changes', lock, lambda: (top / 'planted.c').write_text('x')),
            ('has changes', lock, lambda: (top / 'build.o').write_text('x')),   # ignored files are copied too
            ('ext/sub has changes', lock, lambda: (top / 'ext/sub/lib.c').write_text('int y;\n')),
        )
        for why, pin, change in cases:
            with self.subTest(why=why):
                change()
                with self.assertRaisesRegex(cp.Refused, why):
                    cp.check_source(top, pin)
                git(top, 'checkout', '-q', '--', 'README')
                git(top, 'clean', '-qfdx', '-e', 'ext')
                git(top / 'ext/sub', 'checkout', '-q', '--', 'lib.c')
        self.assertEqual(cp.check_source(top, lock)['checkouts'], 2)

    def test_a_submodule_at_another_commit_is_refused(self) -> None:
        top, lock = self.source()
        (top / 'ext/sub/lib.c').write_text('int z;\n')
        git(top / 'ext/sub', 'commit', '-q', '-am', 'moved')
        with self.assertRaisesRegex(cp.Refused, 'ext/sub is not at'):
            cp.check_source(top, lock)

    def toolchain(self) -> tuple[Path, Path]:
        import tarfile
        src = self.tmp / 'tc' / 'swift-x'
        (src / 'usr/bin').mkdir(parents=True)
        (src / 'usr/bin/clang').write_bytes(b'clang bytes')
        os.symlink('clang', src / 'usr/bin/cc')
        os.link(src / 'usr/bin/clang', src / 'usr/bin/clang-19')   # the archive stores it as a hard link
        archive = self.tmp / 'tc.tar.gz'
        with tarfile.open(archive, 'w:gz') as t:
            t.add(src, arcname='swift-x')
        dest = self.tmp / 'extracted'
        with tarfile.open(archive) as t:
            t.extractall(self.tmp / 'x', filter='tar')
        (self.tmp / 'x/swift-x').rename(dest)
        (dest / '.lab-receipt.json').write_text('{}')
        return archive, dest

    def test_the_extracted_toolchain_is_the_archive_s_bytes(self) -> None:
        archive, dest = self.toolchain()
        self.assertEqual(cp.verify_tree(archive, 'swift-x', dest), 5)
        hard = dest / 'usr/bin/clang-19'
        for why, change in (('is not the file', lambda: (dest / 'usr/bin/clang').write_bytes(b'other clang')),
                            ('is not the file', lambda: ((dest / 'usr/bin/cc').unlink(), os.symlink('/bin/sh', dest / 'usr/bin/cc'))),
                            ('holds files its archive does not', lambda: (dest / 'usr/bin/cmake').write_text('x')),
                            # F6: a hard link's path holds other bytes, or is a symlink to a file outside the tree
                            ('is not the file', lambda: (hard.unlink(), hard.write_bytes(b'other clang'))),
                            ('is not the file', lambda: (hard.unlink(), os.symlink(dest.parent / 'x/swift-x/usr/bin/clang', hard))),
                            # F7: the skipped receipt name is skipped at the top only
                            ('holds files its archive does not', lambda: (dest / 'usr/bin/.lab-receipt.json').write_text('{}')),
                            # F8: a mode the archive does not give (setuid, world-writable)
                            ('is not the file', lambda: (dest / 'usr/bin/clang').chmod(0o4755)),
                            ('is not the file', lambda: (dest / 'usr').chmod(0o777))):
            with self.subTest(why=why):
                change()
                with self.assertRaisesRegex(cp.Refused, why):
                    cp.verify_tree(archive, 'swift-x', dest)
                subprocess.run(['rm', '-rf', str(dest), str(self.tmp / 'x'), str(self.tmp / 'tc'), str(archive)])
                archive, dest = self.toolchain()
                hard = dest / 'usr/bin/clang-19'

    def crafted(self, label: str, *members: tuple[str, str, bytes | str]) -> Path:
        """a .tar.gz of MEMBERS (name, 'file' or 'hard', bytes or the hard link's target), as no tar of a real tree is"""
        import tarfile
        archive = self.tmp / ('crafted-%s.tar.gz' % label)
        with tarfile.open(archive, 'w:gz') as t:
            for name, kind, what in members:
                info = tarfile.TarInfo(name)
                if kind == 'hard':
                    info.type, info.linkname = tarfile.LNKTYPE, what
                    t.addfile(info)
                else:
                    info.size, info.mode = len(what), 0o644
                    t.addfile(info, io.BytesIO(what))
        return archive

    def test_an_entry_or_hard_link_outside_the_folder_is_refused(self) -> None:
        """F6/F11: a hard link compares bytes only with an earlier file of the same folder; no entry is named outside it"""
        dest = self.tmp / 'dest'
        (dest / 'bin').mkdir(parents=True)
        (self.tmp / 'outside').write_bytes(b'secret')
        os.link(self.tmp / 'outside', dest / 'bin/tool')
        for why, archive in (
                ('hard link swift-x/bin/tool to other/outside', self.crafted('a', ('swift-x/bin/tool', 'hard', 'other/outside'))),
                ('hard link swift-x/bin/tool to swift-x/../outside', self.crafted('b', ('swift-x/bin/tool', 'hard', 'swift-x/../outside'))),
                ('outside its folder: swift-x/../outside', self.crafted('c', ('swift-x/../outside', 'file', b'secret')))):
            with self.subTest(why=why), self.assertRaisesRegex(cp.Refused, re.escape(why)):
                cp.verify_tree(archive, 'swift-x', dest)


@unittest.skipUnless(shutil.which('dpkg-deb'), 'no dpkg-deb to build a synthetic package with')
class HostPackages(unittest.TestCase):
    """the extracted host packages are the pinned .debs' bytes, checked at use (check_toolchain), not taken from a receipt"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='core-deps-'))
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.tmp)])
        work = self.tmp / 'work'
        # the toolchain: an archive and its extracted folder
        import tarfile
        src = self.tmp / 'tc-src' / 'swift-x'
        (src / 'usr/bin').mkdir(parents=True)
        (src / 'usr/bin/clang').write_bytes(b'clang')
        (work / 'cache').mkdir(parents=True)
        archive = self.tmp / 'tc.tar.gz'
        with tarfile.open(archive, 'w:gz') as t:
            t.add(src, arcname='swift-x')
        digest = sha(archive)
        archive.rename(work / 'cache' / (digest + '.tar.gz'))
        tc = work / 'toolchain/swift-x'
        (tc / 'usr/bin').mkdir(parents=True)
        (tc / 'usr/bin/clang').write_bytes(b'clang')
        (tc / '.lab-receipt.json').write_text('{}')
        # one host package, built and extracted as core_build.py deps does
        pkg = self.tmp / 'pkg'
        (pkg / 'DEBIAN').mkdir(parents=True)
        (pkg / 'DEBIAN/control').write_text('Package: libfake-dev\nVersion: 1.0-1\nArchitecture: arm64\n'
                                            'Maintainer: t <t@t.invalid>\nDescription: t\n')
        (pkg / 'usr/include/fake').mkdir(parents=True)
        (pkg / 'usr/include/fake/fake.h').write_text('int fake;\n')
        os.symlink('fake.h', pkg / 'usr/include/fake/link.h')
        os.link(pkg / 'usr/include/fake/fake.h', pkg / 'usr/include/fake/hard.h')   # dpkg-deb stores it as a hard link
        self.pkg = pkg
        (work / 'deps/debs').mkdir(parents=True)
        deb = work / 'deps/debs/libfake-dev_1.0-1_arm64.deb'
        subprocess.run(['dpkg-deb', '--root-owner-group', '-Zgzip', '--build', str(pkg), str(deb)], check=True,
                       capture_output=True)
        self.root = work / 'deps/fake'
        subprocess.run(['dpkg-deb', '-x', str(deb), str(self.root)], check=True)
        pins = [{'name': 'libfake-dev', 'version': '1.0-1', 'sha256': sha(deb)}]
        (self.root / '.lab-receipt.json').write_text(json.dumps({'packages': pins}))
        self.cb = mock.Mock(LOCK={'swift': {'sha256': digest, 'directory': 'swift-x'}, 'deps': {'name': 'fake', 'packages': pins}},
                            toolchain_dir=lambda: str(tc), work=lambda: str(work), deps_root=lambda: str(self.root))

    def test_the_pinned_packages_pass_and_say_what_was_checked(self) -> None:
        got = cp.check_toolchain(self.cb)
        self.assertEqual({k: got['deps_contents'][k] for k in ('packages', 'files')}, {'packages': 1, 'files': 2})
        self.assertIn('owners not compared', got['deps_contents']['check'])

    def test_a_changed_planted_or_relinked_file_is_refused(self) -> None:
        header = self.root / 'usr/include/fake/fake.h'
        hard = self.root / 'usr/include/fake/hard.h'
        header.chmod(0o644)

        def relink():
            hard.unlink()
            os.link(header, hard)
        for why, change, undo in (
                ('is not what', lambda: header.write_text('int evil;\n'), lambda: header.write_text('int fake;\n')),
                ('holds files its packages do not', lambda: (self.root / 'usr/include/fake/new.h').write_text('x'),
                 lambda: (self.root / 'usr/include/fake/new.h').unlink()),
                ('is not what', lambda: ((self.root / 'usr/include/fake/link.h').unlink(),
                                         os.symlink('/etc/passwd', self.root / 'usr/include/fake/link.h')),
                 lambda: ((self.root / 'usr/include/fake/link.h').unlink(), os.symlink('fake.h', self.root / 'usr/include/fake/link.h'))),
                # F6: the hard link's path with other bytes, or a symlink to a file outside the tree
                ('is not what', lambda: (hard.unlink(), hard.write_text('int evil;\n')), relink),
                ('is not what', lambda: (hard.unlink(), os.symlink(self.tmp / 'pkg/usr/include/fake/fake.h', hard)), relink),
                # F7: the receipt name is skipped at the top only
                ('holds files its packages do not', lambda: (self.root / 'usr/include/.lab-receipt.json').write_text('{}'),
                 lambda: (self.root / 'usr/include/.lab-receipt.json').unlink()),
                # F8: a mode the .deb does not give
                ('is not what', lambda: header.chmod(0o4777), lambda: header.chmod(0o644))):
            with self.subTest(why=why):
                change()
                with self.assertRaisesRegex(cp.Refused, why):
                    cp.check_toolchain(self.cb)
                undo()
        cp.check_toolchain(self.cb)

    def test_dpkg_reads_the_bytes_that_were_hashed(self) -> None:
        """F10: a .deb swapped after its hash is checked is never the one unpacked"""
        deb = Path(self.cb.work()) / 'deps/debs/libfake-dev_1.0-1_arm64.deb'
        (self.pkg / 'usr/include/fake/fake.h').write_text('int swapped;\n')
        other = self.tmp / 'other.deb'
        subprocess.run(['dpkg-deb', '--root-owner-group', '-Zgzip', '--build', str(self.pkg), str(other)], check=True,
                       capture_output=True)
        real = subprocess.run

        def swap_then_run(argv, *a, **kw):
            if argv[:2] == ['dpkg-deb', '--fsys-tarfile']:
                shutil.copyfile(other, deb)
            return real(argv, *a, **kw)
        with mock.patch.object(cp.subprocess, 'run', swap_then_run):
            cp.check_toolchain(self.cb)

    def test_a_package_file_that_is_not_the_pin_is_refused(self) -> None:
        deb = Path(self.cb.work()) / 'deps/debs/libfake-dev_1.0-1_arm64.deb'
        deb.write_bytes(deb.read_bytes() + b'x')
        with self.assertRaisesRegex(cp.Refused, 'not the pinned package'):
            cp.check_toolchain(self.cb)


class Passed(PublicFixture):
    def test_a_failing_gate_writes_nothing(self) -> None:
        for which in ('guest', 'safety', 'one_thread'):
            with self.subTest(which), self.gates(**{which: FAIL}), self.assertRaisesRegex(cp.Refused, 'no record'):
                self.record()
            self.assertEqual(self.written(), [])

    def test_a_gate_that_changes_an_artifact_writes_nothing(self) -> None:
        with self.gates(safety=TAMPER), self.assertRaisesRegex(cp.Refused, 'changed during the gates'):
            self.record()
        self.assertEqual(self.written(), [])

    def test_no_environment_variable_sets_it(self) -> None:
        env = {'FROSTLINE_ALLOW_UNLINKED_CORE': '1', 'FROSTLINE_CORE_PASSED': '1', 'PASSED': 'true',
               'FROSTLINE_SYSTEM_LINK_ROOT': str(self.link)}
        with mock.patch.dict(os.environ, env), self.gates(guest=FAIL), self.assertRaises(cp.Refused):
            self.record()
        self.assertEqual(self.written(), [])

    def test_an_earlier_run_s_records_are_never_reused(self) -> None:
        old = {'kind': cr.KIND, 'passed': True}
        (self.out / cr.RECEIPT).write_text(json.dumps(old))
        with self.gates(), self.assertRaisesRegex(cp.Refused, 'written once'):
            self.record()
        self.assertEqual(json.loads((self.out / cr.RECEIPT).read_text()), old)
        self.assertEqual(self.written(), [cr.RECEIPT])

    def test_the_command_line_has_no_way_to_say_passed(self) -> None:
        said = {'passed': True, 'capabilities': [], 'diagnostic_receipt': '', 'core_public': ''}
        quiet = (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()))
        with mock.patch.object(cp, 'record', return_value=said) as rec, quiet[0], quiet[1]:
            self.assertEqual(cp.main(['record', '--out', str(self.out), '--link-root', str(self.link),
                                      '--native-build', str(self.native)]), 0)
            with self.assertRaises(SystemExit):
                cp.main(['record', '--out', str(self.out), '--link-root', str(self.link), '--native-build',
                         str(self.native), '--passed'])
        self.assertEqual(rec.call_args.args, (self.out.resolve(), self.link, self.native.resolve()))

    def test_the_command_line_needs_the_native_build(self) -> None:
        """record takes the compiler lane's root from its caller: without --native-build argparse refuses"""
        quiet = (contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()))
        said = {'passed': True, 'capabilities': [], 'diagnostic_receipt': '', 'core_public': ''}
        with mock.patch.object(cp, 'record', return_value=said) as rec, quiet[0], quiet[1], self.assertRaises(SystemExit) as e:
            cp.main(['record', '--out', str(self.out), '--link-root', str(self.link)])
        self.assertEqual(e.exception.code, 2)
        rec.assert_not_called()

    def test_a_folder_without_the_lane_tools_is_refused_before_the_gates(self) -> None:
        empty = self.tmp / 'not-native'
        empty.mkdir()
        with self.gates(guest=FAIL), self.assertRaisesRegex(cp.Refused, 'not a native-build folder'):
            cp.record(self.out, self.link, empty, self.inputs)
        self.assertEqual(self.written(), [])

    def test_the_guest_probes_compile_with_the_callers_native_build(self) -> None:
        argv = self.tmp / 'guest-argv.json'
        with mock.patch.dict(os.environ, {'RECORD_ARGV': str(argv)}), self.gates(guest=RECORD_ARGV):
            self.record()
        got = json.loads(argv.read_text())
        self.assertEqual(got[1:], [str(self.link.resolve()), str(self.out / 'gates/guest-probes'), str(self.native)])

    def test_record_always_runs_the_guest_probes(self) -> None:
        # the public writer passes its link runtime: no skipped gate can count
        calls = []
        real = cr.gates

        def spy(tree, build, runtime_root, evidence, native_build):
            calls.append(runtime_root)
            return real(tree, build, runtime_root, evidence, native_build)
        with mock.patch.object(cr, 'gates', spy), self.gates():
            self.record()
        self.assertEqual(calls, [self.link.resolve()])

    def test_passed_needs_a_gate_that_ran(self) -> None:
        self.assertFalse(cr.passed([]))
        self.assertFalse(cr.passed([{'name': 'guest-probes', 'skipped': 'x'}]))
        self.assertFalse(cr.passed([{'name': 'a', 'exit': 0}, {'name': 'b', 'exit': 1}]))
        self.assertTrue(cr.passed([{'name': 'a', 'exit': 0}]))


class GuestProbeLane(unittest.TestCase):
    """the guest probes' compiler lane is the caller's native-build folder: arm-hello's lane_path joins the lock's relative
    tool paths to the folder it is given, and run_guest_probes.py takes that folder as an argument"""

    def test_lane_path_joins_the_lock_paths_to_the_callers_folder(self) -> None:
        hello = load('hello_lane_under_test', REPO / 'runtime/arm-hello/hello.py')
        for key in ('clang', 'ld', 'sdk'):
            self.assertEqual(hello.lane_path('/elsewhere/native', key), '/elsewhere/native/' + LANE[key])

    def test_run_guest_probes_needs_the_native_build(self) -> None:
        r = subprocess.run([sys.executable, '-B', str(DARLING / 'tests/run_guest_probes.py'), 'core.json', 'RuntimeRoot',
                            'evidence'], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn('native_build', r.stderr)


class OneWriter(PublicFixture):
    SHARED = ('kind', 'passed', 'capabilities')

    def test_lab_and_public_routes_give_the_same_shared_fields(self) -> None:
        """the same artifacts and tree through write() as build_canon3 calls it (absolute paths, o2's base record) and as
        record calls it (relative paths)"""
        art = self.out / 'artifacts'
        files = {rel: art / name for name, (_, rel) in cp.ARTIFACTS.items()}
        owner = self.tmp / 'owner'
        owner.mkdir()
        tree = self.out / 'src/canon'
        platform, libsystem = self.out / 'build/canon' / cp.PLATFORM, self.link / 'usr/lib/libSystem.B.dylib'
        with self.gates():
            lab = cr.write(owner, {'kind': cr.KIND, 'passed': True, 'build': {'label': 'o2', 'artifacts': {
                rel: cr.artifact(f, str(f)) for rel, f in files.items()}}}, {'name': 'frostline-canon3'}, tree,
                self.link, owner, native_build=self.native, system_link=cr.system_link_inputs(platform, libsystem, str))
            pub = self.record()
        for key in self.SHARED:
            self.assertEqual(lab[key], pub[key], key)
        strip = lambda arts: {rel: {k: v for k, v in a.items() if k != 'path'} for rel, a in arts.items()}  # noqa: E731
        self.assertEqual(strip(lab['build']['artifacts']), strip(pub['build']['artifacts']))
        lab_link, pub_link = lab['system_link_inputs'], pub['system_link_inputs']
        self.assertEqual(lab_link.keys(), pub_link.keys())
        for k in ('platform', 'libSystem'):
            self.assertEqual(lab_link[k]['sha256'], pub_link[k]['sha256'])
        lab_receipt = json.loads((owner / cr.RECEIPT).read_text())
        pub_receipt = json.loads((self.out / cr.RECEIPT).read_text())
        for key in ('kind', 'passed', 'gates'):
            self.assertEqual(lab_receipt[key], pub_receipt[key], key)
        self.assertEqual(lab['diagnostic_receipt'], sha(owner / cr.RECEIPT))

    def test_build_canon3_calls_the_shared_writer_and_keeps_no_copy(self) -> None:
        text = (DARLING / 'build_canon3.py').read_text()
        calls = {n.func.attr for n in ast.walk(ast.parse(text)) if isinstance(n, ast.Call)
                 and isinstance(n.func, ast.Attribute) and isinstance(n.func.value, ast.Name) and n.func.value.id == 'core_record'}
        self.assertLessEqual({'write', 'artifact', 'darling_tree', 'system_link_inputs'}, calls)
        for needs in cr.CAPABILITIES.values():
            for _, grep in needs:
                self.assertFalse(grep in text, grep)
        for private in ("'passed'", 'run_guest_probes', 'run_dserver_safety_test', 'diagnostic_receipt',
                        'fastloop-build-receipt.json', "'capabilities'", 'system-link-inputs.json'):
            self.assertFalse(private in text, private)
        public = (DARLING / 'core_public.py').read_text()
        self.assertIn('core_record.write(', public)
        self.assertNotIn("'passed'", public.split('def record')[1].split('core_record.write(')[0])


class SealCore(PublicFixture):
    def setUp(self) -> None:
        super().setUp()
        with self.gates():
            self.record()

    def problems(self):
        return seal.core_problems(self.out / 'core.json', self.inputs)

    def test_a_recorded_public_core_has_none(self) -> None:
        self.assertEqual(self.problems(), [])

    def test_a_tampered_artifact_is_refused(self) -> None:
        for name in cp.ARTIFACTS:
            with self.subTest(name=name):
                f = self.out / 'artifacts' / name
                was = f.read_bytes()
                f.write_bytes(was + b'x')
                self.assertTrue(any('differs' in p and name in p for p in self.problems()), self.problems())
                f.write_bytes(was)

    def test_a_tampered_receipt_or_core_public_is_refused(self) -> None:
        for name in (cr.RECEIPT, 'core-public.json'):
            with self.subTest(name=name):
                f = self.out / name
                was = f.read_text()
                f.write_text(was.replace('"passed": true', '"passed": true ') + ' ')
                self.assertTrue(any('differs' in p and name in p for p in self.problems()), self.problems())
                f.write_text(was)

    def test_a_receipt_that_did_not_pass_is_refused(self) -> None:
        f = self.out / cr.RECEIPT
        f.write_text(f.read_text().replace('"passed": true', '"passed": false'))
        core = json.loads((self.out / 'core.json').read_text())
        core['diagnostic_receipt'] = sha(f)
        (self.out / 'core.json').write_text(json.dumps(core))
        self.assertTrue(any('not a passed' in p for p in self.problems()), self.problems())

    def test_another_kind_never_skips_the_passed_and_receipt_checks(self) -> None:
        """F4: a public core of another or no kind, a failed receipt rebound, or the receipt edited without rebinding"""
        core = json.loads((self.out / 'core.json').read_text())
        f = self.out / cr.RECEIPT
        f.write_text(f.read_text().replace('"passed": true', '"passed": false'))
        (self.out / 'core.json').write_text(json.dumps(dict(core, kind='other', passed=False, diagnostic_receipt=sha(f))))
        self.assertTrue(any('not a passed' in p for p in self.problems()), self.problems())
        (self.out / 'core.json').write_text(json.dumps({k: v for k, v in core.items() if k != 'kind'}))
        self.assertTrue(any('differs' in p and cr.RECEIPT in p for p in self.problems()), self.problems())
        self.assertTrue(any('not a passed' in p for p in self.problems()), self.problems())

    def test_an_artifact_outside_the_core_folder_is_refused(self) -> None:
        """F9: a public core's artifact path is inside its folder: no .. part, not absolute"""
        core = json.loads((self.out / 'core.json').read_text())
        rel, art = next(iter(core['build']['artifacts'].items()))
        (self.tmp / 'elsewhere.bin').write_bytes((self.out / art['path']).read_bytes())
        core['build']['artifacts'][rel] = dict(art, path='../elsewhere.bin')
        (self.out / 'core.json').write_text(json.dumps(core))
        self.assertTrue(any('outside its folder (../elsewhere.bin)' in p for p in self.problems()), self.problems())

    def test_a_core_from_other_inputs_is_refused(self) -> None:
        self.inputs.write_text(json.dumps({'patches': [{'name': '0002', 'sha256': '0' * 64}]}))
        self.assertTrue(any("inputs are not" in p for p in self.problems()), self.problems())

    def test_a_contributor_seal_records_a_non_release_series_as_such(self) -> None:
        entry = self.entry(not_a_release=True)
        self.assertEqual(entry['route'], 'public')
        self.assertEqual({k: entry['series'][k] for k in seal.CORE_SERIES},
                         {'release_series': False, 'series_release': None, 'series_source': 'git HEAD', 'series_at': 'c' * 40,
                          'series_private_commit': None})
        self.assertEqual(entry['series']['not_a_release'], 'not a release series, built from ' + 'c' * 40)
        self.assertNotIn('series_digest', entry['series'])
        self.assertEqual(entry['series_digest'], {'order': ['0002-D02-two.patch', '0001-D01-one.patch'], 'files': {
            n: sha(self.series_dir / n) for n in ('0001-D01-one.patch', '0002-D02-two.patch')}})
        self.assertEqual(entry['sha256'], sha(self.out / 'core.json'))
        self.assertEqual(entry['build_receipt']['sha256'], sha(self.out / cr.RECEIPT))
        self.assertFalse(seal.REPORTS.keys() & entry.keys())   # a contributor's kit is no release: no report

    def test_a_release_seal_of_a_non_release_series_is_refused_naming_both(self) -> None:
        with self.assertRaisesRegex(SystemExit, r'release 9\.9\.9 seal: the core says release_series=false series_release=null'):
            self.entry('9.9.9')

    def test_there_is_no_third_seal(self) -> None:
        with self.assertRaisesRegex(SystemExit, 'needs --release X.Y.Z .* or --not-a-release'):
            self.entry()
        with self.assertRaisesRegex(SystemExit, 'one of the two'):
            self.entry('9.9.9', True)


class LabCore(PublicFixture):
    """a lab core (build_canon3: absolute lab paths, no public field) and what makes it not one"""

    def setUp(self) -> None:
        super().setUp()
        self.lab = self.tmp / 'lab'
        self.lab.mkdir()
        arts = {}
        for name, (_, rel) in cp.ARTIFACTS.items():
            (self.lab / name).write_bytes(os.urandom(64))
            arts[rel] = {'path': str(self.lab / name), 'sha256': sha(self.lab / name)}
        (self.lab / cr.RECEIPT).write_text(json.dumps({'kind': cr.KIND, 'passed': True, 'gates': []}))
        self.core = {'name': 'frostline-canon3', 'kind': cr.KIND, 'passed': True, 'diagnostic_receipt': sha(self.lab / cr.RECEIPT),
                     'build': {'label': 'o2', 'artifacts': arts},
                     # build_canon3 records the series digest of its checkout, which the seal computes the same way
                     'darling_tree': {'head': 'a' * 40, 'base': 'b' * 40, 'series': [],
                                      'series_digest': seal.tree_series_digest(self.tree)},
                     # build_canon3 starts from the o2 base record (fastloop-speed/o2/core.json), which carries the workqueue inputs
                     'inputs': {'patches': ['0001-x.patch']}}
        self.write()
        self.report = self.drift(self.lab)

    def write(self, core=None, receipt=None) -> None:
        if receipt is not None:
            (self.lab / cr.RECEIPT).write_text(json.dumps(receipt))
        (self.lab / 'core.json').write_text(json.dumps(core or self.core))

    def problems(self):
        return seal.core_problems(self.lab / 'core.json', self.inputs)

    def test_a_lab_core_has_none_and_records_the_seal_s_digest_and_no_series_claim(self) -> None:
        """G7: the seal records the digest it computed from the tree it seals for a lab core too (the kit carries it), and
        a series digest alone is no public evidence; a lab core still takes no release claim"""
        self.assertEqual(self.problems(), [])
        entry = seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        self.assertEqual(entry['series_digest'], seal.tree_series_digest(self.tree))
        self.assertEqual(entry['series_digest']['order'], ['0002-D02-two.patch', '0001-D01-one.patch'])
        self.assertNotIn('series', entry)
        self.assertNotIn('route', entry)
        with self.assertRaisesRegex(SystemExit, 'this is a lab core'):
            seal.core_entry(self.lab / 'core.json', '9.9.9', series_tree=self.tree)

    def test_a_lab_core_naming_the_trees_series_digest_stays_a_lab_core_and_another_series_is_refused(self) -> None:
        """12-14 one core route: build_canon3 composes by core_public's order and records darling_tree.series_digest. That is
        no public evidence, and the seal holds it to the digest it computes from the tree, as for a public core"""
        digest = seal.tree_series_digest(self.tree)
        self.assertGreater(len(digest['order']), 1)
        core = dict(self.core, darling_tree=dict(self.core['darling_tree'], series_digest=digest))
        self.write(core)
        self.assertEqual(self.problems(), [])
        self.assertEqual(seal.core_route(core, {}, self.lab), ('lab', None))
        self.assertNotIn('series', seal.core_entry(self.lab / 'core.json', series_tree=self.tree))
        other = dict(digest, order=digest['order'][1:] + digest['order'][:1])
        self.write(dict(core, darling_tree=dict(core['darling_tree'], series_digest=other)))
        with self.assertRaisesRegex(SystemExit, 'another series than this tree'):
            seal.core_entry(self.lab / 'core.json', series_tree=self.tree)

    def test_a_lab_seal_takes_its_series_from_the_candidate_never_the_lab_provider(self) -> None:
        """12-14 lab 3 seal red on #3093 048791c45: build() handed core_entry the lab tree's provider frostline/, an older
        checkout with no core_public.py. A lab seal's series tree is the inputs' darling_tools' checkout (the candidate)"""
        provider = self.tmp / 'old-provider'
        provider.mkdir()
        inputs = {'infra': str(self.tmp), 'darling_tools': str(self.tree / 'canon/darling')}
        self.assertEqual(seal.series_tree(inputs, provider), self.tree.resolve())
        self.assertEqual(seal.series_tree({}, provider), provider)
        with self.assertRaisesRegex(SystemExit, "darling_tools"):
            seal.series_tree({'infra': str(self.tmp)}, provider)
        digest = seal.tree_series_digest(seal.series_tree(inputs, provider))
        self.write(dict(self.core, darling_tree=dict(self.core['darling_tree'], series_digest=digest)))
        self.assertNotIn('series', seal.core_entry(self.lab / 'core.json', series_tree=seal.series_tree(inputs, provider)))

    def test_build_hands_core_entry_the_series_tree_of_its_inputs(self) -> None:
        """the call itself: build() names series_tree(inputs, root), not the provider root"""
        tree = ast.parse((REPO / 'canon/stack/seal.py').read_text())
        fn = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == 'build')
        calls = [c for c in ast.walk(fn) if isinstance(c, ast.Call) and getattr(c.func, 'id', None) == 'core_entry']
        self.assertEqual(len(calls), 1)
        kw = {k.arg: ast.unparse(k.value) for k in calls[0].keywords}
        self.assertEqual(kw.get('series_tree'), 'series_tree(inputs, root)')

    def test_a_lab_core_that_records_no_series_digest_is_refused(self) -> None:
        """G7: a lab core's record must name the series it was built from; the seal never fills one in"""
        for tree in ({k: v for k, v in self.core['darling_tree'].items() if k != 'series_digest'},
                     dict(self.core['darling_tree'], series_digest=None), None):
            with self.subTest(tree=tree):
                self.write(dict(self.core, darling_tree=tree) if tree is not None
                           else {k: v for k, v in self.core.items() if k != 'darling_tree'})
                with self.assertRaisesRegex(SystemExit, 'its record names no series digest'):
                    seal.core_entry(self.lab / 'core.json', series_tree=self.tree)

    def test_a_lab_core_built_from_another_series_is_refused(self) -> None:
        """G7: a lab core whose record names another series than the sealed tree's (a file's bytes, an added file or the
        order) is refused, as a public core is"""
        digest = seal.tree_series_digest(self.tree)
        for why, other, words in (
                ('a file changed', dict(digest, files=dict(digest['files'], **{'0001-D01-one.patch': '0' * 64})), '0001-D01-one.patch'),
                ('a file added', {'order': digest['order'] + ['0004-D04-new.patch'],
                                  'files': dict(digest['files'], **{'0004-D04-new.patch': '1' * 64})}, '0004-D04-new.patch'),
                ('the order', dict(digest, order=list(reversed(digest['order']))), 'the order differs')):
            with self.subTest(why=why):
                self.write(dict(self.core, darling_tree=dict(self.core['darling_tree'], series_digest=other)))
                with self.assertRaisesRegex(SystemExit, "another series than this tree's .*" + re.escape(words)):
                    seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        self.write()
        (self.series_dir / '0002-D02-two.patch').write_bytes(b'the tree moved on')
        with self.assertRaisesRegex(SystemExit, r"another series than this tree's \(0002-D02-two.patch\)"):
            seal.core_entry(self.lab / 'core.json', series_tree=self.tree)

    def test_a_lab_core_with_an_equal_route_drift_of_its_series_seals_and_pins_it(self) -> None:
        """route_drift.py's report beside core.json, run on the core's own series digest and equal, is pinned by the core
        entry; its series_digest_sha256 is the sha256 of the digest's canonical JSON (sort_keys, no spaces)"""
        entry = seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        self.assertEqual(entry['route_drift'], {'path': str(self.lab / 'route_drift.json'), 'sha256': sha(self.lab / 'route_drift.json')})
        canonical = json.dumps(entry['series_digest'], sort_keys=True, separators=(',', ':')).encode()
        self.assertEqual(self.report['series_digest_sha256'], hashlib.sha256(canonical).hexdigest())
        self.assertTrue(self.report['equal'])
        self.assertEqual(sorted(self.report['artifacts']), sorted(cp.ARTIFACTS))

    def test_a_lab_core_without_a_route_drift_is_refused(self) -> None:
        """a lab seal ships the lab route's core: without the drift report against core_public.py's it is refused"""
        (self.lab / seal.ROUTE_DRIFT).unlink()
        with self.assertRaisesRegex(SystemExit, 'core is refused: it has no route_drift.json beside its core.json'):
            seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        (self.lab / seal.ROUTE_DRIFT).write_text('{not json')
        with self.assertRaisesRegex(SystemExit, 'route_drift.json cannot be read'):
            seal.core_entry(self.lab / 'core.json', series_tree=self.tree)

    def test_a_lab_core_whose_routes_differ_is_refused(self) -> None:
        self.drift(self.lab, differ=True)
        with self.assertRaisesRegex(SystemExit, r"route_drift.json says the two routes' artifacts differ \(equal false: mldr\)"):
            seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        # equal must be true itself, not a truthy stand-in or a missing field
        for equal in ('true', 1, None):
            with self.subTest(equal=equal):
                (self.lab / seal.ROUTE_DRIFT).write_text(json.dumps(dict(self.report, equal=equal)))
                with self.assertRaisesRegex(SystemExit, "the two routes' artifacts differ"):
                    seal.core_entry(self.lab / 'core.json', series_tree=self.tree)

    def test_a_route_drift_run_on_another_series_digest_is_refused(self) -> None:
        """the report names the digest it ran on by the sha256 of its canonical JSON: another digest, or the same digest
        hashed in another JSON form, is refused"""
        digest = seal.tree_series_digest(self.tree)
        other = dict(digest, order=list(reversed(digest['order'])))
        for case, named in (
                ('another order', rd.canonical_sha(other)),
                ('not canonical JSON', hashlib.sha256(json.dumps(digest).encode()).hexdigest()),
                ('none', None)):
            with self.subTest(case=case):
                (self.lab / seal.ROUTE_DRIFT).write_text(json.dumps(dict(self.report, series_digest_sha256=named)))
                with self.assertRaisesRegex(SystemExit, 'route_drift.json was run on another series digest'):
                    seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        # route_drift.py run on another core.json's digest
        (self.tmp / 'other').mkdir()
        (self.tmp / 'other/core.json').write_text(json.dumps({'darling_tree': {'series_digest': other}}))
        self.drift(self.tmp / 'other')
        shutil.copy(self.tmp / 'other' / seal.ROUTE_DRIFT, self.lab / seal.ROUTE_DRIFT)
        with self.assertRaisesRegex(SystemExit, 'route_drift.json was run on another series digest'):
            seal.core_entry(self.lab / 'core.json', series_tree=self.tree)

    def test_verify_rechecks_the_pinned_route_drift(self) -> None:
        entry = seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        recipe = {'core': entry, 'darling_tree': {'series_digest': entry['series_digest'], 'route_drift': self.report}}
        self.assertEqual(seal.series_problems(recipe), [])
        for case, bad in {
                'the pin dropped': dict(recipe, core={k: v for k, v in entry.items() if k != 'route_drift'}),
                'the pin and the report dropped': dict(recipe, core={k: v for k, v in entry.items() if k != 'route_drift'},
                                                      darling_tree={'series_digest': entry['series_digest']}),
                'the report dropped': dict(recipe, darling_tree={'series_digest': entry['series_digest']}),
                'the report edited': dict(recipe, darling_tree={'series_digest': entry['series_digest'],
                                                                'route_drift': dict(self.report, run='another')})}.items():
            with self.subTest(case=case):
                self.assertTrue(seal.series_problems(bad), case)
        (self.lab / seal.ROUTE_DRIFT).write_text(json.dumps(dict(self.report, run='another')))
        self.assertTrue(any('differs' in p and 'route_drift.json' in p for p in seal.series_problems(recipe)))
        (self.lab / seal.ROUTE_DRIFT).unlink()
        self.assertTrue(any('missing' in p and 'route_drift.json' in p for p in seal.series_problems(recipe)))

    def test_a_lab_core_from_the_o2_base_record_keeps_its_inputs_and_stays_a_lab_core(self) -> None:
        """12-14: `inputs` comes from the o2 base record on the lab route, so it is no public evidence; with it or without it a
        lab core seals, and other inputs than the tree's are not checked for a lab core (as before #2866)"""
        for inputs in ({'patches': ['0001-x.patch']}, {}, None):
            with self.subTest(inputs=inputs):
                core = dict(self.core, inputs=inputs) if inputs is not None else {k: v for k, v in self.core.items() if k != 'inputs'}
                self.write(core)
                self.assertEqual(self.problems(), [])
                self.assertEqual(seal.core_route(core, {}, self.lab), ('lab', None))

    def test_a_lab_core_s_kit_carries_the_sealed_digest_alone(self) -> None:
        """G7: the kit's stack/core.json darling_tree of a lab core is the seal's series digest and nothing else, so
        core_public.py parity can compare a public build of a release series with it, and release_check.py sees no public
        series claim in it; a recipe that pins no digest makes no kit"""
        kit_darling_tree = make_kit_function('kit_darling_tree')
        entry = seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        recipe = {'core': entry, 'darling_tree': {'series_digest': entry['series_digest'], 'route_drift': self.report}}
        self.assertEqual(kit_darling_tree(recipe['core'].get('series_digest'), recipe['core'].get('series'), recipe.get('darling_tree')), {'series_digest': seal.tree_series_digest(self.tree), 'route_drift': self.report})
        with self.assertRaisesRegex(SystemExit, 'the recipe pins no core series digest'):
            kit_darling_tree(None, entry.get('series'), recipe['darling_tree'])

    def test_a_lab_recipe_has_no_series_problem(self) -> None:
        entry = seal.core_entry(self.lab / 'core.json', series_tree=self.tree)
        recipe = {'core': entry, 'darling_tree': {'series_digest': entry['series_digest'], 'route_drift': self.report}}
        self.assertEqual(seal.series_problems(recipe), [])
        self.assertTrue(seal.series_problems(dict(recipe, core=dict(entry, route='public'))))
        for case, bad in {
                'no digest pinned in darling_tree': dict(recipe, darling_tree={'route_drift': self.report}),
                'another digest pinned in darling_tree': dict(recipe, darling_tree={'series_digest': {'order': [], 'files': {}},
                                                                                    'route_drift': self.report}),
                'the core entry\'s digest dropped': dict(recipe, core={k: v for k, v in entry.items() if k != 'series_digest'}),
                'a claim added': dict(recipe, core=dict(entry, series={'release_series': False}))}.items():
            with self.subTest(case=case):
                self.assertTrue(seal.series_problems(bad), case)

    def test_any_public_evidence_without_the_route_is_refused(self) -> None:
        """F3: core-public.json, core_public, the public label, the receipt's route, a relative path, a series account"""
        rel = next(iter(self.core['build']['artifacts']))
        cases = {
            'core-public.json': (self.core, lambda: (self.lab / 'core-public.json').write_text('{}')),
            'core_public': (dict(self.core, core_public='0' * 64), None),
            "label 'core-public'": (dict(self.core, build=dict(self.core['build'], label='core-public')), None),
            'a relative artifact path': (dict(self.core, build=dict(self.core['build'], artifacts=dict(
                self.core['build']['artifacts'], **{rel: dict(self.core['build']['artifacts'][rel], path='artifacts/x')}))), None),
            'a series account': (dict(self.core, darling_tree=dict(self.core['darling_tree'], release_series=False)), None)}
        for why, (core, extra) in cases.items():
            with self.subTest(why=why):
                self.write(core)
                if extra:
                    extra()
                self.assertTrue(any('without build.route public (%s' % why in p for p in self.problems()), self.problems())
                (self.lab / 'core-public.json').unlink(missing_ok=True)
        self.write(self.core, {'kind': cr.KIND, 'passed': True, 'route': 'public'})
        self.assertTrue(any("the receipt's route" in p for p in self.problems()), self.problems())

    def test_a_missing_or_other_kind_is_a_problem(self) -> None:
        """F4: the kind never switches the passed and receipt checks off"""
        for case, core, receipt in (
                ('no kind', {k: v for k, v in self.core.items() if k != 'kind'}, None),
                ('another kind', dict(self.core, kind='other'), None),
                ('a receipt of another kind', self.core, {'kind': 'other', 'passed': True})):
            with self.subTest(case=case):
                self.write(core, receipt)
                if receipt is not None:
                    self.write(dict(core, diagnostic_receipt=sha(self.lab / cr.RECEIPT)))
                self.assertTrue(any('not a passed' in p for p in self.problems()), self.problems())
                self.write(self.core, {'kind': cr.KIND, 'passed': True, 'gates': []})


class KitMark(unittest.TestCase):
    def test_the_release_mark_is_inside_the_content_digest(self) -> None:
        """F5: make_kit writes stack/KIT-RELEASE.json before it lists the files the content digest covers, and it is no pin
        file, so one edit of KIT-VERSION.json, KIT-FILES.json or core.json never removes the mark"""
        text = (REPO / 'canon/stack/kit/make_kit412.py').read_text()
        mark = text.index("put('stack/KIT-RELEASE.json', text=json.dumps(dict(release_fields(SERIES, RELEASE)")
        listed = text.index("files = {}\nfor p in sorted(STAGE.rglob('*')):")
        self.assertLess(mark, listed)
        pins = ast.literal_eval((REPO / 'canon/stack/kit/kit_variant.py').read_text().split('PIN_FILES = ', 1)[1].split('\n', 1)[0])
        self.assertNotIn('stack/KIT-RELEASE.json', pins)


class ReleaseSeal(PublicFixture):
    def setUp(self) -> None:
        super().setUp()
        self.series(release_series=True, series_release='9.9.9', series_source='series-at.json', series_private_commit='a' * 40)
        with self.gates():
            self.record()
        self.report = self.check()

    def recipe(self, entry) -> dict:
        """the recipe seal.py build makes of a core ENTRY, as far as its series goes"""
        reports = {'core_check': self.report} if 'core_check' in entry else {}
        return {'core': entry, 'darling_tree': {'series_digest': entry['series_digest'], **reports}}

    def test_the_release_s_own_series_seals_as_that_release(self) -> None:
        entry = self.entry('9.9.9')
        self.assertTrue(entry['series']['release_series'])
        self.assertNotIn('not_a_release', entry['series'])
        # the export's release claim (export.py --version: the version and the commit exported), which promote reads in the kit
        self.assertEqual((entry['series']['series_release'], entry['series']['series_private_commit']), ('9.9.9', 'a' * 40))

    def test_another_release_is_refused_naming_both(self) -> None:
        with self.assertRaisesRegex(SystemExit, r'release 9\.9\.8 seal: the core says release_series=true series_release="9\.9\.9"'):
            self.entry('9.9.8')

    def test_a_series_file_the_core_did_not_apply_is_refused(self) -> None:
        (self.series_dir / '0002-D02-two.patch').write_bytes(b'other bytes')
        with self.assertRaisesRegex(SystemExit, r"another series than this tree's \(0002-D02-two.patch\)"):
            self.entry('9.9.9')
        (self.series_dir / '0004-D04-new.patch').write_bytes(b'new')
        with self.assertRaisesRegex(SystemExit, '0004-D04-new.patch'):
            self.entry(not_a_release=True)

    def test_a_forged_digest_in_the_build_s_record_is_refused(self) -> None:
        """the builder's own record cannot vouch for itself: the seal computes the digest from its tree"""
        core = json.loads((self.out / 'core.json').read_text())
        core['darling_tree']['series_digest']['files']['0001-D01-one.patch'] = '0' * 64
        (self.out / 'core.json').write_text(json.dumps(core))
        with self.assertRaisesRegex(SystemExit, r"another series than this tree's \(0001-D01-one.patch\)"):
            self.entry('9.9.9')
        core['darling_tree']['series_digest'] = {'order': ['0001-D01-one.patch', '0002-D02-two.patch'],
                                                 'files': seal.tree_series_digest(self.tree)['files']}
        (self.out / 'core.json').write_text(json.dumps(core))
        with self.assertRaisesRegex(SystemExit, 'the order differs'):
            self.entry(not_a_release=True)

    def test_the_recorded_digest_is_the_seal_s_own(self) -> None:
        self.assertEqual(self.entry('9.9.9')['series_digest'], seal.tree_series_digest(self.tree))

    def test_a_contributor_seal_of_a_release_series_still_says_not_a_release(self) -> None:
        self.assertIn('not_a_release', self.entry(not_a_release=True)['series'])

    def test_the_kit_of_each_seal_says_what_it_is(self) -> None:
        """F2: a public core's label is the seal's --release, never the builder's FROSTLINE_KIT_RELEASE or canon/LABEL; F1: it
        is a claim, not verified against a published digest"""
        release_fields = make_kit_function('release_fields')
        self.assertEqual(release_fields(self.entry('9.9.9')['series'], 'canon4.38.37'),
                         {'release': 'canon9.9.9', 'release_claim': seal.RELEASE_CLAIM})
        marked = release_fields(self.entry(not_a_release=True)['series'], 'canon4.38.37')
        self.assertEqual(marked, {'release': None, 'not_a_release': 'not a release series, built from ' + 'c' * 40})
        self.assertEqual(release_fields(None, 'canon4.38.37'), {'release': 'canon4.38.37'})   # a lab core

    def test_a_public_core_s_kit_carries_the_claim_and_the_digest(self) -> None:
        kit_darling_tree = make_kit_function('kit_darling_tree')
        for entry in (self.entry('9.9.9'), self.entry(not_a_release=True)):
            with self.subTest(claim=entry['series'].get('release')):
                recipe, reports = self.recipe(entry), {'core_check': self.report} if entry['series'].get('release') else {}
                self.assertEqual(kit_darling_tree(entry['series_digest'], entry['series'], recipe['darling_tree']),
                                 dict(entry['series'], series_digest=seal.tree_series_digest(self.tree), **reports))

    def test_a_series_without_a_positive_claim_is_not_a_release(self) -> None:
        """F2: release only on the seal's claim; no mark, an empty mark or a broken claim is not a release"""
        release_fields = make_kit_function('release_fields')
        claim = self.entry('9.9.9')['series']
        for case, series in {
                'release_series false, no mark': {'release_series': False},
                'an empty mark': dict(claim, not_a_release=''),
                'no series fields at all': {},
                'no --release in the claim': {k: v for k, v in claim.items() if k != 'release'},
                'another release than the series': dict(claim, release='9.9.8'),
                'release_series not true': dict(claim, release_series='true'),
                'a mark beside the claim': dict(claim, not_a_release='x')}.items():
            with self.subTest(case=case):
                got = release_fields(series, 'canon4.38.37')
                self.assertIsNone(got['release'], got)
                self.assertTrue(got['not_a_release'], got)

    def test_verify_rechecks_the_series_claim(self) -> None:
        """F2: seal.py verify re-runs series_claim on the recipe: an edited, dropped or added mark is a problem"""
        recipe = self.recipe
        release, contributor = self.entry('9.9.9'), self.entry(not_a_release=True)
        self.assertEqual(seal.series_problems(recipe(release)), [])
        self.assertEqual(seal.series_problems(recipe(contributor)), [])
        drop = lambda e, k: dict(e, series={x: v for x, v in e['series'].items() if x != k})  # noqa: E731
        put = lambda e, **kv: dict(e, series=dict(e['series'], **kv))  # noqa: E731
        for case, bad in {
                'the mark deleted': recipe(drop(contributor, 'not_a_release')),
                'the mark emptied': recipe(put(contributor, not_a_release='')),
                'a mark added to a release': recipe(put(release, not_a_release='x')),
                'another release': recipe(put(release, release='9.9.8')),
                'release_series flipped': recipe(put(release, release_series=False)),
                'a series field not the core record\'s': recipe(put(contributor, series_source='elsewhere')),
                'the claim\'s commit not the core record\'s': recipe(put(release, series_private_commit='b' * 40)),
                'the claim text edited': recipe(put(release, release_claim='verified')),
                'the route dropped': recipe({k: v for k, v in release.items() if k != 'route'}),
                'another digest pinned': dict(recipe(release), darling_tree={'series_digest': {'order': [], 'files': {}}})}.items():
            with self.subTest(case=case):
                self.assertTrue(seal.series_problems(bad), case)

    def test_verify_compares_the_recipe_route_with_the_core_record(self) -> None:
        """D3: a recipe whose core route and series are both deleted fails verify: the core record says public"""
        stripped = {k: v for k, v in self.entry('9.9.9').items() if k not in ('route', 'series')}
        self.assertTrue(any("is not its core record's (public)" in p
                            for p in seal.series_problems({'core': stripped, 'darling_tree': {}})))

    def test_a_release_seal_says_it_is_a_claim(self) -> None:
        """F1: nothing outside the builder vouches for the tree the seal compares with, so never 'verified'"""
        series = self.entry('9.9.9')['series']
        self.assertEqual(series['release_claim'], 'release claim, not verified against a published digest')
        self.assertEqual(series['release'], '9.9.9')
        self.assertIn('a release claim, not verified against a published digest', ' '.join(seal.__doc__.split()))

    def test_a_public_core_without_its_route_is_refused(self) -> None:
        """F3: deleting build.route never makes a public core a lab core"""
        core = json.loads((self.out / 'core.json').read_text())
        core['build'].pop('route')
        (self.out / 'core.json').write_text(json.dumps(core))
        self.assertTrue(any('without build.route public' in p for p in seal.core_problems(self.out / 'core.json', self.inputs)))
        with self.assertRaisesRegex(SystemExit, 'without build.route public'):
            seal.core_entry(self.out / 'core.json', series_tree=self.tree)
        core['build']['route'] = 'lab'
        (self.out / 'core.json').write_text(json.dumps(core))
        with self.assertRaisesRegex(SystemExit, 'unknown build.route "lab"'):
            seal.core_entry(self.out / 'core.json', series_tree=self.tree)

    def test_a_public_core_that_records_no_series_digest_is_refused_by_either_seal(self) -> None:
        """G7: a public core's record must name its series digest too, for a release seal and a contributor's"""
        core = json.loads((self.out / 'core.json').read_text())
        del core['darling_tree']['series_digest']
        (self.out / 'core.json').write_text(json.dumps(core))
        for release, contributor in (('9.9.9', False), (None, True)):
            with self.subTest(release=release):
                with self.assertRaisesRegex(SystemExit, 'its record names no series digest'):
                    self.entry(release, contributor)

    def test_a_release_seal_needs_a_passed_core_check_and_a_contributor_seal_does_not(self) -> None:
        """a release ships a core that anybody can build again: its seal wants the report that this was done and compared"""
        self.assertEqual(self.entry('9.9.9')['core_check'], {'path': str(self.out / 'core_check.json'), 'sha256': sha(self.out / 'core_check.json')})
        (self.out / seal.CORE_CHECK).unlink()
        with self.assertRaisesRegex(SystemExit, 'it has no core_check.json beside its core.json'):
            self.entry('9.9.9')
        self.assertFalse(seal.REPORTS.keys() & self.entry(not_a_release=True).keys())
        self.drift(self.out)   # the lab route's report is no stand-in
        with self.assertRaisesRegex(SystemExit, 'it has no core_check.json beside its core.json'):
            self.entry('9.9.9')
        (self.out / seal.CORE_CHECK).write_text('{not json')
        with self.assertRaisesRegex(SystemExit, 'core_check.json cannot be read'):
            self.entry('9.9.9')
        self.check(differ=True)
        with self.assertRaisesRegex(SystemExit, 'its core_check.json did not pass'):
            self.entry('9.9.9')

    def test_a_core_check_of_another_core_release_series_or_changes_file_is_refused(self) -> None:
        cases = (({'passed': 'true'}, 'did not pass'), ({'series_digest_sha256': '0' * 64}, 'another series digest'),
                 ({'release': '9.9.8'}, 'is for release "9.9.8", not 9.9.9'), ({'release': None}, 'is for release null'),
                 ({'artifacts': dict(self.report['artifacts'], mldr='0' * 64)}, 'other artifacts'), ({'artifacts': None}, 'other artifacts'),
                 ({'last': dict(self.report['last'], release='9.9.7')}, 'another core-changes.json'),
                 ({'last': dict(self.report['last'], kit_sha256='0' * 64)}, 'another core-changes.json'), ({'last': None}, 'another core-changes.json'))
        for change, why in cases:
            with self.subTest(change=change):
                (self.out / seal.CORE_CHECK).write_text(json.dumps(dict(self.report, **change)))
                with self.assertRaisesRegex(SystemExit, why):
                    self.entry('9.9.9')
        (self.out / seal.CORE_CHECK).write_text(json.dumps(self.report))
        self.entry('9.9.9')
        # a change named after the check ran: the check has not seen it
        file = self.tree / 'canon/darling/core-changes.json'
        named = json.loads(file.read_text())
        named['changes'] = [{'artifact': 'mldr', 'change': 'export added', 'symbol': '_n', 'reason': 'named after the check'}]
        file.write_text(json.dumps(named))
        with self.assertRaisesRegex(SystemExit, 'another core-changes.json'):
            self.entry('9.9.9')
        file.unlink()
        with self.assertRaisesRegex(SystemExit, 'core-changes.json cannot be read'):
            self.entry('9.9.9')

    def test_verify_rechecks_the_pinned_core_check(self) -> None:
        release, contributor = self.entry('9.9.9'), self.entry(not_a_release=True)
        good = self.recipe(release)
        self.assertEqual(seal.series_problems(good), [])
        self.assertEqual(seal.series_problems(self.recipe(contributor)), [])
        bare = {k: v for k, v in release.items() if k != 'core_check'}
        for case, bad in {
                'the pin dropped': dict(good, core=bare), 'the pin and the report dropped': self.recipe(bare),
                'the report dropped': dict(good, darling_tree={'series_digest': release['series_digest']}),
                'the report edited': dict(good, darling_tree=dict(good['darling_tree'], core_check=dict(self.report, run='x'))),
                'a report in a contributor seal': self.recipe(dict(contributor, core_check=release['core_check'])),
                'the lab route\'s report instead': {'core': dict(bare, route_drift=release['core_check']),
                                                   'darling_tree': {'series_digest': release['series_digest'], 'route_drift': self.report}}}.items():
            with self.subTest(case=case):
                self.assertTrue(seal.series_problems(bad), case)
        (self.out / seal.CORE_CHECK).write_text(json.dumps(dict(self.report, run='another')))
        self.assertTrue(any('differs' in p and 'core_check.json' in p for p in seal.series_problems(good)))
        (self.out / seal.CORE_CHECK).unlink()
        self.assertTrue(any('missing' in p and 'core_check.json' in p for p in seal.series_problems(good)))

    def test_the_seal_refuses_a_core_with_problems(self) -> None:
        (self.out / 'artifacts/mldr').write_bytes(b'tampered')
        shared = self.inputs.parent / 'shared'
        (shared / 'arm-workqueue').mkdir(parents=True)
        (shared / 'arm-workqueue/inputs.json').write_text(self.inputs.read_text())
        # the seal reads the core from the kit build's inputs file (kit_inputs.py) and the workqueue inputs from its infrastructure
        stubs = dict(_runtime_base=lambda r, f: {}, descriptor_fingerprint=lambda: '', core_darling=lambda c: {},
                     git=lambda *a: '', infrastructure=lambda i=None: (shared, [], []))
        inputs = {k: str(self.out) for k in ('runtime', 'core', 'derived', 'cache')}
        with mock.patch.multiple(seal, **stubs), self.assertRaisesRegex(SystemExit, 'core is refused.*mldr'):
            seal.build(inputs, not_a_release=True)


if __name__ == '__main__':
    unittest.main()
