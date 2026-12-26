"""own_cache.py: the library cache a runtime brings itself is admitted by what its files say, or the launch stops with one sentence.

Synthetic cache headers in Apple's layout (dyld_cache_format.h); no Apple bytes.
Run: python3 runtime/ui-runtime-inputs/test_own_cache.py"""
import importlib.util
import os
from pathlib import Path
import struct
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
spec = importlib.util.spec_from_file_location('own_cache', HERE / 'own_cache.py')
own_cache = importlib.util.module_from_spec(spec)
spec.loader.exec_module(own_cache)

STEM = 'dyld_sim_shared_cache_arm64'
MAIN, SECOND, DATA = 'a1' * 16, 'b2' * 16, 'c3' * 16
LIBRARY, OTHER = '/System/Library/Frameworks/One.framework/One', '/usr/lib/libtwo.dylib'
IMAGES = {LIBRARY: 'd4' * 16, OTHER: 'e5' * 16}
ROW = {'directory': 'System/Library/Caches/com.apple.dyld', 'stem': STEM, 'uuid': MAIN}


def cache_file(uuid, subs=(), images=None, platform=7, magic=b'dyld_v1   arm64\0', header=0x200):
    """One file of a cache: SUBS = [(uuid, suffix)], IMAGES = {install path: uuid}."""
    h = bytearray(0x200)
    h[:16] = magic
    struct.pack_into('<I', h, 0x10, header)
    h[0x58:0x68] = bytes.fromhex(uuid)
    struct.pack_into('<I', h, 0xd8, platform)
    body = bytearray()
    struct.pack_into('<II', h, 0x188, 0x200, len(subs))
    for u, suffix in subs:
        body += bytes.fromhex(u) + struct.pack('<Q', 0) + suffix.encode().ljust(32, b'\0')
    images = images or {}
    names, paths = 0x200 + len(body) + 32 * len(images), bytearray()
    struct.pack_into('<QQ', h, 0x88, 0x200 + len(body), len(images))
    for path, u in images.items():
        body += bytes.fromhex(u) + struct.pack('<QII', 0x180000000, 0x4000, names + len(paths))
        paths += path.encode() + b'\0'
    return bytes(h + body + paths)


class OwnCache(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve() / 'RuntimeRoot'
        self.dir = self.root / ROW['directory']
        self.dir.mkdir(parents=True)
        self.put(STEM, cache_file(MAIN, [(SECOND, '.01'), (DATA, '.02.dyldlinkedit')], IMAGES))
        self.put(STEM + '.01', cache_file(SECOND))
        self.put(STEM + '.02.dyldlinkedit', cache_file(DATA))

    def put(self, name, data):
        (self.dir / name).write_bytes(data)

    def refused(self, words, row=ROW):
        with self.assertRaisesRegex(own_cache.Refused, words):
            own_cache.admit(self.root, row)

    def test_the_cache_the_kit_knows_is_admitted(self):
        c = own_cache.admit(self.root, ROW)
        self.assertEqual((c['directory'], c['uuid']), (str(self.dir), MAIN))
        self.assertEqual(c['files'], {STEM: MAIN, STEM + '.01': SECOND, STEM + '.02.dyldlinkedit': DATA})
        self.assertEqual(c['images'], IMAGES)

    def test_another_cache_is_refused_with_both_names(self):
        self.refused('is %s, this kit knows %s' % (MAIN, '0' * 32), dict(ROW, uuid='0' * 32))

    def test_the_file_decides_and_no_receipt_beside_it(self):
        (self.dir.parents[4] / 'receipt.json').write_text('{"uuid": "%s"}' % MAIN)
        self.put(STEM, cache_file('99' * 16, [], IMAGES))
        self.refused('is %s, this kit knows' % ('99' * 16))

    def test_a_cache_with_a_part_missing_or_from_another_cache_is_refused(self):
        self.put(STEM + '.01', cache_file('77' * 16))
        self.refused(r'\.01 is not the file that belongs to it')
        os.unlink(self.dir / (STEM + '.01'))
        self.refused(r'has no \S+\.01: No such file')

    def test_a_link_in_place_of_a_part_or_the_folder_is_refused(self):
        os.rename(self.dir / (STEM + '.01'), self.root / 'elsewhere')
        os.symlink(self.root / 'elsewhere', self.dir / (STEM + '.01'))
        self.refused(r'has no \S+\.01')
        os.rename(self.dir, self.root / 'moved')
        os.symlink(self.root / 'moved', self.dir)
        self.refused('is not a folder of its layer')

    def test_no_cache_at_all_is_refused(self):
        for p in self.dir.iterdir():
            p.unlink()
        self.refused('has no ' + STEM)
        self.dir.rmdir()
        self.refused('has no library cache at')

    def test_what_is_not_a_simulator_cache_is_refused(self):
        for data, words in ((cache_file(MAIN, platform=2), 'for platform 2'), (cache_file(MAIN, magic=b'dyld_v1  arm64e\0'), 'layout'),
                            (cache_file(MAIN, header=0x138), 'layout'), (b'dyld_v1   arm64\0', 'layout'), (b'', 'layout'),
                            (cache_file(MAIN), 'lists no library'), (cache_file(MAIN, [(SECOND, '/../x')], IMAGES), "names a file '/../x'"),
                            (cache_file(MAIN, [(SECOND, '.01')], IMAGES)[:0x210], 'ends inside a table')):
            with self.subTest(words):
                self.put(STEM, data)
                self.refused(words)

    def test_an_image_is_the_one_the_row_names(self):
        c = own_cache.admit(self.root, ROW)
        self.assertEqual(own_cache.image(c, LIBRARY, IMAGES[LIBRARY]), LIBRARY)
        for install, uuid, words in ((LIBRARY, IMAGES[OTHER], 'is %s, this kit knows %s' % (IMAGES[LIBRARY], IMAGES[OTHER])),
                                     ('/usr/lib/none.dylib', '1' * 32, 'not in its library cache'), (LIBRARY, None, 'has no row for')):
            with self.subTest(words), self.assertRaisesRegex(own_cache.Refused, words):
                own_cache.image(c, install, uuid)


if __name__ == '__main__':
    unittest.main()
