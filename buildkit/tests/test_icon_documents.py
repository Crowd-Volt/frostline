"""The asset compiler of a kit (assets/patches/0013-icon-variants.patch): what an .icon says for one device, one look or a whole group"""
import json
import os
import struct
import zlib
from pathlib import Path

from support import Case, unittest

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
SQUARE = '<svg xmlns="http://www.w3.org/2000/svg" width="400" height="400"><rect width="400" height="400" fill="red"/></svg>'


def pixel(path, x, y):
    """One pixel of a PNG with eight bits a part"""
    data, at, body = path.read_bytes(), 8, b''
    while at < len(data):
        size, kind = struct.unpack_from('>I4s', data, at)
        if kind == b'IHDR':
            width, _, bits, color = struct.unpack_from('>IIBB', data, at + 8)
        body += data[at + 8:at + 8 + size] if kind == b'IDAT' else b''
        at += 12 + size
    parts = {2: 3, 6: 4}[color]
    assert bits == 8
    rows, before = zlib.decompress(body), bytearray(width * parts)
    for row in range(y + 1):
        start = row * (width * parts + 1)
        how, now = rows[start], bytearray(rows[start + 1:start + 1 + width * parts])
        for i in range(len(now)):
            left, up, corner = now[i - parts] if i >= parts else 0, before[i], before[i - parts] if i >= parts else 0
            guess = left + up - corner
            nearest = min((abs(guess - left), 0, left), (abs(guess - up), 1, up), (abs(guess - corner), 2, corner))[2]
            now[i] = (now[i] + (0, left, up, (left + up) // 2, nearest)[how]) & 255
        before = now
    return tuple(before[x * parts:x * parts + 3])


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class Icons(Case):
    def icon(self, layer, **group):
        """Compile an icon of one red square on gray: (the middle of its flat picture, the blend modes in the catalog)"""
        said = {'fill': {'solid': 'gray:0.5,1'}, 'groups': [{'layers': [{'image-name': 'a.svg', 'glass': False, **layer}], 'shadow': {'kind': 'none', 'opacity': 1}, **group}]}
        self.file(self.dir / 'Look.icon/icon.json', json.dumps(said))
        self.file(self.dir / 'Look.icon/Assets/a.svg', SQUARE)
        out = self.dir / 'out'
        out.mkdir()
        self.run_tool(KIT / 'swb/bin/actool', self.dir / 'Look.icon', '--compile', out, '--platform', 'iphoneos', '--app-icon', 'Look', '--target-device', 'iphone',
                      '--minimum-deployment-target', '17.0', '--output-partial-info-plist', out / 'partial.plist')
        car, at, modes = (out / 'Assets.car').read_bytes(), -1, set()
        while (at := car.find(b'\xf4\x03\0\0', at + 1)) >= 0:
            size, count = struct.unpack_from('<II', car, at + 4)
            if 0 < count < 9 and size == 8 + 48 * count:
                modes |= {struct.unpack_from('<I', car, at + 12 + 48 * i + 24)[0] for i in range(count)}
        return pixel(out / 'Look60x60@2x.png', 60, 60), modes

    def test_the_value_for_ios_counts(self):
        gray = lambda white: {'solid': 'gray:%s,1' % white}
        fills = [{'value': gray(0.2)}, {'idiom': 'macOS', 'value': gray(0.8)}, {'idiom': 'square', 'value': gray(0.6)}, {'idiom': 'iOS', 'value': gray(0.4)}]
        self.assertEqual(self.icon({'fill-specializations': fills})[0], (102, 102, 102))

    def test_a_position_for_dark_mode_does_not_end_the_build(self):
        self.assertEqual(self.icon({'position-specializations': [{'appearance': 'dark', 'value': {'scale': 2, 'translation-in-points': [0, 0]}}]})[0], (255, 0, 0))

    def test_blend_modes(self):
        self.assertEqual(self.icon({'blend-mode': 'multiply'}, **{'blend-mode': 'plus-lighter'}), ((255, 128, 128), {0, 1, 27}))

    def test_a_hidden_group(self):
        self.assertEqual(self.icon({}, hidden=True)[0], (128, 128, 128))


if __name__ == '__main__':
    unittest.main()
