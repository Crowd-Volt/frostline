"""canon/darling/core_public.py: the series order (core.json's seed in its order, then the rest in name order, an entry that maps
to no file or to two refused), the series applied one commit per file under a caller's hostile GIT_ variables with a patch
that does not apply named, the libsystem_kernel relink line rewritten (and refused when it is not the link it knows), and
the parity report's load-command and export comparison. The CMake builds and the relink itself are a lab run
(BOOTSTRAP-public.md section 2 step 4)."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location('core_public_under_test', REPO / 'canon/darling/core_public.py')
cp = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cp)

HOSTILE = {'GIT_DIR': '/nonexistent/.git', 'GIT_WORK_TREE': '/nonexistent', 'GIT_INDEX_FILE': '/nonexistent/index',
           'GIT_CONFIG_PARAMETERS': "'core.autocrlf'='true'", 'GIT_AUTHOR_NAME': 'someone else'}


def patch_file(n: int, title: str, path: str, old: str, new: str) -> str:
    return (f'From 0000000000000000000000000000000000000000 Mon Sep 17 00:00:00 2001\n'
            f'From: The Frostline authors <authors@frostline.invalid>\nDate: Wed, 4 Nov 2026 21:21:53 +0000\n'
            f'Subject: [PATCH] {title}\n\nWhat: {n}\n---\n'
            f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n')


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='core-public-'))
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.tmp)])
        self.series = self.tmp / 'series'
        self.series.mkdir()
        self.core = self.tmp / 'core.json'

    def write(self, name: str, text: str = 'x') -> None:
        (self.series / name).write_text(text)

    def seed(self, *entries: str) -> None:
        self.core.write_text(json.dumps({'darling_tree': {'series': list(entries)}}))

    def pins(self) -> dict[str, str]:
        """{repo path: sha256} of the fixture's series, as series_for hands it to apply_series"""
        return {f'canon/darling/series/{f.name}': cp.sha(f) for f in self.series.iterdir()}


class Order(Fixture):
    def test_the_seed_in_core_json_order_then_the_rest_in_name_order(self) -> None:
        for n in ('0001-D01-first.patch', '0002-D02-second.patch', '0003-D03-not-sealed.patch', '0004-D04-also-new.patch',
                  '0005-D05-a-title-format-patch-cut.patch'):
            self.write(n)
        self.seed('D02: second', 'D05: a title format-patch cut short because it is long', 'D01: first')
        seed, added = cp.series_order(self.core, self.series, {})
        self.assertEqual([p.name[:4] for p in seed], ['0002', '0005', '0001'])
        self.assertEqual([p.name[:4] for p in added], ['0003', '0004'])

    def test_an_entry_with_no_file_is_refused(self) -> None:
        self.write('0001-D01-first.patch')
        self.seed('D01: first', 'D09: gone')
        with self.assertRaisesRegex(cp.Refused, r"'D09: gone' maps to 0 files"):
            cp.series_order(self.core, self.series, {})

    def test_an_entry_two_files_could_be_is_refused(self) -> None:
        self.write('0001-D07-kq.patch')
        self.write('0002-D07-kq-x.patch')
        self.seed('D07: kq x y')   # its slug starts with both
        with self.assertRaisesRegex(cp.Refused, 'maps to 2 files'):
            cp.series_order(self.core, self.series, {})

    def test_a_superseded_file_is_left_out_and_a_stale_rule_refused(self) -> None:
        superseded = cp.superseded_of(cp.SUPERSEDED_JSON)
        name = next(iter(superseded))
        for n in ('0001-D01-first.patch', name, '0300-D300-later.patch'):
            self.write(n)
        self.seed('D01: first')
        seed, added = cp.series_order(self.core, self.series, superseded)
        self.assertEqual([p.name for p in added], ['0300-D300-later.patch'])
        (self.series / name).unlink()
        with self.assertRaisesRegex(cp.Refused, 'superseded series file is gone'):
            cp.series_order(self.core, self.series, superseded)

    def test_an_entry_that_is_not_a_regular_patch_file_is_refused_never_listed(self) -> None:
        """SEC-2864 R1: a FIFO, a link (to /dev/stdin, say) or a folder named *.patch was listed and applied unhashed"""
        self.write('0001-D01-first.patch')
        self.seed('D01: first')
        bad = self.series / '0999-ZZ-extra.patch'
        for make, kind in ((lambda: os.mkfifo(bad), 'not a regular file'), (lambda: bad.symlink_to('/dev/stdin'), 'a link'),
                           (lambda: bad.symlink_to('0001-D01-first.patch'), 'a link'), (lambda: bad.mkdir(), 'not a regular file'),
                           (lambda: (self.series / 'notes.txt').write_text('x'), 'not a .patch')):
            make()
            with self.assertRaisesRegex(cp.Refused, f'series entry .* is {kind}: a series holds regular'):
                cp.series_order(self.core, self.series, {})
            subprocess.run(['rm', '-rf', str(bad), str(self.series / 'notes.txt')], check=True)

    def test_the_tree_s_own_series_maps_one_to_one(self) -> None:
        seed, added = cp.series_order()
        self.assertEqual(len(seed), len(json.loads(cp.CORE_JSON.read_text())['darling_tree']['series']))
        self.assertEqual(len(seed) + len(added) + len(cp.superseded_of(cp.SUPERSEDED_JSON)), len(cp.series_entries(cp.SERIES)))
        self.assertEqual(added, sorted(added, key=lambda p: p.name.encode()))


