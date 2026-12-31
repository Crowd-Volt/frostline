"""The asset compiler of a kit (assets/patches/0006-alternate-icons.patch): the icons that an app can change to"""
import json
import os
import plistlib
import re
import struct
import zlib
from pathlib import Path

from support import Case, unittest

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))


def picture(size):
    chunk = lambda kind, data: struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    row = b'\0' + b'\x20\x80\xc0' * size
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 2, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(row * size)) + chunk(b'IEND', b'')


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class AlternateIcons(Case):
    def icons(self, *words, target='16.0'):
        """What actool writes for four icon sets: (the names in Assets.car, the loose files, the icons in the Info.plist)"""
        catalog = self.dir / 'Assets.xcassets'
        self.file(catalog / 'Contents.json', '{"info": {"author": "xcode", "version": 1}}')
        for name, size in ('Main', 1024), ('Alt', 1024), ('Other', 1024), ('Small', 500):
            self.file(catalog / (name + '.appiconset') / 'i.png', picture(size))
            self.file(catalog / (name + '.appiconset') / 'Contents.json',
                      json.dumps({'images': [{'filename': 'i.png', 'idiom': 'universal', 'platform': 'ios', 'size': '1024x1024'}], 'info': {'author': 'xcode', 'version': 1}}))
        out = self.dir / 'out'
        out.mkdir()
        self.run_tool(KIT / 'swb/bin/actool', catalog, '--compile', out, '--output-partial-info-plist', out / 'partial.plist', '--platform', 'iphoneos', '--app-icon', 'Main',
                      '--target-device', 'iphone', '--target-device', 'ipad', '--minimum-deployment-target', target, *words)
        car = (out / 'Assets.car').read_bytes()
        found = [name for name in ('Alt', 'Main', 'Other', 'Small') if re.search(rb'(?<![\w.])%s(?![\w.])' % name.encode(), car)]
        said = plistlib.loads((out / 'partial.plist').read_bytes())
        self.assertEqual(said['CFBundleIcons'].get('CFBundleAlternateIcons'), said['CFBundleIcons~ipad'].get('CFBundleAlternateIcons'))
        self.assertEqual(said['CFBundleIcons']['CFBundlePrimaryIcon'], {'CFBundleIconFiles': ['Main60x60'], 'CFBundleIconName': 'Main'})
        return found, sorted(path.name for path in out.glob('*.png')), said['CFBundleIcons'].get('CFBundleAlternateIcons')

    MAIN = ['Main60x60@2x.png', 'Main76x76@2x~ipad.png']

    def test_the_named_ones_are_in_the_app(self):
        self.assertEqual(self.icons('--alternate-app-icon', 'Alt'), (['Alt', 'Main'], self.MAIN, {'Alt': {'CFBundleIconName': 'Alt'}}))

    def test_all_of_them_but_not_one_with_a_picture_of_another_size(self):
        self.assertEqual(self.icons('--include-all-app-icons'), (['Alt', 'Main', 'Other'], self.MAIN, {'Alt': {'CFBundleIconName': 'Alt'}, 'Other': {'CFBundleIconName': 'Other'}}))

    def test_an_app_for_ios_14_needs_their_files_too(self):
        self.assertEqual(self.icons('--alternate-app-icon', 'Alt', target='14.0'), (['Alt', 'Main'], ['Alt60x60@2x.png', 'Alt76x76@2x~ipad.png'] + self.MAIN, {
            'Alt': {'CFBundleIconFiles': ['Alt60x60', 'Alt76x76'], 'CFBundleIconName': 'Alt'}}))


if __name__ == '__main__':
    unittest.main()
