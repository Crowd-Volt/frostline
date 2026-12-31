"""The asset compiler of a kit (assets/patches/0007-accents.patch): an accent in the name of an asset or of its picture"""
import json
import os
import struct
import zlib
from pathlib import Path

from support import Case, unittest

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
ONE, TWO = 'Caf\u00e9', 'Cafe\u0301'  # the same name: an accented letter, and a letter with an accent of its own


def picture():
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 8, 8, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress((b'\0' + b'\x20\x80\xc0' * 8) * 8)) + chunk(b'IEND', b'')


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class Accents(Case):
    def test_the_name_is_stored_as_ios_looks_it_up_and_the_picture_is_found(self):
        for name, disk, listed in (ONE, ONE, ONE), (TWO, ONE, TWO), (ONE, TWO, ONE):
            with self.subTest(name=ascii(name), disk=ascii(disk), listed=ascii(listed)):
                at = self.dir / ascii(name + disk + listed).strip("'").replace('\\', '-')
                self.file(at / 'Assets.xcassets/Contents.json', '{"info": {"author": "xcode", "version": 1}}')
                self.file(at / ('Assets.xcassets/%s.imageset/%s.png' % (name, disk)), picture())
                self.file(at / ('Assets.xcassets/%s.imageset/Contents.json' % name),
                          json.dumps({'images': [{'idiom': 'universal', 'filename': listed + '.png'}], 'info': {'author': 'xcode', 'version': 1}}))
                self.run_tool(KIT / 'swb/bin/actool', at / 'Assets.xcassets', '--compile', at, '--platform', 'iphoneos', '--target-device', 'iphone', '--minimum-deployment-target', '16.0')
                car = (at / 'Assets.car').read_bytes()
                self.assertIn(TWO.encode(), car)
                self.assertNotIn(ONE.encode() + b'\0', car)


if __name__ == '__main__':
    unittest.main()