class Apply(Fixture):
    def gate(self) -> Path:
        g = self.tmp / 'gate'
        (g / 'src').mkdir(parents=True)
        (g / 'src/f.txt').write_text('a\n')
        subprocess.run(['git', 'init', '-q', str(g)], check=True, env=cp.env())
        subprocess.run(['git', 'add', '-A'], cwd=g, check=True, env=cp.env())
        return g

    def test_seed_then_added_one_commit_each_whatever_the_caller_s_git_env(self) -> None:
        g = self.gate()
        # name order alone (a -> c, then b -> c fails) would not apply: the seed order (b first) does
        self.write('0001-D01-to-c.patch', patch_file(1, 'D01: to c', 'src/f.txt', 'b', 'c'))
        self.write('0002-D02-to-b.patch', patch_file(2, 'D02: to b', 'src/f.txt', 'a', 'b'))
        self.write('0003-D03-to-d.patch', patch_file(3, 'D03: to d', 'src/f.txt', 'c', 'd'))
        self.seed('D02: to b', 'D01: to c')
        with mock.patch.dict(os.environ, HOSTILE):
            rec = cp.apply_series(g, self.tmp / 'repo', self.core, self.series, {}, self.pins())
        repo = self.tmp / 'repo'
        self.assertEqual((repo / 'src/f.txt').read_text(), 'd\n')
        self.assertEqual(rec['seed'], 2)
        self.assertEqual(rec['added'], ['0003-D03-to-d.patch'])
        log = subprocess.run(['git', 'log', '--format=%an|%s'], cwd=repo, env=cp.env(), capture_output=True, text=True).stdout
        self.assertEqual(log.splitlines(), ['The Frostline authors|D03: to d', 'The Frostline authors|D01: to c',
                                            'The Frostline authors|D02: to b', 'The Frostline authors|base'])
        seed_tree = subprocess.run(['git', 'rev-parse', 'HEAD~1^{tree}'], cwd=repo, env=cp.env(), capture_output=True,
                                   text=True).stdout.strip()
        self.assertEqual(rec['seed_tree'], seed_tree)
        self.assertEqual(rec['series_digest'], {'order': ['0002-D02-to-b.patch', '0001-D01-to-c.patch', '0003-D03-to-d.patch'],
                                                'files': {k.rsplit('/', 1)[1]: v for k, v in self.pins().items()}})

    def test_the_bytes_applied_are_the_bytes_hashed_and_the_set_is_the_hashed_set(self) -> None:
        """SEC-2864 R2: a file swapped between the hash and git am was applied under the release's record"""
        g = self.gate()
        self.write('0001-D01-to-b.patch', patch_file(1, 'D01: to b', 'src/f.txt', 'a', 'b'))
        self.seed('D01: to b')
        pins = self.pins()
        self.write('0001-D01-to-b.patch', patch_file(1, 'D01: to b', 'src/f.txt', 'a', 'EVIL'))
        with self.assertRaisesRegex(cp.Refused, 'series file 0001-D01-to-b.patch changed after it was hashed'):
            cp.apply_series(g, self.tmp / 'repo', self.core, self.series, {}, pins)
        self.write('0002-D02-new.patch', patch_file(2, 'D02: new', 'src/f.txt', 'b', 'c'))
        with self.assertRaisesRegex(cp.Refused, 'not the set that was hashed'):
            cp.apply_series(g, self.tmp / 'repo2', self.core, self.series, {}, self.pins() | {'canon/darling/series/x.patch': 'y'})

    def test_a_file_that_does_not_apply_is_named(self) -> None:
        g = self.gate()
        self.write('0001-D01-to-b.patch', patch_file(1, 'D01: to b', 'src/f.txt', 'a', 'b'))
        self.write('0002-D02-wrong.patch', patch_file(2, 'D02: wrong', 'src/f.txt', 'zzz', 'q'))
        self.seed('D01: to b')
        with self.assertRaisesRegex(cp.Refused, r'series file 2/2 0002-D02-wrong.patch does not apply'):
            cp.apply_series(g, self.tmp / 'repo', self.core, self.series, {}, self.pins())

    def test_an_existing_folder_is_refused(self) -> None:
        (self.tmp / 'repo').mkdir()
        self.seed()
        with self.assertRaisesRegex(cp.Refused, 'exists'):
            cp.apply_series(self.gate(), self.tmp / 'repo', self.core, self.series, {}, self.pins())


LINE = ('cd /b && : && /tc/clang -fPIC -nostdlib -Wl,-dylib_install_name,/usr/lib/system/libsystem_kernel.dylib '
        '-Wl,-U,_os_unfair_lock_lock -Wl,-U,_os_unfair_lock_unlock -Wl,-U,_calloc -arch arm64 '
        "-o src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib @CMakeFiles/k.rsp 'a b.o' && :")


class Relink(unittest.TestCase):
    def setUp(self) -> None:
        self.b = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.b)
        (self.b / 'CMakeFiles').mkdir()
        (self.b / 'CMakeFiles/k.rsp').write_text("k.o 'c d.o' -Wl,-rpath,/home/b/core/build/canon/x:/home/b/core/y "
                                                  '-Wl,-rpath-link,/b/z -lk\n')

    def test_the_binds_go_and_the_link_root_comes_in(self) -> None:
        cmd = cp.relink_command(LINE, '/out/k.dylib', '/rt', str(self.b))
        self.assertEqual(cmd[0], '/tc/clang')
        for u in cp.UNBOUND:
            self.assertNotIn(u, cmd)
        self.assertEqual(cmd[cmd.index('-o') + 1], '/out/k.dylib')
        self.assertIn('a b.o', cmd)   # quoting survives
        self.assertEqual(cmd[-3:], ['-Wl,-syslibroot,/rt', str(self.b / cp.PLATFORM), '/rt/usr/lib/libSystem.B.dylib'])
        # the response file inline (its quoting kept) without CMake's build rpath, which ld64 writes as an LC_RPATH naming the
        # build folders (int r5 on lab 3, 12-15); -rpath-link records nothing
        self.assertNotIn('@CMakeFiles/k.rsp', cmd)
        self.assertEqual(cmd[cmd.index('-o') + 2:cmd.index('a b.o')], ['k.o', 'c d.o', '-Wl,-rpath-link,/b/z', '-lk'])
        self.assertEqual([a for a in cmd if '-rpath,' in a], [])

    def test_a_link_without_the_binds_is_refused(self) -> None:
        with self.assertRaisesRegex(cp.Refused, '-Wl,-U,_calloc'):
            cp.relink_command(LINE.replace(' -Wl,-U,_calloc', ''), '/o', '/rt', str(self.b))

    def test_a_line_that_links_something_else_is_refused(self) -> None:
        with self.assertRaisesRegex(cp.Refused, '0 link commands'):
            cp.relink_command(LINE.replace('libsystem_kernel.dylib @', 'other.dylib @'), '/o', '/rt', str(self.b))

    def test_a_response_file_ninja_deleted_is_refused(self) -> None:
        """export proof 12-14 (fresh Ubuntu 24.04 VM): ninja deleted CMakeFiles/system_kernel.rsp after the kernel linked, and
        the relink failed in clang after the whole build"""
        (self.b / 'CMakeFiles/k.rsp').unlink()
        with self.assertRaisesRegex(cp.Refused, r'@CMakeFiles/k.rsp, which .* does not hold: .*-d keeprsp'):
            cp.relink_command(LINE, '/o', '/rt', str(self.b))

    def test_every_file_is_built_from_the_series(self):
        """D457: dyld came from the replayed base, and none of the series' path mends ever reached the loader"""
        self.assertEqual({which for which, _ in cp.ARTIFACTS.values()}, {'canon', 'relinked'})
        self.assertIn('system_loader', cp.CANON_TARGETS)

    def test_the_build_keeps_response_files(self) -> None:
        """every ninja run of the build keeps its response files, so the replayed link line finds its object list"""
        self.assertEqual(cp.NINJA, ('ninja', '-d', 'keeprsp'))
        src = Path(cp.__file__).read_text()
        self.assertEqual(src.count("['ninja', '-C', str(b)"), 0)
        self.assertEqual(src.count("[*NINJA, '-C', str(canon)"), 2)


