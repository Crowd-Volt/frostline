"""The texture atlases of a kit (swb/bin/TextureAtlas, assets/patches/0008-texture-atlases.patch): a folder of pictures for SpriteKit"""
import os
import plistlib
import re
import struct
import zlib
from pathlib import Path

from support import Case, unittest

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
RED, CLEAR = (200, 30, 40, 255), (0, 0, 0, 0)


def png(rows):
    """A picture of ROWS of (red, green, blue, alpha)"""
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    pixels = b''.join(b'\0' + b''.join(map(bytes, row)) for row in rows)
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', len(rows[0]), len(rows), 8, 6, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(pixels)) + chunk(b'IEND', b'')


def numbers(text):
    return [int(one) for one in re.findall(r'\d+', text)]


@unittest.skipUnless((KIT / 'swb/bin/TextureAtlas').is_file() and (KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class TextureAtlas(Case):
    def atlas(self, pictures, *words, name='Coins', code=0):
        """What the tool makes of PICTURES: (its words, the names in the folder, {picture: (large picture, what the list says)})"""
        for path, data in pictures.items():
            self.file(f'{name}.atlas/{path}', data)
        done = self.run_tool(KIT / 'swb/bin/TextureAtlas', *words, self.dir / (name + '.atlas'), self.dir / 'App.app', code=code)
        folder = next(iter((self.dir / 'App.app').glob('*.atlasc')), None)
        if folder is None:
            return done.stderr, [], {}
        made = plistlib.loads(next(folder.glob('*.plist')).read_bytes())
        self.assertEqual((made['format'], made['version']), ('APPL', 1))
        for large in made['images']:
            self.assertEqual(list(struct.unpack('>II', (folder / large['path']).read_bytes()[16:24])), numbers(large['size']))
        return done.stderr, sorted(path.name for path in folder.iterdir()), {one['name']: (large['path'], one) for large in made['images'] for one in large['subimages']}

    def test_the_list_says_what_was_cut_off_as_xcodes_does(self):
        # Six wide and five high: one empty column to the left, two empty rows below.
        cut = [[CLEAR] + [RED] * 5] * 3 + [[CLEAR] * 6] * 2
        said, names, found = self.atlas({'coin@3x.png': png(cut), 'tile@3x.png': png([[RED] * 30] * 18)})
        self.assertEqual((said, names), ('', ['Coins.1@3x.png', 'Coins.plist']))
        words = {name: [one[key] for key in ('spriteOffset', 'spriteSourceSize', 'isFullyOpaque', 'textureRotated', 'aliases')] for name, (_, one) in found.items()}
        self.assertEqual(words, {'coin@3x.png': ['{1, 2}', '{6, 5}', True, False, []], 'tile@3x.png': ['{0, 0}', '{30, 18}', True, False, []]})
        (x, y, wide, high), (left, top, width, height) = (numbers(found[name][1]['textureRect']) for name in ('coin@3x.png', 'tile@3x.png'))
        self.assertEqual((wide, high, width, height), (5, 3, 30, 18))
        self.assertTrue(x + wide < left or left + width < x or y + high < top or top + height < y)

    def test_each_scale_and_device_has_its_own_large_picture(self):
        dot = png([[RED] * 4] * 4)
        said, names, found = self.atlas({'a.png': dot, 'a@2x.png': dot, 'a@2X~iPad.png': dot, 'a@3x~ipad.png': dot, 'sub/b c.PNG': dot, 'notes.txt': b'', '.hidden.png': b''}, name='My game')
        self.assertEqual(names, ['My%20game.1.png', 'My%20game.2@2x.png', 'My%20game.3@2x~ipad.png', 'My%20game.4~ipad.png', 'My%20game.plist'])
        self.assertEqual({name: large for name, (large, _) in found.items()}, {
            'a.png': names[0], 'b%20c.PNG': names[0], 'a@2x.png': names[1], 'a@2X~iPad.png': names[2], 'a@3x~ipad.png': names[3]})
        self.assertRegex(said, r'My game\.atlas: warning: notes\.txt is not in the atlas')

    def test_the_options_of_the_build(self):
        long = {'long.png': png([[RED] * 2049])}
        said, names, _ = self.atlas(long, code=1)
        self.assertRegex(said, r'Coins\.atlas: error: long\.png is 2049 x 1 pixels .*TEXTURE_ATLAS_MAXIMUM_SIZE')
        self.assertEqual(names, [])
        self.file('App.app/Coins.atlasc/Coins.9.png', b'of the last time')
        self.assertEqual(self.atlas(long, '-s 2', '-f 5', '-g')[:2], ('', ['Coins.1.png', 'Coins.plist']))
        self.assertIn('warning: TEXTURE_ATLAS_FORMAT', self.atlas(long, '-s 2', '-f 5')[0])
        self.assertIn('error: broken.png', self.atlas({'broken.png': b'no picture'}, '-s 2', code=1)[0])


if __name__ == '__main__':
    unittest.main()
