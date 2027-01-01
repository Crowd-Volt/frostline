"""The tables inside a compiled asset catalog. The catalogs here are made by the test itself, a few numbers large."""
import struct
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'swb'))
import catalogs                                                             # noqa: E402

IOS = 7, 13, 12, 15, 16, 9, 17, 1, 2                                        # KEYFORMAT of an iPhone's catalog
MAC = 7, 13, 1, 2, 3, 17, 9, 11, 12


def bom(blocks):
    """A BOMStore with BLOCKS, {name: bytes, or [(key, value)] for a tree. A key that is a number stands in the tree itself}"""
    kept, names = [b''], {}

    def keep(data):
        kept.append(data)
        return len(kept) - 1

    for name, what in blocks.items():
        if isinstance(what, list):
            pairs = [(key if isinstance(key, int) else keep(key), keep(value)) for key, value in what]
            leaf = keep(struct.pack('>HHII', 1, len(pairs), 0, 0) + b''.join(struct.pack('>II', value, key) for key, value in pairs))
            what = b'tree' + struct.pack('>IIII', 1, leaf, 4096, len(pairs))
        names[name] = keep(what)
    data, index = bytearray(512), []
    for block in kept:
        index.append((len(data), len(block)))
        data += block
    table = struct.pack('>I', len(index)) + b''.join(struct.pack('>II', *one) for one in index)
    words = struct.pack('>I', len(names)) + b''.join(struct.pack('>IB', at, len(name)) + name.encode() for name, at in names.items())
    struct.pack_into('>8sIIIIII', data, 0, b'BOMStore', 1, len(index), len(data), len(table), len(data) + len(table), len(words))
    return bytes(data) + table + words


def raw(size):
    """An LZFSE stream of SIZE bytes that packs nothing"""
    return b'bvx-' + struct.pack('<I', size) + bytes(size) + b'bvx$'


def picture(name='icon.png', width=4, height=4, stride=16, pieces=None, form=4, row=16):
    """A rendition whose pieces have the numbers of rows PIECES, each ROW bytes wide"""
    head = struct.pack('<4sIIII', b'ISTC', 1, 0, width, height).ljust(40, b'\0') + name.encode().ljust(128, b'\0')
    says = struct.pack('<III', 1007, 4, stride)
    pieces = [height] if pieces is None else pieces
    body = b'MLEC' + struct.pack('<III', 0, form, len(pieces))
    for lines in pieces:
        packed = raw(lines * row)
        body += b'KCBC' + struct.pack('<IIII', 0, 0, lines, len(packed)) + packed
    return head + struct.pack('<IIII', len(says), 1, 0, len(body)) + says + body


def catalog(form=IOS, renditions=None, rows=None, **more):
    """RENDITIONS: [({property: value}, rendition)]. ROWS: {identifier: {property: word}}, what stands there in place of the right word"""
    renditions = [({17: 100, 12: 2}, picture()), ({17: 100, 12: 3, 16: 1792}, picture())] if renditions is None else renditions
    right = {100: {12: 12, 16: 65537}} if rows is None else rows
    lines = [(one, struct.pack('<%dI' % (4 + len(form)), 1, 0, 4 * (len(form) + 1), len(form), *[words.get(kind, 0xffffffff if kind in (1, 2, 7, 17) else 1) for kind in form]))
             for one, words in right.items()]
    blocks = dict(CARHEADER=b'RATC'.ljust(436, b'\0'), KEYFORMAT=struct.pack('<4sII', b'tmfk', 0, len(form)) + struct.pack('<%dI' % len(form), *form),
                  RENDITIONS=[(struct.pack('<%dH' % len(form), *[key.get(kind, 0) for kind in form]), value) for key, value in renditions],
                  FACETKEYS=[], BITMAPKEYS=lines)
    blocks.update(more)
    return bom({name: what for name, what in blocks.items() if what is not None})


