"""flb xcodebuild: what a line of xcodebuild means here, and which words of it end it. The engine and the compilers are stand-ins; the example stamp is the project."""
import json
import os
import re
import shutil
import sys
from pathlib import Path

from support import ROOT, Case, load, unittest
from test_flb import flb

sys.path.insert(0, str(ROOT / 'swb'))
import xcodeline                    # noqa: E402

SIMULATOR = ('-destination', 'generic/platform=iOS Simulator')
# bkit: it leaves its words, and an app of that configuration where build.py would
BUILT = """
import os
import re
words = sys.argv[1:]
if 'swb' in words:
    rest = [one for one in words if one.startswith('/')]
    at = next(number for number, one in enumerate(words) if one.endswith(('.xcodeproj', '.xcworkspace')))
    name, work, config = words[at + 1:at + 4]
    os.makedirs(work, exist_ok=True)
    json.dump({'name': 'Stamp.app', 'targets': ['A1'], 'names': ['Stamp']}, open(work + '/product.json', 'w'))
    if 'clean' in words:
        sys.exit('CLEANFAILS=1' in words)
    elif '--only' in words:
        print(json.dumps({'A1': {'FULL_PRODUCT_NAME': 'Stamp.app', 'TARGET_BUILD_DIR': os.environ.get('PLACE', '/nowhere'), 'CONFIGURATION': config}}))
    elif 'FAILS=1' in words:
        print('/a/B.swift:3:1: error: no such thing')
        sys.exit(1)
    else:
        data = words[words.index('--data') + 1] if '--data' in words else work + '/dd'
        os.makedirs(os.environ.get('PLACE') or data + '/Build/Products/' + config + '-iphonesimulator/Stamp.app', exist_ok=True)
        os.makedirs((os.environ.get('PLACE') or data + '/Build/Products/' + config + '-iphonesimulator') + '/Stamp.app', exist_ok=True)
        print(json.dumps({'kind': 'taskStarted', 'taskID': 1, 'executionDescription': 'Compile A.swift'}))
        print('/a/A.swift:1:1: warning: old')
"""


