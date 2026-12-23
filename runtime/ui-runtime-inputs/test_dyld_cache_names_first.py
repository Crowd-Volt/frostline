"""The generator's names-first step on a small cache built here: no Apple file, no device."""
import json
import mmap
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest import mock

import dyld_cache as cache
import test_dyld_cache_cross_mount as xm
from test_dyld_cache_trie import check_signature, signed_file

BASE = 0x180000000
SUB = BASE + 0x40000
SIZE = 0x20000
SEGMENT, UUID, ID, LOAD = 0x19, 0x1b, 0xd, 0xc


def command(cmd, text):
    body = text.encode() + b'\0'
    body += bytes(-len(body) % 8)
    return struct.pack('<II', cmd, 8 + len(body)) + body


def image(name, *, ids=1, segments=4):
    """An image's header: the segments, then its name, then what it links, as Apple's builder leaves them."""
    c = [command(SEGMENT, 'segment %d of %s' % (i, name)) for i in range(segments)]
    c += [command(ID, name)] * ids + [command(UUID, 'uuid'), command(LOAD, '/usr/lib/libSystem.B.dylib')]
    return struct.pack('<IiiIIIII', 0xfeedfacf, 0x100000c, 0, 6, len(c), sum(map(len, c)), 0, 0) + b''.join(c)


def commands(header):
    count, size = struct.unpack_from('<II', header, 16)
    out, at = [], 32
    for _ in range(count):
        cmd, n = struct.unpack_from('<II', header, at)
        out.append((cmd, bytes(header[at:at + n])))
        at += n
    assert at == 32 + size
    return out