class PrefixMaps(unittest.TestCase):
    """every C, C++ and ASM compile of the build gets the prefix maps last, through the one launcher CMake runs them with, so
    no build, work, toolchain or home folder reaches an artifact (SCRUB-GATE group 6)"""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='prefix-maps-'))
        self.addCleanup(shutil.rmtree, self.tmp)
        home = self.tmp / 'home/builder'
        self.roots = {'home': str(home), 'work': str(home / 'core-work'), 'out': str(home / 'core-work/../public'),
                      'toolchain': str(home / 'core-work/toolchain/swift'), 'deps': str(home / 'core-work/deps/boost')}

    def test_each_folder_maps_to_its_placeholder_the_inner_one_last(self) -> None:
        flags = cp.prefix_maps(self.roots)
        for name, folder in self.roots.items():
            for p in {os.path.abspath(folder), os.path.realpath(folder)}:
                for kind in ('-ffile-prefix-map', '-fdebug-prefix-map'):
                    self.assertIn(f'{kind}={p}={cp.PREFIX_PLACEHOLDERS[name]}', flags, (name, kind))
        mapped = [f.split('=', 1)[1].rsplit('=', 1)[0] for f in flags if f.startswith('-ffile-prefix-map=')]
        # clang uses the last map that matches: $HOME before the work folder before the toolchain inside it
        self.assertLess(mapped.index(self.roots['home']), mapped.index(self.roots['work']))
        self.assertLess(mapped.index(self.roots['work']), mapped.index(self.roots['toolchain']))
        self.assertTrue(all(not p.startswith('/home/') for p in cp.PREFIX_PLACEHOLDERS.values()))
        self.assertEqual(len(set(cp.PREFIX_PLACEHOLDERS.values())), len(cp.PREFIX_PLACEHOLDERS))

    def test_a_folder_no_map_can_name_is_refused(self) -> None:
        for bad in ('/', str(self.tmp / 'a=b')):
            with self.subTest(bad=bad), self.assertRaisesRegex(cp.Refused, 'cannot be prefix-mapped'):
                cp.prefix_maps(dict(self.roots, out=bad))

    def test_the_launcher_appends_the_maps_to_c_cxx_and_asm_compiles(self) -> None:
        """the launcher configure_argv gives CMake for C, CXX and ASM runs each compile with o2's flags and the maps last"""
        cc = self.tmp / 'cc'
        cc.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
        cc.chmod(0o755)
        launcher = self.tmp / 'o2-launch'
        flags = list(cp.O2_FLAGS) + cp.prefix_maps(dict(self.roots, home=str(self.tmp / 'my home')))
        cp.write_launcher(launcher, flags)
        for src in ('a.c', 'b.cpp', 'c.S'):
            with self.subTest(src=src):
                got = subprocess.run([str(launcher), str(cc), '-O0', '-c', src], capture_output=True, text=True,
                                     check=True).stdout.splitlines()
                self.assertEqual(got, ['-O0', '-c', src] + flags)

        class CB:
            LOCK = {'cmake_profile': [], 'deps': {'boost_dir': 'b'}}
            toolchain_dir = staticmethod(lambda: '/t')
            deps_root = staticmethod(lambda: '/d')
        maps = ['-ffile-prefix-map=/home/b/core/=frostline/core', '-ffile-prefix-map=/t/=frostline/toolchain']
        argv = cp.configure_argv(CB, Path('/s'), Path('/b'), launcher, Path('/b/link-launch'), maps)
        # CMake 3.28 gives an ASM compile no launcher (lab 3: 489 ASM edges, none launched), so the maps reach it as flags
        self.assertEqual({a for a in argv if '_COMPILER_LAUNCHER=' in a},
                         {f'-DCMAKE_{lang}_COMPILER_LAUNCHER={launcher}' for lang in ('C', 'CXX')})
        self.assertEqual({a for a in argv if a.startswith('-DCMAKE_') and '_FLAGS=' in a},
                         {f'-DCMAKE_{lang}_FLAGS=' + ' '.join(maps) for lang in ('C', 'ASM')})
        self.assertEqual({a for a in argv if '_LINKER_LAUNCHER=' in a},
                         {f'-DCMAKE_{lang}_LINKER_LAUNCHER=/b/link-launch' for lang in ('C', 'CXX')})

    def test_a_macho_link_cuts_the_core_folder_from_its_debug_map_and_an_elf_link_runs_as_it_is(self) -> None:
        """ld64 writes each object's absolute path into a Mach-O image's debug map (N_OSO, as the sealed dylibs carry), which
        no compiler map reaches: the link launcher gives every link with -arch ld64's -oso_prefix and drops CMake's build rpath"""
        ld = self.tmp / 'ld'
        ld.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
        ld.chmod(0o755)
        link = self.tmp / 'link-launch'
        cp.write_link_launcher(link, '/home/b/core/')
        macho = ['-fPIC', '-arch', 'arm64', '-o', 'k.dylib', '@CMakeFiles/k.rsp']
        rpath = '-Wl,-rpath,/home/b/core/build/canon/src/a:/home/b/core/build/canon/src/b'
        got = subprocess.run([str(link), str(ld), *macho[:3], rpath, *macho[3:]], capture_output=True, text=True,
                             check=True).stdout.splitlines()
        # CMake's build rpath would be an LC_RPATH naming the build folders (int r4): a Mach-O link loses it
        self.assertEqual(got, macho + ['-Wl,-oso_prefix,/home/b/core/'])
        elf = ['-O2', '-o', 'mldr', 'a.o', '-lpthread', rpath]
        got = subprocess.run([str(link), str(ld), *elf], capture_output=True, text=True, check=True).stdout.splitlines()
        self.assertEqual(got, elf)

    def test_build_writes_the_launcher_with_the_maps_and_records_the_folders(self) -> None:
        """build() itself: its launcher carries o2's flags and the maps of build_roots, and build.json keeps those folders for
        record's scan (stopped where it runs CMake, which a test PATH lacks: the toolchain and CMake are a lab run)"""
        out = self.tmp / 'core'
        out.mkdir()
        (out / 'compose.json').write_text('{}')
        link = self.tmp / 'RuntimeRoot'
        (link / 'usr/lib').mkdir(parents=True)
        (link / 'usr/lib/libSystem.B.dylib').write_bytes(b'x')

        class CB:
            HOST_TOOLS = {}
            work = staticmethod(lambda: self.roots['work'])
            toolchain_dir = staticmethod(lambda: self.roots['toolchain'])
            deps_root = staticmethod(lambda: self.roots['deps'])
            build_env = staticmethod(lambda: {'PATH': '/nonexistent'})
            LOCK = {'cmake_profile': [], 'deps': {'boost_dir': 'b'}}
        import sys
        with mock.patch.dict(sys.modules, core_build=CB), mock.patch.object(cp, 'check_toolchain', lambda cb: {}), \
                mock.patch.dict(os.environ, HOME=self.roots["home"]), self.assertRaises(OSError):
            cp.build(out, link, 1)
        roots = dict(self.roots, out=str(out))
        self.assertEqual((out / 'build/o2-launch').read_text().splitlines()[-1],
                         'exec "$@" ' + ' '.join(list(cp.O2_FLAGS) + cp.prefix_maps(roots)))
        self.assertIn('-Wl,-oso_prefix,' + os.path.realpath(out) + '/', (out / 'build/link-launch').read_text())


