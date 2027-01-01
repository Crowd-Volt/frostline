"""The code that a build writes by itself: the names of assets (swb/asset_symbols.py)."""
import json
import plistlib
import re
import sys

from support import Case, unittest

NEW = ['--platform', 'iphonesimulator', '--minimum-deployment-target', '17.0', '--bundle-identifier', 'dev.example.App', '--generate-swift-asset-symbol-extensions', 'YES',
       '--generate-asset-symbol-framework-support', 'SwiftUI UIKit AppKit']
# What Xcode calls an asset whose name has this form: its name, in Swift, in Objective-C after ACImageName or ACColorName
NAMES = [('TV-16', 'TV_16', '_TV_16'), ('API-ON-24', 'API_ON_24', '_API_ON_24'), ('API-Closed-24', 'apiClosed24', 'APIClosed24'), ('TV', 'TV', 'TV'), ('M', 'M', 'M'),
         ('TVShow-24', 'tvShow24', 'TVShow24'), ('24-API', '_24_API', '_24_API'), ('APIs-24', 'apIs24', 'APIs24'), ('\u00c9T\u00c9-24', '\u00c9T\u00c9_24', '_\u00c9T\u00c9_24'),
         ('menu-icon', 'menuIcon', 'MenuIcon'), ('API_v2.0', 'apiV20', 'APIV20'), ('2x', '_2X', '2X'), ('1.5', '_1_5', '_1_5'), ('open', 'open', 'Open'),
         ('\u00fcber-uns', '\u00fcberUns', 'berUns'), ('PDF Image', 'PDF', 'PDFImage'), ('custom.star', 'customStar', 'CustomStar'), ('share-24x24', 'share24X24', 'Share24X24'), ('TV17', 'TV_17', '_TV_17')]


