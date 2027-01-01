"""swb/bin/launch_images.py and swb/bin/actool, with a stand-in for accord: pictures from before launch storyboards"""
import json
import plistlib
import struct

import support

COMPILER = """
import os, plistlib
words = sys.argv[1:]
if "--output-partial-info-plist" in words:
    with open(words[words.index("--output-partial-info-plist") + 1], "wb") as out:
        plistlib.dump({"CFBundleIconName": "AppIcon"}, out)
"""


def picture(width, height):
    return b'\x89PNG\r\n\x1a\n' + struct.pack('>I4sII', 13, b'IHDR', width, height)


def image(file, idiom='iphone', scale='2x', orientation='portrait', extent='full-screen', **more):
    return {'idiom': idiom, 'scale': scale, 'orientation': orientation, 'extent': extent, 'filename': file, **{name.replace('_', '-'): value for name, value in more.items()}}


class LaunchImages(support.Case):
    def setUp(self):
        super().setUp()
        tools = self.kit()
        self.compiler, self.front = self.stand_in(tools / 'bin/accord', COMPILER), tools / 'swb/bin/actool'

    def compiled(self, images, files, *devices, place='A.xcassets/Launch.launchimage'):
        """(the files in the app, what Info.plist gets, what was said) of a set with IMAGES and FILES, {name: content}"""
        self.file(place + '/Contents.json', json.dumps({'images': images}))
        for name, content in files.items():
            self.file('%s/%s' % (place, name), content)
        app, part = self.dir / 'App.app', self.dir / 'part.plist'
        app.mkdir(exist_ok=True)
        said = self.run_tool(self.front, '--compile', app, '--launch-image', 'Launch', *(word for one in devices for word in ('--target-device', one)), '--output-partial-info-plist', part, self.dir / 'A.xcassets').stderr
        return sorted(one.name for one in app.iterdir()), plistlib.loads(part.read_bytes()), said

    def test_each_picture_gets_its_name_and_its_place_in_info_plist(self):
        images = [image('old.png'), image('four.png', subtype='retina4', minimum_system_version='7.0'), image('pad.png', 'ipad', '1x', 'landscape', minimum_system_version='7.0'),
                  image('x.png', scale='3x', orientation='landscape', subtype='2436h', minimum_system_version='11.0'), {'idiom': 'iphone', 'scale': '1x'}]
        files = {'old.png': picture(640, 960), 'four.png': picture(640, 1136), 'pad.png': picture(1024, 768), 'x.png': picture(2436, 1125)}
        names, info, said = self.compiled(images, files, 'iphone', 'ipad')
        self.assertEqual(names, ['Launch-1100-Landscape-2436h@3x.png', 'Launch-700-568h@2x.png', 'Launch-700-Landscape~ipad.png', 'Launch@2x.png'])
        self.assertEqual((info['CFBundleIconName'], info['UILaunchImageFile'], said), ('AppIcon', 'Launch', ''))
        self.assertEqual([(one['UILaunchImageName'], one['UILaunchImageSize'], one['UILaunchImageOrientation'], one['UILaunchImageMinimumOSVersion']) for one in info['UILaunchImages']], [
            ('Launch-1100-Landscape-2436h', '{375, 812}', 'Landscape', '11.0'), ('Launch-700-568h', '{320, 568}', 'Portrait', '7.0'), ('Launch-700-Landscape', '{768, 1024}', 'Landscape', '7.0')])
        self.assertNotIn('--launch-image', self.said(self.compiler)[0])

    def test_what_has_no_place_is_left_out_and_the_build_goes_on(self):
        images = [image('small.png'), image('photo.jpg', subtype='667h', minimum_system_version='8.0'), image('gone.png', subtype='retina4'), image('odd.png', subtype='999h'), image('pad.png', 'ipad')]
        names, info, said = self.compiled(images, {'small.png': picture(10, 10), 'photo.jpg': b'\xff\xd8', 'odd.png': picture(640, 960), 'pad.png': picture(1536, 2048)}, 'iphone')
        self.assertEqual((names, info), ([], {'CFBundleIconName': 'AppIcon'}))
        for words in ('small.png: it is 10x10 and its place is 640x960', 'photo.jpg: only PNG files are taken on Linux', 'gone.png: it is not there', 'odd.png: no place in a set'):
            self.assertIn(words, said)
        self.assertNotIn('pad.png', said, 'the app is not for an iPad')

    def test_one_for_the_whole_screen_goes_before_one_without_the_bar(self):
        images = [image('whole.png', 'ipad', '1x'), image('bar.png', 'ipad', '1x', extent='to-status-bar')]
        names, _, said = self.compiled(images, {'whole.png': picture(768, 1024), 'bar.png': picture(768, 1004)}, place='A.xcassets/Group/Launch.launchimage')
        self.assertEqual((names, said), (['Launch-Portrait~ipad.png'], ''))
        self.assertEqual((self.dir / 'App.app' / names[0]).read_bytes(), picture(768, 1024))


if __name__ == '__main__':
    support.unittest.main()
