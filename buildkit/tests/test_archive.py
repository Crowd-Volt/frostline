"""flb xcodebuild archive: the folder that it makes (swb/archive.py), the scripts of a scheme's page Archive (swb/build.py), and the line. The engine and the compilers are stand-ins."""
import contextlib
import io
import json
import os
import plistlib
import shutil
import struct
import sys
import unittest.mock
from pathlib import Path

import support
import test_build
from support import ROOT, Case, macho

sys.path.insert(0, str(ROOT / 'swb'))
import archive  # noqa: E402

support.load('flb')
ACTION = ('<ExecutionAction ActionType="Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.ShellScriptAction"><ActionContent title="Own" scriptText="%s">'
          '<EnvironmentBuildable><BuildableReference BlueprintIdentifier="A1" BuildableName="App.app" BlueprintName="App" ReferencedContainer="container:App.xcodeproj"/></EnvironmentBuildable>'
          '</ActionContent></ExecutionAction>')


def program(uuid, kind=2):
    return macho(kind, struct.pack('<II', 0x1b, 24) + bytes([uuid]) * 16, 1)


class Folders(Case):
    """What a build left: INSTALLED, and the .dSYM below BUILT"""
    def setUp(self):
        super().setUp()
        self.installed, self.built, self.out = self.dir / 'installed', self.dir / 'built', self.dir / 'out/App.xcarchive'
        self.app(program(1))

    def app(self, main, name='App'):
        self.file('installed/Applications/%s.app/Info.plist' % name, plistlib.dumps({'CFBundleExecutable': name, 'CFBundleIdentifier': 'dev.example.' + name, 'CFBundleShortVersionString': '1.2', 'CFBundleVersion': '7'}))
        self.file('installed/Applications/%s.app/%s' % (name, name), main)
        self.symbols('Release-iphoneos/%s.app' % name, 1)

    def symbols(self, name, uuid):
        return self.file('built/%s.dSYM/Contents/Resources/DWARF/%s' % (name, Path(name).stem), program(uuid, 10))

    def make(self):
        return archive.make(self.installed, self.built, self.out, 'My App')

    def dsyms(self):
        return sorted(one.name for one in (self.out / 'dSYMs').iterdir())

    def test_an_app_with_its_symbols(self):
        self.file('installed/Applications/App.app/Frameworks/Pod.framework/Pod', program(2, 6))
        self.symbols('Release-iphoneos/Pod/Pod.framework', 2)                   # each pod has a folder of its own
        self.symbols('Release-iphoneos/Other.framework', 9)
        (self.installed / 'Applications/App.app/Frameworks/Pod.framework/Current').symlink_to('Pod')
        self.assertEqual(self.make(), [])
        self.assertEqual((sorted(one.name for one in self.out.iterdir()), self.dsyms()), (['Info.plist', 'Products', 'dSYMs'], ['App.app.dSYM', 'Pod.framework.dSYM']), 'and none of what is not in the app')
        about = plistlib.loads((self.out / 'Info.plist').read_bytes())
        self.assertEqual((about['ArchiveVersion'], about['Name'], about['SchemeName']), (2, 'My App', 'My App'))
        self.assertEqual(about['ApplicationProperties'], {'ApplicationPath': 'Applications/App.app', 'Architectures': ['arm64'], 'CFBundleIdentifier': 'dev.example.App',
                                                          'CFBundleShortVersionString': '1.2', 'CFBundleVersion': '7'})
        self.assertEqual(os.readlink(self.out / 'Products/Applications/App.app/Frameworks/Pod.framework/Current'), 'Pod', 'a link stays one')
        self.assertEqual(archive.app_of(self.out)[0], self.out / 'Products/Applications/App.app')

    def test_two_symbols_of_one_name(self):
        for folder, uuid in ('A', 2), ('B', 3):
            self.file('installed/Applications/App.app/PlugIns/%s.appex/Core' % folder, program(uuid))
            self.symbols('Release-iphoneos/%s/Core.framework' % folder, uuid)
        self.make()
        self.assertEqual(self.dsyms(), ['App.app.dSYM', 'Core.framework-%s.dSYM' % ('03' * 16), 'Core.framework.dSYM'], 'neither takes the place of the other')

    def test_a_program_without_symbols_is_named(self):
        self.file('installed/Applications/App.app/Frameworks/Bought.framework/Bought', program(5, 6))
        self.assertEqual(self.make(), ['no .dSYM was made for Frameworks/Bought.framework/Bought: what a crash report says of it stays without names'])

    def test_a_link_among_the_symbols_is_not_followed(self):
        self.file('secret/Contents/Resources/DWARF/App', program(1, 10))
        shutil.rmtree(self.built)
        self.built.mkdir()
        (self.built / 'App.app.dSYM').symlink_to(self.dir / 'secret')
        self.assertEqual((len(self.make()), self.dsyms()), (1, []))

    def test_what_no_ipa_can_be_made_of(self):
        self.file('installed/usr/local/lib/libOwn.a', 'x')
        self.assertRegex(' '.join(self.make()), r'more than one app, or files beside it \(App\.app, usr/local/lib/libOwn\.a\).* SKIP_INSTALL = YES')
        self.assertNotIn('ApplicationProperties', plistlib.loads((self.out / 'Info.plist').read_bytes()), 'as with Xcode')
        with self.assertRaisesRegex(archive.NoArchive, 'holds no app, or more than one'):
            archive.app_of(self.out)
        shutil.rmtree(self.installed)
        with self.assertRaisesRegex(archive.NoArchive, 'the scheme My App installs nothing'):
            self.make()

    def test_an_archive_that_is_there(self):
        self.make()
        old = self.file('out/App.xcarchive/old', 'x')
        self.make()
        self.assertFalse(old.exists(), 'it is replaced as a whole')
        old.write_text('x')
        with unittest.mock.patch.object(archive.shutil, 'copytree', side_effect=OSError('no room')), self.assertRaises(OSError):
            self.make()
        self.assertTrue(old.exists(), 'what was there stays until the new one is whole')
        self.assertEqual(os.listdir(self.out.parent), ['App.xcarchive'], 'and no part of the new one')

    def test_only_an_archive_is_replaced(self):
        self.make()
        self.assertEqual(archive.place(self.out), self.out)
        self.assertEqual(archive.place(self.dir / 'new/My.App'), self.dir / 'new/My.App.xcarchive')
        (self.dir / 'empty.xcarchive').mkdir()
        self.assertEqual(archive.place(self.dir / 'empty'), self.dir / 'empty.xcarchive')
        self.file('mine.xcarchive/letters.txt', 'x')
        self.file('file.xcarchive', 'x')
        (self.dir / 'link.xcarchive').symlink_to(self.out)
        for name in 'mine', 'file', 'link':
            with self.assertRaisesRegex(archive.NoArchive, 'is no archive, so it stays as it is'):
                archive.place(self.dir / name)

    def test_an_archive_that_names_an_app_outside(self):
        self.make()
        about = plistlib.loads((self.out / 'Info.plist').read_bytes())
        for inside in '../../installed/Applications/App.app', 'Applications/Gone.app', 'Applications':
            (self.out / 'Info.plist').write_bytes(plistlib.dumps({**about, 'ApplicationProperties': {'ApplicationPath': inside}}))
            with self.assertRaisesRegex(archive.NoArchive, 'which is not in it'):
                archive.app_of(self.out)
        with self.assertRaisesRegex(archive.NoArchive, 'does not exist'):
            archive.app_of(self.dir / 'no.xcarchive')


