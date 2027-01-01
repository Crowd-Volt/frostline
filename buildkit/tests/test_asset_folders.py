"""The asset compiler of a kit (assets/patches/0011-folders-and-kinds.patch): folders in a catalog, and the kinds of sets that it cannot make"""
import json
import os
import re
from pathlib import Path

from support import Case, unittest
from test_asset_accents import picture

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
INFO = {'info': {'author': 'xcode', 'version': 1}}


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class Folders(Case):
    def compiled(self):
        """The names in the compiled catalog, and what the tool said"""
        done = self.run_tool(KIT / 'swb/bin/actool', self.dir / 'A.xcassets', '--compile', self.dir, '--platform', 'iphoneos', '--target-device', 'iphone', '--minimum-deployment-target', '16.0')
        return re.findall(r'(?m)^facet "([^"]+)"', self.run_tool(KIT / 'bin/accord', 'inspect', self.dir / 'Assets.car').stdout), done.stdout + done.stderr

    def image(self, path):
        self.file(self.dir / 'A.xcassets' / path / 'one.png', picture())
        self.file(self.dir / 'A.xcassets' / path / 'Contents.json', json.dumps({'images': [{'idiom': 'universal', 'filename': 'one.png'}], **INFO}))

    def test_a_folder_with_a_dot_in_its_name(self):
        self.image('Icons 1.2/star.imageset')
        self.image('v2.0/heart.imageset')
        self.file(self.dir / 'A.xcassets/v2.0/Contents.json', json.dumps({'properties': {'provides-namespace': True}, **INFO}))
        self.assertEqual(self.compiled()[0], ['star', 'v2.0/heart'])

    def test_a_kind_that_is_left_out_is_told(self):
        self.image('plain.imageset')
        self.file(self.dir / 'A.xcassets/Wood.textureset/Contents.json', json.dumps(INFO))
        names, said = self.compiled()
        self.assertEqual(names, ['plain'])
        self.assertRegex(said, r'warning: \S+/Wood\.textureset: a \.textureset is not supported here yet: it is not in the app')


if __name__ == '__main__':
    unittest.main()
