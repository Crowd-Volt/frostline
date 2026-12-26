"""Metadata-only regressions. No Apple binary inputs or device execution."""
import hashlib
import json
import mmap
import multiprocessing
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

import dyld_cache as cache
import verdicts

FIXTURES = Path(__file__).with_name('fixtures') / 'cache-trie'


def signed_file(path, address, size, original):
    """One RO mapping with both mapping tables and an ad-hoc SHA256 CD."""
    b = bytearray(size)
    struct.pack_into('<II', b, 16, 0x200, 1)
    struct.pack_into('<QQQII', b, 0x200, address, size, 0, 1, 1)
    struct.pack_into('<II', b, 0x138, 0x300, 1)
    struct.pack_into('<QQQQQQII', b, 0x300, address, size, 0, 0, 0, 0, 1, 1)
    struct.pack_into('<QQQ', b, 0xe0, 0x180000000, 0x200000000, 0)
    b[4096:4096 + len(original)] = original
    cd = bytearray(88 + size // 4096 * 32)
    struct.pack_into('>9I4B', cd, 0, 0xfade0c02, len(cd), 0x20400, 2, 88, 80, 0, size // 4096, size, 32, 2, 0, 12)
    sig = struct.pack('>5I', 0xfade0cc0, 20 + len(cd), 1, 0, 20) + cd
    sig += bytes((-len(sig)) % 16384)
    struct.pack_into('<QQ', b, 40, size, len(sig))
    path.write_bytes(b + sig)
    with path.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
        cache._refresh_code_directory(mm, set(range(size // 4096)))


def check_signature(test, path):
    b = path.read_bytes()
    cs, n = struct.unpack_from('<QQ', b, 40)
    cd = cs + struct.unpack_from('>I', b, cs + 16)[0]
    hashes = struct.unpack_from('>I', b, cd + 16)[0]
    count, limit = struct.unpack_from('>II', b, cd + 28)
    test.assertEqual(limit, cs)
    test.assertEqual(count, (cs + 4095) // 4096)
    for i in range(count):
        test.assertEqual(b[cd + hashes + i * 32:cd + hashes + (i + 1) * 32],
                         hashlib.sha256(b[i * 4096:min(cs, (i + 1) * 4096)]).digest())


# These replay a captured cache layout with sparse files at its real sizes (MEASURED 3.41 and 3.25 GB logical, under 1 MB
# allocated). pr_check's scratch budget counts logical size (cap 1 GB, sampled every 2 s), so under it they stop the whole check
# whenever a sample lands while the files exist (MEASURED 2026-11-26 on the check pool: 3.0 GB > 1.0 GB).
FULL_SIZE = unittest.skipIf('FROSTLINE_PR_CHECK_BASE' in os.environ,
                            "3 GB sparse files are over pr_check's scratch budget: run this file without pr_check")


class TrieAllocation(unittest.TestCase):
    def test_signature_containers_refuse_authenticated_or_nonempty_content(self):
        self.small()
        original = self.main.read_bytes()
        cs = struct.unpack_from('<Q', original, 40)[0]
        end = struct.unpack_from('>I', original, cs + 4)[0]
        cd = original[cs + 20:cs + end]
        for kind, extra in (
                (65536, struct.pack('>II', 0xfade0b01, 9) + b'x'),
                (2, struct.pack('>III', 0xfade0c01, 12, 1)),
                (3, struct.pack('>II', 0xfade0b01, 8))):
            with self.subTest(kind=kind, blob=extra):
                sig = (struct.pack('>7I', 0xfade0cc0, 28 + len(cd) + len(extra),
                                   2, 0, 28, kind, 28 + len(cd)) + cd + extra)
                sig += bytes((-len(sig)) % 16384)
                b = bytearray(original[:cs] + sig)
                struct.pack_into('<QQ', b, 40, cs, len(sig))
                with self.assertRaisesRegex(ValueError, 'only ad-hoc'):
                    cache._expanded_signature(b, cs + 16384)

    def test_real_builder_empty_signature_containers(self):
        for usable in (0, 16384):
            with self.subTest(usable=usable):
                self.small(usable=usable)
                for path in (self.main, self.sub):
                    b = bytearray(path.read_bytes())
                    cs, _ = struct.unpack_from('<QQ', b, 40)
                    old_length = struct.unpack_from('>I', b, cs + 4)[0]
                    cd = b[cs + 20:cs + old_length]
                    requirements = struct.pack('>III', 0xfade0c01, 12, 0)
                    cms = struct.pack('>II', 0xfade0b01, 8)
                    sig = (struct.pack('>9I', 0xfade0cc0, 36 + len(cd) + 20, 3,
                                       0, 36, 2, 36 + len(cd), 65536, 48 + len(cd))
                           + cd + requirements + cms)
                    sig += bytes((-len(sig)) % 16384)
                    struct.pack_into('<QQ', b, 40, cs, len(sig))
                    path.write_bytes(b[:cs] + sig)
                    with path.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
                        cache._refresh_code_directory(mm, {0})
                cache._add_aliases(self.root, [('/alias', '/image')], self.map)
                self.assertEqual(cache._trie_names(self.root), {'/image', '/alias'})
                check_signature(self, self.main)
                check_signature(self, self.sub)
                b = self.sub.read_bytes()
                cs = struct.unpack_from('<Q', b, 40)[0]
                self.assertEqual(struct.unpack_from('>I', b, cs + 8)[0], 3)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.main = self.root / cache.BASE
        self.sub = self.root / (cache.BASE + '.01')
        self.map = self.root / 'cache.map'

    def small(self, entries=None, usable=0):
        entries = entries or {'/image': 7}
        original = cache._trie_build(entries)
        signed_file(self.main, 0x180000000, 16384 + usable, b'')
        signed_file(self.sub, 0x280000000, 16384, original)
        with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            struct.pack_into('<QQ', mm, 0x108, 0x280001000, len(original))
            mm[12287] = 1
            cache._refresh_code_directory(mm, {0, 2})
        self.map.write_text('__TEXT 0x180000000 -> 0x180003000\n')
        return entries

    @FULL_SIZE
    def test_lab4_captured_geometry(self):
        capture = json.loads((FIXTURES / 'lab4.json').read_text())
        original = cache._trie_build(capture['original'])
        final = dict(capture['original'])
        added = []
        for alias, name in capture['aliases']:
            if alias not in final and name in final:
                final[alias] = final[name]
                added.append([alias, name])
        self.assertEqual((len(final), len(added), len(cache._trie_build(final))), (2977, 90, 132799))
        layout = capture['layout']
        self.assertEqual(max(r['usable_bytes'] for r in layout['main_readonly_maps'] if not r['image_overlap']), 114688)
        for record in layout['files']:
            p = self.root / record['name']
            with p.open('w+b') as f:
                f.truncate(record['bytes'])
                with mmap.mmap(f.fileno(), 0) as mm:
                    struct.pack_into('<II', mm, 16, 0x200, len(record['mappings']))
                    for i, row in enumerate(record['mappings']):
                        struct.pack_into('<QQQII', mm, 0x200 + i * 32, *row)
                    struct.pack_into('<QQQ', mm, 0xe0, 0x180000000, 0x100000000, 0)
                    if p == self.main:
                        struct.pack_into('<QQ', mm, 0x108, layout['trie_address'], len(original))
                        for row in layout['main_readonly_maps']:
                            at = row['offset'] + row['size'] - row['trailing_zero_bytes'] - 1
                            mm[at] = 1
                    else:
                        mm[378863616:378863616 + len(original)] = original
        # Unsigned replay: truncate unallocated signature bytes to the mapped end.
        with self.sub.open('r+b') as f:
            f.truncate(378863616 + 192937984)
        overlaps = layout['main_readonly_maps'][-1]
        self.map.write_text('__LINKEDIT %#x -> %#x\n' % (overlaps['address'], overlaps['address'] + overlaps['size']))
        self.assertEqual(cache._add_aliases(self.root, capture['aliases'], self.map), added)
        self.assertEqual(cache._trie_names(self.root), set(final))
        with self.main.open('rb') as f:
            f.seek(0x108)
            address, size = struct.unpack('<QQ', f.read(16))
        self.assertEqual((address, size), (9790668800 + 192937984, 132799))

    def test_growth_rehashes_both_files_and_preserves_identity(self):
        self.small()
        before = self.sub.read_bytes()
        cache._add_aliases(self.root, [('/alias', '/image')], self.map)
        self.assertEqual(self.sub.read_bytes()[88:104], before[88:104])
        self.assertEqual(cache._trie_names(self.root), {'/image', '/alias'})
        check_signature(self, self.main)
        check_signature(self, self.sub)
        b = self.sub.read_bytes()
        self.assertEqual(struct.unpack_from('<Q', b, 0x208), struct.unpack_from('<Q', b, 0x308))

    def test_growth_rehashes_mapping_table_pages(self):
        # The size field at 0x2ffc crosses a 4 KiB boundary.
        for table_offset in (0x2000, 0x2ff4):
            with self.subTest(table_offset=table_offset):
                self.small()
                with self.sub.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
                    mm[table_offset:table_offset + 56] = mm[0x300:0x338]
                    mm[0x300:0x338] = bytes(56)
                    struct.pack_into('<I', mm, 0x138, table_offset)
                    cache._refresh_code_directory(mm, set(range(4)))
                check_signature(self, self.sub)
                cache._add_aliases(self.root, [('/alias', '/image')], self.map)
                check_signature(self, self.main)
                check_signature(self, self.sub)
                b = self.sub.read_bytes()
                self.assertEqual(struct.unpack_from('<Q', b, 0x208)[0], 32768)
                self.assertEqual(struct.unpack_from('<Q', b, table_offset + 8)[0], 32768)

    def test_metadata_and_image_overlap_skip_zero_tail(self):
        for overlap in ('metadata', 'image'):
            self.small(usable=16384)
            if overlap == 'metadata':
                with self.main.open('r+b') as f:
                    f.seek(0x90)
                    f.write(struct.pack('<QQ', 0x180004000, 16384))
            else:
                self.map.write_text('__TEXT 0x180000000 -> 0x180008000\n')
            before = self.main.read_bytes()[16384:32768]
            cache._add_aliases(self.root, [('/alias', '/image')], self.map)
            self.assertEqual(self.main.read_bytes()[16384:32768], before)
            self.assertGreater(len(self.sub.read_bytes()), 32768)

    def test_unsupported_signature_refused_before_subcache_write(self):
        self.small()
        with self.main.open('r+b') as f:
            cs = struct.unpack_from('<Q', self.main.read_bytes(), 40)[0]
            f.seek(cs + 20 + 12)
            f.write(struct.pack('>I', 0))  # not ad-hoc
        before = [p.read_bytes() for p in (self.main, self.sub)]
        with self.assertRaisesRegex(ValueError, 'unsupported cache CodeDirectory'):
            cache._add_aliases(self.root, [('/alias', '/image')], self.map)
        self.assertEqual(before, [p.read_bytes() for p in (self.main, self.sub)])

    def test_generation_receipt_hashes_grown_files_before_publication(self):
        self.small()
        originals = {p.name: p.read_bytes() for p in (self.main, self.sub, self.map)}
        prefix = self.root / 'prefix'
        for rel in cache.HOST_REL:
            p = prefix / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b'host fixture')
        sha = lambda p: hashlib.sha256(Path(p).read_bytes()).hexdigest()
        gen = {'host': {n: sha(prefix / rel) for n, rel in zip(cache.HOST, cache.HOST_REL)}}
        leases = []
        self.addCleanup(cache.store_carry.release, leases)
        def inputs(view, destination, *_):
            destination.mkdir()
            return {'/image': (1, 2, 3)}, [('/alias', '/image')], {}
        def builder(cmd, *args):
            out = Path(cmd[cmd.index('-cache_dir') + 1].removeprefix(cache.SYSTEM_ROOT))
            for name, data in originals.items():
                (out / (cache.BASE + '.map' if name == 'cache.map' else name)).write_bytes(data)
            return 0, 0
        with patch.object(cache, '_input_tree', side_effect=inputs), \
             patch.object(cache, '_capped', side_effect=builder), \
             patch.object(cache, 'link_host'), patch.object(cache, '_rebind', return_value=0), \
             patch.object(cache, '_identity', return_value=(1, 2, 3)), \
             patch.object(cache, 'image_table', return_value=[]), \
             patch.object(cache, 'identity_problems', return_value=([], 0, 0)):
            result = cache.generate(self.root / 'generations', gen, sha, lambda *a: None, [],
                                    prefix, self.root / 'view', self.root / 'tools',
                                    'not-executed', {}, self.root / 'log', lease_fds=leases)
        self.assertEqual(len(leases), 1)   # the build's own lock is off what it published: a launch leases it at once
        published = Path(result['directory'])
        receipt = json.loads((published / 'receipt.json').read_text())
        self.assertEqual(receipt['aliases'], [['/alias', '/image']])
        self.assertFalse(list(published.parent.glob('*.staging-*')))
        for row in receipt['files']:
            p = published / row['name']
            self.assertEqual(row['sha256'], sha(p))
            self.assertEqual(row['bytes'], p.stat().st_size)
            self.assertEqual(p.stat().st_mode & 0o222, 0)
            check_signature(self, p)
        self.assertGreater((published / self.sub.name).stat().st_size, len(originals[self.sub.name]))

    def test_single_file_growth(self):
        self.small()
        self.sub.unlink()
        original = cache._trie_build({'/image': 7})
        with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            mm[4096:4096 + len(original)] = original
            struct.pack_into('<QQ', mm, 0x108, 0x180001000, len(original))
            cache._refresh_code_directory(mm, {0, 1})
        cache._add_aliases(self.root, [('/alias', '/image')], self.map)
        self.assertEqual(cache._trie_names(self.root), {'/image', '/alias'})
        check_signature(self, self.main)

    def test_growth_reduces_slide_to_keep_reserved_region_bounds(self):
        self.small()
        with self.main.open('r+b') as f:
            f.seek(0xe8)
            f.write(struct.pack('<QQ', 0x10000c000, 32768))
        cache._add_aliases(self.root, [('/alias', '/image')], self.map)
        self.assertEqual(struct.unpack_from('<Q', self.main.read_bytes(), 0xf0)[0], 16384)
        check_signature(self, self.main)

    @FULL_SIZE
    def test_measured_main_staging_mapping_shape(self):
        # Exact fresh staging geometry captured before failure cleanup. Sparse,
        # unsigned files reproduce mapping policy; signed tests cover hashing.
        f = json.loads((FIXTURES / 'main-staging.json').read_text())
        for record in f['files']:
            path = self.root / record['name']
            with path.open('w+b') as stream:
                stream.truncate(record['mapped_bytes'])
                with mmap.mmap(stream.fileno(), 0) as mm:
                    mm[:16] = b'dyld_v1   arm64\0'
                    struct.pack_into('<II', mm, 16, 0x228, len(record['mappings']))
                    struct.pack_into('<II', mm, 0x138, 0x400, len(record['mappings']))
                    struct.pack_into('<II', mm, 0xd8, 7, 5888)
                    struct.pack_into('<QQQ', mm, 0xe0, *record['region'])
                    for i, row in enumerate(record['mappings']):
                        struct.pack_into('<QQQII', mm, 0x228 + i * 32, *row[:3], *row[-2:])
                        struct.pack_into('<QQQQQQII', mm, 0x400 + i * 56, *row)
                    if path == self.main:
                        struct.pack_into('<QQ', mm, 0x1f0, *f['dynamic'])
        with self.main.open('r+b') as stream, mmap.mmap(stream.fileno(), 0) as mm:
            cache._grow_alias_trie(self.root, mm, bytes(f['trie_bytes']), [])
            self.assertEqual(struct.unpack_from('<Q', mm, 0xe8)[0], f['capacity'] + f['growth'])
            self.assertEqual(struct.unpack_from('<QQ', mm, 0x108), (f['terminal_end'], f['trie_bytes']))
            self.assertEqual(struct.unpack_from('<QQ', mm, 0x1f0), (f['dynamic'][0] + f['growth'], 16384))
        self.assertEqual(self.sub.stat().st_size, f['files'][1]['mapped_bytes'] + f['growth'])

    def simulator_extent(self, end=9826222080):
        self.small()
        base = 0x180000000
        with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            mm[:16] = b'dyld_v1   arm64\0'
            struct.pack_into('<II', mm, 0xd8, 7, 1 << 9)
            struct.pack_into('<QQQ', mm, 0xe0, base, end - base + 16384, 0)
            struct.pack_into('<QQ', mm, 0x1f0, end - base, 16384)
            struct.pack_into('<Q', mm, 0x108, end - 16384 + 4096)
            cache._refresh_code_directory(mm, {0})
        with self.sub.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            for at in (0x200, 0x300):
                struct.pack_into('<Q', mm, at, end - 16384)
            cache._refresh_code_directory(mm, {0})

    def test_simulator_exact_extent_allocates_and_rehashes(self):
        # Main measured stock terminal end, not artificial reserve slack.
        self.simulator_extent()
        cache._add_aliases(self.root, [('/alias', '/image')], self.map)
        b = self.main.read_bytes()
        self.assertEqual(struct.unpack_from('<Q', b, 0xe8)[0], 3383787520 + 16384)
        self.assertEqual(struct.unpack_from('<QQ', b, 0x108), (9826222080, len(cache._trie_build({'/image': 7, '/alias': 7}))))
        self.assertEqual(struct.unpack_from('<QQ', b, 0x1f0), (3383771136 + 16384, 16384))
        self.assertEqual(cache._trie_names(self.root), {'/image', '/alias'})
        for p in (self.main, self.sub):
            check_signature(self, p)

    def test_simulator_extent_refusals_are_unchanged(self):
        for case in ('platform', 'flag', 'slide', 'limit', 'overlap', 'bounds', 'signature', 'dynamic-size', 'dynamic-offset', 'dynamic-overlap', 'dynamic-destination'):
            with self.subTest(case=case):
                self.simulator_extent(0x260000000 if case == 'limit' else 9826222080)
                with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
                    if case == 'platform': struct.pack_into('<I', mm, 0xd8, 2)
                    if case == 'flag': struct.pack_into('<I', mm, 0xdc, 0)
                    if case == 'slide': struct.pack_into('<Q', mm, 0xf0, 16384)
                    if case == 'bounds': struct.pack_into('<Q', mm, 0xe8, 16384)
                    if case == 'dynamic-size': struct.pack_into('<Q', mm, 0x1f8, 32768)
                    if case == 'dynamic-offset': struct.pack_into('<Q', mm, 0x1f0, 3383771136 - 16384)
                    if case in ('dynamic-overlap', 'dynamic-destination'):
                        at = 9826222080 + (16384 if case == 'dynamic-destination' else 0)
                        struct.pack_into('<QQ', mm, 0x90, at, 16384)
                    if case == 'overlap':
                        struct.pack_into('<Q', mm, 0x208, 3383787520)
                    if case == 'signature':
                        cs = struct.unpack_from('<Q', mm, 40)[0]
                        struct.pack_into('>I', mm, cs + 20 + 12, 0)
                before = [p.read_bytes() for p in (self.main, self.sub)]
                with self.assertRaises(ValueError):
                    cache._add_aliases(self.root, [('/alias', '/image')], self.map)
                self.assertEqual(before, [p.read_bytes() for p in (self.main, self.sub)])

    def test_no_aliases_changes_no_bytes(self):
        self.small()
        before = [p.read_bytes() for p in (self.main, self.sub)]
        self.assertEqual(cache._add_aliases(self.root, [], self.map), [])
        self.assertEqual(before, [p.read_bytes() for p in (self.main, self.sub)])

    def test_huge_alias_count(self):
        self.small()
        aliases = [('/aliases/%05d' % i, '/image') for i in range(10000)]
        self.assertEqual(len(cache._add_aliases(self.root, aliases, self.map)), 10000)
        self.assertEqual(len(cache._trie_names(self.root)), 10001)
        check_signature(self, self.sub)

    def test_shared_subcache_refused_without_mutation(self):
        self.small()
        os.link(self.sub, self.root / 'shared')
        before = [p.read_bytes() for p in (self.main, self.sub)]
        with self.assertRaisesRegex(ValueError, 'shared or unowned'):
            cache._add_aliases(self.root, [('/alias', '/image')], self.map)
        self.assertEqual(before, [p.read_bytes() for p in (self.main, self.sub)])

    def test_reserved_region_boundary_refused(self):
        self.small()
        with self.main.open('r+b') as f:
            f.seek(0xe8)
            f.write(struct.pack('<Q', 0x100004000))
        with self.assertRaisesRegex(ValueError, 'unsafe final'):
            cache._add_aliases(self.root, [('/alias', '/image')], self.map)

    def test_main_passing_capacity_and_exact_fit_preserve_old_bytes(self):
        layout = json.loads((FIXTURES / 'main-layout.json').read_text())
        self.assertEqual((layout['rebuilt_trie_bytes'], layout['main_readonly_maps'][2]['usable_bytes']), (74689, 118784))
        for capacity, final_size in ((118784, 74689), (77824, 77824)):
            with self.sub.open('wb'):
                pass
            # Match the measured final size exactly without needing main-lab path names.
            entries = {'/image': 7}
            alias = '/' + 'a' * 74669
            while len(cache._trie_build(dict(entries, **{alias: 7}))) != final_size:
                n = len(cache._trie_build(dict(entries, **{alias: 7})))
                alias = '/' + 'a' * (len(alias) - 1 + final_size - n)
            self.small(entries, usable=capacity)
            before = self.main.read_bytes()
            sub_before = self.sub.read_bytes()
            data = cache._trie_build(dict(entries, **{alias: 7}))
            expected = bytearray(before)
            expected[16384:16384 + len(data)] = data
            struct.pack_into('<QQ', expected, 0x108, 0x180004000, len(data))
            cache._refresh_code_directory(expected, {0} | set(range(4, (16384 + len(data) + 4095) // 4096)))
            cache._add_aliases(self.root, [(alias, '/image')], self.map)
            self.assertEqual(self.main.read_bytes(), expected)
            self.assertEqual(self.sub.read_bytes(), sub_before)
            check_signature(self, self.main)


class RelocateTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.view = self.root / 'view'
        self.view.mkdir(mode=0o700)
        self.image = self.view / 'usr/lib/image'
        (self.view / 'usr/lib').mkdir(parents=True)
        (self.view / 'usr/lib/dyld_sim').touch()
        self.image.write_bytes(b'original')
        self.view.joinpath('usr/lib/alias').symlink_to('image')
        self.gen = {'host': {}}
        for name in cache.HOST:
            self.gen['host'][name] = cache.hashlib.sha256(name.encode()).hexdigest()
        self.directory = self.root / cache.key(self.gen)
        self.directory.mkdir(mode=0o700)
        (self.directory / 'host').mkdir(mode=0o700)
        for name in cache.HOST:
            p = self.directory / 'host' / name
            p.write_text(name)
            p.chmod(0o444)
        self.main = self.directory / cache.BASE
        names = ['/usr/lib/image'] + ['/' + p for p in cache.HOST_REL]
        signed_file(self.main, 0x180000000, 16384, cache._trie_build({'/usr/lib/image': 0, '/usr/lib/alias': 0}))
        with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            mm[:16] = b'dyld_v1   arm64\x00'
            struct.pack_into('<II', mm, 0xd8, 7, 0x300)
            struct.pack_into('<QQ', mm, 0x108, 0x180001000, len(cache._trie_build({'/usr/lib/image': 0, '/usr/lib/alias': 0})))
            struct.pack_into('<II', mm, 0x1c0, 0x800, len(names))
            offset = 0x900
            for i, name in enumerate(names):
                encoded = name.encode() + b'\0'
                struct.pack_into('<QQQII', mm, 0x800 + i * 32, 0, 2, i + 2, offset, 0)
                mm[offset:offset + len(encoded)] = encoded
                offset += len(encoded)
            cache._refresh_code_directory(mm, {0})
        self.main.chmod(0o444)
        self.sub = self.directory / (cache.BASE + '.01')
        self.sub.write_bytes(b'subcache fixture')
        self.sub.chmod(0o444)
        files = [{'name': path.name, 'bytes': path.stat().st_size, 'sha256': cache._file_sha256(path)}
                 for path in (self.main, self.sub)]
        s = self.image.stat()
        self.receipt = self.directory / 'receipt.json'
        self.receipt.write_text(json.dumps({
            'kind': 'frostline-derived-dyld-cache', 'generation': self.gen,
            'files': files,
            'images': len(names), 'aliases': [['/usr/lib/alias', '/usr/lib/image']],
            'identities': {'/usr/lib/image': [s.st_dev + 1, 2, s.st_size, s.st_mtime_ns, s.st_ctime_ns]},
            'digests': {'/usr/lib/image': cache._file_sha256(self.image)},
        }))
        self.receipt.chmod(0o444)

    def admit(self, **kw):
        return cache.admit(self.root, self.gen, cache._file_sha256, verdicts.protected, [], self.view, **kw)

    def test_relocates_and_readmits_under_same_key(self):
        sub_inode = self.sub.stat().st_ino
        with self.main.open('rb') as old:
            inode = self.main.stat().st_ino
            self.assertEqual(self.admit()['key'], self.directory.name)
            self.assertNotEqual(self.main.stat().st_ino, inode)
            self.assertNotEqual(old.read(), self.main.read_bytes())
        self.assertEqual(self.admit(read_only=True)['matched'], len(cache.HOST) + 1)
        check_signature(self, self.main)
        self.assertEqual(self.sub.stat().st_ino, sub_inode)

    def test_missing_tracked_image_after_host_inode_change_requires_rebuild(self):
        self.admit()
        self.image.unlink()
        host = self.directory / 'host' / cache.HOST[0]
        original = host.stat()
        replacement = host.with_name('replacement')
        replacement.write_bytes(host.read_bytes())
        replacement.chmod(0o444)
        replacement.replace(host)
        self.assertNotEqual(original.st_ino, host.stat().st_ino)
        with self.assertRaisesRegex(cache.RebuildRequired, 'cached image left the view') as refused:
            self.admit()
        self.assertIsNotNone(cache.withdraw(self.root, self.directory.name, refused.exception))
        self.assertFalse(self.directory.exists())

    def test_reseal_retention_keeps_other_devices_admitted_generation(self):
        self.admit()
        os.utime(self.directory, (1, 1))
        for digit in ('1', '2'):
            (self.root / (digit * 64)).mkdir()
        ctx = multiprocessing.get_context('fork')
        admitted, link, linked, teardown = (ctx.Event() for _ in range(4))
        prefix = self.root / 'device-a'
        for rel in cache.HOST_REL:
            target = prefix / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(target.name)

        def device_a():
            leases = []
            try:
                result = self.admit(lease_fds=leases)
                admitted.set()
                if not link.wait(10):
                    raise TimeoutError('reseal did not finish')
                cache.link_host(prefix, result['directory'])
                for rel in cache.HOST_REL:
                    target = os.readlink(prefix / rel).removeprefix(cache.SYSTEM_ROOT)
                    self.assertEqual(Path(target).read_text(), Path(rel).name)
                linked.set()
                if not teardown.wait(10):
                    raise TimeoutError('device A teardown not signalled')
            finally:
                for fd in leases:
                    os.close(fd)

        def device_b():
            self.assertEqual(self.carry()[1]['state'], 'relocated')

        first = ctx.Process(target=device_a)
        second = ctx.Process(target=device_b)
        try:
            first.start()
            self.assertTrue(admitted.wait(10))
            second.start()
            second.join(10)
            self.assertEqual(second.exitcode, 0)
            link.set()
            self.assertTrue(linked.wait(10))
            self.assertTrue(self.directory.is_dir())
            teardown.set()
            first.join(10)
            self.assertEqual(first.exitcode, 0)
            self.assertIn(self.directory.name, cache.prune(self.root, '1' * 64))
        finally:
            link.set()
            teardown.set()
            for proc in (first, second):
                if proc.is_alive():
                    proc.terminate()
                    proc.join()

    def test_a_read_only_hit_is_not_blocked_by_a_carry_check(self):   # xct-dyld-cache-2 (F1): before, CacheBusy
        self.admit()
        ctx = multiprocessing.get_context('fork')
        verifying, resume = ctx.Event(), ctx.Event()

        def slow_carry():
            def pause(*_args, **_kwargs):
                verifying.set()
                if not resume.wait(10):
                    raise TimeoutError('verification did not resume')
                raise OSError('injected temporary read error')

            with patch.object(cache, '_verify_cache_files', side_effect=pause):
                with self.assertRaisesRegex(ValueError, 'temporary read error'):
                    self.carry()

        writer = ctx.Process(target=slow_carry)
        try:
            writer.start()
            self.assertTrue(verifying.wait(10))
            self.assertEqual(self.admit(read_only=True)['key'], self.directory.name)
            self.assertTrue(writer.is_alive())
        finally:
            resume.set()
            writer.join(10)
            if writer.is_alive():
                writer.terminate()
                writer.join()
        self.assertEqual(writer.exitcode, 0)
        self.assertEqual(self.admit(read_only=True)['key'], self.directory.name)

    def test_missing_alias_refuses_relocation(self):
        alias = self.view / 'usr/lib/alias'
        alias.unlink()
        with self.assertRaisesRegex(cache.RebuildRequired, 'alias paths differ'):
            self.admit()
        self.assertTrue(self.main.exists())

    def test_changed_image_does_not_modify_cache(self):
        before = self.main.read_bytes()
        self.image.write_bytes(b'modified')
        with self.assertRaisesRegex(ValueError, 'content differs'):
            self.admit()
        self.assertEqual(self.main.read_bytes(), before)

    def carry(self):
        new = dict(self.gen, base_receipt='new-host-seal', view='new-host-view')
        result = cache.carry(self.root, new, cache._file_sha256, lambda *_: None, [], self.view)
        return new, result

    def test_reuses_verified_cache_after_a_new_base_seal(self):
        original = self.main.read_bytes()
        new, result = self.carry()
        self.assertEqual(result['state'], 'relocated')
        self.assertEqual(self.main.read_bytes(), original)
        admitted = cache.admit(self.root, new, cache._file_sha256, lambda *_: None, [], self.view, read_only=True)
        self.assertEqual(admitted['matched'], len(cache.HOST) + 1)

    def test_refuses_a_tampered_donor_after_a_new_base_seal(self):
        original = self.main.read_bytes()
        self.main.chmod(0o644)
        self.main.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
        self.main.chmod(0o444)
        with self.assertRaisesRegex(ValueError, 'cache output differs'):
            self.carry()
        self.assertEqual(len(list(self.root.glob('?' * 64))), 1)

    def test_withdraw_only_the_bound_refusal(self):
        self.image.write_bytes(b'modified')
        with self.assertRaises(cache.RebuildRequired) as refused:
            self.admit()
        saved = self.directory.with_name('original')
        self.directory.rename(saved)
        self.directory.mkdir()
        self.assertIsNone(cache.withdraw(self.root, self.directory.name, refused.exception))
        self.assertTrue(self.directory.exists())
        self.directory.rmdir()
        saved.rename(self.directory)
        with self.assertRaises(cache.RebuildRequired) as current:
            self.admit()
        self.assertIsNotNone(cache.withdraw(self.root, self.directory.name, current.exception))
        self.assertFalse(self.directory.exists())

    def test_transient_verify_failure_preserves_donor(self):
        with patch.object(cache, '_file_sha256', side_effect=OSError('temporary read error')):
            with self.assertRaises(OSError) as error:
                self.admit()
        self.assertIsNone(cache.withdraw(self.root, self.directory.name, error.exception))
        self.assertTrue(self.main.exists())

    def test_sync_failures_preserve_original_generation(self):
        sync = cache._sync
        ino = self.directory.stat().st_ino
        before = self.main.read_bytes()
        for phase in ('before', 'after'):
            with self.subTest(phase=phase):
                failed = False

                def inject(path):
                    nonlocal failed
                    exchanged = self.directory.stat().st_ino != ino
                    if not failed and exchanged == (phase == 'after'):
                        failed = True
                        raise OSError('injected sync failure')
                    sync(path)

                with patch.object(cache, '_sync', side_effect=inject):
                    with self.assertRaisesRegex(OSError, 'injected sync failure'):
                        self.admit()
                self.assertEqual(self.directory.stat().st_ino, ino)
                self.assertEqual(self.main.read_bytes(), before)
                self.assertFalse(list(self.root.glob('*.relocate-*')))

    def test_retired_readonly_host_tree_is_removed(self):
        previous = self.directory / 'host'
        previous.chmod(0o555)
        self.addCleanup(lambda: previous.chmod(0o700) if previous.exists() else None)
        report = self.admit()['relocation']
        self.assertNotIn('cleanup_error', report)
        self.assertFalse(list(self.root.glob('*.relocate-*')))
        self.assertEqual(self.admit(read_only=True)['matched'], len(cache.HOST) + 1)

    def test_interrupted_relocation_is_collected_before_and_after_exchange(self):
        ctx = multiprocessing.get_context('fork')
        publish = cache._publish
        initial = self.directory.stat().st_ino
        for phase in ('before', 'after'):
            with self.subTest(phase=phase):
                def terminate(*args, **kwargs):
                    if phase == 'after':
                        publish(*args, **kwargs)
                    os._exit(17)

                def relocate():
                    with patch.object(cache, '_publish', side_effect=terminate):
                        self.admit()

                proc = ctx.Process(target=relocate)
                proc.start()
                try:
                    proc.join(10)
                    self.assertEqual(proc.exitcode, 17)
                finally:
                    if proc.is_alive():
                        proc.terminate()
                        proc.join()
                self.assertTrue(list(self.root.glob('*.relocate-*')))
                self.assertEqual(self.directory.stat().st_ino == initial, phase == 'before')
                self.assertEqual(len(cache.remove_dead_partials(self.root)), 1)
                self.assertFalse(list(self.root.glob('*.relocate-*')))

    def test_cleanup_failure_does_not_fail_committed_exchange(self):
        with patch.object(cache, '_remove_tree', side_effect=OSError('injected cleanup failure')):
            report = self.admit()['relocation']
        self.assertEqual(report['state'], 'relocated')
        self.assertIn('injected cleanup failure', report['cleanup_error'])
        self.assertEqual(self.admit(read_only=True)['matched'], len(cache.HOST) + 1)

    def test_reseal_retention_keeps_rollback_generation(self):
        old_key = self.directory.name
        with patch.object(cache, 'protected_keys', return_value={old_key}):
            for index in range(5):
                gen = dict(self.gen, base_receipt=f'seal-{index}')
                result = cache.carry(self.root, gen, cache._file_sha256, lambda *_: None, [], self.view)
                self.assertEqual(result['state'], 'relocated')
                self.assertTrue((self.root / cache.key(gen)).is_dir())
        self.assertEqual(len(list(self.root.glob('?' * 64))), cache.KEEP_GENERATIONS)
        self.assertTrue(self.directory.is_dir())

    def test_staged_admission_pins_donor_against_process_prune(self):
        ctx = multiprocessing.get_context('fork')
        staged, resume, pruning, done = (ctx.Event() for _ in range(4))
        admit = cache._admit
        for digit in ('1', '2', '3'):
            (self.root / (digit * 64)).mkdir()
        os.utime(self.directory, (1, 1))

        def paused(*args, **kwargs):
            result = admit(*args, **kwargs)
            if '.relocate-' in Path(args[0]).name:
                staged.set()
                if not resume.wait(10):
                    raise TimeoutError('relocation test did not resume')
            return result

        def relocate():
            with patch.object(cache, '_admit', side_effect=paused):
                self.admit()

        def prune():
            pruning.set()
            cache.prune(self.root, '1' * 64)
            done.set()

        writer = ctx.Process(target=relocate)
        gc = ctx.Process(target=prune)
        try:
            writer.start()
            self.assertTrue(staged.wait(10))
            gc.start()
            self.assertTrue(pruning.wait(10))
            self.assertFalse(done.wait(.3))
            self.assertTrue(self.directory.is_dir())
            resume.set()
            for proc in (writer, gc):
                proc.join(10)
                self.assertEqual(proc.exitcode, 0)
            self.assertTrue(done.is_set())
            self.assertEqual(self.admit(read_only=True)['matched'], len(cache.HOST) + 1)
        finally:
            resume.set()
            for proc in (writer, gc):
                if proc.is_alive():
                    proc.terminate()
                    proc.join()

    def test_read_only_never_relocates(self):
        with self.assertRaises(cache.MovedCache):
            self.admit(read_only=True)


if __name__ == '__main__':
    unittest.main()