class Building(test_build.Building):
    """The scripts of the page Archive, and what the engine is asked for"""
    def archive(self, pre='exit 0', installs=True, entries='buildForArchiving="YES"'):
        place = self.dir / 'App.xcarchive'
        self.file('App.xcodeproj/project.pbxproj', '// !$*UTF8*$!\n{ objects = { P0 = { isa = PBXProject; targets = (); }; }; rootObject = P0; }\n')
        reference = '<BuildableReference BlueprintIdentifier="%s1" BuildableName="%s.app" BlueprintName="%s" ReferencedContainer="container:App.xcodeproj"/>'
        self.file('App.xcodeproj/xcshareddata/xcschemes/Everything.xcscheme', '<Scheme version="1.7"><BuildAction><BuildActionEntries><BuildActionEntry %s>%s</BuildActionEntry>'
                  '<BuildActionEntry buildForArchiving="NO">%s</BuildActionEntry></BuildActionEntries></BuildAction><LaunchAction buildConfiguration="Debug"/>'
                  '<ArchiveAction buildConfiguration="Release"><PreActions>%s</PreActions><PostActions>%s</PostActions></ArchiveAction></Scheme>' % (
                      entries, reference % ('A', 'App', 'App'), reference % ('H', 'Helper', 'Helper'), ACTION % ('echo $ACTION $NAME [$ARCHIVE_PATH] &gt;&gt; %s/said.txt; %s' % (self.dir, pre)),
                      ACTION % ('test -f $ARCHIVE_PATH/Info.plist &amp;&amp; echo $ARCHIVE_PATH $ARCHIVE_PRODUCTS_PATH $ARCHIVE_DSYMS_PATH &gt;&gt; %s/said.txt' % self.dir)))
        self.file('said.txt')
        installed = self.dir / 'work/dd/Build/Intermediates.noindex/ArchiveIntermediates/Everything/InstallationBuildProductsLocation'
        self.file(installed / 'Applications/Old.app/Info.plist', plistlib.dumps({}))                        # of an earlier build
        self.stand_in(self.engine, '''
import os, plistlib
asked = json.load(open(sys.argv[sys.argv.index('--buildRequestFile') + 1]))
if '--showBuildSettings' in sys.argv:
    print(json.dumps({'App': {'NAME': 'the app'}}))
else:
    json.dump(dict(targets=[one['guid'] for one in asked['configuredTargets']], action=asked['parameters']['action'], file=asked['parameters']['overrides']['commandLineConfigPath']), open(%r, 'w'))
    if %r:
        os.makedirs(%r)
        plistlib.dump({'CFBundleExecutable': 'App'}, open(%r, 'wb'))
''' % (str(self.dir / 'asked'), installs, str(installed / 'Applications/App.app'), str(installed / 'Applications/App.app/Info.plist')))
        one = self.build.Build(str(self.dir / 'App.xcodeproj'), 'Everything', str(self.dir / 'work'), 'Release', scheme=True, purpose='Archiving', archive=str(place))
        with unittest.mock.patch.object(test_build.project, 'alone', return_value=({}, 'A1')), contextlib.redirect_stdout(io.StringIO()) as out, \
                unittest.mock.patch.object(sys.modules['schemes'], 'say', lambda text: print(text, file=out)):
            code = one.run()
        return code, json.loads((self.dir / 'asked').read_text()), (self.dir / 'said.txt').read_text(), out.getvalue(), place, installed

    def test_an_archive(self):
        code, asked, said, _, place, installed = self.archive()
        self.assertEqual((code, asked['action'], asked['targets']), (0, 'install', ['App-ID']), 'the action that Xcode takes for an archive, and the targets that the scheme archives')
        self.assertIn('DSTROOT = %s\n' % installed, Path(asked['file']).read_text())
        self.assertEqual([one.name for one in (place / 'Products/Applications').iterdir()], ['App.app'], 'nothing of an earlier build')
        self.assertEqual(said.splitlines()[0], 'install the app []', 'before the archive there is no place for it')
        self.assertEqual(said.splitlines()[1:], ['{0} {0}/Products {0}/dSYMs'.format(place)])

    def test_a_script_of_the_page_archive_that_fails(self):
        code, _, said, out, place, _ = self.archive(pre='exit 3')
        self.assertEqual((code, place.is_dir()), (0, True), 'as with Xcode')
        self.assertIn('"kind": "warning"', out)
        self.assertIn('ended with status 3. The archive is made all the same, as with Xcode', out)
        self.assertNotIn('error', out)

    def test_a_scheme_that_installs_nothing(self):
        code, _, said, out, place, _ = self.archive(installs=False)
        self.assertEqual((code, place.exists()), (1, False))
        self.assertIn('error: the scheme Everything installs nothing', out)
        self.assertNotIn('Products', said, 'and no script hears of an archive')

    def test_a_plain_build_stays_where_it_was(self):
        one = self.one()
        self.assertEqual((one.action, one.data), ('build', self.dir / 'work/dd/Build'))
        self.assertNotIn('DSTROOT', Path(one.settings()['commandLineConfigPath']).read_text())