class Words(unittest.TestCase):
    """xcodeline.py, which knows nothing of files"""
    def refused(self, *words, version='27.3'):
        with self.assertRaises(xcodeline.Refused) as caught:
            line = xcodeline.Line(words)
            line.refuse(version)
        self.assertNotIn('\n', str(caught.exception), 'one sentence')
        return caught.exception.status, str(caught.exception)

    def test_a_whole_line(self):
        line = xcodeline.Line(['-workspace', 'A.xcworkspace', '-scheme', 'My App', '-configuration', 'Release', *SIMULATOR, '-derivedDataPath', 'dd', '-skipMacroValidation', '-only-testing:Tests/One', '-only-testing', 'Tests/Two',
                               'EXCLUDED_ARCHS=x86_64', 'OTHER_LDFLAGS[sdk=iphonesimulator*]=-a=b', 'EMPTY=', '-IDEBuildOperationMaxNumberOfConcurrentCompileTasks=3', 'clean', 'build'])
        line.refuse('27.3')
        self.assertEqual((line.actions, line.one('-scheme'), line.given['-only-testing'], line.one('-jobs')), (['clean', 'build'], 'My App', ['Tests/One', 'Tests/Two'], '3'))
        self.assertEqual((line.settings, line.without), (['EXCLUDED_ARCHS=x86_64', 'OTHER_LDFLAGS[sdk=iphonesimulator*]=-a=b', 'EMPTY='], []), 'nobody asks about macros here, so that word is fulfilled')

    def test_words_that_have_no_effect_are_said(self):
        line = xcodeline.Line([*SIMULATOR, '-packageCachePath', 'p', '-enableCodesizeProfile', 'YES', '-enableAddressSanitizer', 'NO', '-DVTSomething=1', '-showBuildTimingSummary'])
        line.refuse('27.3')
        self.assertEqual(line.without, ['-packageCachePath p', '-DVTSomething=1', '-showBuildTimingSummary', '-enableCodesizeProfile YES (no profile of the code size is made)'])

    def test_code_coverage_is_a_setting_of_the_products(self):
        for more, actions, settings, said in ((['YES'], ['build-for-testing'], ['CLANG_COVERAGE_MAPPING=YES'], 0), (['NO'], ['build-for-testing'], [], 0), (['YES', 'CLANG_COVERAGE_MAPPING=NO'], ['build-for-testing'], ['CLANG_COVERAGE_MAPPING=NO'], 0),
                                              (['YES'], ['test'], [], 1), (['YES'], ['test-without-building'], [], 1)):
            with self.subTest(more=more, actions=actions):
                line = xcodeline.Line([*SIMULATOR, '-enableCodeCoverage', *more, *actions])
                line.refuse('27.3')
                self.assertEqual((line.settings, len(line.without)), (settings, said))
                self.assertTrue(all('frostline test xctest --enable-code-coverage' in one for one in line.without))

    def test_what_is_not_known_ends_the_line(self):
        for words, says in ((['-sheme', 'A'], "invalid option '-sheme'"), (['-scheme'], "'-scheme' needs a word behind it"),
                            (['-scheme', '-configuration', 'Debug'], "'-scheme' needs a word"), (['-scheme', 'A', '-scheme', 'B'], 'once: A, B')):
            with self.subTest(words):
                status, said = self.refused(*words)
                self.assertEqual(status, 64)
                self.assertIn(says, said)
        for action in ('bild', ''):                                 # xcodebuild ends with 65 here and not with 64
            status, said = self.refused(action)
            self.assertEqual(status, 65)
            self.assertIn("Unknown build action '%s'" % action, said)

    def test_what_is_for_a_real_iphone_or_a_mac(self):
        """The sentence names the word that is wrong and what to write or do"""
        for words, *says in ((['build'], 'neither -sdk nor -destination', 'add -sdk iphonesimulator', 'flb ipa'), (['-sdk', 'watchos'], '-sdk watchos', 'write -sdk iphonesimulator'), (['-sdk', 'iphoneos', *SIMULATOR], 'two platforms', 'leave one out'),
                             (['-sdk', 'iphonesimulator26.0'], 'the SDK here is iphonesimulator27.3'), (['SDKROOT=macosx'], '-sdk macosx'), ([*SIMULATOR, '-destination', 'platform=macOS,arch=arm64'], 'platform=macOS'),
                             (['-destination', 'platform=iOS Simulator,arch=x86_64'], 'arm64 only'), (['-destination', 'nonsense'], 'names no platform'), ([*SIMULATOR, 'ARCHS=x86_64'], 'ARCHS=x86_64', 'write ARCHS=arm64'),
                             ([*SIMULATOR, '-arch', 'x86_64'], '-arch x86_64'), ([*SIMULATOR, 'EXCLUDED_ARCHS=arm64 i386'], 'leaves out arm64'), ([*SIMULATOR, '-enableThreadSanitizer', 'YES'], 'has no library for it'),
                             ([*SIMULATOR, '-toolchain', 'org.swift.632'], 'no other'), ([*SIMULATOR, '-scheme', 'A', 'archive'], 'made for a real iPhone', "write -destination 'generic/platform=iOS'"), (['-scheme', 'A', 'DSTROOT=/x', 'archive'], 'DSTROOT=/x', '-archivePath'), (['-sdk', 'iphoneos', 'test'], 'tests run on a simulated phone'), (['-n'], '-showBuildSettings'),
                             ([*SIMULATOR, 'analyze'], 'analyze is not done')):
            with self.subTest(words):
                status, said = self.refused(*words)
                self.assertEqual(status, 70)
                for one in says:
                    self.assertIn(one, said)

    def test_what_means_the_simulator(self):
        for words in (['-sdk', 'iphonesimulator'], ['-sdk', 'iphonesimulator27.3'], ['-sdk', '/X.app/iPhoneSimulator27.3.sdk'], ['SDKROOT=iphonesimulator'], ['-destination', 'id=6E9C'], ['-destination', 'platform=iOS Simulator,name=iPhone 17,OS=26.5'],
                      [*SIMULATOR, 'ARCHS="arm64"'], [*SIMULATOR, 'ARCHS=arm64 x86_64', '-toolchain', 'XcodeDefault'], ['-sdk', 'iphonesimulator', '-arch', 'arm64']):
            with self.subTest(words):
                xcodeline.Line(words).refuse('27.3')

    def test_what_means_a_real_iphone(self):
        for words in (['-sdk', 'iphoneos'], ['-sdk', 'iphoneos27.3', 'build'], ['SDKROOT=iphoneos'], ['-destination', 'generic/platform=iOS'], ['-scheme', 'A', 'archive'], ['-scheme', 'A', '-destination', 'generic/platform=iOS', 'clean', 'archive']):
            with self.subTest(words):
                line = xcodeline.Line(words)
                line.refuse('27.3', '27.3')
                self.assertIs(line.iphone, True)
        with self.assertRaisesRegex(xcodeline.Refused, 'the SDK here is iphoneos27.2'):
            xcodeline.Line(['-sdk', 'iphoneos27.3']).refuse('27.3', '27.2')
        line = xcodeline.Line([*SIMULATOR, '-archivePath', 'a', 'EXCLUDED_ARCHS[sdk=iphoneos*]=arm64'])
        line.refuse('27.3', '27.3')
        self.assertEqual((line.iphone, line.without), (False, ['-archivePath a (nothing is archived)']))
        with self.assertRaisesRegex(xcodeline.Refused, 'archive needs a scheme') as caught:
            xcodeline.Line(['-target', 'A', 'archive']).refuse('27.3', '27.3')
        self.assertEqual(caught.exception.status, 64)

    def test_every_option_of_xcode_27_3_is_known(self):
        """The words that `xcodebuild -help` lists there: each is done, said to have no effect, or refused by its name"""
        options = '''-usage -help -verbose -license -checkFirstLaunchStatus -runFirstLaunch -project -target -alltargets -workspace -scheme -configuration -xcconfig -arch -sdk -toolchain -destination -destination-timeout
                 -parallelizeTargets -jobs -maximum-concurrent-test-device-destinations -maximum-concurrent-test-simulator-destinations -parallel-testing-enabled -parallel-testing-worker-count
                 -maximum-parallel-testing-workers -quiet -hideShellScriptEnvironment -showsdks -showdestinations -showTestPlans -showBuildSettings -showBuildSettingsForIndex -list -convert-project
                 -find-executable -find-library -version -enableAddressSanitizer -enableThreadSanitizer -enableUndefinedBehaviorSanitizer -resultBundlePath -resultStreamPath -resultBundleVersion
                 -clonedSourcePackagesDirPath -derivedDataPath -archivePath -exportArchive -exportNotarizedApp -exportOptionsPlist -enableCodeCoverage -enableCodesizeProfile -codesizeProfileOutputDir
                 -exportPath -skipUnavailableActions -exportLocalizations -importLocalizations -localizationPath -exportLanguage -defaultLanguage -xctestrun -testProductsPath
                 -enablePerformanceTestsDiagnostics -testPlan -only-testing -skip-testing -test-timeouts-enabled -default-test-execution-time-allowance -maximum-test-execution-time-allowance
                 -test-iterations -retry-tests-on-failure -run-tests-until-failure -test-repetition-relaunch-enabled -only-test-configuration -skip-test-configuration -collect-test-diagnostics
                 -testLanguage -testRegion -enumerate-tests -test-enumeration-style -test-enumeration-format -test-enumeration-output-path -resolvePackageDependencies
                 -disableAutomaticPackageResolution -onlyUsePackageVersionsFromResolvedFile -skipPackageUpdates -disablePackageRepositoryCache -skipPackagePluginValidation -skipMacroValidation
                 -packageCachePath -packageAuthorizationProvider -defaultPackageRegistryURL -packageDependencySCMToRegistryTransformation -skipPackageSignatureValidation -packageFingerprintPolicy
                 -packageSigningEntityPolicy -json -allowProvisioningUpdates -allowProvisioningDeviceRegistration -authenticationKeyPath -authenticationKeyID -authenticationKeyIssuerID -scmProvider
                 -showBuildTimingSummary -create-xcframework -downloadAllPlatforms -prepareDeviceSupport -platform -osVersion -modelCode -architecture -importPath -downloadPlatform -importPlatform
                 -downloadComponent -importComponent -deleteComponent -showComponent'''.split()
        self.assertEqual([one for one in options if one not in xcodeline.KNOWN], [])
        self.assertEqual(xcodeline.Line(['-prepareDeviceSupport', '-platform', 'iOS', '-osVersion', '27.3', '-modelCode', 'iPhone18,1', '-architecture', 'arm64e']).question(), '-prepareDeviceSupport')

    def test_how_often_a_failed_test_runs(self):
        """Xcode's three without a number, and the most that Frostline takes. What a line asks beyond that is told and not done."""
        again, number, fresh = ['-retry-tests-on-failure'], lambda n: ['-test-iterations', n], lambda word: ['-test-repetition-relaunch-enabled', word]
        for words, runs, without in (([], 1, 0), (again, 3, 0), ([*again, *number('5')], 5, 0), ([*number('1'), *again], 1, 0), ([*again, *number('100')], 20, 1), (number('5'), 1, 1), (['-run-tests-until-failure'], 1, 1),
                                     ([*again, *fresh('YES')], 3, 0), ([*again, *fresh('NO')], 3, 1), (fresh('YES'), 1, 1)):
            with self.subTest(words):
                line = xcodeline.Line([*SIMULATOR, *words])
                self.assertEqual((line.runs(), len(line.without)), (runs, without), line.without)
        for words in (number('0'), number('many'), number('-3'), [*again, '-run-tests-until-failure']):
            with self.subTest(words), self.assertRaises(xcodeline.Refused):
                xcodeline.Line([*SIMULATOR, *words]).runs()

    def test_every_option_has_one_meaning(self):
        kinds = [xcodeline.TAKEN, set(xcodeline.SWITCHES), xcodeline.IDLE_VALUES, xcodeline.FULFILLED_VALUES, xcodeline.FLAGS, xcodeline.FULFILLED, xcodeline.IDLE, xcodeline.SETUP, set(xcodeline.REFUSED)]
        self.assertEqual(sum(map(len, kinds)), len(xcodeline.KNOWN))