MACHO = """/x/k.dylib:
Mach header
      magic cputype cpusubtype  caps    filetype ncmds sizeofcmds      flags
Load command 0
      cmd LC_SEGMENT_64
  cmdsize 552
  segname __TEXT
Load command 1
          cmd LC_ID_DYLIB
      cmdsize 72
         name /usr/lib/system/libsystem_kernel.dylib (offset 24)
Load command 2
          cmd LC_UUID
      cmdsize 24
         uuid 1B2D9C1E-0000-0000-0000-000000000000
Load command 3
          cmd LC_LOAD_DYLIB
         name /usr/lib/libSystem.B.dylib (offset 24)
Load command 4
          cmd LC_RPATH
         path /home/someone/build/src/external/libc (offset 12)
"""
ELF = """
/x/mldr:	file format elf64-littleaarch64

Program Header:
    PHDR off    0x0000000000000040 vaddr 0x0000000000000040
  INTERP off    0x00000000000002a8 vaddr 0x00000000000002a8
    LOAD off    0x0000000000000000 vaddr 0x0000000000000000

Dynamic Section:
  NEEDED       libc.so.6
  FLAGS        0x0000000000000008
"""


class Parity(unittest.TestCase):
    def test_macho_load_commands_keep_kind_and_name_not_the_uuid(self) -> None:
        self.assertEqual(cp.load_commands(MACHO), [
            'LC_SEGMENT_64 segname __TEXT', 'LC_ID_DYLIB name /usr/lib/system/libsystem_kernel.dylib', 'LC_UUID',
            'LC_LOAD_DYLIB name /usr/lib/libSystem.B.dylib', 'LC_RPATH path /home/someone/build/src/external/libc'])

    def test_elf_program_headers_and_needed(self) -> None:
        self.assertEqual(cp.load_commands(ELF), ['PHDR', 'INTERP', 'LOAD', 'NEEDED libc.so.6', 'FLAGS 0x0000000000000008'])

    def test_the_report_names_each_side_s_extras(self) -> None:
        r = cp.diff_report(110, 100, ['_a', '_b', '_new'], ['_a', '_b', '_old'], ['LC_UUID', 'LC_RPATH path /p'],
                           ['LC_UUID', 'LC_RPATH path /q'])
        self.assertEqual(r['size_delta_pct'], 10.0)
        self.assertEqual((r['exports_only_public'], r['exports_only_sealed']), (['_new'], ['_old']))
        self.assertFalse(r['load_commands_equal'])
        self.assertEqual((r['load_commands_only_public'], r['load_commands_only_sealed']), (['LC_RPATH path /p'], ['LC_RPATH path /q']))


def make_tree(root: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)


def commit_all(repo: Path, msg: str) -> str:
    subprocess.run(['git', 'add', '-A'], cwd=repo, check=True, env=cp.env())
    subprocess.run(['git', 'commit', '-q', '-m', msg], cwd=repo, check=True, env=cp.env())
    return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, check=True, env=cp.env(), capture_output=True,
                          text=True).stdout.strip()


TREE = {'canon/darling/series/0001-D01-first.patch': 'one', 'canon/stack/core.json': json.dumps({'darling_tree': {'series': ['D01: first']}}),
        'canon/darling/superseded.json': json.dumps({'superseded': {}}), 'canon/darling/core_public.py': '# selection code\n',
        'canon/darling/base_replay.py': '# replay code\n', 'canon/darling/tpidrro_rows.py': '# rows\n',
        'canon/darling/base.json': '{}', 'canon/darling/base-o2-overrides.diff': '', 'runtime/arm-bootstrap/inputs.lock.json': '{}',
        'runtime/arm-hello/hello.lock.json': '{}', 'runtime/arm-workqueue/inputs.json': '{}'}


