"""flb ipa (swb/commands/ipa.py), what it reads in a finished app (swb/programs.py), and the two platforms (swb/platforms.py). The compilers are stand-ins."""
import json
import os
import plistlib
import shutil
import struct
import sys
import unittest
import zipfile
from pathlib import Path

from support import ROOT, Case, load, macho, universal

sys.path.insert(0, str(ROOT / 'swb'))
import platforms  # noqa: E402
import programs  # noqa: E402

load('flb')

GROUP = {'com.apple.security.application-groups': ['group.dev.example'], 'application-identifier': 'FAKETEAMID.dev.example.App'}


def blobs(claims):
    """A signature that holds the entitlements CLAIMS and nothing else"""
    if claims is None:
        return struct.pack('>III', 0xfade0cc0, 12, 0)
    text = plistlib.dumps(claims)
    return struct.pack('>IIIII', 0xfade0cc0, 28 + len(text), 1, 5, 20) + struct.pack('>II', 0xfade7171, 8 + len(text)) + text


def program(system=2, needs=(), rpaths=(), claims=None, encrypted=False, variant=0, processor=0x100000c):
    def named(kind, name, head):
        size = len(head) + 12 + len(name) + 1
        size += -size % 8
        return struct.pack('<III', kind, size, 12 + len(head)) + head + name.encode() + b'\0' * (size - 12 - len(head) - len(name))
    parts = [struct.pack('<IIIIII', 0x32, 24, system, 0x110000, 0x1b0300, 0), struct.pack('<IIIIII', 0x2c, 24, 0, 0, int(encrypted), 0)]
    parts += [named(0x80000018 if name.startswith('?') else 0xc, name.lstrip('?'), struct.pack('<III', 0, 0, 0)) for name in needs]
    parts += [named(0x8000001c, name, b'') for name in rpaths]
    signature = blobs(claims)
    whole = b''.join(parts) + struct.pack('<IIII', 0x1d, 16, 32 + sum(map(len, parts)) + 16, len(signature))
    made = bytearray(macho(2, whole, len(parts) + 1, processor, signature))
    struct.pack_into('<I', made, 8, variant)
    return bytes(made)


class Platforms(Case):
    def test_an_sdk_says_itself_which_one_it_is_for(self):
        self.assertIs(platforms.of(self.sdk('iPhoneSimulator.sdk')), platforms.SIMULATOR)
        self.assertIs(platforms.of(self.sdk('iPhoneOS.sdk', 'iPhoneOS')), platforms.IPHONE)
        with self.assertRaisesRegex(ValueError, 'neither the SDK of the iOS simulator nor that of an iPhone: .*watchos27.3'):
            platforms.of(self.sdk('W.sdk', 'WatchOS'))