class AssetNames(Case):
    def catalog(self, *names, space=()):
        for name in names:
            self.file('A.xcassets/%s/Contents.json' % name, '{}')
        for name in space:
            self.file('A.xcassets/%s/Contents.json' % name, json.dumps({'properties': {'provides-namespace': True}}))
        return self.dir / 'A.xcassets'

    def write(self, *names, space=(), options=NEW):
        catalog, out = self.catalog(*names, space=space), self.dir / 'out'
        out.mkdir(exist_ok=True)
        done = self.run_tool(sys.executable, self.kit_once() / 'swb/bin/actool', '--generate-swift-asset-symbols', out / 's.swift', '--generate-objc-asset-symbols', out / 's.h',
                             '--generate-asset-symbol-index', out / 'i.plist', *options, catalog)
        self.assertEqual(done.stderr, '')
        self.swift, self.header = (out / 's.swift').read_text(), (out / 's.h').read_text()
        self.index = plistlib.loads((out / 'i.plist').read_bytes())

    def kit_once(self):
        return self.dir / 'kit' if (self.dir / 'kit').exists() else self.kit()

    def members(self, text=None):
        """{(name in Swift, resource): enclosing namespaces} of the Swift file"""
        return {(found[1], found[2]) for found in re.finditer(r'static let (\S+) = [\w.]+\(name: "([^"]+)"', text or self.swift)}

    def test_names_are_those_of_xcode(self):
        kinds = ('imageset', 'colorset', 'symbolset')
        self.write(*('%s%s.%s' % (place, name, kind) for place in ('', 'CASES/') for name, _, _ in NAMES for kind in kinds), space=['CASES'])
        records = {one['relativePath']: one for each in self.index.values() for one in each}
        for name, swift, objc in NAMES:
            for kind, before in zip(kinds, ('ACImageName', 'ACColorName', 'ACImageName')):
                for place in ('', 'CASES/'):
                    with self.subTest(name=name, kind=kind, place=place):
                        one = records['./%s%s.%s' % (place, name, kind)]
                        self.assertEqual((one['swiftSymbol'], one['objcSymbol']), (swift, before + objc))
                        self.assertIn((swift, place + name), self.members())
                self.assertIn('%s%s AC_SWIFT_PRIVATE = @"%s";' % (before, objc, name), self.header)
        self.assertIn('enum CASES {', self.swift)

    def test_the_last_word_that_says_what_it_is(self):
        self.write('AccentColor.colorset', 'Color.colorset', 'Colorful.colorset', 'RedColor.imageset', 'photoImage.imageset', 'URLImage.imageset', 'theme_color.colorset', 'imageView.imageset')
        self.assertEqual(self.members(), {('accent', 'AccentColor'), ('color', 'Color'), ('colorful', 'Colorful'), ('red', 'RedColor'), ('photo', 'photoImage'), ('URL', 'URLImage'),
                                          ('theme', 'theme_color'), ('imageView', 'imageView')})
        self.assertIn('* const ACImageNamePhotoImage AC_SWIFT_PRIVATE = @"photoImage";', self.header)
        for text in ('static var accent: SwiftUI.Color', 'static var accent: UIKit.UIColor', 'static var red: UIKit.UIImage', 'extension SwiftUI.ShapeStyle where Self == SwiftUI.Color'):
            self.assertIn(text, self.swift)
        self.assertNotIn('AppKit', self.swift)

    def test_a_word_of_swift(self):
        self.write('public.imageset', '2nd.imageset')
        self.assertEqual({name for name, _ in self.members()}, {'`public`', '_2Nd'})

    def test_a_name_that_the_system_has(self):
        """Color.primary stays the system's: Xcode writes no short name for an asset called primary"""
        names = ('primary.colorset', 'RedColor.colorset', 'label.colorset', 'brand.colorset', 'add.imageset', 'Theme/red.colorset')
        self.write(*names, space=['Theme'])
        self.assertEqual({name for name, _ in self.members()}, {'primary', 'red', 'label', 'brand', 'add'})
        places = dict(re.findall(r'^extension ([\w.]+(?: where [^{]*)?) \{\n(.*?)^\}$', self.swift, re.M | re.S))
        short = {place: re.findall(r'^    static var (\w+):', text, re.M) for place, text in places.items()}
        self.assertEqual(short, {'DeveloperToolsSupport.ColorResource': [], 'DeveloperToolsSupport.ImageResource': [], 'UIKit.UIColor': ['brand', 'primary'],
                                 'SwiftUI.Color': ['brand', 'label'], 'SwiftUI.ShapeStyle where Self == SwiftUI.Color': ['brand', 'label'], 'UIKit.UIImage': []})
        self.assertIn('        static var red: SwiftUI.Color', places['SwiftUI.Color'])
        self.assertEqual(self.swift.count('#warning("the asset '), 5)
        self.write(*names, space=['Theme'], options=[*NEW, '--generate-asset-symbol-warnings', 'NO'])
        self.assertNotIn('#warning', self.swift)

    def test_a_name_without_a_letter(self):
        self.write('---.imageset', '\u65e5\u672c.imageset')
        self.assertEqual(self.members(), {('\u65e5\u672c', '\u65e5\u672c')})
        self.assertNotIn('const', self.header)

    def test_two_assets_with_one_name(self):
        self.write('some-name.imageset', 'Some Name.imageset', 'photo.imageset', 'photo.symbolset')
        self.assertEqual(len([name for name, _ in self.members() if name == 'someName']), 1)
        self.assertEqual(self.swift.count('static let photo ='), 1)
        self.assertEqual(self.swift.count('#warning('), 1)
        self.assertEqual(self.header.count('* const ACImageNamePhoto '), 1)
        self.assertIn('#warning the asset photo', self.header)

    def test_a_picture_and_a_namespace_with_one_name(self):
        self.write('menu.imageset', 'menu/top.imageset', space=['menu'])
        self.assertEqual(self.members(), {('menu', 'menu'), ('top', 'menu/top')})
        self.assertIn('enum Menu {', self.swift)

    def test_a_name_in_a_namespace_has_shortcuts_too(self):
        """view.backgroundColor = .Theme.sticky"""
        self.write('Sticky.colorset', 'Theme/Sticky.colorset', 'Theme/dark mode/Line.colorset', 'Theme/Logo.imageset', space=['Theme', 'Theme/dark mode'])
        places = dict(re.findall(r'^extension ([\w.]+(?: where [^{]*)?) \{\n(.*?)^\}$', self.swift, re.M | re.S))
        colour = '''    static var sticky: %(value)s { .init(%(label)sDeveloperToolsSupport.ColorResource.sticky) }
    enum Theme {
        static var sticky: %(value)s { .init(%(label)sDeveloperToolsSupport.ColorResource.Theme.sticky) }
        enum DarkMode {
            static var line: %(value)s { .init(%(label)sDeveloperToolsSupport.ColorResource.Theme.DarkMode.line) }
        }
    }
'''
        self.assertEqual(places['UIKit.UIColor'], colour % {'value': 'UIKit.UIColor', 'label': 'resource: '})
        self.assertEqual(places['SwiftUI.Color'], colour % {'value': 'SwiftUI.Color', 'label': ''})
        self.assertEqual(places['SwiftUI.ShapeStyle where Self == SwiftUI.Color'], '    static var sticky: SwiftUI.Color { .init(DeveloperToolsSupport.ColorResource.sticky) }\n')
        self.assertIn('    enum Theme {\n        static var logo: UIKit.UIImage { .init(resource: DeveloperToolsSupport.ImageResource.Theme.logo) }\n    }\n', places['UIKit.UIImage'])

    def test_a_namespace_with_a_word_of_swift(self):
        """X.Type is the type of X in Swift, so a type of that name inside of X cannot be reached."""
        spaces = {'any': '`Any`', 'default': 'Default', 'Configuration': 'Configuration'}
        self.write(*(name + '/Line.colorset' for name in (*spaces, 'Type', 'protocol', 'Self')), space=[*spaces, 'Type', 'protocol', 'Self'])
        self.assertEqual(set(re.findall(r'^    enum (\S+) \{', self.swift, re.M)), set(spaces.values()))
        self.assertIn('static var line: UIKit.UIColor { .init(resource: DeveloperToolsSupport.ColorResource.`Any`.line) }', self.swift)
        self.assertEqual(re.findall(r'#warning\("the assets in the folder (\S+) have no names', self.swift), ['Self', 'Type', 'protocol'])
        self.assertIn('Type/Line', self.header)

    def test_without_shortcuts(self):
        self.write('a.imageset', options=[*NEW[:6], '--generate-swift-asset-symbol-extensions', 'NO'])
        self.assertIn('static let a = ', self.swift)
        self.assertNotIn('static var', self.swift)

    def test_an_app_for_an_older_ios_brings_the_two_types(self):
        self.write('a.imageset', options=['--platform', 'iphonesimulator', '--minimum-deployment-target', '16.0'])
        self.assertIn('struct ImageResource: Hashable', self.swift)
        self.assertNotIn('DeveloperToolsSupport', self.swift)

    def test_an_app_for_ios_12_or_10(self):
        self.write('a.imageset', 'b.colorset', options=['--platform', 'iphonesimulator', '--minimum-deployment-target', '12.0'])
        since = {place: before for before, place in re.findall(r'^(@available\(.*\)\n|)extension ([\w.]+(?: where .*)?) \{$', self.swift, re.M) if '.' in place}
        self.assertEqual(set(since), {'UIKit.UIColor', 'UIKit.UIImage', 'SwiftUI.Color', 'SwiftUI.Image', 'SwiftUI.ShapeStyle where Self == SwiftUI.Color'})
        for place, before in since.items():
            self.assertIn('(iOS 13.0, ' if place.startswith('SwiftUI') else '(iOS 11.0, ', before, place)

    def test_an_app_with_a_type_of_that_name(self):
        """Kingfisher has an ImageResource too. The compiler takes the app's own when the system's is not called by its full name."""
        self.write('a.imageset', 'b.colorset', 'Space/c.imageset', space=['Space'])
        self.assertEqual(re.findall(r'(?<![.\w])(?:Color|Image)Resource\b', self.swift), [])
        for text in ('extension DeveloperToolsSupport.ImageResource {', 'static let c = DeveloperToolsSupport.ImageResource(name: "Space/c"', '.init(resource: DeveloperToolsSupport.ImageResource.a)'):
            self.assertIn(text, self.swift)

    def test_tags(self):
        self.file('A.xcassets/a.imageset/Contents.json', json.dumps({'properties': {'on-demand-resource-tags': ['b', 'a']}}))
        self.file('A.xcassets/c.imageset/Contents.json', '{}')
        done = self.run_tool(sys.executable, self.kit() / 'swb/bin/actool', '--print-asset-tag-combinations', self.dir / 'A.xcassets')
        self.assertEqual(plistlib.loads(done.stdout.encode()), {'com.apple.actool.asset-tag-combinations': [['a', 'b']]})


if __name__ == '__main__':
    unittest.main()