class SeriesAt(Fixture):
    """The series and core.json are a release's (MEASURED 12-12: main's series, with D314 re-landed after alpha-4.38.36, made a
    core that alpha-4.38.36 refused every app with). --series-at REF reads them at a commit; with none, the checkout's are used
    only when series-at.json pins every file and HEAD has them committed, which an export of a release tag has
    (canon/ci/export.py writes the record; test_export.py TestSeriesRecord). Both routes compose from a copy."""

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True, env=cp.env())
        make_tree(self.repo, TREE)
        self.sealed = commit_all(self.repo, 'sealed')
        make_tree(self.repo, {'canon/darling/series/0294-D314-after-the-seal.patch': 'later'})
        self.main = commit_all(self.repo, 'main')
        self.record = self.repo / 'canon/darling/series-at.json'

    def at(self, ref: str, name: str = 'at') -> dict:
        return cp.series_at(ref, self.tmp / name, self.repo)

    def export(self) -> str:
        """the tree as an export of the sealed commit holds it: the record written in it, then committed"""
        subprocess.run(['git', 'checkout', '-q', self.sealed], cwd=self.repo, check=True, env=cp.env())
        cp.write_series_at('4.38.37', 'a' * 40, self.record, self.repo)
        return commit_all(self.repo, 'export')

    def pinned(self, name: str = 'copy') -> dict:
        return cp.pinned_series(self.tmp / name, self.record, self.repo)

    def test_the_commit_s_series_whatever_the_caller_s_git_env_is_never_a_release_series(self) -> None:
        with mock.patch.dict(os.environ, HOSTILE):
            at = self.at(self.sealed[:12])
        self.assertEqual((at['commit'], at['release'], at['release_series'], at['record_sha256']), (self.sealed, None, False, None))
        self.assertEqual(at['source'], f'git {self.sealed[:12]} (not a release series)')
        self.assertEqual(sorted(p.name for p in at['series'].iterdir()), ['0001-D01-first.patch'])
        self.assertIn('0294-D314-after-the-seal.patch', [p.name for p in self.at(self.main, 'at-main')['series'].iterdir()])
        with self.assertRaisesRegex(cp.Refused, '--series-at nosuch is not a commit'):
            self.at('nosuch', 'at3')

    def test_a_ref_from_before_superseded_json_gets_the_checkout_s_and_says_so(self) -> None:
        subprocess.run(['git', 'rm', '-q', 'canon/darling/superseded.json'], cwd=self.repo, check=True, env=cp.env())
        old = commit_all(self.repo, 'before superseded.json')
        at = self.at(old)
        self.assertTrue(at['source'].endswith('; superseded.json from this checkout'))
        self.assertEqual(cp.superseded_of(at['superseded']), cp.superseded_of(cp.SUPERSEDED_JSON))

    def test_the_writer_pins_every_series_file_and_the_selection_data_and_code(self) -> None:
        self.export()
        rec = json.loads(self.record.read_text())
        self.assertEqual((rec['release'], rec['private_commit']), ('4.38.37', 'a' * 40))
        self.assertEqual(rec['files'], [{'path': k, 'sha256': cp.sha(self.repo / k)} for k in sorted(TREE)])
        self.assertEqual(cp.record_files(rec['files']), {k: cp.sha(self.repo / k) for k in TREE})
        # no line holds a file name, a colon and its hash: a secret scanner reads that as a key and its value
        self.assertIsNone(re.search(r'"(?!sha256")[^"\n]+":\s*"[0-9a-f]{64}"', self.record.read_text()))
        (self.repo / 'canon/darling/series/0999-ZZ-stdin.patch').symlink_to('/dev/stdin')   # the hash side refuses it too (R1)
        with self.assertRaisesRegex(cp.Refused, 'series entry 0999-ZZ-stdin.patch is a link'):
            cp.write_series_at('4.38.37', 'a' * 40, self.record, self.repo)
        (self.repo / 'canon/darling/series/0999-ZZ-stdin.patch').unlink()
        for release, commit, why in (('alpha-4.38.37', 'a' * 40, 'is not a release number'), ('4.38.37', 'a' * 12, 'not a full commit id')):
            with self.assertRaisesRegex(cp.Refused, why):
                cp.write_series_at(release, commit, self.record, self.repo)

    def test_the_default_names_head_and_composes_from_a_copy_of_the_hashed_bytes(self) -> None:
        head = self.export()
        at = self.pinned()
        self.assertEqual((at['commit'], at['release'], at['release_series'], at['private_commit']), (head, '4.38.37', True, 'a' * 40))
        self.assertEqual(at['source'], f'series-at.json: matches the record in this tree at {head}')
        self.assertEqual(at['record_sha256'], cp.sha(self.record))
        self.assertEqual(at['series'], self.tmp / 'copy/canon/darling/series')
        self.assertEqual({k: cp.sha(self.tmp / 'copy' / k) for k in TREE}, at['files'])

    def test_series_for_with_no_ref_runs_the_check(self) -> None:
        """SEC-2864 R5: a default path that reads the record without the check left every test green"""
        self.export()
        (self.repo / 'canon/darling/series/0001-D01-first.patch').write_text('one, edited')
        commit_all(self.repo, 'an edit, committed')
        with mock.patch.object(cp, 'REPO', self.repo), mock.patch.object(cp, 'SERIES_AT', self.record):
            with self.assertRaisesRegex(cp.Refused, 'changed: canon/darling/series/0001-D01-first.patch'):
                cp.pinned_series(self.tmp / 'c')
            with mock.patch.object(cp, 'pinned_series', wraps=cp.pinned_series) as checked, \
                    self.assertRaises(cp.Refused):
                cp.series_for(None, self.tmp / 'c2')
            checked.assert_called_once()

    def test_a_changed_missing_or_unpinned_file_or_changed_code_is_refused_naming_it(self) -> None:
        self.export()
        for rel, text, why in (('canon/darling/series/0294-D314-after-the-seal.patch', 'later', 'not pinned: canon/darling/series/0294'),
                               ('canon/darling/core_public.py', '# SUPERSEDED grew\n', 'changed: canon/darling/core_public.py'),
                               ('canon/darling/superseded.json', json.dumps({'superseded': {'0001-D01-first.patch': 'x'}}),
                                'changed: canon/darling/superseded.json')):
            subprocess.run(['git', 'reset', '-q', '--hard'], cwd=self.repo, check=True, env=cp.env())
            make_tree(self.repo, {rel: text})
            commit_all(self.repo, 'change ' + rel)
            with self.assertRaisesRegex(cp.Refused, why + '.*commit your series and pass --series-at HEAD'):
                self.pinned('c-' + rel.rsplit('/', 1)[1])
            subprocess.run(['git', 'reset', '-q', '--hard', 'HEAD~1'], cwd=self.repo, check=True, env=cp.env())
        (self.repo / 'canon/darling/series/0001-D01-first.patch').unlink()
        commit_all(self.repo, 'remove')
        with self.assertRaisesRegex(cp.Refused, 'missing: canon/darling/series/0001-D01-first.patch'):
            self.pinned('c-missing')

    def test_an_uncommitted_change_or_a_rewritten_record_is_refused(self) -> None:
        """SEC-2864 R3: `series-at` rewrote the record after an edit and the build took the edit as the release's"""
        self.export()
        (self.repo / 'canon/darling/series/0001-D01-first.patch').write_text('one, edited')
        with self.assertRaisesRegex(cp.Refused, 'uncommitted changes to the pinned files'):
            self.pinned('c1')
        cp.write_series_at('4.38.37', 'a' * 40, self.record, self.repo)   # the record re-written over the edit
        with self.assertRaisesRegex(cp.Refused, 'uncommitted changes to the pinned files'):
            self.pinned('c2')
        subprocess.run(['git', 'checkout', '-q', '--', '.'], cwd=self.repo, check=True, env=cp.env())
        make_tree(self.repo, {'canon/darling/series/0999-ZZ-untracked.patch': 'x'})
        with self.assertRaisesRegex(cp.Refused, 'uncommitted changes to the pinned files.*0999-ZZ-untracked.patch'):
            self.pinned('c3')

    def test_a_record_that_is_absent_or_names_no_release_commit_and_files_or_a_tree_without_git_is_refused(self) -> None:
        subprocess.run(['git', 'checkout', '-q', self.sealed], cwd=self.repo, check=True, env=cp.env())
        with self.assertRaisesRegex(cp.Refused, 'cannot be read.*pass --series-at REF'):
            self.pinned()
        for bad in ({'release': '4.38.37', 'private_commit': '688d1fa77', 'files': {'x': 'y'}},
                    {'release': 'canon4.38.37', 'private_commit': 'a' * 40, 'files': {'x': 'y'}},
                    {'release': '4.38.37', 'private_commit': 'a' * 40, 'files': {}},
                    {'release': '4.38.37', 'main': 'a' * 40, 'files': {'x': 'y'}}, ['not', 'a', 'record'],
                    {'release': '4.38.37', 'private_commit': 'a' * 40, 'files': {'x': 'f' * 64}},   # the old map
                    {'release': '4.38.37', 'private_commit': 'a' * 40, 'files': [{'path': 'b', 'sha256': 'f' * 64},
                                                                                 {'path': 'a', 'sha256': 'f' * 64}]},
                    {'release': '4.38.37', 'private_commit': 'a' * 40, 'files': [{'path': 'a', 'sha256': 'f' * 64}] * 2},
                    {'release': '4.38.37', 'private_commit': 'a' * 40, 'files': [{'path': 'a', 'sha256': 'F' * 64}]},
                    {'release': '4.38.37', 'private_commit': 'a' * 40,
                     'files': [{'path': 'a', 'sha256': 'f' * 64, 'mode': '100644'}]}):
            self.record.write_text(json.dumps(bad))
            commit_all(self.repo, 'bad record')
            with self.assertRaisesRegex(cp.Refused, 'names no release, private commit and files'):
                self.pinned()
        plain = self.tmp / 'plain'
        make_tree(plain, TREE)
        cp.write_series_at('4.38.37', 'a' * 40, plain / 'canon/darling/series-at.json', plain)
        with self.assertRaisesRegex(cp.Refused, 'is not the top of a git work tree with a commit'):
            cp.pinned_series(self.tmp / 'c', plain / 'canon/darling/series-at.json', plain)