for inherited in [name for name in dir(test_build.Building) if name.startswith('test_') and name not in vars(Building)]:
    setattr(Building, inherited, None)                                      # they run in test_build.py


BKIT = '''
words = sys.argv[1:]
import os, plistlib
if 'swb' in words:
    at = next(number for number, one in enumerate(words) if one.endswith(('.xcodeproj', '.xcworkspace')))
    os.makedirs(words[at + 2], exist_ok=True)
    json.dump({'name': 'Stamp.app', 'targets': ['A1'], 'names': ['Stamp']}, open(words[at + 2] + '/product.json', 'w'))
    json.dump(os.environ.get('BKIT_SDK'), open(os.environ['SEEN'], 'w'))
    if '--archive' in words:
        app = words[words.index('--archive') + 1] + '/Products/Applications/Stamp.app'
        os.makedirs(app)
        plistlib.dump({'CFBundleExecutable': 'Stamp', 'CFBundleIdentifier': 'dev.example.Stamp', 'UIApplicationSceneManifest': {}}, open(app + '/Info.plist', 'wb'))
        open(app + '/Stamp', 'wb').write(bytes.fromhex(os.environ['PROGRAM']))
    else:
        data = words[words.index('--data') + 1] if '--data' in words else words[at + 2] + '/dd'
        os.makedirs(data + '/Build/Products/' + words[at + 3] + '-iphoneos/Stamp.app', exist_ok=True)
'''


