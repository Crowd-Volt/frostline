"""canon/darling/core_public.py: the series order (core.json's seed in its order, then the rest in name order, an entry that maps
to no file or to two refused), the series applied one commit per file under a caller's hostile GIT_ variables with a patch
that does not apply named, the libsystem_kernel relink line rewritten (and refused when it is not the link it knows), and
the parity report's load-command and export comparison. The CMake builds and the relink itself are a lab run
(BOOTSTRAP-public.md section 2 step 4)."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import tempfile
import unittest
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
        name = next(iter(cp.SUPERSEDED))
        for n in ('0001-D01-first.patch', name, '0300-D300-later.patch'):
            self.write(n)
        self.seed('D01: first')
        seed, added = cp.series_order(self.core, self.series)
        self.assertEqual([p.name for p in added], ['0300-D300-later.patch'])
        (self.series / name).unlink()
        with self.assertRaisesRegex(cp.Refused, 'superseded series file is gone'):
            cp.series_order(self.core, self.series)

    def test_the_tree_s_own_series_maps_one_to_one(self) -> None:
        seed, added = cp.series_order()
        self.assertEqual(len(seed), len(json.loads(cp.CORE_JSON.read_text())['darling_tree']['series']))
        self.assertEqual(len(seed) + len(added) + len(cp.SUPERSEDED), len(list(cp.SERIES.glob('*.patch'))))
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
            rec = cp.apply_series(g, self.tmp / 'repo', self.core, self.series, {})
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

    def test_a_file_that_does_not_apply_is_named(self) -> None:
        g = self.gate()
        self.write('0001-D01-to-b.patch', patch_file(1, 'D01: to b', 'src/f.txt', 'a', 'b'))
        self.write('0002-D02-wrong.patch', patch_file(2, 'D02: wrong', 'src/f.txt', 'zzz', 'q'))
        self.seed('D01: to b')
        with self.assertRaisesRegex(cp.Refused, r'series file 2/2 0002-D02-wrong.patch does not apply'):
            cp.apply_series(g, self.tmp / 'repo', self.core, self.series, {})

    def test_an_existing_folder_is_refused(self) -> None:
        (self.tmp / 'repo').mkdir()
        self.seed()
        with self.assertRaisesRegex(cp.Refused, 'exists'):
            cp.apply_series(self.gate(), self.tmp / 'repo', self.core, self.series, {})


LINE = ('cd /b && : && /tc/clang -fPIC -nostdlib -Wl,-dylib_install_name,/usr/lib/system/libsystem_kernel.dylib '
        '-Wl,-U,_os_unfair_lock_lock -Wl,-U,_os_unfair_lock_unlock -Wl,-U,_calloc -arch arm64 '
        "-o src/external/xnu/darling/src/libsystem_kernel/libsystem_kernel.dylib @CMakeFiles/k.rsp 'a b.o' && :")


class Relink(unittest.TestCase):
    def test_the_binds_go_and_the_link_root_comes_in(self) -> None:
        cmd = cp.relink_command(LINE, '/out/k.dylib', '/rt', '/b')
        self.assertEqual(cmd[0], '/tc/clang')
        for u in cp.UNBOUND:
            self.assertNotIn(u, cmd)
        self.assertEqual(cmd[cmd.index('-o') + 1], '/out/k.dylib')
        self.assertIn('a b.o', cmd)   # quoting survives
        self.assertEqual(cmd[-3:], ['-Wl,-syslibroot,/rt', '/b/' + cp.PLATFORM, '/rt/usr/lib/libSystem.B.dylib'])

    def test_a_link_without_the_binds_is_refused(self) -> None:
        with self.assertRaisesRegex(cp.Refused, '-Wl,-U,_calloc'):
            cp.relink_command(LINE.replace(' -Wl,-U,_calloc', ''), '/o', '/rt', '/b')

    def test_a_line_that_links_something_else_is_refused(self) -> None:
        with self.assertRaisesRegex(cp.Refused, '0 link commands'):
            cp.relink_command(LINE.replace('libsystem_kernel.dylib @', 'other.dylib @'), '/o', '/rt', '/b')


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


class SeriesAt(Fixture):
    """--series-at: the series and core.json come from one commit, not this checkout (MEASURED 12-12: main's series, with D314
    re-landed after alpha-4.38.36, made a core that alpha-4.38.36 refused every app with), with the build-only files laid over."""

    BUILD_ONLY = {'0324-D345-build-only.patch': 'the public CMake build only'}

    def commit(self, repo: Path, files: dict[str, str], msg: str) -> str:
        for rel, text in files.items():
            (repo / rel).parent.mkdir(parents=True, exist_ok=True)
            (repo / rel).write_text(text)
        subprocess.run(['git', 'add', '-A'], cwd=repo, check=True, env=cp.env())
        subprocess.run(['git', 'commit', '-q', '-m', msg], cwd=repo, check=True, env=cp.env())
        return subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=repo, check=True, env=cp.env(), capture_output=True,
                              text=True).stdout.strip()

    def setUp(self) -> None:
        super().setUp()
        self.repo = self.tmp / 'repo'
        self.repo.mkdir()
        subprocess.run(['git', 'init', '-q', str(self.repo)], check=True, env=cp.env())
        core = json.dumps({'darling_tree': {'series': ['D01: first']}})
        self.sealed = self.commit(self.repo, {'canon/darling/series/0001-D01-first.patch': 'one',
                                              'canon/stack/core.json': core}, 'sealed')
        self.main = self.commit(self.repo, {'canon/darling/series/0294-D314-after-the-seal.patch': 'later'}, 'main')
        self.write('0324-D345-build-only.patch', 'build only')   # this checkout's series

    def at(self, ref: str, name: str = 'at') -> dict:
        return cp.series_at(ref, self.tmp / name, self.repo, self.series, self.BUILD_ONLY)

    def test_the_commit_s_series_and_core_json_with_the_build_only_files_whatever_the_caller_s_git_env(self) -> None:
        with mock.patch.dict(os.environ, HOSTILE):
            at = self.at(self.sealed[:12])
        self.assertEqual(at['commit'], self.sealed)
        self.assertEqual(sorted(p.name for p in at['series'].iterdir()), ['0001-D01-first.patch', '0324-D345-build-only.patch'])
        seed, added = cp.series_order(at['core_json'], at['series'], {})
        self.assertEqual([p.name for p in seed + added], ['0001-D01-first.patch', '0324-D345-build-only.patch'])
        self.assertIn('0294-D314-after-the-seal.patch', [p.name for p in self.at(self.main, 'at-main')['series'].iterdir()])

    def test_a_stale_build_only_rule_a_missing_file_and_a_bad_ref_are_refused(self) -> None:
        has = self.commit(self.repo, {'canon/darling/series/0324-D345-build-only.patch': 'build only'}, 'sealed with it')
        with self.assertRaisesRegex(cp.Refused, 'already has build-only series file.*0324-D345-build-only.patch: drop them'):
            self.at(has)
        (self.series / '0324-D345-build-only.patch').unlink()
        with self.assertRaisesRegex(cp.Refused, 'build-only series file 0324-D345-build-only.patch is not in'):
            self.at(self.sealed, 'at2')
        with self.assertRaisesRegex(cp.Refused, '--series-at nosuch is not a commit'):
            self.at('nosuch', 'at3')

    def test_the_default_is_sealed_json_s_main(self) -> None:
        good = self.tmp / 'SEALED-good.json'   # the canary's own record is private: the public tree has none
        good.write_text(json.dumps({'release': '4.38.36', 'main': 'a' * 40}))
        self.assertEqual(cp.sealed_release(good)['main'], 'a' * 40)
        bad = self.tmp / 'SEALED.json'
        bad.write_text(json.dumps({'release': '4.38.36', 'main': '688d1fa77'}))
        with self.assertRaisesRegex(cp.Refused, 'names no release and full main commit'):
            cp.sealed_release(bad)


class KitMatches(Fixture):
    """parity refuses a kit that was not sealed from the commit the core's series was read at, naming both."""

    MAIN = 'a' * 40

    def setUp(self) -> None:
        super().setUp()
        self.out, self.kit = self.tmp / 'out', self.tmp / 'kit'
        self.out.mkdir()
        (self.kit / 'stack').mkdir(parents=True)
        (self.kit / 'core').mkdir()
        self.sealed = self.tmp / 'SEALED.json'
        self.sealed.write_text(json.dumps({'release': '4.38.36', 'main': self.MAIN, 'kit': '7c018091802c'}))

    def case(self, release: str, series_at: str) -> str:
        (self.kit / 'stack/KIT-VERSION.json').write_text(json.dumps({'release': release}))
        (self.out / 'compose.json').write_text(json.dumps({'series_at': series_at}))
        return cp.kit_matches(self.out, self.kit / 'core', self.sealed)

    def test_the_sealed_kit_and_its_commit_match(self) -> None:
        self.assertEqual(self.case('canon4.38.36', self.MAIN), 'canon4.38.36')

    def test_a_series_at_another_commit_is_refused_naming_both(self) -> None:
        with self.assertRaisesRegex(cp.Refused, 'is canon4.38.36, sealed from aaaaaaaaaaaa; this core.s series is at '
                                                'bbbbbbbbbbbb: compose again with --series-at aaaaaaaaaaaa'):
            self.case('canon4.38.36', 'b' * 40)

    def test_a_kit_sealed_json_does_not_name_is_refused(self) -> None:
        with self.assertRaisesRegex(cp.Refused, 'is canon4.38.35; SEALED.json names 4.38.36 .aaaaaaaaaaaa.'):
            self.case('canon4.38.35', self.MAIN)
        (self.kit / 'stack/KIT-VERSION.json').unlink()
        with self.assertRaisesRegex(cp.Refused, 'has no stack/KIT-VERSION.json release'):
            cp.kit_matches(self.out, self.kit / 'core', self.sealed)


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


if __name__ == '__main__':
    unittest.main()