class SeriesAtHidden(Fixture):
    """SEC-2864-delta R-new1: each way below made `git status` call an edited series clean, and the build then named it the
    release's series at the genuine commit. The check compares the bytes read with HEAD's blobs and never asks git about the
    work tree, so each is refused. Every case first proves its hiding works (`git status` says clean)."""

    PATCH = 'canon/darling/series/0001-D01-first.patch'
    RECORD = 'canon/darling/series-at.json'

    def fresh(self, name: str) -> Path:
        repo = self.tmp / name
        repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(repo)], check=True, env=cp.env())
        make_tree(repo, TREE)
        cp.write_series_at('4.38.37', 'a' * 40, repo / self.RECORD, repo)
        commit_all(repo, 'export')
        return repo

    def git(self, repo: Path, *args: str) -> str:
        return subprocess.run(['git', *args], cwd=repo, check=True, env=cp.env(), capture_output=True, text=True).stdout

    def edit(self, repo: Path) -> None:
        """the R3 move: edit a patch, then let the tool re-write the record over the edit"""
        (repo / self.PATCH).write_text('one, edited')
        cp.write_series_at('4.38.37', 'a' * 40, repo / self.RECORD, repo)

    def refused(self, repo: Path, why: str = 'uncommitted changes to the pinned files') -> None:
        self.assertEqual(self.git(repo, 'status', '--porcelain', '--untracked-files=all'), '')   # the hiding works
        with self.assertRaisesRegex(cp.Refused, why):
            cp.pinned_series(self.tmp / ('copy-' + repo.name), repo / self.RECORD, repo)

    def test_an_index_flag_hides_nothing(self) -> None:
        for flag in ('--skip-worktree', '--assume-unchanged'):
            repo = self.fresh(flag.strip('-'))
            self.git(repo, 'update-index', flag, self.PATCH, self.RECORD)
            self.edit(repo)
            self.refused(repo)

    def test_core_worktree_pointing_at_a_pristine_copy_hides_nothing(self) -> None:
        repo = self.fresh('worktree')
        pristine = self.tmp / 'pristine'
        shutil.copytree(repo, pristine, ignore=shutil.ignore_patterns('.git'))
        self.git(repo, 'config', 'core.worktree', str(pristine))
        self.edit(repo)
        self.refused(repo, 'is not the top of a git work tree')

    def test_a_replace_object_hides_nothing(self) -> None:
        repo = self.fresh('replace')
        head = self.git(repo, 'rev-parse', 'HEAD').strip()
        self.edit(repo)
        edited = commit_all(repo, 'the edit')
        self.git(repo, 'reset', '-q', '--soft', head)
        self.git(repo, 'replace', head, edited)
        self.assertEqual(self.git(repo, 'rev-parse', 'HEAD').strip(), head)
        self.refused(repo)

    def test_a_parent_repository_that_ignores_the_tree_hides_nothing(self) -> None:
        parent = self.tmp / 'parent'
        parent.mkdir()
        subprocess.run(['git', 'init', '-q', str(parent)], check=True, env=cp.env())
        (parent / '.gitignore').write_text('/*\n!/.gitignore\n')
        commit_all(parent, 'parent')
        tree = parent / 'export'
        make_tree(tree, TREE)
        self.edit(tree)
        self.refused(tree, 'is not the top of a git work tree')

    def test_a_record_only_rewrite_is_refused(self) -> None:
        """SHOULD-2: a committed series with an uncommitted record that renames the release"""
        repo = self.fresh('record')
        rec = json.loads((repo / self.RECORD).read_text())
        (repo / self.RECORD).write_text(json.dumps(dict(rec, release='9.9.91')))
        with self.assertRaisesRegex(cp.Refused, 'uncommitted changes to the pinned files.*series-at.json'):
            cp.pinned_series(self.tmp / 'copy-record', repo / self.RECORD, repo)

    def test_the_control_passes(self) -> None:
        repo = self.fresh('control')
        self.assertTrue(cp.pinned_series(self.tmp / 'copy-control', repo / self.RECORD, repo)['release_series'])


class SeriesRecords(Fixture):
    """a build of a series that is not a release's (--series-at REF, the one route to it) says so in every record: compose.json,
    then core-public.json, which the seal's darling_tree reads; release_series is true only from series-at.json's pinned files"""

    def setUp(self) -> None:
        super().setUp()
        self.base = self.tmp / 'base.json'
        self.base.write_text(json.dumps({'canon_darling_base_tree': 'fe09137b'}))

    def records(self, at: dict) -> dict:
        out = self.tmp / ('out-' + str(at['release_series']))
        digest = {'order': ['0001-D01-first.patch'], 'files': {'0001-D01-first.patch': 'f' * 64}}
        with mock.patch.object(cp, 'series_for', return_value=at), \
                mock.patch.object(cp.base_replay, 'replay', return_value=self.tmp / 'tree'), \
                mock.patch.object(cp.base_replay, 'gate', return_value='fe09137b'), \
                mock.patch.object(cp, 'apply_series', return_value={'head_tree': 'ed4efa0a', 'series_digest': digest}), \
                mock.patch.object(cp, 'superseded_of', return_value={}), \
                mock.patch.object(cp, 'overlay'), mock.patch.object(cp.shutil, 'copytree'), \
                mock.patch.object(cp.base_replay, 'BASE', self.base), \
                mock.patch.object(cp, 'check_source', return_value={'commit': 'a' * 40}):   # its own tests: test_core_record
            src = self.tmp / 'src'
            (src / 'src/external/xnu').mkdir(parents=True, exist_ok=True)
            rec = cp.compose(out, self.tmp / 'fork', src, at.get('ref'))
        written = json.loads((out / 'compose.json').read_text())
        self.assertEqual(rec, written)
        return written

    def test_a_git_ref_build_is_never_a_release_series_and_the_pinned_one_is(self) -> None:
        own = {'commit': 'c' * 40, 'release': None, 'series': self.series, 'core_json': self.core, 'superseded': self.core,
               'ref': 'HEAD', 'files': {'canon/darling/series/0001-D01-first.patch': 'f' * 64}, 'record_sha256': None,
               'private_commit': None, 'source': 'git HEAD (not a release series)', 'release_series': False}
        rel = dict(own, release='4.38.37', source='series-at.json: matches the record in this tree at ' + 'c' * 40,
                   release_series=True, ref=None, record_sha256='e' * 64, private_commit='a' * 40)
        for at in (own, rel):
            w = self.records(at)
            self.assertEqual((w['release_series'], w['series_release'], w['series_source'], w['series_at']),
                             (at['release_series'], at['release'], at['source'], at['commit']))
            self.assertEqual((w['series_record_sha256'], w['series_private_commit'], w['series_files']),
                             (at['record_sha256'], at['private_commit'], at['files']))


