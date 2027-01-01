"""The asset compiler of a kit (assets/patches/0012-sprite-atlases.patch): the pictures of a sprite atlas in an asset catalog"""
import json
import os
import re
import struct
import zlib
from pathlib import Path

from support import Case, unittest
from test_vector_pictures import pixels

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
INFO = {'info': {'author': 'xcode', 'version': 1}}


def picture(width, height, seed):
    """A PNG file in which no two rows are the same"""
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    rows = b''.join(b'\0' + b''.join(bytes((seed * 40 % 256, x * 20, y * 30, 255)) for x in range(width)) for y in range(height))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(rows)) + chunk(b'IEND', b'')


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class SpriteAtlases(Case):
    def folder(self, path, namespace=False):
        self.file(self.dir / 'A.xcassets' / path / 'Contents.json', json.dumps({**({'properties': {'provides-namespace': True}} if namespace else {}), **INFO}))

    def image(self, path, *entries):
        files = []
        for number, entry in enumerate(entries or [{'idiom': 'universal', 'scale': '2x'}]):
            files.append(picture(9 + number, 7, number + 1))
            self.file(self.dir / 'A.xcassets' / path / ('%d.png' % number), files[-1])
            entry['filename'] = '%d.png' % number
        self.file(self.dir / 'A.xcassets' / path / 'Contents.json', json.dumps({'images': entries or [{'idiom': 'universal', 'scale': '2x', 'filename': '0.png'}], **INFO}))
        return files

    def compiled(self):
        done = self.run_tool(KIT / 'swb/bin/actool', self.dir / 'A.xcassets', '--compile', self.dir, '--platform', 'iphoneos', '--target-device', 'iphone', '--target-device', 'ipad',
                             '--minimum-deployment-target', '16.0')
        listing = self.run_tool(KIT / 'bin/accord', 'inspect', self.dir / 'Assets.car').stdout
        return re.findall(r'(?m)^facet "([^"]+)"', listing), listing, done.stdout + done.stderr

    def test_the_names(self):
        self.folder('Plain.spriteatlas')
        self.image('Plain.spriteatlas/ball.imageset')
        self.image('Plain.spriteatlas/Ace.imageset')
        self.folder('Own.spriteatlas', namespace=True)
        self.image('Own.spriteatlas/flag.imageset')
        self.folder('Level', namespace=True)
        self.folder('Level/Inner.spriteatlas')
        self.image('Level/Inner.spriteatlas/door.imageset')
        names, listing, _ = self.compiled()
        self.assertEqual(sorted(names), ['Ace', 'Level/Inner', 'Level/door', 'Own', 'Own/flag', 'Plain', 'ball'])
        lists = {bytes.fromhex(one) for one in re.findall(r'"tag":1013,"type":"raw","hex":"(\w+)"', listing)}
        inside = lambda *names: struct.pack('<II', len(names), 0) + b''.join(struct.pack('<I', len(one)) + one for one in names)
        self.assertEqual(lists, {inside(b'Ace', b'ball'), inside(b'Own/flag'), inside(b'Level/door')})

    def test_a_picture_for_each_device_and_the_dark_look(self):
        self.folder('S.spriteatlas')
        dark = {'appearances': [{'appearance': 'luminosity', 'value': 'dark'}]}
        files = self.image('S.spriteatlas/p.imageset', {'idiom': 'iphone', 'scale': '2x'}, {'idiom': 'ipad', 'scale': '2x'}, {'idiom': 'ipad', 'scale': '2x', **dark})
        _, listing, _ = self.compiled()
        keys = re.findall(r'(?m)^InternalReference .*"(\d)\.png" +\[([^]]*)\]', listing)
        self.assertEqual([(file, 'Appearance=1' in key, re.search(r'Idiom=(\d)', key)[1]) for file, key in sorted(keys)], [('0', False, '1'), ('1', False, '2'), ('2', True, '2')])
        self.run_tool(KIT / 'bin/accord', 'extract', self.dir / 'Assets.car', self.dir / 'pictures')
        sheets = [pixels(one.read_bytes())[2] for one in (self.dir / 'pictures').glob('ZZZZExplicitly*')]
        for number, file in enumerate(files):
            width, height, rows = pixels(file)
            # A large picture is stored with half of the steps of its colors, by Xcode as well, so each may be one off.
            same = lambda one, two: all(abs(a - b) <= 1 for first, second in zip(one, two) for a, b in zip(first, second))
            found = any(all(same(sheet[y + row][x:x + width], rows[row]) for row in range(height))
                        for sheet in sheets for y in range(len(sheet) - height + 1) for x in range(len(sheet[0]) - width + 1))
            self.assertTrue(found, 'the pixels of picture %d' % number)

    def test_of_two_images_with_one_name_the_second_is_told(self):
        self.image('a/star.imageset')
        self.image('b/star.imageset')
        names, listing, said = self.compiled()
        self.assertEqual(names, ['star'])
        self.assertEqual(len(re.findall(r'"0\.png"', listing)), 1)
        self.assertRegex(said, r'warning: \S+/b/star\.imageset: another image is called star: this one is not in the app')


if __name__ == '__main__':
    unittest.main()