class NamesFirst(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.d = Path(tmp.name)
        self.main, self.sub = self.d / cache.BASE, self.d / (cache.BASE + '.01')

    def build(self, *images):
        """IMAGES (name, address, header) in one main file and one sub-cache, both signed."""
        for path, address in ((self.main, BASE), (self.sub, SUB)):
            signed_file(path, address, SIZE, b'')
        for path, address in ((self.main, BASE), (self.sub, SUB)):
            with path.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
                if path == self.main:
                    mm[:16] = b'dyld_v1   arm64\0'
                    struct.pack_into('<II', mm, 0xd8, 7, 5888)   # a locally built cache for the simulator
                    struct.pack_into('<II', mm, 0x1c0, 0x400, len(images))
                    for i, (name, at, _) in enumerate(images):
                        struct.pack_into('<QQQII', mm, 0x400 + 32 * i, at, 0, 0, 0x1000 + 256 * i, 0)
                        mm[0x1000 + 256 * i:0x1000 + 256 * i + len(name) + 1] = name.encode() + b'\0'
                for _, at, header in images:
                    if address <= at < address + SIZE:
                        mm[at - address:at - address + len(header)] = header
                cache._refresh_code_directory(mm, set(range(SIZE // 4096)))

    def header(self, at):
        path, address = (self.main, BASE) if at < SUB else (self.sub, SUB)
        return path.read_bytes()[at - address:]

    def test_the_name_comes_first_and_the_rest_keeps_its_order(self):
        # the second image's commands cross a page, the third is in the sub-cache
        images = [('/usr/lib/libobjc.A.dylib', BASE + 0x4000, image('/usr/lib/libobjc.A.dylib')),
                  ('/A.framework/A', BASE + 0x8f80, image('/A.framework/A', segments=9)),
                  ('/B.framework/B', SUB + 0x5000, image('/B.framework/B'))]
        self.build(*images)
        self.assertEqual(cache._names_first(self.d), 3)
        for name, at, old in images:
            with self.subTest(name):
                was, now = commands(old), commands(self.header(at))
                self.assertEqual(now[0], (ID, command(ID, name)))
                self.assertEqual(now[1:], [c for c in was if c[0] != ID])
                self.assertEqual(self.header(at)[:32], old[:32])
        check_signature(self, self.main)
        check_signature(self, self.sub)
        bytes_now = self.main.read_bytes(), self.sub.read_bytes()
        self.assertEqual(cache._names_first(self.d), 0)
        self.assertEqual((self.main.read_bytes(), self.sub.read_bytes()), bytes_now)

    def test_an_image_is_found_by_the_files_mappings(self):
        # two mappings in the main file, the second from 0x10000 in the file
        for what, second, at in (('it is where one mapping ends and the next begins', BASE + 0x10000, BASE + 0x10000),
                                 ('its mapping lies elsewhere than its place in the file says', BASE + 0x30000, BASE + 0x34000)):
            with self.subTest(what):
                place = 0x10000 + at - second
                self.build(('/A', BASE + place, image('/A')))
                with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
                    struct.pack_into('<II', mm, 16, 0x200, 2)
                    struct.pack_into('<QQQII', mm, 0x200, BASE, 0x10000, 0, 1, 1)
                    struct.pack_into('<QQQII', mm, 0x220, second, 0x10000, 0x10000, 1, 1)
                    struct.pack_into('<Q', mm, 0x400, at)
                    cache._refresh_code_directory(mm, {0})
                self.assertEqual(cache._names_first(self.d), 1)
                self.assertEqual(commands(self.main.read_bytes()[place:])[0], (ID, command(ID, '/A')))
                check_signature(self, self.main)

    def test_a_build_asks_for_the_room_of_its_copies_before_it_makes_one(self):
        lib = self.d / 'view/usr/lib/libx.dylib'
        lib.parent.mkdir(parents=True)
        lib.write_bytes(image('/usr/lib/libx.dylib').ljust(8192, b'\0'))

        def full(need):
            self.assertEqual(need, 8192)
            raise ValueError('full')
        with self.assertRaisesRegex(ValueError, 'full'):
            cache._input_tree(self.d / 'view', self.d / 'input', full)
        self.assertEqual(list((self.d / 'input').iterdir()), [])

    def test_a_new_build_moves_the_names_and_says_so(self):
        """generate() with a builder that leaves the cache Apple's would: the names behind the segments."""
        self.build(*[(n, BASE + 0x4000 * (i + 1), image(n)) for i, n in enumerate(('/A', '/B', *cache.NAME_STAYS))])
        built = {p.name: p.read_bytes() for p in (self.main, self.sub)}
        prefix, sha = self.d / 'prefix', cache._file_sha256
        for rel in cache.HOST_REL:
            (prefix / rel).parent.mkdir(parents=True, exist_ok=True)
            (prefix / rel).write_bytes(b'host fixture')
        gen = {'generator': cache.GENERATOR, 'host': {n: sha(prefix / rel) for n, rel in zip(cache.HOST, cache.HOST_REL)}}

        def inputs(view, destination, *_):
            destination.mkdir()
            return {}, [], {}

        def builder(cmd, *_):
            out = Path(cmd[cmd.index('-cache_dir') + 1].removeprefix(cache.SYSTEM_ROOT))
            for name, data in built.items():
                (out / name).write_bytes(data)
            return 0, 0
        with mock.patch.multiple(cache, _input_tree=inputs, _capped=builder, link_host=mock.DEFAULT,
                                 _add_aliases=lambda *_: [], identity_problems=lambda *_: ([], 0, 0)):
            def build():
                return cache.generate(self.d / 'generations', gen, sha, lambda *_: None, [], prefix, self.d / 'view',
                                      self.d / 'tools', 'not-executed', {}, self.d / 'log')
            # a disk that filled up during the build: nothing is published, and nothing of it stays
            with mock.patch.dict(os.environ, {cache.store_carry.FLOOR_ENV: '1e9'}), self.assertRaisesRegex(ValueError, cache.store_carry.NO_ROOM):
                build()
            self.assertEqual([p.name for p in (self.d / 'generations').iterdir() if cache.key(gen) in p.name], [])
            result = build()
        published = Path(result['directory'])
        receipt = json.loads((published / 'receipt.json').read_text())
        self.assertEqual((receipt['names_first'], receipt['images']), (2, 4))
        now = (published / self.main.name).read_bytes()
        for i, name in enumerate(('/A', '/B', *cache.NAME_STAYS)):
            first = commands(now[0x4000 * (i + 1):])[0]
            self.assertEqual(first == (ID, command(ID, name)), name not in cache.NAME_STAYS, name)
        for row in receipt['files']:   # the digests are those of the files as they were published
            self.assertEqual(row['sha256'], sha(published / row['name']))
            check_signature(self, published / row['name'])

    def test_the_two_images_left_out_stay(self):
        images = [(name, BASE + 0x4000 * (i + 1), image(name)) for i, name in enumerate(cache.NAME_STAYS)]
        self.build(*images)
        was = self.main.read_bytes()
        self.assertEqual(cache._names_first(self.d), 0)
        self.assertEqual(self.main.read_bytes(), was)

    def test_an_image_without_one_name_stays(self):
        self.build(('/none', BASE + 0x4000, image('/none', ids=0)), ('/two', BASE + 0x8000, image('/two', ids=2)))
        was = self.main.read_bytes()
        self.assertEqual(cache._names_first(self.d), 0)
        self.assertEqual(self.main.read_bytes(), was)

    def test_a_damaged_image_stops_the_generation(self):
        good = image('/A')
        size = struct.unpack_from('<I', good, 20)[0]
        for what, header, said in (
                ('no header', bytes(len(good)), 'no 64-bit header'),
                ('a command of no size', good[:32] + struct.pack('<II', SEGMENT, 0) + good[40:], 'malformed'),
                ('a command past the end', good[:32] + struct.pack('<II', SEGMENT, size + 8) + good[40:], 'malformed'),
                ('fewer commands than bytes', good[:16] + struct.pack('<I', 2) + good[20:], 'malformed')):
            with self.subTest(what):
                self.build(('/A', BASE + 0x4000, header))
                with self.assertRaisesRegex(ValueError, said):
                    cache._names_first(self.d)
        self.build(('/A', BASE + 0x30000, good))   # between the two files
        with self.assertRaisesRegex(ValueError, 'no 64-bit header'):
            cache._names_first(self.d)

    def test_a_file_another_generation_shares_is_never_written(self):
        self.build(('/A', BASE + 0x4000, image('/A')))
        os.link(self.main, self.d / 'held')
        was = self.main.read_bytes()
        with self.assertRaisesRegex(ValueError, 'shared cache file'):
            cache._names_first(self.d)
        self.assertEqual(self.main.read_bytes(), was)


class RenewsAnOlderCache(unittest.TestCase):
    """The first launch of a kit with this step takes the cache the kit before it built, copies it and moves the names there."""
    admit, carry = xm.CrossMountCarry.admit, xm.CrossMountCarry.carry

    def setUp(self):
        xm.CrossMountCarry.setUp(self)
        gen = dict(self.gen, generator=cache.GENERATOR_BEFORE_NAMES)
        self.main.chmod(0o600)
        with self.main.open('r+b') as f, mmap.mmap(f.fileno(), 0) as mm:
            for i, (name, _, _) in enumerate(cache.image_table(self.main)):
                header, at = image(name), 0x2000 + 0x400 * i
                mm[at:at + len(header)] = header
                struct.pack_into('<Q', mm, 0x800 + 32 * i, BASE + at)
            cache._refresh_code_directory(mm, set(range(4)))
        signed_file(self.sub_file(), SUB, 0x4000, b'')
        for p in (self.main, self.sub):
            p.chmod(0o444)
        receipt = json.loads(self.receipt.read_text())
        receipt.update(generation=gen, files=[{'name': p.name, 'bytes': p.stat().st_size, 'sha256': cache._file_sha256(p)} for p in (self.main, self.sub)])
        self.receipt.chmod(0o600)
        self.receipt.write_text(json.dumps(receipt))
        self.receipt.chmod(0o444)
        self.donor = self.directory.rename(self.root / cache.key(gen))
        self.new = dict(gen, generator=cache.GENERATOR, view='the next kit')

    def sub_file(self):
        self.sub.unlink()
        return self.sub

    def bytes_of(self, directory):
        return {p.name: p.read_bytes() for p in directory.rglob('*') if p.is_file()}

    def test_the_copy_has_the_names_first_and_the_older_cache_stays_as_it_is(self):
        for how, donors in (('the account built it', ()), ('the store published it', (self.donor,))):
            with self.subTest(how), xm.across(*donors):
                before, new = self.bytes_of(self.donor), dict(self.new, view=how)
                result = self.carry(new)
                self.assertEqual((result['state'], result['renewed'], result['copied']), ('carried', True, True))
                target = self.root / cache.key(new)
                self.assertEqual(self.admit(new, read_only=True)['matched'], len(cache.HOST) + 1)
                rows, main = cache.image_table(target / cache.BASE), (target / cache.BASE).read_bytes()
                for i, (name, _, _) in enumerate(rows):
                    first = commands(main[0x2000 + 0x400 * i:])[0]
                    self.assertEqual(first == (ID, command(ID, name)), name not in cache.NAME_STAYS, name)
                receipt = json.loads((target / 'receipt.json').read_text())
                self.assertEqual(receipt['names_first'], len(rows) - 1)
                self.assertEqual((receipt['carried']['renewed'], receipt['carried']['copied']), (True, True))
                self.assertIn('the generator before this one', receipt['carried']['rule'])
                check_signature(self, target / cache.BASE)
                check_signature(self, target / self.sub.name)
                self.assertEqual(self.bytes_of(self.donor), before)
                cache._remove_tree(target)   # the next one would take this one instead

    def test_a_cache_of_this_generator_is_taken_before_an_older_one(self):
        self.carry(self.new)
        os.utime(self.donor)   # the older one is newer on disk
        result = self.carry(dict(self.new, view='and one more'))
        self.assertEqual((result['from'], result['renewed'], result['copied']), (cache.key(self.new), False, False))

    def test_without_room_for_the_copy_nothing_is_taken_over(self):
        # the account's own older cache: a carry of today's generator would link its files and need no room
        with mock.patch.dict(os.environ, {cache.store_carry.FLOOR_ENV: '1e9'}), self.assertRaisesRegex(ValueError, 'no room'):
            self.carry(self.new)
        self.assertEqual([p.name for p in self.root.iterdir() if '.carry-' in p.name], [])

    def test_an_older_cache_that_would_have_to_move_and_one_of_another_generator_are_built_anew(self):
        with self.assertRaisesRegex(ValueError, 'older generator'):
            self.carry(dict(self.new, base_receipt='another seal'))
        with self.assertRaises(cache.NoDonor):
            self.carry(dict(self.new, generator='a later one'))
        self.assertEqual([p.name for p in self.root.iterdir() if '.carry-' in p.name], [])


if __name__ == '__main__':
    unittest.main()