class KitMatches(SeriesAt):
    """parity refuses a kit that does not carry this core's series: a release series against the kit's sealed series digest,
    any other by the kit's release tag on the commit it was read at"""

    DIGEST = {'order': ['0001-D01-first.patch'], 'files': {'0001-D01-first.patch': 'f' * 64}}

    def setUp(self) -> None:
        super().setUp()
        self.out, self.kit = self.tmp / 'out', self.tmp / 'kit'
        self.out.mkdir()
        (self.kit / 'stack').mkdir(parents=True)
        (self.kit / 'core').mkdir()
        subprocess.run(['git', 'tag', 'alpha-4.38.37', self.sealed], cwd=self.repo, check=True, env=cp.env())

    def case(self, release: str, comp: dict, sealed_digest: dict | None = None) -> str:
        (self.kit / 'stack/KIT-VERSION.json').write_text(json.dumps({'release': release}))
        (self.kit / 'stack/core.json').write_text(json.dumps({'darling_tree': {'series_digest': sealed_digest} if sealed_digest else {}}))
        (self.out / 'compose.json').write_text(json.dumps(comp))
        return cp.kit_matches(self.out, self.kit / 'core', self.repo)

    def test_a_release_series_matches_the_kit_s_sealed_digest_only(self) -> None:
        comp = {'release_series': True, 'series_release': '4.38.37', 'series_digest': self.DIGEST, 'series_at': 'c' * 40}
        self.assertEqual(self.case('canon4.38.37', comp, self.DIGEST), 'canon4.38.37')
        other = {'order': self.DIGEST['order'], 'files': {'0001-D01-first.patch': '0' * 64}}
        with self.assertRaisesRegex(cp.Refused, 'sealed from another series than this core.s: 0001-D01-first.patch'):
            self.case('canon4.38.37', comp, other)
        with self.assertRaisesRegex(cp.Refused, 'records no series digest'):
            self.case('canon4.38.37', comp)
        with self.assertRaisesRegex(cp.Refused, 'is canon4.38.36; this core.s series is 4.38.37.s record'):
            self.case('canon4.38.36', comp, self.DIGEST)

    def test_any_other_series_matches_by_the_kit_s_release_tag_on_its_commit(self) -> None:
        """the private route: compose --series-at alpha-4.38.37, then parity on a 4.38.37 kit"""
        comp = {'release_series': False, 'series_release': None, 'series_at': self.at('alpha-4.38.37')['commit']}
        self.assertEqual(self.case('canon4.38.37', comp), 'canon4.38.37')
        with self.assertRaisesRegex(cp.Refused, 'does not carry the tag alpha-4.38.36: compose again with --series-at alpha-4.38.36'):
            self.case('canon4.38.36', comp)
        with self.assertRaisesRegex(cp.Refused, 'does not carry the tag alpha-4.38.37'):
            self.case('canon4.38.37', dict(comp, series_at=self.main))
        (self.kit / 'stack/KIT-VERSION.json').unlink()
        with self.assertRaisesRegex(cp.Refused, 'has no stack/KIT-VERSION.json release'):
            cp.kit_matches(self.out, self.kit / 'core', self.repo)


def macho(uuid: bytes, pad: bytes = b'') -> bytes:
    """a 64-bit Mach-O image: one LC_SEGMENT_64-sized filler command, then LC_UUID"""
    filler = (0x19).to_bytes(4, 'little') + (72).to_bytes(4, 'little') + bytes(64)
    lc_uuid = (0x1b).to_bytes(4, 'little') + (24).to_bytes(4, 'little') + uuid
    header = b'\xcf\xfa\xed\xfe' + bytes(12) + (2).to_bytes(4, 'little') + (len(filler) + len(lc_uuid)).to_bytes(4, 'little')
    return header + bytes(8) + filler + lc_uuid + pad


SEALED_ROW = """static const struct tpidrro_pin_image images[NIMAGES] = {
\t{ "libsystem_pthread.dylib", "@prefix/usr/lib/system/libsystem_pthread.dylib",
\t  { 0x5e,0xfb,0x73,0xcc,0x96,0x68,0x2f,0x20,0x60,0x35,0x52,0x68,0x2f,0x9c,0x17,0x86,
\t    0x7d,0xb3,0x60,0x32,0x64,0x40,0x48,0xf1,0xae,0xd3,0x50,0x82,0x4b,0x52,0xdf,0x1b },
\t  { 0xb9,0x58,0x74,0x7b,0xdb,0x62,0x30,0x41,0x97,0x5e,0x66,0x00,0xeb,0x26,0x1f,0xe1 },
\t  6 /* MH_DYLIB */ },
\tTPIDRRO_GEN_IMAGES
};
"""


class PthreadPin(Fixture):
    """Lab 6 12-12: the TPIDRRO table pins libsystem_pthread by sha256 and LC_UUID; a public pthread (same code, its own
    bytes) left the sealed row in place, so mldr never prebound it and no app reached a first screen. The build rewrites
    the row from the pthread it made."""

    def test_the_row_takes_the_built_pthreads_sha256_and_uuid(self) -> None:
        import hashlib

        uuid = bytes(range(16))
        pthread = self.tmp / 'libsystem_pthread.dylib'
        pthread.write_bytes(macho(uuid, b'code'))
        table = self.tmp / 'tpidrro_emulation.c'
        table.write_text(SEALED_ROW)
        got = cp.pin_pthread(table, pthread)
        want = (hashlib.sha256(pthread.read_bytes()).digest(), uuid)
        self.assertEqual(cp.pthread_row(table.read_text()), want)
        self.assertEqual(got['was'], {'sha256': '5efb73cc96682f2060355268' '2f9c17867db36032644048f1aed350824b52df1b',
                                      'uuid': 'b958747bdb623041975e6600eb261fe1'})
        self.assertEqual(got['now'], {'sha256': want[0].hex(), 'uuid': uuid.hex()})
        # the rest of the table is untouched, and a second pass changes nothing
        self.assertIn('6 /* MH_DYLIB */ },\n\tTPIDRRO_GEN_IMAGES\n};', table.read_text())
        text = table.read_text()
        cp.pin_pthread(table, pthread)
        self.assertEqual(table.read_text(), text)

    def test_a_table_without_exactly_one_row_or_an_image_without_lc_uuid_is_refused(self) -> None:
        pthread = self.tmp / 'libsystem_pthread.dylib'
        pthread.write_bytes(macho(bytes(16)))
        table = self.tmp / 'tpidrro_emulation.c'
        for text in ('static const int none;\n', SEALED_ROW + SEALED_ROW):
            table.write_text(text)
            with self.assertRaises(cp.Refused):
                cp.pin_pthread(table, pthread)
        table.write_text(SEALED_ROW)
        for bad in (b'\x7fELF' + bytes(60), macho(bytes(16))[:32]):
            pthread.write_bytes(bad)
            with self.assertRaises(cp.Refused):
                cp.pin_pthread(table, pthread)
        self.assertEqual(table.read_text(), SEALED_ROW)  # never rewritten from an image it could not read

    def test_a_kernel_naming_another_pthread_fails_the_build(self) -> None:
        """the one rule (tpidrro_rows.py) the kit build and labctl overlay apply too: a public pthread under the sealed row
        is the lab 6 12-12 failure, refused at build time with both identities"""
        import hashlib

        tr = cp.TR
        pthread = macho(bytes(range(16)), b'public')
        art = self.tmp / 'artifacts'
        art.mkdir()
        (art / 'libsystem_pthread.dylib').write_bytes(pthread)
        sealed = bytes.fromhex('5efb73cc96682f2060355268' '2f9c17867db36032644048f1aed350824b52df1b')
        sealed_uuid = bytes.fromhex('b958747bdb623041975e6600eb261fe1')
        (art / 'libsystem_kernel.dylib').write_bytes(tr.table_image(sealed, sealed_uuid))
        (art / 'libsystem_kernel_firstpass.dylib').write_bytes(
            tr.table_image(hashlib.sha256(pthread).digest(), bytes(range(16))))
        with self.assertRaises(cp.Refused) as e:
            cp.check_rows(art)
        self.assertEqual(str(e.exception), "libsystem_kernel.dylib's TPIDRRO row names libsystem_pthread "
                         "5efb73cc9668/b958747bdb623041975e6600eb261fe1, the kit's is %s/%s"
                         % (hashlib.sha256(pthread).hexdigest()[:12], bytes(range(16)).hex()))
        (art / 'libsystem_kernel.dylib').write_bytes(tr.table_image(hashlib.sha256(pthread).digest(), bytes(range(16))))
        cp.check_rows(art)   # both name the built pthread: the build goes on