class Reading(Case):
    def app(self, name='App', identifier='dev.example.App', **files):
        self.file(name + '.app/Info.plist', plistlib.dumps({'CFBundleExecutable': name, 'CFBundleIdentifier': identifier, 'UIApplicationSceneManifest': {}}))
        self.file('%s.app/%s' % (name, name), files.pop('main', program()))
        return self.dir / (name + '.app')

    def test_an_app_without_a_mistake(self):
        app = self.app(main=program(needs=['/usr/lib/libSystem.B.dylib', '@rpath/Own.framework/Own', '?@rpath/Gone.framework/Gone', '@rpath/libswiftCore.dylib'], rpaths=['@executable_path/Frameworks']))
        self.file('App.app/Frameworks/Own.framework/Own', universal(program(), program(variant=2)))
        self.file('App.app/Main.class', b'\xca\xfe\xba\xbe\0\0\0\x41' + b'\0' * 64)            # of Java
        self.assertEqual(programs.wrong(app), [])

    def test_a_program_for_another_system_or_processor(self):
        app = self.app()
        for name, one in (('Sim', program(system=7)), ('Mac', program(system=1)), ('Old', program(processor=0x1000007)), ('E', program(variant=2)), ('Bought', program(encrypted=True))):
            self.file('App.app/Frameworks/%s.dylib' % name, one)
        self.assertEqual(programs.wrong(app), [
            'Frameworks/Bought.dylib is encrypted, as apps from the App Store are; nothing here can read it',
            'Frameworks/E.dylib is only for arm64e; iPhones before the XS need arm64',
            'Frameworks/Mac.dylib is built for the Mac; an iPhone does not load it',
            'Frameworks/Old.dylib is only for x86_64; an iPhone needs arm64',
            'Frameworks/Sim.dylib is built for the iOS simulator; an iPhone does not load it'])

    def test_a_library_that_is_not_in_the_app(self):
        app = self.app(main=program(needs=['@rpath/Own.framework/Own'], rpaths=['@executable_path/Frameworks']))
        self.assertEqual(programs.wrong(app), ['App needs @rpath/Own.framework/Own, which is not in the app; an iPhone ends the app at its start ("Library not loaded")'])
        self.file('App.app/Frameworks/Own.framework/Own', program())
        self.assertEqual(programs.wrong(app), [])
        self.file('App.app/Frameworks/Second.framework/Second', program(needs=['@rpath/Own.framework/Own']))          # the app's own places count for its libraries
        self.assertEqual(programs.wrong(app), [])

    def test_a_library_that_ios_27_does_not_load(self):
        app = self.app()
        for name, at, size, sdk in (('Loose', 0x1004, 8, 0x1b0300), ('Older', 0x1004, 8, 0x1a0400), ('Fine', 0x1008, 8, 0x1b0300), ('Bare', 0x1004, 0, 0x1b0300)):
            self.file('App.app/Frameworks/%s.dylib' % name, macho(6, struct.pack('<IIIIII', 0x32, 24, 2, 0x110000, sdk, 0) + struct.pack('<6I', 2, 24, 0x1000, 0, at, size), 2))
        self.assertEqual([one[:48] for one in programs.wrong(app)], ['Frameworks/Loose.dylib has the names of its symb'])

    def test_the_library_for_older_versions_of_ios(self):
        app = self.app(main=program(needs=['@rpath/libswiftCompatibilitySpan.dylib', '@rpath/libswiftCore.dylib'], rpaths=['/usr/lib/swift']))
        self.assertEqual(programs.wrong(app), ['App needs @rpath/libswiftCompatibilitySpan.dylib, which Xcode puts into the app and these tools do not; before iOS 26 an iPhone ends the app at its start'])

    def test_an_app_without_scenes(self):
        app = self.app()
        self.file('App.app/Info.plist', plistlib.dumps({'CFBundleExecutable': 'App', 'CFBundleIdentifier': 'dev.example.App'}))
        self.assertEqual([one[:58] for one in programs.wrong(app)], ['App.app is built with the SDK of iOS 27.3 and has no UIAppl'[:58]])

    def test_an_app_that_does_not_say_what_it_asks_for(self):
        ask = lambda *names: program() + b''.join(b'\0_OBJC_CLASS_$_' + name + b'\0' for name in names)
        app = self.app(main=ask(b'AVCaptureDevice', b'CLLocationManagerOfOurs', b'UIApplication'))
        self.file('App.app/Frameworks/Own.framework/Own', ask(b'CNContactStore'))                      # a library that may never be asked
        self.assertEqual(programs.wrong(app), ['App.app can ask for the camera or the microphone (AVCaptureDevice) and its Info.plist has no NSCameraUsageDescription or NSMicrophoneUsageDescription; '
                                               'iOS ends an app that asks without this text, or does not ask'])
        said = {'CFBundleExecutable': 'App', 'CFBundleIdentifier': 'dev.example.App', 'UIApplicationSceneManifest': {}}
        self.file('App.app/Info.plist', plistlib.dumps({**said, 'NSCameraUsageDescription': ' '}))
        self.assertEqual(len(programs.wrong(app)), 1)
        self.file('App.app/Info.plist', plistlib.dumps({**said, 'NSCameraUsageDescription': 'Takes a picture of a receipt'}))
        self.assertEqual(programs.wrong(app), [])
        self.file('App.app/PlugIns/Share.appex/Info.plist', plistlib.dumps({'CFBundleExecutable': 'Share', 'CFBundleIdentifier': 'dev.example.App.Share'}))
        self.file('App.app/PlugIns/Share.appex/Share', ask(b'AVCaptureDevice', b'PHPhotoLibrary'))          # the text of the app counts for its extensions
        self.assertEqual([one[:52] for one in programs.wrong(app)], ['Share.appex can ask for the photos (PHPhotoLibrary) '])

    def test_an_app_that_does_not_claim_what_it_asks_for(self):
        calls = b'\0registerForRemoteNotifications\0containerURLForSecurityApplicationGroupIdentifier:\0_OBJC_CLASS_$_HMHomeManager\0'
        app = self.app(main=program(claims=GROUP) + calls)
        self.assertEqual(programs.wrong(app), ['App.app can ask for push messages (registerForRemoteNotifications) and its entitlements do not claim aps-environment; an iPhone refuses it',
                                               'App.app can ask for the devices of a home (HMHomeManager) and its entitlements do not claim com.apple.developer.homekit; an iPhone refuses it'])
        self.file('App.app/App', program(claims={**GROUP, 'aps-environment': 'development', 'com.apple.developer.homekit': True}) + calls)
        self.file('App.app/PlugIns/Share.appex/Info.plist', plistlib.dumps({'CFBundleExecutable': 'Share', 'CFBundleIdentifier': 'dev.example.App.Share'}))
        self.file('App.app/PlugIns/Share.appex/Share', program() + calls[31:90])
        self.assertEqual([one[:63] for one in programs.wrong(app)], ['Share.appex can ask for the folder of an app group (containerURL'[:63]], 'an extension claims for itself')

    def test_the_place_in_the_background(self):
        app, said = self.app(main=program() + b'\0setAllowsBackgroundLocationUpdates:\0'), {'CFBundleExecutable': 'App', 'CFBundleIdentifier': 'dev.example.App', 'UIApplicationSceneManifest': {}}
        for modes, many in ((None, 1), (['fetch'], 1), (['fetch', 'location'], 0)):
            self.file('App.app/Info.plist', plistlib.dumps({**said, **({'UIBackgroundModes': modes} if modes else {})}))
            self.assertEqual(['has no "location" in UIBackgroundModes' in one for one in programs.wrong(app)], [True] * many)

    def test_two_with_one_identifier(self):
        app = self.app()
        self.file('App.app/Frameworks/Own.framework/Info.plist', plistlib.dumps({'CFBundleIdentifier': 'dev.example.App'}))
        self.assertEqual(programs.wrong(app), ['App.app and Own.framework have the same identifier, dev.example.App; an iPhone installs no app with two of a name'])

    def test_an_extension_looks_beside_itself(self):
        app = self.app()
        self.file('App.app/PlugIns/Share.appex/Info.plist', plistlib.dumps({'CFBundleExecutable': 'Share', 'CFBundleIdentifier': 'dev.example.App.Share'}))
        self.file('App.app/PlugIns/Share.appex/Share', program(needs=['@rpath/Own.framework/Own'], rpaths=['@executable_path/../../Frameworks'], claims=GROUP))
        self.file('App.app/Frameworks/Own.framework/Own', program())
        self.assertEqual(programs.wrong(app), [])
        self.assertEqual(programs.claims(app), [('App.app', []), ('Share.appex', ['com.apple.security.application-groups (group.dev.example)'])])