class Rows(unittest.TestCase):
    def test_a_catalog_whose_tables_agree_has_nothing_wrong(self):
        self.assertEqual(catalogs.wrong(catalog()), [])

    def test_the_catalog_of_a_mac_has_its_properties_in_another_order(self):
        self.assertEqual(catalogs.wrong(catalog(MAC, [({17: 9, 12: 1}, picture()), ({17: 9, 12: 2, 9: 3}, picture())], {9: {12: 6, 9: 9}})), [])

    def test_a_scale_that_is_missing_in_the_row_is_named(self):
        self.assertEqual(catalogs.wrong(catalog(rows={100: {12: 4, 16: 65537}})), ['the row of the picture 100 in BITMAPKEYS does not fit its renditions (property 12)'])

    def test_the_bit_of_a_screen_is_not_its_number(self):
        self.assertEqual(catalogs.wrong(catalog(rows={100: {12: 12, 16: 1}})), ['the row of the picture 100 in BITMAPKEYS does not fit its renditions (property 16)'])

    def test_a_screen_that_is_not_known_here_is_no_fault(self):
        self.assertEqual(catalogs.wrong(catalog(renditions=[({17: 100, 12: 2, 16: 9999}, picture())], rows={100: {12: 4, 16: 77}})), [])

    def test_every_language_has_the_same_bit(self):
        self.assertEqual(catalogs.wrong(catalog(renditions=[({17: 7, 12: 2}, picture()), ({17: 7, 12: 2, 13: 40915}, picture())], rows={7: {12: 4, 13: 3}})), [])

    def test_a_picture_without_a_row_and_a_row_without_a_picture(self):
        self.assertEqual(catalogs.wrong(catalog(rows={5: {}})),
                         ['BITMAPKEYS has a row for the picture 5, which has no renditions', 'BITMAPKEYS has no row for the pictures 100'])

    def test_an_atlas_of_symbols_needs_no_row(self):
        self.assertEqual(catalogs.wrong(catalog(renditions=[({17: 100, 12: 2}, picture()), ({17: 3, 12: 2}, picture('ZZZZPackedAsset-2.0.0'))], rows={100: {12: 4}})), [])

    def test_a_row_of_another_length(self):
        self.assertEqual(catalogs.wrong(catalog(BITMAPKEYS=[(100, struct.pack('<5I', 1, 0, 8, 1, 1))])),
                         ['the row of the picture 100 in BITMAPKEYS has another form than KEYFORMAT asks for'])

    def test_no_table_and_no_pictures(self):
        self.assertEqual(catalogs.wrong(catalog(BITMAPKEYS=None)), ['it has renditions and no BITMAPKEYS'])
        self.assertEqual(catalogs.wrong(catalog(renditions=[], rows={})), ['it holds no renditions'])

    def test_many_wrong_rows_are_counted(self):
        many = range(1, 9)
        told = catalogs.wrong(catalog(renditions=[({17: one, 12: 2}, picture()) for one in many], rows={one: {12: 1} for one in many}))
        self.assertEqual((len(told), told[-1]), (4, '8 rows of BITMAPKEYS are wrong in all'))


class Pieces(unittest.TestCase):
    def said(self, **about):
        return catalogs.wrong(catalog(renditions=[({17: 100, 12: 2}, picture(**about))], rows={100: {12: 4}}))

    def test_two_pieces_that_make_the_picture(self):
        self.assertEqual(self.said(height=6, pieces=[4, 2]), [])

    def test_a_width_that_the_pieces_do_not_have(self):
        self.assertEqual(self.said(stride=32), ['the picture icon.png has a piece 0 of 4 rows that unpacks to 64 bytes and not to 128'])

    def test_rows_that_are_missing(self):
        self.assertEqual(self.said(height=9, pieces=[4]), ['the picture icon.png has pieces for 4 rows and is 9 high'])

    def test_another_way_to_pack_is_not_judged(self):
        self.assertEqual(self.said(form=11, stride=32), [])


class Broken(unittest.TestCase):
    def test_a_file_that_is_no_catalog_or_is_cut_off_is_said_and_raises_nothing(self):
        whole = catalog()
        self.assertEqual(catalogs.wrong(b'{}'), ['it cannot be read: it is no BOMStore file'])
        for size in range(8, len(whole), 97):
            self.assertTrue(catalogs.wrong(whole[:size]), size)
        for at in range(8, len(whole), 5):                                  # no byte of it may bring the reader to a stop
            catalogs.wrong(whole[:at] + b'\xff' + whole[at + 1:])
            catalogs.pictures(whole[:at] + b'\xff' + whole[at + 1:])

    def test_the_sizes_of_the_pictures(self):
        self.assertEqual(catalogs.pictures(catalog(renditions=[({17: 1}, picture(width=1024, height=1024))])), {(1024, 1024)})


if __name__ == '__main__':
    unittest.main()
