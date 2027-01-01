"""The asset compiler of a kit (assets/patches/0010-symbols.patch): what a custom symbol says of its colors and its direction"""
import json
import os
import re
from pathlib import Path

from support import Case, unittest
from test_vector_pictures import pixels

KIT = Path(os.environ.get('BKIT_PREFIX', '/nowhere'))
TEMPLATE = '''<svg xmlns="http://www.w3.org/2000/svg"><text id="template-version">Template v.5.0</text>
<g id="Guides"><line id="Baseline-M" x1="0" x2="9" y1="100" y2="100"/><line id="Capline-M" x1="0" x2="9" y1="30" y2="30"/>
<line id="left-margin-Regular-M" x1="10" x2="10" y1="0" y2="9"/><line id="right-margin-Regular-M" x1="90" x2="90" y1="0" y2="9"/></g>
<g id="Symbols"><g id="Regular-M"%s><path d="M20 50h60v50h-60z"/></g></g></svg>'''


@unittest.skipUnless((KIT / 'bin/accord').is_file(), 'BKIT_PREFIX names no kit')
class Symbols(Case):
    def compiled(self, name, properties=(), entries=({},), look=''):
        """What the compiled catalog holds for each drawing: its key, the number of its rendering and its flag for a turn"""
        at = self.dir / name
        self.file(at / 'A.xcassets/Contents.json', '{"info": {"author": "xcode", "version": 1}}')
        symbols = []
        for number, entry in enumerate(entries):
            self.file(at / ('A.xcassets/one.symbolset/%d.svg' % number), TEMPLATE % look)
            symbols.append({'idiom': 'universal', 'filename': '%d.svg' % number, **entry})
        self.file(at / 'A.xcassets/one.symbolset/Contents.json', json.dumps({'symbols': symbols, 'properties': dict(properties), 'info': {'author': 'xcode', 'version': 1}}))
        self.run_tool(KIT / 'swb/bin/actool', at / 'A.xcassets', '--compile', at, '--platform', 'iphonesimulator', '--target-device', 'iphone', '--target-device', 'ipad',
                      '--minimum-deployment-target', '17.0')
        listing = self.run_tool(KIT / 'bin/accord', 'inspect', at / 'Assets.car').stdout
        drawn = re.findall(r'(?m)^\S+ +\S+ +@\d SVG +"[^"]+" +\[([^]]*)\]\n((?: .*\n)+)', listing)
        self.assertTrue(drawn, listing)
        car = (at / 'Assets.car').read_bytes()
        turned = [int.from_bytes(car[one.start() + 8:one.start() + 12], 'little') & 0x40 for one in re.finditer(b'ISTC', car)]
        return [(dict(word.split('=') for word in key.split()), bytes.fromhex(re.search(r'"tag":1019,"type":"raw","hex":"(\w+)"', rest)[1])[4]) for key, rest in drawn], turned

    def test_how_it_is_rendered(self):
        for word, number in (None, 0), ('template', 1), ('multicolor', 2), ('hierarchical', 3), ('palette', 4):
            with self.subTest(word):
                drawn, _ = self.compiled('as-%s' % word, {'symbol-rendering-intent': word} if word else {})
                self.assertEqual([rendering for _, rendering in drawn], [number])

    def test_a_symbol_for_one_direction_is_turned_around(self):
        left, right = {'language-direction': 'left-to-right'}, {'language-direction': 'right-to-left'}
        for name, entries, keys, turns in (('any', [{}], [None], False), ('left', [left], ['5'], True), ('both', [left, right], ['4', '5'], False)):
            with self.subTest(name):
                drawn, turned = self.compiled(name, entries=entries)
                self.assertEqual(sorted((key.get('Direction') for key, _ in drawn), key=str), keys)
                self.assertTrue(turned)
                self.assertEqual({bool(one) for one in turned}, {turns})

    def test_the_lines_of_its_own_group_hold(self):
        """The small picture, which the phone takes for the usual size, is a frame and not a filled box"""
        for name, look, middle in ('box', '', 255), ('frame', ' fill="none" stroke="black" stroke-width="4"', 0):
            with self.subTest(name):
                self.compiled(name, look=look)
                self.run_tool(KIT / 'bin/accord', 'extract', self.dir / name / 'Assets.car', self.dir / name / 'pictures')
                width, height, rows = pixels(max((self.dir / name / 'pictures').glob('0.svg.Scale3*')).read_bytes())
                self.assertEqual(rows[height // 2][width // 2][3], middle)


if __name__ == '__main__':
    unittest.main()
