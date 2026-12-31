"""flb xcodebuild -exportArchive: what it makes of each key of an options file (swb/export.py). The archive is made by the test."""
import plistlib
import sys
import unittest.mock
import zipfile
from pathlib import Path

from support import ROOT, load
from test_storecheck import Checked, program

load('flb')
sys.path.insert(0, str(ROOT / 'swb'))
import archive  # noqa: E402
import export  # noqa: E402
import xcodeline  # noqa: E402


class Archived(Checked):
    def setUp(self):
        super().setUp()
        self.at = self.kit(iphone=True)
        (self.at / 'bin/flb').write_bytes((ROOT / 'flb').read_bytes())
        self.stand_in(self.at / 'bin/bkit')

    def archive(self, **words):
        installed = self.dir / 'installed/Applications'
        installed.mkdir(parents=True, exist_ok=True)
        self.app(**words).rename(installed / 'App.app')
        archive.make(installed.parent, self.dir / 'built', self.dir / 'App.xcarchive', 'App')
        return self.dir / 'App.xcarchive'

    def options(self, **said):
        return self.file('Options.plist', plistlib.dumps(said))

    def line(self, *more, code=0, env=None, **said):
        """What a whole line says that exports App.xcarchive with the keys SAID"""
        return self.run_tool(sys.executable, self.at / 'bin/flb', 'xcodebuild', '-exportArchive', '-archivePath', self.dir / 'App.xcarchive', '-exportPath', self.dir / 'out',
                             '-exportOptionsPlist', self.options(**said), *more, code=code, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.at), **(env or {})})

    def left(self):
        """All that lies in the test's folder and was not there before the export"""
        return sorted(one.name for one in self.dir.iterdir() if one.name.startswith('.') or one.name == 'out')


class Exported(Archived):
    def test_each_method_by_its_new_and_its_old_name(self):
        self.archive()
        for old, new in ('development', 'debugging'), ('ad-hoc', 'release-testing'), ('app-store', 'app-store-connect'), ('enterprise', 'enterprise'):
            for name in {old, new}:
                done = self.line(method=name)
                self.assertIn('** EXPORT SUCCEEDED **', done.stdout)
                self.assertIn('Exported App to: %s' % (self.dir / 'out'), done.stdout)
                self.assertIn('App.ipa is signed for nobody: an iPhone takes it only when it is signed again, with a certificate of Apple\'s and a profile for dev.example.App and one for dev.example.App.More',
                              done.stderr)
                self.assertEqual(sorted(one.name for one in (self.dir / 'out').iterdir()), ['App.ipa', 'ExportOptions.plist'])
                self.assertEqual(plistlib.loads((self.dir / 'out/ExportOptions.plist').read_bytes())['method'], new)
        self.assertEqual(self.left(), ['out'])

    def test_the_file_holds_the_app_of_the_archive(self):
        app = self.archive() / 'Products/Applications/App.app'
        self.line()
        with zipfile.ZipFile(self.dir / 'out/App.ipa') as made:
            self.assertEqual({name: made.read(name) for name in made.namelist() if name[-1] != '/'},
                             {'Payload/App.app/' + str(one.relative_to(app)): one.read_bytes() for one in app.rglob('*') if one.is_file()})
        self.names(self.see(self.dir / 'out/App.ipa'))

    def test_what_would_be_refused_is_said(self):
        self.archive(info={'CFBundleIcons': None}, main={'claims': {}}, library={'CFBundleIdentifier': 'dev.example.App'})
        said = self.line(method='app-store-connect').stdout
        self.assertIn('warning: App.app and Kit.framework have the same identifier', said)
        self.assertIn('(ITMS-90713)', said)
        self.assertNotIn('90713', self.line(method='debugging').stdout, 'a phone of your own asks for no icon')

    def test_swifts_own_libraries_go_with_it_to_the_store_alone(self):
        self.file('App.xcarchive/x')
        (self.dir / 'App.xcarchive/x').unlink()
        self.file(self.archive(files={'Frameworks/libswiftCore.dylib': program(6)}) / 'SwiftSupport/iphoneos/libswiftCore.dylib', b'x')
        for method, wanted in ('app-store', True), ('ad-hoc', False):
            self.line(method=method)
            with zipfile.ZipFile(self.dir / 'out/App.ipa') as made:
                self.assertEqual('SwiftSupport/iphoneos/libswiftCore.dylib' in made.namelist(), wanted)