class Line(Case):
    def setUp(self):
        super().setUp()
        kit = self.kit(iphone=True)
        self.file('kit/darwin-resource/iphoneos/CxxStdlib.swiftmodule')
        self.bkit = self.stand_in(kit / 'bin/bkit', BKIT)
        shutil.copytree(ROOT / 'examples/stamp', self.dir / 'app')

    def flb(self, *words, code=0):
        simulator = macho(2, struct.pack('<IIIIII', 0x32, 24, 7, 0x110000, 0x1b0300, 0), 1)
        return self.run_tool(sys.executable, ROOT / 'flb', 'xcodebuild', *words, code=code, cwd=self.dir / 'app', env={
            'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit'), 'SEEN': str(self.dir / 'seen'), 'PROGRAM': simulator.hex()})

    def asked(self):
        return [one for one in self.said(self.bkit) if one[0] == 'swb'][-1][1:]

    def test_an_archive(self):
        done, place = self.flb('-scheme', 'Stamp', '-archivePath', '../out/One', 'archive'), self.dir / 'out/One.xcarchive'
        words = self.asked()
        self.assertEqual(words[:5], ['--scheme', '--for', 'Archiving', '--archive', str(place)])
        self.assertEqual(words[-1], 'Release', 'the configuration of the page Archive')
        self.assertEqual(json.loads((self.dir / 'seen').read_text()), str((self.dir / 'kit/sdk/iphone/SDK').resolve()))
        self.assertIn('** ARCHIVE SUCCEEDED **', done.stdout)
        self.assertIn('warning: Stamp is built for the iOS simulator; an iPhone does not load it', done.stdout, 'what a real iPhone would refuse')
        self.assertRegex(done.stderr, r'built in [\d.]+ s: %s' % place)

    def test_an_archive_without_a_place_goes_into_the_cache(self):
        self.flb('-scheme', 'Stamp', 'archive')
        self.assertRegex(self.asked()[4], r'%s/cache/Stamp-\w+-iphone/Stamp\.xcarchive' % self.dir)

    def test_what_is_there_is_not_deleted(self):
        self.file('out/mine.xcarchive/letters.txt', 'x')
        self.assertIn('is no archive, so it stays as it is', self.flb('-scheme', 'Stamp', '-archivePath', '../out/mine', 'archive', code=64).stderr)
        self.assertEqual(self.said(self.bkit), [], 'and that is said before the build')

    def test_a_build_for_a_real_iphone(self):
        done = self.flb('-scheme', 'Stamp', '-configuration', 'Release', '-destination', 'generic/platform=iOS', '-derivedDataPath', 'out')
        self.assertRegex(done.stderr, r'built in [\d.]+ s: %s/app/out/Build/Products/Release-iphoneos/Stamp.app' % self.dir)

    def test_a_kit_without_the_sdk_of_an_iphone(self):
        (self.dir / 'kit/sdk/iphone').unlink()
        said = self.flb('-scheme', 'Stamp', 'archive', code=70).stderr
        self.assertIn('has no SDK of an iPhone. setup.sh takes it', said)
        self.assertIn('the SDK here is iphonesimulator27.3', self.flb('-version', '-sdk', 'iphoneos', 'Path', code=70).stderr)
        self.assertNotIn('iphoneos', self.flb('-showsdks').stdout)

    def test_questions(self):
        self.assertIn('iOS SDKs:\n\tiOS 27.3          \t-sdk iphoneos27.3\n\niOS Simulator SDKs:\n', self.flb('-showsdks').stdout)
        self.assertEqual(Path(self.flb('-version', '-sdk', 'iphoneos', 'Path').stdout.strip()), (self.dir / 'kit/sdk/iphone/SDK').resolve())
        self.assertIn('name:Any iOS Device }', self.flb('-showdestinations', '-scheme', 'Stamp').stdout)
