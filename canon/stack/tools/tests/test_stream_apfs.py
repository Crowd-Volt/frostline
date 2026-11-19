"""canon4.26 goal 4: the stream-APFS sink installs a tree from DMG bytes in order, and refuses any layout mismatch.

A synthetic UDIF image (raw, zlib and zero chunks; plist block map and koly trailer at the end like Apple's) holds a tiny
"container"; the layout names where each file's bytes are. No Apple bytes.
"""
from _scratch import scratch_dir
import hashlib
import os
import plistlib
import random
import stat
import struct
import sys
import tempfile
import unittest
import zlib
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import frostline_apfs as FA  # noqa: E402

BS = 4096
PART = 34 * 512
MTIME = 1778107543000000000


def mish(sec0, chunks):
    """chunks: (type, sector rel, n, dmg offset, length)"""
    total = sum(c[2] for c in chunks)
    head = b'mish' + struct.pack('>IQQQII', 1, sec0, total, 0, 0, 0) + bytes(24) + bytes(136)
    body = b''.join(struct.pack('>IIQQQQ', t, 0, s, n, off, ln) for t, s, n, off, ln in chunks)
    end = struct.pack('>IIQQQQ', FA.UDIF_END, 0, total, 0, 0, 0)
    return head + struct.pack('>I', len(chunks) + 1) + body + end


def koly(data_len, xml_off, xml_len, sectors):
    b = bytearray(512)
    b[0:4] = b'koly'
    struct.pack_into('>III', b, 4, 4, 512, 1)
    struct.pack_into('>QQQ', b, 0x10, 0, 0, data_len)
    struct.pack_into('>QQ', b, 0xd8, xml_off, xml_len)
    struct.pack_into('>Q', b, 0x1ec, sectors)
    return bytes(b)


