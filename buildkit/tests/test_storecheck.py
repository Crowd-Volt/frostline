"""flb ipa --check: one app without a mistake, made by the test, and then one mistake after another in it"""
import datetime
import hashlib
import plistlib
import re
import shutil
import struct
import sys
import unittest
import zipfile
import zlib
from pathlib import Path

from support import ROOT, Case, load, macho, universal
from test_catalogs import IOS, catalog, picture

load('flb')
sys.path.insert(0, str(ROOT / 'swb'))
import seals  # noqa: E402
import storecheck  # noqa: E402

CERTIFICATE = b'0\x82 the certificate of this test'
TURNS = ['UIInterfaceOrientation' + one for one in ('Portrait', 'PortraitUpsideDown', 'LandscapeLeft', 'LandscapeRight')]
SHARED = {'NSPrivacyAccessedAPIType': 'NSPrivacyAccessedAPICategoryUserDefaults', 'NSPrivacyAccessedAPITypeReasons': ['CA92.1']}
DEFAULTS = '_OBJC_CLASS_$_NSUserDefaults'
PLIST = {'CFBundleShortVersionString': '1.0', 'CFBundleVersion': '7', 'CFBundleSupportedPlatforms': ['iPhoneOS'], 'MinimumOSVersion': '17.0', 'DTCompiler': 'c', 'DTPlatformBuild': '1',
         'DTPlatformName': 'iphoneos', 'DTPlatformVersion': '27.3', 'DTSDKBuild': '1', 'DTSDKName': 'iphoneos27.3', 'DTXcode': '2730', 'DTXcodeBuild': '1', 'UIRequiredDeviceCapabilities': ['arm64']}
APP = {**PLIST, 'CFBundleExecutable': 'App', 'CFBundleIdentifier': 'dev.example.App', 'CFBundlePackageType': 'APPL', 'UIDeviceFamily': [1, 2], 'UILaunchScreen': {}, 'BuildMachineOSBuild': '1',
       'UIApplicationSceneManifest': {}, 'UISupportedInterfaceOrientations~ipad': TURNS, 'ITSAppUsesNonExemptEncryption': False,
       'CFBundleIcons': {'CFBundlePrimaryIcon': {'CFBundleIconName': 'AppIcon', 'CFBundleIconFiles': ['AppIcon60x60']}}}
MORE = {**PLIST, 'CFBundleExecutable': 'More', 'CFBundleIdentifier': 'dev.example.App.More', 'CFBundlePackageType': 'XPC!', 'NSExtension': {'NSExtensionPointIdentifier': 'com.apple.share-services'}}
KIT = {**PLIST, 'CFBundleExecutable': 'Kit', 'CFBundleIdentifier': 'dev.example.Kit', 'CFBundlePackageType': 'FMWK'}


def program(kind=2, sdk=27, oldest=17, takes=(), claims=None, pie=True, encryptable=True, bitcode=False, bundle=None, team=None, words=b'', certificate=CERTIFICATE):
    """A program that is signed: for nobody, or for TEAM with the CERTIFICATE. BUNDLE: (Info.plist, CodeResources) that belong to it"""
    names = b'\0' + b''.join(name.encode() + b'\0' for name in takes)
    names += b'\0' * (-len(names) % 8)
    table = b''.join(struct.pack('<IBBHQ', names.index(name.encode()), 1, 0, 0, 0) for name in takes)
    parts = [struct.pack('<IIIIII', 0x32, 24, 2, oldest << 16, sdk << 16, 0)]
    parts += [struct.pack('<IIIIII', 0x2c, 24, 0, 0, 0, 0)] * encryptable + [struct.pack('<II16sQQQQIIII', 0x19, 72, b'__LLVM', 0, 0, 0, 0, 0, 0, 0, 0)] * bitcode
    behind = 32 + sum(map(len, parts)) + 72 + 24 + 16
    parts += [struct.pack('<II16sQQQQIIII', 0x19, 72, b'__LINKEDIT', 0, 0, behind, 0, 0, 0, 0, 0)]
    parts += [struct.pack('<IIIIII', 2, 24, behind, len(takes), behind + len(table), len(names))]
    text = plistlib.dumps(claims or {})
    blobs = {5: struct.pack('>II', 0xfade7171, 8 + len(text)) + text, 0x10000: struct.pack('>II', 0xfade0b01, 8 + len(certificate) * bool(team)) + certificate * bool(team)}

    def whole(signature):
        made = bytearray(macho(kind, b''.join(parts) + struct.pack('<IIII', 0x1d, 16, limit, len(signature)), len(parts) + 1, rest=table + names + words))
        struct.pack_into('<I', made, 24, 0x200000 * pie)
        return bytes(made) + signature

    def sign(code):
        pages = [hashlib.sha256(code[at:at + 4096]).digest() for at in range(0, len(code), 4096)]
        special = [hashlib.sha256(one).digest() if one else bytes(32) for one in (blobs[5], None, bundle and bundle[1], None, bundle and bundle[0])]
        said = b'dev.example\0' + (team or '').encode() + b'\0'
        head = struct.pack('>IIIIIIIBBBBI', 0x20200, 0 if team else 2, 52 + len(said) + 160, 52, 5, len(pages), len(code), 32, 2, 0, 12, 0) + struct.pack('>II', 0, 64 if team else 0)
        directory = struct.pack('>II', 0xfade0c02, 52 + len(said) + 160 + 32 * len(pages)) + head + said + b''.join(special) + b''.join(pages)
        there, at, index = {0: directory, **blobs}, 12 + 8 * 3, b''
        for place, one in there.items():
            index += struct.pack('>II', place, at)
            at += len(one)
        return struct.pack('>III', 0xfade0cc0, at, 3) + index + b''.join(there.values())

    limit = behind + len(table) + len(names) + len(words)
    size = len(sign(bytes(limit)))
    return whole(sign(whole(bytes(size))[:limit]))