class Packing(Case):
    def setUp(self):
        super().setUp()
        self.ipa = load('swb/commands/ipa.py')

    def test_the_same_app_gives_the_same_file_with_its_modes_and_links(self):
        app = self.dir / 'App.app'
        self.file('App.app/App', b'program').chmod(0o755)
        self.file('App.app/en.lproj/a.strings', b'text')
        (app / 'Link').symlink_to('App')
        first = self.ipa.pack(app, self.dir / 'one.ipa').read_bytes()
        os.utime(app / 'App', (1, 1))
        self.assertEqual(self.ipa.pack(app, self.dir / 'two.ipa').read_bytes(), first)
        with zipfile.ZipFile(self.dir / 'one.ipa') as made:
            self.assertEqual(made.namelist(), ['Payload/App.app/', 'Payload/App.app/App', 'Payload/App.app/Link', 'Payload/App.app/en.lproj/', 'Payload/App.app/en.lproj/a.strings'])
            self.assertEqual(made.getinfo('Payload/App.app/App').external_attr >> 16, 0o100755)
            self.assertEqual((made.getinfo('Payload/App.app/Link').external_attr >> 16 & 0o170000, made.read('Payload/App.app/Link')), (0o120000, b'App'))
        self.assertEqual(sorted(one.name for one in self.dir.glob('*.ipa*')), ['one.ipa', 'two.ipa'])