class Image:
    """A container of `nblocks` blocks behind a 34-sector prefix; chunks of 8 sectors (one block)."""

    def __init__(self, nblocks=16, seed=7):
        rnd = random.Random(seed)
        self.disk = bytearray(PART + nblocks * BS)
        for blk in range(nblocks):
            if blk in (4, 11):   # zero blocks become zero chunks
                continue
            self.disk[PART + blk * BS:PART + (blk + 1) * BS] = bytes(rnd.getrandbits(8) for _ in range(BS))
        self.nblocks = nblocks

    def put(self, container_off, data):
        self.disk[PART + container_off:PART + container_off + len(data)] = data

    def dmg(self):
        # partition 0: the prefix (one raw chunk); partition 1: the container, one chunk per block
        data = bytearray()
        layout_chunks = []
        pre = bytes(self.disk[:PART])
        layout_chunks.append((FA.UDIF_RAW, 0, PART // 512, 0, len(pre), zlib.crc32(pre)))
        data += pre
        part_chunks = []
        for blk in range(self.nblocks):
            raw = bytes(self.disk[PART + blk * BS:PART + (blk + 1) * BS])
            sec = blk * 8
            if raw == bytes(BS):
                part_chunks.append((2, sec, 8, 0, 0))
                layout_chunks.append((2, 34 + sec, 8, 0, 0, 0))
                continue
            enc = zlib.compress(raw) if blk % 2 else raw
            t = FA.UDIF_ZLIB if blk % 2 else FA.UDIF_RAW
            part_chunks.append((t, sec, 8, len(data), len(enc)))
            layout_chunks.append((t, 34 + sec, 8, len(data), len(enc), zlib.crc32(enc)))
            data += enc
        pl = plistlib.dumps({'resource-fork': {'blkx': [
            {'Name': 'Protective Master Boot Record (MBR : 0)', 'Data': mish(0, [(FA.UDIF_RAW, 0, PART // 512, 0, len(pre))])},
            {'Name': 'Apple_APFS', 'Data': mish(34, part_chunks)}]}})
        data_end = len(data)
        tail = pl + koly(data_end, data_end, len(pl), len(self.disk) // 512)
        k = FA.parse_koly(tail[-512:])
        return bytes(data) + tail, layout_chunks, data_end, k, hashlib.sha256(pl).hexdigest()


def sha(b):
    return hashlib.sha256(b).hexdigest()


class StreamApfsTest(unittest.TestCase):
    def build(self):
        img = Image()
        # files: a (blocks 2-3, 5000 bytes), b + b2 hard links (block 5, 100 bytes), big (blocks 6-10 incl. zero
        # block... no: 6-8), e (empty), symlink d/l (text inside block 12 at byte 100), tool (block 13)
        a = bytes(img.disk[PART + 2 * BS:PART + 2 * BS + 5000])
        b = bytes(img.disk[PART + 5 * BS:PART + 5 * BS + 100])
        big = bytes(img.disk[PART + 6 * BS:PART + 9 * BS - 7])
        z = bytes(img.disk[PART + 4 * BS:PART + 4 * BS + 300])   # a file inside a zero chunk
        img.put(12 * BS + 100, b'../a\0')
        tool = bytes(img.disk[PART + 13 * BS:PART + 13 * BS + 777])
        man = {
            'a': ('f', len(a), sha(a), None, True, MTIME),
            'd': ('d', None, None, None, False, MTIME),
            'd/b': ('f', len(b), sha(b), None, False, MTIME),
            'd/sub': ('d', None, None, None, False, MTIME),
            'd/sub/b2': ('f', len(b), sha(b), None, False, MTIME),
            'd/l': ('l', None, None, '../a', False, MTIME),
            'd/sub/big': ('f', len(big), sha(big), None, False, MTIME),
            'e': ('f', 0, sha(b''), None, False, MTIME),
            'zeros': ('f', len(z), sha(z), None, False, MTIME),
            'emptydir': ('d', None, None, None, False, MTIME),
        }
        rels = list(man)
        ix = {r: i for i, r in enumerate(rels)}
        objects = [([ix['a']], [(2, 2)]), ([ix['d/b'], ix['d/sub/b2']], [(5, 1)]), ([ix['d/sub/big']], [(6, 3)]),
                   ([ix['e']], []), ([ix['zeros']], [(4, 1)]), ([len(rels)], [(13, 1)])]
        links = [(ix['d/l'], 12 * BS + 100, 5)]
        dmg, chunks, data_end, k, plsha = img.dmg()
        header = {'kind': FA.LAYOUT_KIND, 'version': FA.LAYOUT_VERSION, 'build': 'TEST', 'manifest_sha256': 'm',
                  'archive_sha256': 'x', 'dmg_member': 'x.dmg', 'dmg_bytes': len(dmg), 'dmg_sha256': sha(dmg), 'koly': k,
                  'plist_sha256': plsha, 'data_end': data_end, 'partition_offset': PART, 'block_size': BS,
                  'tools': ['tool'], 'tool_pins': {'tool': {'size': len(tool), 'sha256': sha(tool)}}}
        return man, objects, links, chunks, header, dmg, tool

    def run_sink(self, man, objects, links, chunks, header, dmg, seed=1):
        blob = FA.encode_layout(header, chunks, objects, links)
        L = FA.Layout(blob)
        d = Path(scratch_dir())
        root = d / 'RuntimeRoot'
        root.mkdir()
        sink = FA.ApfsSink(L, root, d / 'tools', lambda: man, jobs=2, writers=2)
        rnd = random.Random(seed)
        pos = 0
        try:
            while pos < len(dmg):
                n = rnd.randint(1, 6000)
                sink.feed(dmg[pos:pos + n])
                pos += n
            return d, sink.finish(dmg_sha256=sha(dmg))
        except BaseException:
            sink.abort()
            raise

    def test_roundtrip_layout(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        h, c, o, l = FA.decode_layout(FA.encode_layout(header, chunks, objects, links))
        self.assertEqual((c, o, l), ([tuple(x) for x in chunks], objects, links))
        self.assertEqual(h['block_size'], BS)

    def test_installs_tree(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        d, rep = self.run_sink(man, objects, links, chunks, header, dmg)
        root = d / 'RuntimeRoot'
        self.assertTrue(rep['ok'])
        self.assertEqual(rep['entries'], len(man))
        for rel, m in man.items():
            p = root / rel
            st = os.lstat(p)
            self.assertEqual(st.st_mtime_ns, MTIME, rel)
            if m[0] == 'f':
                self.assertEqual(sha(p.read_bytes()), m[2], rel)
                self.assertEqual(stat.S_IMODE(st.st_mode), 0o555 if m[4] else 0o444, rel)
            elif m[0] == 'l':
                self.assertEqual(os.readlink(p), m[3])
            else:
                self.assertEqual(stat.S_IMODE(st.st_mode), 0o555, rel)
            self.assertEqual(rep['stats'][rel][3], st.st_ino, rel)
        self.assertNotEqual(os.stat(root / 'd/b').st_ino, os.stat(root / 'd/sub/b2').st_ino)   # copies, as 7-Zip makes
        self.assertEqual((d / 'tools' / 'tool').read_bytes(), tool)

    def test_big_file_path(self):
        old = FA.BIG
        FA.BIG = 50   # every file but the empty one is "big": streamed piece by piece, hard links copied
        try:
            self.test_installs_tree()
            man, objects, links, chunks, header, dmg, tool = self.build()
            m = man['d/sub/big']
            man['d/sub/big'] = (m[0], m[1], '0' * 64) + m[3:]
            with self.assertRaises(FA.LayoutMismatch):
                self.run_sink(man, objects, links, chunks, header, dmg)
        finally:
            FA.BIG = old

    def test_wrong_file_hash_refused(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        m = man['d/sub/big']
        man['d/sub/big'] = (m[0], m[1], '0' * 64) + m[3:]
        with self.assertRaises(FA.LayoutMismatch):
            self.run_sink(man, objects, links, chunks, header, dmg)

    def test_wrong_extent_refused(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        objects[0] = (objects[0][0], [(3, 2)])   # file a one block off
        with self.assertRaises(FA.LayoutMismatch):
            self.run_sink(man, objects, links, chunks, header, dmg)

    def test_changed_chunk_refused(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        bad = bytearray(dmg)
        bad[chunks[3][3] + 10] ^= 0xff   # a byte inside a chunk no file uses still fails its CRC
        with self.assertRaises(FA.LayoutMismatch):
            self.run_sink(man, objects, links, chunks, header, bytes(bad))

    def test_wrong_symlink_refused(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        man['d/l'] = ('l', None, None, '../b', False, MTIME)
        with self.assertRaises(FA.LayoutMismatch):
            self.run_sink(man, objects, links, chunks, header, dmg)

    def test_other_block_map_refused(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        header = dict(header, plist_sha256='0' * 64)
        with self.assertRaises(FA.LayoutMismatch):
            self.run_sink(man, objects, links, chunks, header, dmg)

    def test_abort_mid_stream(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        L = FA.Layout(FA.encode_layout(header, chunks, objects, links))
        d = Path(scratch_dir(self.addCleanup))
        (d / 'RuntimeRoot').mkdir()
        sink = FA.ApfsSink(L, d / 'RuntimeRoot', d / 'tools', lambda: man, jobs=2, writers=2)
        sink.feed(dmg[:len(dmg) // 2])
        sink.abort()   # returns (no hang); the caller discards the tree
        self.assertIsNotNone(sink.error)

    def test_layout_row_check(self):
        man, objects, links, chunks, header, dmg, tool = self.build()
        L = FA.Layout(FA.encode_layout(header, chunks, objects, links))
        row = {'build': 'TEST', 'manifest_sha256': 'm', 'archive_sha256': 'x', 'dmg_member': 'x.dmg', 'dmg_bytes': len(dmg)}
        L.check_row(row)
        with self.assertRaises(FA.LayoutError):
            L.check_row(dict(row, archive_sha256='y'))


if __name__ == '__main__':
    unittest.main()