class Keys(Archived):
    def test_every_key_of_xcode_27_3_is_done_or_named_or_refused(self):
        """The keys that `xcodebuild -help` lists there"""
        keys = '''compileBitcode destination distributionBundleIdentifier embedOnDemandResourcesAssetPacksInBundle generateAppStoreInformation iCloudContainerEnvironment installerSigningCertificate
                  manageAppVersionAndBuildNumber manifest method onDemandResourcesAssetPacksBaseURL provisioningProfiles signingCertificate signingStyle stripSwiftSymbols teamID
                  testFlightInternalTestingOnly thinning uploadSymbols'''.split()
        self.assertEqual(set(keys) - set(export.KINDS), set())
        quiet = {'destination': 'export', 'method': 'debugging', 'signingStyle': 'manual', 'thinning': '<none>'}
        for key, kind in export.KINDS.items():
            asks = {bool: True, str: 'x', dict: {'a': 'b'}}[kind]
            try:
                options = export.Options(self.options(**{key: asks}))
                told = ' '.join(options.without)
            except export.NoExport as none:
                told = str(none)
            self.assertTrue(key in told or key in export.SIGNING or key == 'stripSwiftSymbols', (key, told))
            if key in quiet or kind is bool:
                self.assertEqual([one for one in export.Options(self.options(**{key: quiet.get(key, key == 'stripSwiftSymbols')})).without if key != 'embedOnDemandResourcesAssetPacksInBundle'], [], key)

    def test_what_has_no_effect_is_said_once(self):
        self.archive()
        done = self.line('-allowProvisioningUpdates', '-scheme', 'App', teamID='TEAM', uploadSymbols=True, compileBitcode=False)
        self.assertIn('no effect here: -scheme (it is for a build), -allowProvisioningUpdates (nothing is asked at Apple), uploadSymbols (the names for crash reports stay in the archive, in the '
                      'folder dSYMs), teamID (nothing is signed)\n', done.stderr)

    def test_what_is_refused_leaves_nothing(self):
        self.archive()
        for said, why in (({'destination': 'upload'}, 'sends the app to Apple'), ({'signingStyle': 'automatic'}, 'write manual'), ({'method': 'validation'}, 'flb ipa --check'),
                          ({'method': 'developer-id'}, 'for an app of a Mac'), ({'method': 'store'}, 'the methods are app-store-connect, debugging, enterprise, release-testing'),
                          ({'thinning': '<thin-for-all-variants>'}, 'write <none>'), ({'manifest': {'appURL': 'https://example.com'}}, 'from a web page'), ({'teamId': 'x'}, 'which Xcode does not know either'),
                          ({'uploadSymbols': 'YES'}, 'it takes YES or NO'), ({'provisioningProfiles': 'x'}, 'it takes names with values'), ({'testFlightInternalTestingOnly': True}, 'TestFlight'),
                          ({'iCloudContainerEnvironment': 'Test'}, 'Development or Production')):
            done = self.line(code=70, **said)
            self.assertIn('error: exportArchive: ', done.stderr)
            self.assertIn(why, done.stderr)
            self.assertIn('** EXPORT FAILED **', done.stdout)
            self.assertEqual(self.left(), [], said)

    def test_an_options_file_or_an_archive_that_is_none(self):
        self.archive()
        with self.assertRaisesRegex(export.NoExport, 'does not exist'):
            export.Options(self.dir / 'none.plist')
        with self.assertRaisesRegex(export.NoExport, 'no property list'):
            export.Options(self.file('odd.plist', b'method = debugging'))
        options = export.Options(self.options())
        with self.assertRaisesRegex(export.NoExport, 'is no archive'):
            export.export(self.dir, options, self.dir / 'out', None)
        with self.assertRaisesRegex(export.NoExport, 'is a file'):
            export.export(self.dir / 'App.xcarchive', options, self.file('taken'), None)


class Leftovers(Archived):
    def test_nothing_is_left_when_it_is_stopped_in_the_middle(self):
        self.archive()
        options = export.Options(self.options())
        for error in KeyboardInterrupt, OSError, SystemExit:
            for pack, sign in (unittest.mock.Mock(side_effect=error), None), (None, unittest.mock.Mock(side_effect=error)):
                with self.assertRaises(error):
                    export.export(self.dir / 'App.xcarchive', options, self.dir / 'out/deep', pack, sign)
                self.assertEqual(self.left(), [])

    def test_the_folder_of_the_work_is_for_nobody_else(self):
        self.archive()
        seen = []

        def sign(app):
            seen.append((app.parent.stat().st_mode & 0o777, app != self.dir / 'App.xcarchive/Products/Applications/App.app', app.is_dir()))
            raise KeyboardInterrupt
        with self.assertRaises(KeyboardInterrupt):
            export.export(self.dir / 'App.xcarchive', export.Options(self.options()), self.dir / 'out', None, sign)
        self.assertEqual(seen, [(0o700, True, True)])


class Words(Archived):
    def test_a_line_that_lacks_something_or_says_more(self):
        for words, why in ((['-exportArchive'], 'needs -archivePath and -exportPath and -exportOptionsPlist'), (['-exportArchive', '-archivePath', 'a', '-exportPath', 'b'], 'needs -exportOptionsPlist'),
                           (['-exportArchive', 'archive', '-archivePath', 'a', '-exportPath', 'b', '-exportOptionsPlist', 'c'], 'write two lines')):
            with self.assertRaisesRegex(xcodeline.Refused, why) as caught:
                xcodeline.Line(words).export()
            self.assertEqual(caught.exception.status, 64)

    def test_the_options_of_an_export_without_one(self):
        line = xcodeline.Line(['-scheme', 'A', '-sdk', 'iphonesimulator', '-exportPath', 'b'])
        line.refuse('27.3')
        self.assertEqual(line.without, ['-exportPath b (there is no -exportArchive in the line)'])


if __name__ == '__main__':
    unittest.main()