def kit_legal_loop() -> Callable[[Path, Path], dict[str, Path]]:
    """make_kit412's legal step (LEGAL = S / 'legal' and the loop that puts LICENSE, THIRD-PARTY-NOTICES and the source offer)
    as a function of (S, CORE) -> {kit path: source}: the builder stages a whole kit at import time, so only these two
    statements are run"""
    builder = REPO / 'canon/stack/kit/make_kit412.py'
    tree = ast.parse(builder.read_text())

    def legal(node: ast.stmt) -> bool:
        if isinstance(node, ast.Assign):
            return [ast.unparse(t) for t in node.targets] == ['LEGAL']
        return isinstance(node, ast.For) and "'stack/SOURCE-OFFER.json'" in ast.unparse(node.iter)
    tree.body = [n for n in tree.body if legal(n)]
    assert len(tree.body) == 2, 'make_kit412 has no single LEGAL and legal loop'
    code = compile(tree, str(builder), 'exec')

    def run(stack: Path, core: Path) -> dict[str, Path]:
        put = {}
        exec(code, {'S': stack, 'CORE': core, 'put': lambda dest, src: put.__setitem__(dest, src)})
        return put
    return run


class RecordOffer(unittest.TestCase):
    """BUILDING.md's route (core_public.py record, then kit/build.sh) needs the core folder's SOURCE-OFFER.json, which
    make_kit412 reads with no fallback: record writes it, from the committed offer's fixed text, with the composed Darling
    head and series and no tarball fields. Before it did, a contributor's kit build stopped at "SOURCE-OFFER.json is
    missing". The gates and Mach-O checks are stubbed; the series is a real git repository."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix='core-public-record-'))
        self.addCleanup(subprocess.run, ['rm', '-rf', str(self.tmp)])
        out, self.link, self.native = self.tmp / 'core', self.tmp / 'runtime', self.tmp / 'native'
        series = out / 'series'
        series.mkdir(parents=True)
        cp.git('init', '-q', cwd=series)
        for n, text in enumerate(('base', 'one', 'two', 'three')):
            (series / 'f').write_text(text)
            cp.git('add', 'f', cwd=series)
            cp.git('commit', '-q', '-m', f'commit {n}', cwd=series)
        self.head = cp.git('rev-parse', 'HEAD', cwd=series)
        lane = json.loads(cp.HELLO_LOCK.read_text())['compiler']
        for k in ('clang', 'ld', 'sdk'):
            (self.native / lane[k]).parent.mkdir(parents=True, exist_ok=True)
            (self.native / lane[k]).write_text(k)
        libsystem = self.link / 'usr/lib/libSystem.B.dylib'
        libsystem.parent.mkdir(parents=True)
        libsystem.write_text('libSystem')
        (out / 'artifacts').mkdir()
        artifacts = {}
        for name in cp.ARTIFACTS:
            (out / 'artifacts' / name).write_text(name)
            artifacts[name] = {'from': 'canon', 'sha256': cp.sha(out / 'artifacts' / name), 'size': len(name)}
        (out / 'compose.json').write_text(json.dumps({
            'head_tree': cp.git('rev-parse', 'HEAD^{tree}', cwd=series), 'fork': {}, 'base_tree': 'b', 'replayed_base': 'b'}))
        (out / 'build.json').write_text(json.dumps({
            'link_root': {'libSystem_sha256': cp.sha(libsystem)}, 'artifacts': artifacts,
            'prefix_roots': {k: str(self.tmp / 'roots' / k) for k in cp.PREFIX_PLACEHOLDERS}, 'flags': [], 'prefix_map': [],
            'toolchain': {}, 'host_tools': {}, 'jobs': 1}))
        self.out = out
        for target, name, stub in ((cp.core_record, 'capabilities', lambda tree: list(cp.REQUIRED_CAPABILITIES)),
                                   (cp, 'check_rows', lambda art: None),
                                   (cp.core_record, 'system_link_inputs', lambda *a: {})):
            patcher = mock.patch.object(target, name, stub)
            patcher.start()
            self.addCleanup(patcher.stop)

    def record(self, write: Callable[..., dict]) -> None:
        with mock.patch.object(cp.core_record, 'write', write):
            cp.record(self.out, self.link, self.native)

    def written(self, out: Path, core: dict, receipt: dict, tree: Path, *a: object, bind: dict, **k: object) -> dict:
        for name, rec in {'core.json': core, cp.core_record.RECEIPT: receipt, **bind}.items():
            (out / name).write_text(json.dumps(rec))
        return core

    def test_record_writes_the_committed_offer_with_the_composed_head_and_no_tarball(self) -> None:
        self.record(self.written)
        offer = json.loads((self.out / 'SOURCE-OFFER.json').read_text())
        base = json.loads(cp.LEGAL_OFFER.read_text())
        for field in cp.TARBALL_FIELDS:
            self.assertIn(field, base, 'the committed offer has the field the build leaves out')
            self.assertNotIn(field, offer)
        self.assertEqual(offer['darling_head'], self.head)
        self.assertEqual(offer['series'], '3 patches in canon/darling/series')
        kept = {k: v for k, v in base.items() if k not in cp.TARBALL_FIELDS + ('darling_head', 'series')}
        self.assertEqual({k: offer[k] for k in kept}, kept)
        self.assertEqual(set(offer), set(kept) | {'darling_head', 'series'})
        with self.assertRaisesRegex(cp.Refused, 'already has'):
            self.record(self.written)

    def test_a_failed_gate_writes_no_offer(self) -> None:
        def failed(*a: object, **k: object) -> dict:
            raise cp.core_record.GateFailed('a guest probe failed')
        with self.assertRaisesRegex(cp.Refused, 'no record written'):
            self.record(failed)
        self.assertFalse((self.out / 'SOURCE-OFFER.json').exists())

    def test_make_kit412_s_legal_step_takes_the_offer_from_this_core_folder(self) -> None:
        legal = kit_legal_loop()
        with self.assertRaisesRegex(SystemExit, 'SOURCE-OFFER.json is missing'):
            legal(REPO / 'canon/stack', self.out)   # before record: the step the contributor's build stopped at
        self.record(self.written)
        put = legal(REPO / 'canon/stack', self.out)
        self.assertEqual(put['stack/SOURCE-OFFER.json'], self.out / 'SOURCE-OFFER.json')
        self.assertEqual(set(put), {'LICENSE', 'THIRD-PARTY-NOTICES', 'stack/SOURCE-OFFER.json'})


if __name__ == '__main__':
    unittest.main()