def png(alpha=255, way=0, size=1024, spot=None):
    """A PNG file of one colour, each row packed in the WAY 0 to 4 of the format, with a SPOT (row, column) that is clear"""
    rows, above = b'', bytes(4 * size)
    plain = b'\x10\x20\x30' + bytes([alpha])
    for one in range(size):
        row = bytearray(plain * size)
        if spot and spot[0] == one:
            row[4 * spot[1] + 3] = 0
        packed = bytearray()
        if way < 3 and (spot is None or way < 2) and way != 1:
            packed = row if way == 0 else bytearray((value - up) & 255 for value, up in zip(row, above))
        else:
            for at, value in enumerate(row):
                left, up, corner = row[at - 4] if at > 3 else 0, above[at], above[at - 4] if at > 3 else 0
                near = left + up - corner
                guess = {1: left, 2: up, 3: (left + up) // 2, 4: min((left, up, corner), key=lambda two: abs(near - two))}[way]
                packed.append((value - guess) & 255)
        rows += bytes([way]) + packed
        above = bytes(row)

    def part(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
    return b'\x89PNG\r\n\x1a\n' + part(b'IHDR', struct.pack('>IIBBBBB', size, size, 8, 6, 0, 0, 0)) + part(b'IDAT', zlib.compress(rows, 1)) + part(b'IEND', b'')


def assets(size=1024, name='AppIcon', **more):
    return catalog(IOS, [({17: 100, 12: 1}, picture('icon.png', size, size, form=11, pieces=[]))], {100: {12: 2}},
                   FACETKEYS=[(name.encode() + b'\0', struct.pack('<HHHHHHHHH', 0, 0, 3, 1, 85, 2, 220, 17, 100))], **more)


def seal(place, **words):
    """Write the program of the bundle PLACE, signed, and the list of its files"""
    about, main = (place / 'Info.plist').read_bytes(), place / plistlib.loads((place / 'Info.plist').read_bytes())['CFBundleExecutable']
    listed = {str(one.relative_to(place)): {'hash2': hashlib.sha256(one.read_bytes()).digest()} for one in place.rglob('*')
              if one.is_file() and one not in (place / 'Info.plist', place / 'PkgInfo', main) and one.parent != place / '_CodeSignature'}
    listed = plistlib.dumps({'files2': listed, 'rules2': {'^.*': True, r'^Info\.plist$': {'omit': True, 'weight': 20.0}, r'^PkgInfo$': {'omit': True, 'weight': 20.0}}})
    (place / '_CodeSignature').mkdir(exist_ok=True)
    (place / '_CodeSignature/CodeResources').write_bytes(listed)
    main.write_bytes(program(bundle=(about, listed), **words))


class Checked(Case):
    def app(self, info=None, extension=None, library=None, main=None, more=None, kit=None, team=None, files=None, profile=None):
        """App.app with an extension and a framework. Each word changes one part of it; None as a value in a plist takes the key away"""
        app = self.dir / 'App.app'
        shutil.rmtree(app, ignore_errors=True)
        for place, base, change, words in ((app / 'Frameworks/Kit.framework', KIT, library, {'kind': 6, **(kit or {})}), (app / 'PlugIns/More.appex', MORE, extension, more or {}),
                                           (app, APP, info, main or {})):
            self.file(place / 'Info.plist', plistlib.dumps({key: value for key, value in {**base, **(change or {})}.items() if value is not None}))
            if place == app:
                for name, data in {'Assets.car': assets(), 'AppIcon60x60@2x.png': b'png', 'PkgInfo': b'APPL????', **(files or {})}.items():
                    if data is not None:
                        self.file(app / name, data)
            if profile and place.suffix != '.framework':
                self.file(place / 'embedded.mobileprovision', b'0\x82..' + plistlib.dumps({**profile, 'Entitlements': {
                    'application-identifier': 'TEAM.' + base['CFBundleIdentifier'], **profile.get('Entitlements', {})}}) + b'..')
            seal(place, team=team, **words)
        return app

    def pack(self, app, *more):
        out = self.dir / 'App.ipa'
        with zipfile.ZipFile(out, 'w') as made:
            for one in sorted(app.rglob('*')):
                if one.is_file():
                    made.write(one, 'Payload/' + str(one.relative_to(app.parent)))
            for name, data in more:
                made.writestr(name, data)
        return out

    def names(self, look, phone=(), store=(), notes=()):
        """LOOK has as many mistakes of each kind as there are patterns, and each fits its own"""
        for title, there, wanted in ('phone', look.phone, phone), ('store', look.store, store), ('notes', look.notes, notes):
            self.assertEqual(len(there), len(wanted), (title, there))
            for one, pattern in zip(there, wanted):
                self.assertRegex(one, pattern, title)

    def see(self, path=None, reader=None, **words):
        return storecheck.Look(path or self.app(**words), reader)


class Sound(Checked):
    def test_an_app_without_a_mistake(self):
        look = self.see()
        self.names(look)
        self.assertRegex(look.unseen[0], 'whether the icon')                        # without the kit's reader of pictures
        self.assertRegex(look.unseen[1], 'it is signed for nobody')
        self.names(self.see(self.pack(self.app())))
        self.assertEqual(look.what, 'App.app, dev.example.App 1.0 (7)')

    def test_an_app_that_is_signed_with_a_certificate(self):
        profile = {'DeveloperCertificates': [CERTIFICATE], 'TeamIdentifier': ['TEAM'], 'ExpirationDate': datetime.datetime(2999, 1, 1)}
        look = self.see(team='TEAM', profile=profile)
        self.names(look)
        self.assertNotIn('nobody', ' '.join(look.unseen))

    def test_nothing_is_changed(self):
        app = self.app()
        before = {one: one.read_bytes() for one in app.rglob('*') if one.is_file()}
        self.see(app)
        self.assertEqual({one: one.read_bytes() for one in app.rglob('*') if one.is_file()}, before)


class Container(Checked):
    def ipa(self, *more):
        return self.see(self.pack(self.app(), *more))

    def test_what_a_mac_leaves_behind_and_what_lies_beside_payload(self):
        self.names(self.ipa(('__MACOSX/Payload/._App.app', b''), ('Payload/App.app/.DS_Store', b''), ('notes.txt', b'')),
                   phone=['App.app: .DS_Store came after it was signed'], store=['the Finder of a Mac leaves behind: .*DS_Store', 'it holds notes.txt beside Payload'])

    def test_no_app_and_two_apps(self):
        self.names(self.ipa(('Payload/Two.app/Info.plist', b'')), phone=['one app in the folder Payload, and holds App.app, Two.app'])
        with zipfile.ZipFile(self.dir / 'Empty.ipa', 'w') as made:
            made.writestr('App.app/Info.plist', b'')
        self.names(self.see(self.dir / 'Empty.ipa'), phone=['and holds none'], store=['it holds App.app beside Payload'])

    def test_nothing_is_written_outside_the_folder_it_is_unpacked_into(self):
        self.names(self.ipa(('Payload/App.app/../../../../../../../../tmp/ship-outside', b'x')), phone=['does not stay in the folder'])
        self.names(self.ipa(('/tmp/ship-outside', b'x')), phone=['does not stay in the folder'])
        link = zipfile.ZipInfo('Payload/App.app/out')
        link.external_attr = 0o120777 << 16
        self.names(self.ipa((link, str(self.dir))), phone=['the link Payload/App.app/out leads out of the app'])
        self.names(self.ipa((link, '../../x')), phone=['leads out of the app'])
        self.names(self.ipa((link, 'PlugIns'), ('Payload/App.app/out/x', b'x')), phone=['a file below a link'])
        self.assertFalse(Path('/tmp/ship-outside').exists())

    def test_a_link_inside_the_app_is_none(self):
        link = zipfile.ZipInfo('Payload/App.app/PlugIns/same')
        link.external_attr = 0o120777 << 16
        self.names(self.ipa((link, '../Assets.car')), phone=['PlugIns/same came after it was signed'])

    def test_an_app_that_is_too_large(self):
        largest, storecheck.LARGEST = storecheck.LARGEST, 10
        self.addCleanup(setattr, storecheck, 'LARGEST', largest)
        self.names(self.ipa(), store=['it is larger than'])

    def test_what_is_no_app_at_all(self):
        for path in (self.file('a.txt'), self.file('b.ipa', b'x'), self.dir / 'none.ipa', self.dir):
            with self.assertRaises(storecheck.Unusable):
                self.see(path)


class Plists(Checked):
    def test_one_that_cannot_be_read(self):
        for data in b'', b'{', b'<?xml version="1.0"?><plist><dict><key>', plistlib.dumps(['a']):
            app = self.app()
            self.file(app / 'Info.plist', data)
            self.names(self.see(app), phone=['App.app has no Info.plist that can be read'])
        app = self.app()
        self.file(app / 'PlugIns/More.appex/Info.plist', b'{')
        self.assertIn('PlugIns/More.appex has no Info.plist that can be read', self.see(app).phone)

    def test_a_value_of_another_kind_ends_nothing(self):
        for change in {'UIDeviceFamily': 'x'}, {'CFBundleIcons': ['x']}, {'UIApplicationSceneManifest': 'x'}, {'UISupportedInterfaceOrientations~ipad': 5}, {'CFBundleIdentifier': ['x']}, {'NSExtension': 'x'}:
            look = self.see(info=change, extension=change)
            self.assertTrue(look.phone + look.store, change)

    def test_versions_and_identifier(self):
        four = '.'.join('1000')
        self.names(self.see(info={'CFBundleVersion': '1.0b2', 'CFBundleShortVersionString': four}, extension={'CFBundleVersion': '1.0b2', 'CFBundleShortVersionString': four}),
                   store=[f"String of App.app is '{four}'; .*90060", 'Version of App.app .*90058', 'String of More.appex .*90060', 'Version of More.appex .*90058'])
        self.names(self.see(library={'CFBundleIdentifier': 'dev.example.my_kit'}), store=["Kit.framework is 'dev.example.my_kit'; .*90049"])

    def test_a_word_that_no_build_filled_in(self):
        self.names(self.see(info={'Deep': {'List': ['x', '$(MARKETING_VERSION)']}, 'Price': '$5 (new)'}), store=[r'App.app has a word that no build filled in: List = \$\(MARKETING_VERSION\)$'])

    def test_what_a_build_writes_into_it(self):
        self.names(self.see(extension={'DTXcode': None}), store=['More.appex lacks DTXcode, .*90507'])
        self.names(self.see(info={'CFBundlePackageType': 'BNDL', 'CFBundleSupportedPlatforms': ['iPhoneSimulator']}), phone=['iPhoneSimulator'], store=["'BNDL' and not APPL"])

    def test_the_first_ios(self):
        self.names(self.see(info={'MinimumOSVersion': '12.0'}, main={'oldest': 12}), store=['App.app is for iOS 12.0 and later; Apple takes apps for iOS 13'])
        self.names(self.see(info={'MinimumOSVersion': '16.4'}), phone=['App needs iOS 17.0, and its Info.plist promises 16.4 .*90208'])
        self.names(self.see(library={'MinimumOSVersion': None}), store=['Kit.framework has no MinimumOSVersion .*90360'])

    def test_phones_and_their_screens(self):
        self.names(self.see(info={'UIDeviceFamily': [1, 7]}), store=['90100'])
        self.names(self.see(info={'UILaunchScreen': None}), store=['no launch screen .*90475'])
        self.names(self.see(info={'UISupportedInterfaceOrientations~ipad': TURNS[:3]}), store=['lacks LandscapeRight. .*90474'])
        self.names(self.see(info={'UISupportedInterfaceOrientations~ipad': None, 'UISupportedInterfaceOrientations': TURNS}))
        self.names(self.see(info={'UISupportedInterfaceOrientations~ipad': None, 'UIRequiresFullScreen': True}))
        self.names(self.see(info={'UISupportedInterfaceOrientations~ipad': None, 'UIDeviceFamily': [1]}))

    def test_storyboards(self):
        self.names(self.see(info={'UIMainStoryboardFile': 'Main', 'UILaunchStoryboardName': 'Launch'}), phone=['storyboard Main .*90029'], store=['storyboard Launch .*90029'])
        self.names(self.see(info={'UIMainStoryboardFile': 'Main'}, files={'Base.lproj/Main.storyboardc/Info.plist': b''}))
        scene = {'UISceneConfigurations': {'UIWindowSceneSessionRoleApplication': [{'UISceneStoryboardFile': 'Main'}]}}
        self.names(self.see(info={'UIApplicationSceneManifest': scene}), phone=['storyboard Main .UISceneStoryboardFile'])

    def test_what_is_no_mistake_and_worth_knowing(self):
        self.names(self.see(info={'ITSAppUsesNonExemptEncryption': None, 'BuildMachineOSBuild': None}), notes=['ITSAppUsesNonExemptEncryption', 'BuildMachineOSBuild'])


class Extensions(Checked):
    def test_its_identifier_and_versions(self):
        self.names(self.see(extension={'CFBundleIdentifier': 'dev.example.Appendix'}), phone=['does not begin with that of the app, dev.example.App.$'])
        self.names(self.see(extension={'CFBundleVersion': '8'}), notes=['CFBundleVersion of More.appex is 8 and that of the app 7; .*90473'])

    def test_what_it_extends_and_needs(self):
        self.names(self.see(extension={'NSExtension': None}), phone=['does not say what it extends'])
        self.names(self.see(extension={'UIRequiredDeviceCapabilities': None}), store=['More.appex does not name arm64 .*90502'])
        self.names(self.see(extension={'NSExtension': {'NSExtensionMainStoryboard': 'MainInterface', 'NSExtensionAttributes': {'NSExtensionJavaScriptPreprocessingFile': 'Read'}}}),
                   phone=['storyboard MainInterface .*90357'], store=['script Read.js, .*90362'])


class Code(Checked):
    def test_the_sdk(self):
        self.names(self.see(main={'sdk': 18}, kit={'sdk': 15}), store=['App is built with the SDK of iOS 18.0; .*90725'])                            # a ready-made library may be older

    def test_how_it_is_linked(self):
        self.names(self.see(main={'pie': False}, kit={'bitcode': True}, more={'encryptable': False}), store=['App runs at one', 'Kit holds bitcode, .*90482', 'More has no place .*90125'])

    def test_a_library_for_two_processors(self):
        app = self.app()
        kit = app / 'Frameworks/Kit.framework/Kit'
        kit.write_bytes(re.sub(rb'^(.{8}).{4}', lambda found: found[1] + struct.pack('>i', 0x1000007), universal(macho(6, processor=0x1000007), kit.read_bytes()), count=1, flags=re.S))
        look = self.see(app)
        self.assertRegex(look.store[0], 'Kit is built for x86_64 too; .*90087')

    def test_code_in_a_place_where_none_belongs(self):
        self.names(self.see(files={'Frameworks/libLoose.dylib': program(6), 'tool': program()}), store=['Frameworks/libLoose.dylib is a program in a place .*90171', 'tool is a program in a place .*90171'])
        self.names(self.see(files={'libOld.a': b'!<arch>\n' + bytes(60), 'helper': b'\x7fELF' + bytes(60)}), store=['helper is a program for Linux.*90171', 'libOld.a is a static library.*90171'])
        self.names(self.see(kit={'kind': 1}), store=['Kit is a static library, which .*90171'])

    def test_a_library_inside_an_extension(self):
        look = self.see(files={'PlugIns/More.appex/Frameworks/Other.framework/Other': program(6)})
        self.assertRegex(look.store[0], 'Other lies inside an extension; .*90206')

    def test_swifts_own_libraries_want_a_folder_beside_payload(self):
        app = self.app(files={'Frameworks/libswiftCore.dylib': program(6)})
        self.names(self.see(self.pack(app)), store=['SwiftSupport .*90426'])
        self.names(self.see(self.pack(app, ('SwiftSupport/iphoneos/libswiftCore.dylib', b''))))

    def test_a_program_that_is_missing_or_broken(self):
        app = self.app()
        (app / 'App').write_bytes(macho(2, bytes(8), 1))
        self.names(self.see(app), phone=['App is broken: a broken load command'])
        (app / 'App').write_bytes(b'#!/bin/sh\n')
        self.assertRegex(' '.join(self.see(app).phone), 'App is no program for an iPhone')
        (app / 'App').unlink()
        self.assertIn('its program, App, is not in it', self.see(app).phone)

    def test_the_app_for_a_watch_is_left_out_and_said(self):
        look = self.see(files={'Watch/W.app/W': macho(2, struct.pack('<IIIIII', 0x32, 24, 4, 0, 0, 0), 1)})
        self.names(look)
        self.assertEqual(look.unseen[0], 'the app in the folder Watch')


class Icons(Checked):
    def test_no_icon(self):
        self.names(self.see(info={'CFBundleIcons': None}), store=['no icon: .*90713'])
        self.names(self.see(files={'Assets.car': assets(512)}), store=['of 1024 times 1024 .*90704'])
        self.names(self.see(files={'Assets.car': assets(name='Other')}), store=['of 1024 times 1024 .*90704'])
        some = catalog(IOS, [({17: 100, 12: 1, 9: at}, picture('icon.png', size, size, form=11, pieces=[])) for at, size in enumerate((1024, 180))], {100: {12: 2, 9: 3}},
                       FACETKEYS=[(b'AppIcon\0', struct.pack('<HHHHH', 0, 0, 1, 17, 100))])
        self.names(self.see(files={'Assets.car': some}), store=['lacks the size of 120 .*90022'])
        self.names(self.see(files={'AppIcon60x60@2x.png': None}), store=['names the icon AppIcon60x60, and no such file'])

    def test_tables_that_do_not_agree(self):
        self.names(self.see(files={'Assets.car': assets(BITMAPKEYS=None)}), store=['App.app/Assets.car: it has renditions and no BITMAPKEYS'])
        app = self.app()
        self.file(app / 'PlugIns/More.appex/Assets.car', catalog(rows={100: {12: 4, 16: 65537}}))
        self.names(self.see(app), phone=['came after it was signed'] * 2, store=['More.appex/Assets.car: the row of the picture 100 '])

    def test_an_icon_that_lets_something_show_through(self):
        for spot, store in ((None, []), ((900, 3), ['lets something show through; .*90717'])):
            self.file('there.png', png(spot=spot))
            reader = self.stand_in(self.dir / 'accord', 'import os, shutil; os.makedirs(sys.argv[3]); shutil.copy(%r, sys.argv[3] + "/icon.png.Scale1.png")' % str(self.dir / 'there.png'))
            look = self.see(reader=reader)
            self.names(look, store=store)
            self.assertNotIn('icon', ' '.join(look.unseen))

    def test_each_way_to_pack_a_row_of_a_png(self):
        for way in range(5):
            self.assertIs(storecheck.transparent(png(way=way, size=40), 40), False, way)
        for way in 0, 1, 3, 4:
            self.assertIs(storecheck.transparent(png(way=way, size=40, spot=(2, 37)), 40), True, way)
        self.assertIs(storecheck.transparent(png(alpha=254, way=2, size=40), 40), True)
        self.assertIsNone(storecheck.transparent(png(size=16)))


class Reasons(Checked):
    def manifest(self, *rows):
        return plistlib.dumps({'NSPrivacyAccessedAPITypes': list(rows)})

    def test_a_call_that_needs_a_reason(self):
        self.names(self.see(main={'takes': [DEFAULTS, '_stat']}), store=['App uses stat, .*CategoryFileTimestamp.*91053', 'App uses NSUserDefaults, .*CategoryUserDefaults.*91053'])
        self.names(self.see(main={'takes': [DEFAULTS]}, files={'PrivacyInfo.xcprivacy': self.manifest(SHARED)}))

    def test_a_library_gives_its_own(self):
        self.names(self.see(kit={'takes': [DEFAULTS]}, files={'PrivacyInfo.xcprivacy': self.manifest(SHARED)}), store=['Kit.framework/Kit uses NSUserDefaults, and Kit.framework has no .*91053'])

    def test_a_reason_that_stands_beside_it_is_worth_knowing(self):
        self.names(self.see(main={'takes': [DEFAULTS]}, files={'Lib.bundle/PrivacyInfo.xcprivacy': self.manifest(SHARED)}), notes=['the reason for it stands in a PrivacyInfo.xcprivacy beside it'])
        self.names(self.see(more={'takes': [DEFAULTS]}, files={'PrivacyInfo.xcprivacy': self.manifest(SHARED)}), notes=['not in that of More.appex itself'])

    def test_a_call_by_name_counts_with_its_class_alone(self):
        self.names(self.see(main={'words': b'\0systemUptime\0'}))
        self.names(self.see(main={'words': b'\0systemUptime\0', 'takes': ['_OBJC_CLASS_$_NSProcessInfo']}), store=['uses systemUptime, .*SystemBootTime'])

    def test_a_call_of_two_groups_needs_one_of_them(self):
        disk = {'NSPrivacyAccessedAPIType': 'NSPrivacyAccessedAPICategoryDiskSpace', 'NSPrivacyAccessedAPITypeReasons': ['E174.1']}
        self.names(self.see(main={'takes': ['_getattrlist']}, files={'PrivacyInfo.xcprivacy': self.manifest(disk)}))
        self.names(self.see(main={'takes': ['_getattrlist']}), store=['uses getattrlist'])

    def test_a_manifest_with_a_mistake(self):
        self.names(self.see(files={'PrivacyInfo.xcprivacy': self.manifest({**SHARED, 'NSPrivacyAccessedAPITypeReasons': ['DDA9.1']}, {**SHARED, 'NSPrivacyAccessedAPIType': 'Defaults'})}),
                   store=['gives the reason DDA9.1 for .*91055', 'names Defaults, .*91054'])
        self.names(self.see(files={'PrivacyInfo.xcprivacy': b'{'}), store=['cannot be read .*91056'])

    def test_a_shared_keychain_without_its_claim(self):
        self.names(self.see(main={'takes': ['_kSecAttrAccessGroup']}), notes=['App can ask for a shared group of the keychain .*-34018'])
        self.names(self.see(main={'takes': ['_kSecAttrAccessGroup'], 'claims': {'keychain-access-groups': ['TEAM.shared']}}))

    def test_app_intents_without_their_description(self):
        intent = {'takes': ['_$s10AppIntents0A6IntentMp']}
        self.names(self.see(main=intent), notes=['App.app has App Intents and no description'])
        self.names(self.see(main=intent, files={'Metadata.appintents/extract.actionsdata': b'{}', 'Metadata.appintents/version.json': b'{}'}))


class Signatures(Checked):
    PROFILE = {'DeveloperCertificates': [CERTIFICATE], 'TeamIdentifier': ['TEAM'], 'ExpirationDate': datetime.datetime(2999, 1, 1)}

    def signed(self, profile=None, **words):
        return self.see(team='TEAM', profile={**self.PROFILE, **(profile or {})}, **words)

    def test_a_file_that_was_changed_added_or_taken_away(self):
        app = self.app()
        self.file(app / 'Assets.car', assets() + b' ')
        self.file(app / 'new.txt')
        (app / 'AppIcon60x60@2x.png').unlink()
        self.names(self.see(app), phone=['AppIcon60x60@2x.png, Assets.car are not as it was signed', 'new.txt came after'], store=['names the icon'])

    def test_a_program_or_plist_that_was_changed(self):
        app = self.app(main={'words': b'one'})
        (app / 'App').write_bytes((app / 'App').read_bytes().replace(b'one', b'two'))
        self.file(app / 'Info.plist', plistlib.dumps({**APP, 'CFBundleVersion': '7', 'New': 1}))
        self.names(self.see(app), phone=['App: Info.plist is not the one that was signed', 'App: it was changed after it was signed'])

    def test_entitlements_that_were_changed(self):
        app = self.app(main={'claims': {'aps-environment': 'development'}})
        (app / 'App').write_bytes((app / 'App').read_bytes().replace(b'development', b'productions'))
        self.names(self.see(app), phone=['App: its entitlements were changed after it was signed'])
        (app / 'App').write_bytes((app / 'App').read_bytes().replace(b'<dict>', b'<dint>'))
        self.names(self.see(app), phone=['App is broken: its entitlements cannot be read'])

    def test_a_list_of_files_that_cannot_be_read(self):
        app = self.app()
        self.file(app / '_CodeSignature/CodeResources', b'{')
        self.names(self.see(app), phone=['CodeResources, the list of its files, cannot be read', 'CodeResources is not the one'][::-1])

    def test_a_profile_that_is_missing_or_of_another_app(self):
        self.names(self.see(team='TEAM'), phone=['App.app has no profile', 'More.appex has no profile'])
        self.names(self.signed({'Entitlements': {'application-identifier': 'TEAM.dev.other'}}), phone=['App.app: the profile is for dev.other and not', 'More.appex: the profile is for dev.other'])
        self.names(self.signed({'Entitlements': {'application-identifier': 'TEAM.dev.example.*'}}))

    def test_a_profile_that_ended_or_names_another_certificate_or_team(self):
        self.assertEqual(sorted(set(re.sub('^.*?: ', '', one) for one in self.signed({'ExpirationDate': datetime.datetime(2020, 5, 1), 'DeveloperCertificates': [b'other'], 'TeamIdentifier': ['OTHER']}).phone)),
                         ['it is signed for the team TEAM, and the profile is of the team OTHER', 'it is signed with a certificate that the profile does not name', 'the profile ended on 2020-05-01'])

    def test_a_claim_that_the_profile_does_not_give(self):
        claims = {'aps-environment': 'production', 'com.apple.security.application-groups': ['group.a', 'group.b']}
        self.names(self.signed({'Entitlements': {'com.apple.security.application-groups': ['group.a']}}, main={'claims': claims}),
                   phone=['claims aps-environment, com.apple.security.application-groups, which the profile does not give'])
        self.names(self.signed({'Entitlements': {'aps-environment': 'production', 'com.apple.security.application-groups': ['group.b', 'group.a']}}, main={'claims': claims}))

    def test_a_profile_for_phones_of_your_own(self):
        self.names(self.signed({'ProvisionedDevices': ['a', 'b']}, main={'claims': {'get-task-allow': True}}, extension={'CFBundleVersion': '7'}),
                   phone=['App.app: it claims get-task-allow'], store=['signed for a debugger', 'profile of App.app is for 2 phones', 'profile of More.appex is for 2 phones'])

    def test_a_library_that_is_not_signed(self):
        app = self.app(team='TEAM', profile=self.PROFILE)
        self.file(app / 'Frameworks/Kit.framework/Kit', macho(6, struct.pack('<IIIIII', 0x32, 24, 2, 17 << 16, 27 << 16, 0) + struct.pack('<IIIIII', 0x2c, 24, 0, 0, 0, 0), 2))
        look = self.see(app)
        self.assertIn('not signed: Frameworks/Kit.framework/Kit', look.phone)

    def test_what_a_grant_holds(self):
        for grant, claim, wanted in (('TEAM.*', 'TEAM.a', True), ('TEAM.*', 'OTHER.a', False), (['a', 'b'], ['b'], True), (['a'], ['a', 'c'], False), (True, True, True), (False, True, False),
                                     ('*', ['applinks:x'], True), (['TEAM.*'], ['TEAM.x'], True), ('production', 'development', False)):
            self.assertIs(seals.allows(grant, claim), wanted, (grant, claim))


class Called(Checked):
    def setUp(self):
        super().setUp()
        self.at = self.kit(iphone=True)
        (self.at / 'bin/flb').write_bytes((ROOT / 'flb').read_bytes())
        self.stand_in(self.at / 'bin/bkit')

    def flb(self, *words, code=0):
        return self.run_tool(sys.executable, self.at / 'bin/flb', *words, code=code, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.at)})

    def test_a_finished_file_is_read_and_nothing_is_built(self):
        done = self.flb('ipa', '--check', self.pack(self.app()))
        self.assertIn('looked at App.ipa: App.app, dev.example.App 1.0 (7)', done.stderr)
        self.assertIn("0 for an iPhone, 0 for the upload. This is not Apple's word", done.stderr)
        self.assertIn('calls that Apple keeps for itself', done.stderr)
        self.assertFalse((self.dir / 'cache').exists() and any((self.dir / 'cache').iterdir()))

    def test_a_mistake_ends_with_1(self):
        done = self.flb('ipa', '--check', self.app(info={'CFBundleIcons': None}), code=1)
        self.assertIn('(ITMS-90713)', done.stderr)
        self.assertIn('0 for an iPhone, 1 for the upload', done.stderr)

    def test_words_that_do_not_fit(self):
        self.assertIn('writes nothing', self.flb('ipa', '--check', self.app(), '--out', 'x', code=1).stderr)
        self.assertIn('does not exist', self.flb('ipa', '--check', self.dir / 'none.ipa', code=1).stderr)


if __name__ == '__main__':
    unittest.main()