class Called(Case):
    """The whole command, from a folder of .swift files, with a compiler that writes a program with the platform it was told"""

    def setUp(self):
        super().setUp()
        self.at = self.kit(iphone=True)
        (self.at / 'bin/flb').write_bytes((ROOT / 'flb').read_bytes())
        self.file('kit/darwin-resource/iphoneos/CxxStdlib.swiftmodule')
        self.file('kit/sdks.txt', '27.2=2720:27X0 27.3=2730:27X1')
        self.file('program', program())
        self.bkit = self.stand_in(self.at / 'bin/bkit', 'import os, shutil; print(os.environ.get("BKIT_SDK"), os.environ.get("BKIT_TARGET"), file=open(sys.argv[0] + ".sdk", "a")); shutil.copy(%r, sys.argv[-1])'
                                  % str(self.dir / 'program'))
        self.codesign = self.stand_in(self.at / 'swb/bin/codesign')
        self.file('Hello/Hello.swift', 'import SwiftUI\n@main struct Hello: App { var body: some Scene { WindowGroup { Text("Hello") } } }\n')

    def flb(self, *words, code=0):
        return self.run_tool(sys.executable, self.at / 'bin/flb', *words, code=code, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.at)})

    def test_a_folder_of_swift_files(self):
        done = self.flb('ipa', self.dir / 'Hello', '--out', self.dir / 'made')
        out = self.dir / 'made/Hello.ipa'
        self.assertEqual(done.stdout, '%s\n' % out)                             # a folder, though it was not there
        self.assertEqual(self.flb('ipa', self.dir / 'Hello', '--out', self.dir / 'other/Mine.ipa').stdout, '%s\n' % (self.dir / 'other/Mine.ipa'))
        self.assertIn('It is signed for nobody', done.stderr)
        with zipfile.ZipFile(out) as made:
            info = plistlib.loads(made.read('Payload/Hello.app/Info.plist'))
        self.assertEqual((info['CFBundleSupportedPlatforms'], info['DTPlatformName'], info['DTSDKName'], info['DTPlatformBuild']), (['iPhoneOS'], 'iphoneos', 'iphoneos27.3', '24A1'))
        self.assertEqual((info['DTXcode'], info['DTXcodeBuild'], info['DTCompiler']), ('2730', '27X1', 'com.apple.compilers.llvm.clang.1_0'))
        words = self.said(self.bkit)[0]
        self.assertEqual([words[at + 1] for at, word in enumerate(words) if word == '-Xlinker'][:4], ['-platform_version', 'ios', info['MinimumOSVersion'], '27.3'])
        sdk = str((self.at / 'sdk/iphone/SDK').resolve())
        self.assertEqual(Path(str(self.bkit) + '.sdk').read_text().split('\n')[0], '%s arm64-apple-ios%s' % (sdk, info['MinimumOSVersion']))
        self.assertEqual(self.said(self.codesign)[-1][:4], ['--force', '--sign', '-', '--entitlements'])
        claims = plistlib.loads(Path(self.said(self.codesign)[-1][4]).read_bytes())
        self.assertEqual(claims, {'application-identifier': 'FAKETEAMID.' + info['CFBundleIdentifier']})

    def test_a_package(self):
        """SwiftPM names the folder of what it built after the system, and leaves the version out"""
        self.stand_in(self.at / 'swift/usr/bin/swift', 'print(json.dumps({"products": [{"name": "Pack", "type": {"executable": None}}], "targets": [], "platforms": [{"platformName": "macos", "version": "14.0"}, {"platformName": "ios", "version": "17.0"}]}))')
        self.stand_in(self.bkit, '''
import os, shutil
if sys.argv[1] == 'spm':
    end = '-simulator' if 'ios-simulator' in sys.argv else ''
    made = os.path.join(sys.argv[sys.argv.index('--scratch-path') + 1], 'arm64-apple-ios' + end, sys.argv[3])
    os.makedirs(made, exist_ok=True)
    shutil.copy(%r, made + '/Pack')
''' % str(self.dir / 'program'))
        self.file('Pack/Package.swift', '// swift-tools-version: 6.0')
        made = self.flb('ipa', self.dir / 'Pack').stdout.strip()
        with zipfile.ZipFile(made) as ipa:
            self.assertEqual(plistlib.loads(ipa.read('Payload/Pack.app/Info.plist'))['MinimumOSVersion'], '17.0')
        words = self.said(self.bkit)[0]
        self.assertEqual([words[at + 1] for at, word in enumerate(words) if word == '--target-linker'], ['-platform_version', 'ios', '17.0', '27.3'])
        self.assertTrue(self.flb('build', self.dir / 'Pack').stdout.endswith('/Pack.app\n'))

    def test_the_two_builds_of_a_project_do_not_meet(self):
        self.flb('ipa', self.dir / 'Hello')
        self.flb('build', self.dir / 'Hello')
        self.assertEqual(sorted(one.name.rpartition('-')[2] == 'iphone' for one in (self.dir / 'cache').iterdir()), [False, True])

    def test_an_app_of_a_project_comes_out_of_an_archive(self):
        self.stand_in(self.bkit, '''
import os, plistlib, shutil
words = sys.argv[1:]
at = next(number for number, one in enumerate(words) if one.endswith('.xcodeproj'))
os.makedirs(words[at + 2], exist_ok=True)
json.dump({'name': 'Stamp.app', 'targets': ['A1'], 'names': ['Stamp']}, open(words[at + 2] + '/product.json', 'w'))
app = words[words.index('--archive') + 1] + '/Products/' + os.environ.get('PLACE', 'Applications') + '/Stamp.app'
os.makedirs(app)
plistlib.dump({'CFBundleExecutable': 'Stamp', 'CFBundleIdentifier': 'dev.example.Stamp', 'UIApplicationSceneManifest': {}}, open(app + '/Info.plist', 'wb'))
shutil.copy(%r, app + '/Stamp')
''' % str(self.dir / 'program'))
        project = shutil.copytree(ROOT / 'examples/stamp', self.dir / 'stamp') / 'Stamp.xcodeproj'
        done = self.flb('ipa', project, '--target', 'Stamp')
        words = self.said(self.bkit)[-1][1:]
        self.assertEqual((words[:3], words[-1]), (['--for', 'Archiving', '--archive'], 'Release'))
        self.assertIn('the names for its crash reports (.dSYM): %s/dSYMs' % words[3], done.stderr)
        with zipfile.ZipFile(done.stdout.strip()) as made:
            self.assertEqual(made.read('Payload/Stamp.app/Stamp'), program())
        shutil.rmtree(words[3])
        os.environ['PLACE'] = 'Library'
        self.addCleanup(os.environ.pop, 'PLACE')
        self.assertIn('An app needs SKIP_INSTALL = NO', self.flb('ipa', project, '--target', 'Stamp', code=1).stderr)
        self.flb('clean', project)
        self.assertEqual([one.name for one in (self.dir / 'cache').glob('Stamp-*')], [], 'what was built for an iPhone goes too')

    def test_what_is_missing_is_said_before_the_build(self):
        (self.at / 'darwin-resource/iphoneos/CxxStdlib.swiftmodule').unlink()
        self.assertIn('Its setup was stopped. Run toolchain/setup.sh again', self.flb('ipa', self.dir / 'Hello', code=1).stderr)
        (self.at / 'sdk/iphone').unlink()
        self.assertIn('has no SDK of an iPhone. setup.sh takes it', self.flb('ipa', self.dir / 'Hello', code=1).stderr)
        self.assertEqual(self.said(self.bkit), [])

    def test_a_flutter_app_is_refused_in_words(self):
        self.file('Dart/pubspec.yaml', 'name: app\nenvironment:\n  sdk: ^3.0.0\ndependencies:\n  flutter:\n    sdk: flutter\n')
        self.file('Dart/lib/main.dart', 'void main() {}\n')
        self.file('Dart/ios/Runner.xcodeproj/project.pbxproj')
        self.assertIn("Flutter's compiler for it runs on a Mac alone", self.flb('ipa', self.dir / 'Dart', code=1).stderr)

    def test_an_app_with_kotlin_is_refused_in_words(self):
        self.assertIn('the Kotlin of this app is made for the simulator alone here', self.flb('ipa', ROOT / 'examples/kotlin/App', code=1).stderr)
        self.assertEqual(self.said(self.bkit), [])

    def test_a_mistake_in_the_app_is_said_with_the_file(self):
        self.file('program', program(system=7))
        self.assertIn('warning: Hello is built for the iOS simulator; an iPhone does not load it', self.flb('ipa', self.dir / 'Hello').stderr)


class Configurations(Case):
    def test_the_configuration_is_that_of_the_archive(self):
        ipa = load('swb/commands/ipa.py')
        self.file('App/App.xcodeproj/project.pbxproj', '// !$*UTF8*$!\n{objects = {}; rootObject = A;}')
        self.file('App/App.xcodeproj/xcshareddata/xcschemes/App.xcscheme', '<Scheme version="1.7"><LaunchAction buildConfiguration="Debug"/><ArchiveAction buildConfiguration="Store"/></Scheme>')
        self.assertEqual(ipa.archived(self.dir / 'App', 'App'), 'Store')
        self.assertIsNone(ipa.archived(self.dir / 'App', None))


if __name__ == '__main__':
    unittest.main()