class Commands(Case):
    def setUp(self):
        super().setUp()
        self.kit()
        self.bkit = self.stand_in(self.dir / 'kit/bin/bkit', BUILT)
        shutil.copytree(ROOT / 'examples/stamp', self.dir / 'app')
        self.file('app/All.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0"><FileRef location="group:Stamp.xcodeproj"/></Workspace>')

    def flb(self, *words, code=0, cwd='app', **env):
        return self.run_tool(sys.executable, ROOT / 'flb', 'xcodebuild', *words, code=code, cwd=self.dir / cwd, env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit'), **env})

    def asked(self):
        """The words that build.py would get"""
        return [one for one in self.said(self.bkit) if one[0] == 'swb'][-1][1:]

    def test_a_build(self):
        done = self.flb('-workspace', 'All.xcworkspace', '-scheme', 'Stamp Staging', *SIMULATOR, '-derivedDataPath', 'out', '-clonedSourcePackagesDirPath', 'packages', '-jobs', '2', 'ARCHS=arm64', 'A=b c',
                        '-resultBundlePath', 'r.xcresult')
        app, words = self.dir / 'app', self.asked()
        self.assertEqual(words[:7], ['--scheme', '--data', str(app / 'out'), '--packages', str(app / 'packages'), '--jobs', '2'])
        self.assertEqual((words[7:9], words[10:]), ([str(app / 'All.xcworkspace'), 'Stamp Staging'], ['StagingDebug', 'A=b c']), 'the configuration of the scheme')
        self.assertEqual(done.stdout, 'Compile A.swift\n/a/A.swift:1:1: warning: old\n\n** BUILD SUCCEEDED **\n\n')
        self.assertIn('no effect here: -resultBundlePath (only a run of tests leaves results)', done.stderr)
        self.assertRegex(done.stderr, r'built in [\d.]+ s: %s/out/Build/Products/StagingDebug-iphonesimulator/Stamp.app' % app)

    def test_a_build_that_fails(self):
        done = self.flb('-scheme', 'Stamp', *SIMULATOR, '-quiet', 'FAILS=1', 'clean', 'build', code=65)
        self.assertEqual(done.stdout, '/a/B.swift:3:1: error: no such thing\n\n** BUILD FAILED **\n\n')
        self.assertEqual(self.flb('-scheme', 'Stamp', *SIMULATOR, '-quiet').stdout, '/a/A.swift:1:1: warning: old\n')

    def test_what_comes_after_a_clean_that_fails(self):
        done = self.flb('-scheme', 'Stamp', *SIMULATOR, 'CLEANFAILS=1', 'clean', 'build', code=65)
        self.assertEqual([line for line in done.stdout.splitlines() if line.startswith('**')], ['** CLEAN FAILED **', '** BUILD SUCCEEDED **'], 'the build is made all the same, as with Xcode')

    def test_targets_without_a_scheme(self):
        """The configuration is the project's own, and what is built can be found in the folder build of the project, as on a Mac"""
        self.flb('-target', 'Stamp', '-target', 'Words', '-sdk', 'iphonesimulator')
        self.assertEqual((self.asked()[:3], self.asked()[-1]), (['--also', 'Words', str(self.dir / 'app/Stamp.xcodeproj')], 'Release'))
        self.assertTrue((self.dir / 'app/build/Release-iphonesimulator/Stamp.app').is_dir())
        self.flb('-target', 'Stamp', '-sdk', 'iphonesimulator')     # the link is there
        (self.dir / 'app/build/Debug-iphonesimulator').mkdir()
        self.assertIn('is no link of ours, so it stays', self.flb('-target', 'Stamp', '-sdk', 'iphonesimulator', '-configuration', 'Debug').stderr)
        said = self.flb('-target', 'Words', '-scheme', 'Stamp', '-sdk', 'iphonesimulator')
        self.assertEqual((self.asked()[0], self.asked()[-1]), ('--scheme', 'Debug'))
        self.assertIn('-target Words (the scheme says what is built)', said.stderr)

    def test_a_place_that_a_setting_names(self):
        place = str(self.dir / 'other')
        self.assertIn(': %s/Stamp.app' % place, self.flb('-scheme', 'Stamp', '-sdk', 'iphonesimulator', 'SYMROOT=' + place, PLACE=place).stderr)

    def test_files_of_settings(self):
        own = self.file('app/own.xcconfig')
        self.flb('-scheme', 'Stamp', '-sdk', 'iphonesimulator', '-xcconfig', 'own.xcconfig', XCODE_XCCONFIG_FILE=str(own))
        self.assertEqual(self.asked()[1:5], ['--xcconfig', str(own)] * 2)
        self.assertIn("'gone.xcconfig' does not exist", self.flb('-scheme', 'Stamp', '-sdk', 'iphonesimulator', '-xcconfig', 'gone.xcconfig', code=66).stderr)

    def test_clean_deletes_what_was_built_here_and_nothing_else(self):
        words = ('-target', 'Stamp', '-sdk', 'iphonesimulator')
        self.flb(*words)
        self.flb(*words, 'clean')
        self.assertEqual(list((self.dir / 'cache').glob('*/xcode/dd/Build')), [])
        words = ('-scheme', 'Stamp', *SIMULATOR, '-derivedDataPath', 'out')
        self.assertIn('** CLEAN SUCCEEDED **', self.flb(*words, 'clean').stdout)
        self.assertEqual(self.asked()[:4], ['--scheme', '--data', str(self.dir / 'app/out'), '--only'], 'this scheme has scripts, which run then too')
        for file in (self.dir / 'app/Stamp.xcodeproj/xcshareddata/xcschemes').iterdir():
            file.write_text(re.sub(r'(?s)<(Pre|Post)Actions>.*</\1Actions>', '', file.read_text()))
        self.flb(*words)
        self.assertIn('** CLEAN SUCCEEDED **', self.flb(*words, 'clean').stdout)
        self.assertTrue((self.dir / 'app/out/Build').is_dir(), 'build.py leaves a mark in a folder of its own making, and there is none')
        self.file('app/out/made-by-flb')
        self.flb(*words, 'clean')
        self.assertEqual(os.listdir(self.dir / 'app/out'), ['made-by-flb'])

    def test_the_older_format_in_the_place_of_the_newer(self):
        line, place = ('-project', 'Stamp.xcodeproj', '-convert-project'), self.dir / 'app/Stamp.xcodeproj'
        before = load('swb/pbx.py').Project(str(place)).o
        self.assertIn('only Xcode writes that format', self.flb(*line, 'xcproj', code=70).stderr)
        self.assertIn("the formats are 'pbxproj' and 'xcproj'", self.flb(*line, 'json', code=64).stderr)
        self.assertIn('name it with -project', self.flb('-workspace', 'All.xcworkspace', '-convert-project', 'pbxproj', code=64).stderr)
        text = (place / 'project.xcproj').read_text()
        (place / 'project.xcproj').write_text(text.replace('{', '{ "glow": 1,', 1))
        self.assertIn('has words that these tools do not know, and does without them: "glow"', self.flb(*line, 'pbxproj', code=65).stderr)
        (place / 'project.xcproj').write_text(text)
        for _ in range(2):                                      # the second time there is nothing to do
            self.flb(*line, 'pbxproj')
            self.assertEqual(sorted(one.name for one in place.iterdir() if one.is_file()), ['project.pbxproj'])
        after = load('swb/pbx.py').Project(str(place)).o
        self.assertEqual({name: {**one, 'preferredProjectObjectVersion': 0} for name, one in after.items()}, {name: {**one, 'preferredProjectObjectVersion': 0} for name, one in before.items()})

    def test_which_project(self):
        line = ('-scheme', 'Stamp', '-sdk', 'iphonesimulator')
        self.assertIn('does not contain an Xcode project', self.flb(*line, code=66, cwd='app/Words').stderr)
        self.assertIn("'No.xcodeproj' does not exist", self.flb(*line, '-project', 'No.xcodeproj', code=66).stderr)
        self.assertIn('a workspace is built by a scheme', self.flb('-workspace', 'All.xcworkspace', '-sdk', 'iphonesimulator', code=64).stderr)
        self.assertIn('names a project and a workspace', self.flb(*line, '-workspace', 'All.xcworkspace', '-project', 'Stamp.xcodeproj', code=64).stderr)
        (self.dir / 'app/Two.xcodeproj').mkdir()
        self.assertIn('holds Stamp.xcodeproj, Two.xcodeproj; name the one to build with -project', self.flb(*line, code=66).stderr)
        self.assertIn('These are there: Stamp, Stamp Staging', self.flb('-project', 'Stamp.xcodeproj', '-scheme', 'No', '-sdk', 'iphonesimulator', code=65).stderr)
        self.assertIn('These are there: Debug, Release, StagingDebug', self.flb('-project', 'Stamp.xcodeproj', *line, '-configuration', 'Beta', code=65).stderr)
        self.assertEqual(self.said(self.bkit), [], 'nothing was built meanwhile')

    def test_questions(self):
        self.assertRegex(self.flb('-version').stdout, r'^Xcode 27\.3\nBuild version unknown\n$')
        self.assertIn('iphonesimulator27.3', self.flb('-showsdks').stdout)
        self.assertEqual(Path(self.flb('-version', '-sdk', 'iphonesimulator', 'Path').stdout.strip()), (self.dir / 'kit/sdk/default/SDK').resolve())
        self.assertIn('the SDK here is iphonesimulator27.3', self.flb('-version', '-sdk', 'iphoneos', 'Path', code=70).stderr)
        self.assertEqual(json.loads(self.flb('-list', '-json').stdout), {'project': {'configurations': ['Debug', 'Release', 'StagingDebug'], 'name': 'Stamp', 'schemes': ['Stamp', 'Stamp Staging'], 'targets': ['Stamp', 'Words']}})
        self.assertEqual(self.flb('-list', '-workspace', 'All.xcworkspace').stdout, 'Information about workspace "All":\n    Schemes:\n        Stamp\n        Stamp Staging\n\n')
        self.assertIn('Any iOS Simulator Device', self.flb('-showdestinations', '-scheme', 'Stamp').stdout)
        self.assertEqual(self.flb('-scheme', 'Stamp', '-sdk', 'iphonesimulator', '-showBuildSettings').stdout,
                         'Build settings for action build and target Stamp:\n    CONFIGURATION = Debug\n    FULL_PRODUCT_NAME = Stamp.app\n    TARGET_BUILD_DIR = /nowhere\n\n')
        self.assertEqual(json.loads(self.flb('-scheme', 'Stamp', '-sdk', 'iphonesimulator', '-showBuildSettings', '-json').stdout)[0]['target'], 'Stamp')
        done = self.flb('-scheme', 'Stamp', '-showBuildSettings')
        self.assertIn('TARGET_BUILD_DIR = /nowhere', done.stdout, 'a tool that chooses the destination by these settings has none yet')
        self.assertIn('these are the settings for the iOS simulator', done.stderr)
        self.flb('-scheme', 'Stamp', '-showBuildSettings', '-sdk', 'iphoneos', code=70)
        self.flb('-scheme', 'Stamp', 'build', code=70)
        self.assertIn('nothing to do for -downloadPlatform iOS', self.flb('-downloadPlatform', 'iOS').stderr)
        self.assertIn('Actions: build', self.flb('-help').stdout)

    def test_packages_are_fetched_with_the_versions_that_the_project_has(self):
        self.assertIn('There are no packages to fetch', self.flb('-resolvePackageDependencies', '-onlyUsePackageVersionsFromResolvedFile').stdout)
        self.assertEqual(self.asked()[:3], ['--only', 'packages', '--locked'])

    def test_tests_that_are_refused_before_anything_is_built(self):
        self.file('app/A.xctestrun')
        for words, code, says in ((('build', 'test-without-building', '-xctestrun', 'A.xctestrun'), 64, 'test-without-building alone'), (('test-without-building', '-xctestrun', 'A.xctestrun', '-scheme', 'Stamp'), 64, 'leave out -project'),
                                  (('test-without-building', '-xctestrun', 'B.xctestrun'), 66, "'B.xctestrun' does not exist"), (('test-without-building', '-xctestrun', 'A.xctestrun', '-testProductsPath', 'p'), 70, 'Build/Products'),
                                  (('build-for-testing', *SIMULATOR), 64, 'build-for-testing needs a scheme'), (('test-without-building', *SIMULATOR), 64, 'test-without-building needs a scheme'),
                                  (('test', *SIMULATOR, '-only-test-configuration', 'A'), 64, 'name the scheme'), (('build-for-testing', '-scheme', 'Stamp'), 70, 'neither -sdk nor -destination')):
            with self.subTest(words):
                self.assertIn(says, self.flb(*words, code=code).stderr)
        self.file('app/Only/Package.swift')
        self.assertIn('test needs a scheme', self.flb('build', 'test', *SIMULATOR, code=64, cwd='app/Only').stderr)
        self.assertIn('-xcconfig', self.flb('build-for-testing', '-scheme', 'Only', '-xcconfig', 'a', *SIMULATOR, code=70, cwd='app/Only').stderr)
        self.assertEqual(self.said(self.bkit), [])

    def test_an_app_of_a_scheme_in_flb_itself(self):
        """flb build --scheme: the configuration is the scheme's, and the app has to be one"""
        done = self.run_tool(sys.executable, ROOT / 'flb', 'build', self.dir / 'app', '--scheme', 'Stamp Staging', env={'FLB_CACHE': str(self.dir / 'cache'), 'BKIT_PREFIX': str(self.dir / 'kit')})
        self.assertRegex(done.stdout, r'/StagingDebug-iphonesimulator/Stamp.app\n$')
        self.assertEqual((self.asked()[0], self.asked()[-1]), ('--scheme', 'StagingDebug'))
        self.assertIsNotNone(flb.the_words().parse_args(['xcodebuild', '-help', '--version', '-x']).words)


if __name__ == '__main__':
    unittest.main()
