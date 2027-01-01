"""swb/build.py: what it gives to swift-build, and what it does when that stops. The engine, the compiler and the project reader are stand-ins."""
import contextlib
import io
import json
import os
import plistlib
import stat
import unittest.mock
from pathlib import Path

import support

# build.py reads settings and schemes with these; what it starts is a stand-in for project.py
project, schemes = (support.load('swb/%s.py' % name, name) for name in ('project', 'schemes'))

MAKES = '''
import os
out = sys.argv[sys.argv.index('-o') + 1] if '-o' in sys.argv else sys.argv[-1] if '-output' in sys.argv else sys.argv[2] if 'rcs' in sys.argv else None
print('/kit/clang/21') if '-print-resource-dir' in sys.argv else open(out, 'w').close()
'''
# project.py: the identifier of a target is its name with ID behind it, and what stands before the main one is built before it
PROJECT = '''
import os
from pathlib import Path
word = lambda name: sys.argv[sys.argv.index(name) + 1]
wanted = json.load(open(word('--wanted')))
names = [one['name'] for one in wanted['targets']]
Path(sys.argv[2]).with_name('product.json').write_text(json.dumps({'name': 'App.app', 'targets': [one + '-ID' for one in names], 'names': names, 'left': [], 'before': names.index(wanted['main']) if wanted['main'] in names else 0}))
'''
SCHEME = '''<Scheme version="1.7"><BuildAction %s>
<PreActions><ExecutionAction ActionType="Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.ShellScriptAction">
  <ActionContent title="Before" scriptText="echo $ACTION, before $NAME of $SCHEME_NAME in $PWD &gt;&gt; PLACE/said.txt; exit BEFORE"><EnvironmentBuildable>
    <BuildableReference BlueprintIdentifier="A1" BuildableName="App.app" BlueprintName="App" ReferencedContainer="container:App.xcodeproj"/></EnvironmentBuildable></ActionContent></ExecutionAction></PreActions>
<PostActions><ExecutionAction ActionType="Xcode.IDEStandardExecutionActionsCore.ExecutionActionType.ShellScriptAction">
  <ActionContent title="After" scriptText="echo after &gt;&gt; PLACE/said.txt; exit AFTER"/></ExecutionAction></PostActions>
<BuildActionEntries>
<BuildActionEntry buildForRunning="YES" buildForTesting="NO"><BuildableReference BlueprintIdentifier="P1" BuildableName="Plug.bundle" BlueprintName="Plug" ReferencedContainer="container:App.xcodeproj"/></BuildActionEntry>
<BuildActionEntry buildForRunning="YES"><BuildableReference BlueprintIdentifier="A1" BuildableName="App.app" BlueprintName="App" ReferencedContainer="container:App.xcodeproj"/></BuildActionEntry>
<BuildActionEntry buildForRunning="NO" buildForTesting="YES"><BuildableReference BlueprintIdentifier="T1" BuildableName="Tests.xctest" BlueprintName="Tests" ReferencedContainer="container:App.xcodeproj"/></BuildActionEntry>
</BuildActionEntries></BuildAction><LaunchAction buildConfiguration="Beta"/></Scheme>'''


class Building(support.Case):
    def setUp(self):
        super().setUp()
        self.tools = self.kit()
        for name in ('swift/usr/bin/clang', 'swift/usr/bin/llvm-ar', 'swb/bin/lipo'):
            self.stand_in(self.tools / name, MAKES)
        self.stand_in(self.tools / 'swb/project.py', PROJECT)
        self.engine = self.stand_in(self.tools / 'bin/swbuild', 'import os; json.dump(dict(os.environ), open(%r, "w"))' % str(self.dir / 'environment'))
        given = {'SDK': str(self.tools / 'sdk/default/SDK'), 'SDK_VERSION': '27.3', 'IOSSIM_RT': '/kit/rt.a'}
        patch = unittest.mock.patch.dict(os.environ, given)
        patch.start()
        self.addCleanup(patch.stop)
        self.build = support.load(self.tools / 'swb/build.py')

    def one(self):
        return self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug')

    def settings(self):
        path = Path(self.one().settings()['commandLineConfigPath'])
        return path, dict(line.split(' = ', 1) for line in path.read_text().splitlines())

    def test_the_settings(self):
        path, given = self.settings()
        swift, c, cxx = (given['OTHER_%sFLAGS[sdk=iphonesimulator*]' % one] for one in ('SWIFT_', 'C', 'CPLUSPLUS'))
        self.assertIn('-Xcc -fno-define-target-os-macros', swift, 'Swift would not see TARGET_OS_SIMULATOR')
        for flags in swift, c:
            self.assertIn('-idirafter "%s"' % (self.dir / 'work/case-names') if flags is c else '-Xcc -idirafter -Xcc "%s"' % (self.dir / 'work/case-names'), flags)
        for flags in c, cxx:                                    # C++ reads the first only as long as no project sets the second
            self.assertTrue(flags.startswith('$(inherited) ') and flags.endswith('$(FL_BEFORE_15_$(IPHONEOS_DEPLOYMENT_TARGET:base:base))'), flags)
        page = '"-fdepscan-prefix-map=/^page=%s"' % (self.dir / 'work/store/page')       # the store of compiled files: C++ always, C when it imports no modules, and never tests
        self.assertIn(page, cxx)
        self.assertIn('$(FL_STORE_C_$(CLANG_ENABLE_MODULES))', c)
        self.assertEqual([given.get('FL_STORE_C_' + one) for one in ('', 'NO', 'YES')], [page, page, None])
        for flags in c, cxx:
            self.assertRegex(flags, r'(page"|MODULES\)\)) \$\(FL_STORE_IN_\$\(WRAPPER_EXTENSION\)\)')
        self.assertEqual(given['FL_STORE_IN_xctest'], '"-fdepscan-prefix-map=/^page=/none"', 'clang refuses the word with nothing behind it')
        self.assertEqual([given.get('FL_BEFORE_15_%d' % major) for major in (12, 14, 15)], ['-Wno-error=#warnings'] * 2 + [None])
        self.assertEqual(given['SWIFT_ENABLE_EXPLICIT_MODULES'], 'NO')
        self.assertEqual(given['DISABLE_TASK_SANDBOXING'], 'YES', 'the engine runs the compiler of models in the sandbox-exec of a Mac')
        self.assertEqual(self.one().env['FL_ON_PHONE'], str(self.dir.parent / 'on-phone'), 'beside the folders of all projects')
        self.assertTrue(all(value.startswith('$(inherited)') for name, value in given.items() if name.startswith('OTHER_')), 'the project loses its own flags')
        (self.tools / 'sdks.txt').write_text('27.3=2730:24X1\n')
        other, given = self.settings()
        self.assertNotEqual(path, other, 'swift-build reads a file of one name once')
        self.assertEqual((given['XCODE_VERSION_ACTUAL'], given['XCODE_PRODUCT_BUILD_VERSION']), ('2730', '24X1'))

    def test_a_preview_that_does_not_compile_is_not_given_to_the_compiler(self):
        flags = lambda: self.settings()[1]['OTHER_SWIFT_FLAGS[sdk=iphonesimulator*]']
        self.file('work/project.pif.json', json.dumps([{'type': 'project', 'contents': {'projectDirectory': str(self.dir / 'src')}}, {'type': 'target', 'contents': {}}]))
        source = self.file('src/a.swift', '#Preview { A() }\n')
        self.assertNotIn('-vfsoverlay', flags())
        source.write_text('#Preview {\n  struct A: View { @State var a = 1; var body: some View { B($a) } }\n  A()\n}\n')
        self.assertTrue(flags().endswith(' -vfsoverlay "%s"' % (self.dir / 'work/previews/overlay.yaml')), flags())
        self.assertIn(str(source), (self.dir / 'work/previews/overlay.yaml').read_text())

    def test_the_files_for_tests(self):
        developer = self.dir / 'work/devroot/Platforms/iPhoneSimulator.platform/Developer'

        def properties():
            one = self.one()
            one.platform_folder()
            return plistlib.loads((developer.parent / 'Info.plist').read_bytes())['DefaultProperties']
        self.assertEqual((properties().get('NO_XCTEST'), (developer / 'Library').exists()), ('YES', False))
        for part in ('Library/Frameworks/XCTest.framework', 'usr/lib'):
            (self.tools / 'sdk/iphonesimulator27.3/tests' / part).mkdir(parents=True)
        self.assertEqual((properties()['NO_XCTEST'], (developer / 'Library/Frameworks/XCTest.framework').is_dir(), (developer / 'usr/lib').is_dir()), ('NO', True, True))
        self.assertIn('$(PLATFORM_DIR)/Developer/Library/Frameworks', properties()['TEST_FRAMEWORK_SEARCH_PATHS'])
        _, given = self.settings()
        self.assertTrue(given['OTHER_LDFLAGS[sdk=iphonesimulator*]'].endswith('$(FL_TESTS_IN_$(WRAPPER_EXTENSION)) $(FL_TESTS_$(ENABLE_TESTING_SEARCH_PATHS))'))
        self.assertEqual(sorted(k for k, v in given.items() if '-lXCTestSwiftSupport' in v), ['FL_TESTS_IN_xctest'], 'a test bundle alone links it, no library of a package with tests')
        (self.tools / 'sdk/iphonesimulator27.3/tests').rename(self.dir / 'gone')
        self.assertEqual((properties().get('NO_XCTEST'), (developer / 'Library').is_symlink()), ('YES', False))

    def test_for_a_real_iphone(self):
        sdk = self.sdk('iPhoneOS.sdk', 'iPhoneOS')
        with unittest.mock.patch.dict(os.environ, SDK=str(sdk)):
            given, one = self.settings()[1], self.one()
            one.platform_folder()
            one.helpers()
        self.assertEqual(given['SDKROOT'], 'iphoneos')
        self.assertEqual([name for name in given if 'iphonesimulator' in name], [], 'a setting for the simulator would do nothing')
        self.assertEqual((given['AD_HOC_CODE_SIGNING_ALLOWED[sdk=iphoneos*]'], given['CODE_SIGN_IDENTITY[sdk=iphoneos*]']), ('YES', '-'))
        link = given['OTHER_LDFLAGS[sdk=iphoneos*]']
        self.assertNotIn('-fixup_chains', link, 'iOS before 13.4 reads none')
        self.assertIn(' $(FL_SDK_$(LINKER_DRIVER)) ', link)
        self.assertEqual(given['FL_SDK_swiftc[sdk=iphoneos*]'], '-Xclang-linker -isysroot -Xclang-linker %s' % sdk, 'the oldest iOS would become the version of the SDK')
        folder = self.dir / 'work/devroot/Platforms/iPhoneOS.platform'
        info = plistlib.loads((folder / 'Info.plist').read_bytes())
        self.assertEqual((info['Name'], info['Description'], info['FamilyIdentifier'], info['AdditionalInfo']['CFBundleSupportedPlatforms']), ('iphoneos', 'iOS', 'iphoneos', ['iPhoneOS']))
        self.assertEqual(info['DefaultProperties']['CODE_SIGN_CONTEXT_CLASS'], 'XCiPhoneOSCodeSignContext')
        self.assertTrue((folder / 'Developer/SDKs/iPhoneOS27.3.sdk/SDKSettings.json').is_file())
        targets = {words[words.index('-target') + 1] for words in self.said(self.tools / 'swift/usr/bin/clang') if '-target' in words}
        self.assertEqual({one for one in targets if one.endswith('-simulator')}, set())

    def test_what_scripts_of_bash_read_first(self):
        own = {'BASH_ENV': '/mine.bash'}
        with unittest.mock.patch.dict(os.environ, own):
            given = self.settings()[1]
        self.assertEqual((given['BASH_ENV'], given['FL_BASH_ENV']), (str(self.tools / 'swb/pods/mac.bash'), own['BASH_ENV']))
        self.assertTrue(os.path.isfile(given['BASH_ENV']))

    def test_settings_of_the_command_line_go_on_top(self):
        """But flags for the compilers take the place of the project's, and ours stay behind them: without ours nothing links."""
        own = self.file('Own.xcconfig', '#include "More.xcconfig"\nOTHER_CFLAGS = -DOWN\n')
        more = self.file('More.xcconfig', 'A = 1\n')

        def given():
            one = self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug', 'OTHER_LDFLAGS=$(inherited) -Xlinker -a=b', 'EMPTY=', 'SITE=https://a.b//c',
                                   'ARCHS=x86_64', 'GCC_PREPROCESSOR_DEFINITIONS[sdk=iphonesimulator*]=X=1', xcconfigs=[str(own)])
            with unittest.mock.patch('sys.stderr') as said:
                files = one.settings()
            return files, ''.join(call.args[0] for call in said.write.call_args_list)
        files, said = given()
        top, below = (Path(files[name]).read_text().splitlines() for name in ('commandLineConfigPath', 'environmentConfigPath'))
        self.assertEqual(top[-3:], ['EMPTY = ', 'SITE = https:/$()/a.b/$()/c', 'GCC_PREPROCESSOR_DEFINITIONS[sdk=iphonesimulator*] = X=1'], 'and // begins a comment there')
        self.assertEqual(below[:2], ['#include "%s"' % own, 'OTHER_LDFLAGS = $(inherited) -Xlinker -a=b'])
        self.assertIn('ARCHS=x86_64 has no effect; these tools build with arm64', said)
        more.write_text('A = 2\n')
        self.assertNotEqual(given()[0]['environmentConfigPath'], files['environmentConfigPath'], 'swift-build reads a file of one name once')
        with self.assertRaisesRegex(ValueError, 'the setting TITLE holds a line break'):        # the next line would be a setting of its own
            self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug', 'TITLE=a\nOTHER_LDFLAGS = -b').settings()

    def scheme(self, words='', before=0, after=0, **more):
        """The build of a scheme whose scripts end with the statuses BEFORE and AFTER, and what the engine was asked for each time: the targets, and whether they are built side by side"""
        self.file('App.xcodeproj/project.pbxproj', '// !$*UTF8*$!\n{ objects = { P0 = { isa = PBXProject; targets = (); }; }; rootObject = P0; }\n')
        self.file('App.xcodeproj/xcshareddata/xcschemes/Everything.xcscheme', (SCHEME % words).replace('PLACE', str(self.dir)).replace('BEFORE', str(before)).replace('AFTER', str(after)))
        for one in ('asked', 'said.txt'):
            self.file(one)
        self.stand_in(self.engine, '''
asked = json.load(open(sys.argv[sys.argv.index('--buildRequestFile') + 1]))
if '--showBuildSettings' in sys.argv:
    print(json.dumps({'App': {'NAME': 'the app'}}))
else:
    open(%r, 'a').write(json.dumps([[one['guid'] for one in asked['configuredTargets']], asked['useParallelTargets'], asked['useImplicitDependencies'], asked['parameters']['configurationName']]) + '\\n')
''' % str(self.dir / 'asked'))
        one = self.build.Build(str(self.dir / 'App.xcodeproj'), 'Everything', str(self.dir / 'work'), 'Debug', scheme=True, **more)
        with unittest.mock.patch.object(project, 'alone', return_value=({}, 'A1')) as alone:
            code = one.run()
        self.alone = alone
        return code, [json.loads(line) for line in (self.dir / 'asked').read_text().splitlines()]

    def test_a_scheme_builds_all_its_targets_and_runs_its_scripts(self):
        code, asked = self.scheme()
        self.assertEqual((code, asked), (0, [[['Plug-ID'], True, True, 'Debug'], [['Plug-ID', 'App-ID'], True, True, 'Debug']]), 'a script of the app takes what the target before it made')
        self.assertEqual((self.dir / 'said.txt').read_text(), 'build, before the app of Everything in %s/work/actions\nafter\n' % self.dir)
        self.assertEqual(self.alone.call_args.args, (str(self.dir / 'App.xcodeproj'), 'A1', 'App', None))
        with unittest.mock.patch.dict('os.environ', FLB_IOS='26.5'):
            self.scheme()
        self.assertEqual(self.alone.call_args.args[3], '26.5', 'flb build --ios: its scripts hear of that iOS too')

    def test_a_scheme_in_manual_order_for_tests(self):
        code, asked = self.scheme('parallelizeBuildables="NO" buildImplicitDependencies="NO"', purpose='Testing')
        self.assertEqual((code, asked), (0, [[['App-ID', 'Tests-ID'], False, False, 'Debug']]))

    def test_when_the_scripts_before_a_build_have_ended(self):
        """`flb dev` tells by it what they wrote from what somebody saved"""
        ended, seen = self.dir / 'work/actions/ended', self.dir / 'said.txt'
        self.scheme(before=3)
        self.assertFalse(ended.exists())
        self.scheme()
        self.assertTrue(ended.exists())
        os.utime(ended, (1, 1))
        self.scheme(only='packages')
        self.assertEqual(ended.stat().st_mtime, 1, 'no script ran')

    def test_a_script_that_fails(self):
        code, asked = self.scheme(before=3)
        self.assertEqual((code, asked), (1, []), 'nothing is built')
        self.assertNotIn('after', (self.dir / 'said.txt').read_text())
        code, asked = self.scheme(after=3)
        self.assertEqual((code, len(asked)), (1, 2))

    def test_the_scripts_of_a_scheme_around_targets(self):
        """flb test builds targets by their names, and the scripts of the scheme run all the same"""
        self.scheme()
        for one in ('asked', 'said.txt'):
            self.file(one)
        one = self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug', scripts='Everything', also=['Tests'])
        with unittest.mock.patch.object(project, 'alone', return_value=({}, 'A1')):
            self.assertEqual(one.run(), 0)
        asked = json.loads((self.dir / 'asked').read_text())
        self.assertEqual(asked[1:3], [True, True], 'not in the order of the scheme')
        self.assertEqual([each['name'] for each in json.loads((self.dir / 'work/wanted.json').read_text())['targets']], ['App', 'Tests'])
        self.assertRegex((self.dir / 'said.txt').read_text(), r'^build, before .*\nafter\n$')

    def test_the_last_line_of_the_engine_ends(self):
        self.stand_in(self.engine, 'sys.stdout.write("error: build failed"); sys.exit(1)')
        with unittest.mock.patch('sys.stdout') as out:
            self.assertEqual(self.one().run(), 1)
        self.assertEqual(out.write.call_args.args, ('error: build failed\n',))

    def test_an_older_ios_reaches_the_reader(self):
        """flb build --ios"""
        reader = self.tools / 'swb/project.py'
        for ios, more in ('', []), ('26.5', ['--ios', '26.5']):
            with unittest.mock.patch.dict(os.environ, {'FLB_IOS': ios}):
                self.assertEqual(self.one().run(), 0)
                words = self.said(reader)[-1]
                self.assertEqual(words[words.index('--ios'):] if '--ios' in words else [], more)
                self.scheme()
                self.assertEqual(self.alone.call_args.args[-1], ios or None, 'the settings that a script of the scheme gets')

    def test_what_was_left_out_is_told_after_a_good_build_alone(self):
        """swb/left_out.py"""
        for engine, more, told in ('', {}, True), ('sys.exit(1)', {}, False), ('', {'only': 'packages'}, False):
            self.stand_in(self.engine, engine)
            one = self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug', **more)
            with unittest.mock.patch.object(one.run.__globals__['left_out'], 'told', return_value=['Metal: wave is not there']), contextlib.redirect_stdout(io.StringIO()) as out:
                one.run()
            self.assertEqual('warning: Metal: wave is not there\n' in out.getvalue(), told, (engine, more))

    def test_clean(self):
        """The scripts run then too. What lies in a folder of the caller's goes only when these tools made it."""
        for mark in (False, True):
            made = self.file('DD/Build/Products/a')
            code, asked = self.scheme(only='clean', data=str(self.dir / 'DD'))
            self.assertEqual((code, asked, made.exists()), (0, [], not mark))
            self.assertRegex((self.dir / 'said.txt').read_text(), r'^clean, before the app .*\nafter\n$')

    def test_after_a_build_that_failed_no_script_runs(self):
        self.stand_in(self.tools / 'swb/project.py', 'sys.exit(1)')
        self.assertEqual(self.scheme()[0], 1)
        self.assertNotIn('after', (self.dir / 'said.txt').read_text())
        self.scheme('runPostActionsOnFailure="YES"')
        self.assertIn('after', (self.dir / 'said.txt').read_text())

    def test_folders_of_the_callers_choice(self):
        one = self.build.Build(str(self.dir / 'App.xcodeproj'), 'App', str(self.dir / 'work'), 'Debug', data=str(self.dir / 'DD'), packages=str(self.dir / 'Packages'), jobs=3)
        self.assertEqual(one.run(), 0)
        words = self.said(self.engine)[-1]
        self.assertEqual(words[words.index('--derivedDataPath') + 1], str(self.dir / 'DD/Build'))
        self.assertEqual(json.loads((self.dir / 'work/request.json').read_text())['schedulerLaneWidthOverride'], 3)
        self.assertEqual((self.dir / 'work/packages/umbrella/.build').resolve(), self.dir / 'Packages')
        for kit, stays in ((None, True), ('another kit', False)):       # what another compiler made goes from there too, and only that
            made, mine = self.file('DD/Build/Products/a'), self.file('DD/mine')
            if kit:
                (self.tools / 'VERSION').write_text(kit)
            self.assertEqual(one.run(), 0)
            self.assertEqual((made.exists(), mine.exists()), (stays, True))

    def test_what_a_session_sets_does_not_reach_the_engine(self):
        with unittest.mock.patch.dict(os.environ, {'SSH_CONNECTION': 'a', 'CLAUDE_CODE_SESSION_ID': 'b', 'INVOCATION_ID': 'c', 'MY_TOKEN': 'd', 'FLB_STORE': '0', 'FL_STORE': '/x'}):
            self.assertEqual(self.one().run(), 0)
        seen = json.loads((self.dir / 'environment').read_text())
        self.assertEqual([seen.get(name) for name in ('SSH_CONNECTION', 'CLAUDE_CODE_SESSION_ID', 'INVOCATION_ID', 'FLB_STORE', 'FL_STORE', 'MY_TOKEN', 'SPM_CUDA')], [None, None, None, None, None, 'd', '0'])
        plans = self.dir / 'work/dd/Build/Intermediates.noindex/XCBuildData'
        self.assertEqual(stat.S_IMODE(plans.stat().st_mode), 0o700, 'the plans hold MY_TOKEN')

    def test_the_store_of_compiled_files_is_ready_before_the_engine_and_brought_to_its_size_after_it(self):
        page = self.dir / 'work/store/page'
        self.stand_in(self.engine, 'print("PAGE", open(%r).read().splitlines()[4:6]); open(%r, "w").write("hit")' % (str(page), str(page.with_name('tally'))))
        with unittest.mock.patch.object(self.build.store.Store, 'ready', return_value=None), unittest.mock.patch.object(self.build.store.Store, 'fit_in', return_value='too large') as fit_in, \
                unittest.mock.patch.dict(os.environ, {'FL_STORE': str(self.dir / 'kept')}), contextlib.redirect_stdout(io.StringIO()) as out, open(self.dir / 'said', 'w') as err, contextlib.redirect_stderr(err):
            self.assertEqual(self.one().run(), 0)
        self.assertIn("PAGE ['/^build=%s', '/^project=%s']" % (self.dir / 'work', self.dir), out.getvalue())
        said = (self.dir / 'said').read_text()
        self.assertIn('build: 1 of 1 files of C++', said)
        self.assertIn('build: warning: too large', said)
        fit_in.assert_called_once_with()

    def test_the_words_of_a_failed_command_come_without_its_environment(self):
        """in a build and in a question for the settings, whatever engine is installed"""
        said = 'The command `(cd / && env -i %s /kit/none -version)` failed to launch.'
        event, plain = json.dumps({'kind': 'error', 'message': said % 'INVENTED_NAME=invented-7f3a91'}), 'error: ' + said % "'INVENTED_NAME=1\ninvented-7f3a91'"
        self.stand_in(self.tools / 'bin/swbuild', 'print(%r); print(%r); sys.exit(1)' % (event, plain))
        for what in ('build', 'settings'):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code, more = self.one().engine({}, ['App-ID'], what)
            self.assertEqual(code, 1)
            self.assertNotIn('invented-7f3a91', out.getvalue() + more)
            self.assertIn('/kit/none -version', out.getvalue() + more)

    def test_the_plans_of_a_build_that_is_given_on_do_not_stay(self):
        plans = self.dir / 'work/dd/Build/Intermediates.noindex/XCBuildData'
        for value, stay in ((None, True), ('1', False)):
            with unittest.mock.patch.dict(os.environ, {'FL_ONE_BUILD': value} if value else {}), contextlib.redirect_stdout(io.StringIO()):
                self.one().run()
            self.assertEqual(plans.is_dir(), stay)

    def test_an_engine_that_crashed_is_started_once_more_with_a_new_plan(self):
        plan = 'work/dd/Build/Intermediates.noindex/XCBuildData/plan'
        for does, code in (('import os; os.kill(os.getpid(), 11)', 139), ('print("build system has crashed"); sys.exit(1)', 1)):
            self.file(plan)
            self.stand_in(self.engine, does)
            (self.dir / 'bin').mkdir(exist_ok=True)
            self.assertEqual(self.one().run(), code)
            self.assertEqual(len(self.said(self.engine)), 2)
            self.assertFalse((self.dir / plan).exists())
            os.unlink(str(self.engine) + '.said')
        self.stand_in(self.engine, 'print(\'{"kind":"error"}\\nerror: build failed\', end=""); sys.exit(1)')
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(self.one().run(), 1)
        self.assertTrue(out.getvalue().endswith('failed\n'), 'what comes next would be a part of this line')
        self.assertEqual(len(self.said(self.engine)), 1, 'an error in the code is no crash')

    def test_a_compiler_that_was_ended_from_outside(self):
        """Linux ends one when memory runs out. The lines are the engine's own."""
        records = self.dir / 'work/dd/Build/Intermediates.noindex/XCBuildData/build.db'
        version = '{"id":9,"kind":"taskComplete","result":"failed","signalled":false,"signature":"[/k/ld.lld, -version_details]"}'
        whole, step = '{"kind":"buildCompleted","result":"failed"}', '{"id":11,"kind":"taskComplete","result":"failed","signalled":false}'
        ended, error = '{"id":10,"kind":"taskComplete","result":"cancelled","signalled":true}', '{"kind":"error","message":"cannot open a.o"}'
        for lines, memory, code, stays in (([version, ended, whole], 0, 1, False), ([ended, step, whole], 0, 0, True), ([ended, error], 1, 1, False), ([ended, error], 0, 0, True), ([error], 1, 0, True), (['{"id":10,"kind":"taskComplete"}'], 1, 0, True)):
            self.file(str(records.relative_to(self.dir)))
            self.stand_in(self.engine, 'print(%r)' % '\n'.join(lines))
            with unittest.mock.patch.object(self.build.listen, 'ended_for_memory', side_effect=[5, 5 + memory]), open(self.dir / 'errors', 'w') as errors, contextlib.redirect_stderr(errors):
                self.assertEqual((self.one().run(), records.exists()), (code, stays), (lines, memory))
            self.assertEqual((self.dir / 'errors').read_text().startswith('\nerror: a program of this build was ended'), not stays)

    def test_a_circle_of_targets_is_no_success(self):
        self.stand_in(self.engine, 'print("Cycle in dependencies between targets \'A\' and \'B\'")')
        self.assertEqual(self.one().run(), 1)

    def test_another_kit_compiles_everything_again(self):
        made = self.file('work/dd/Build/Products/old')
        self.assertEqual(self.one().run(), 0)
        self.assertTrue(made.exists())
        (self.tools / 'VERSION').write_text('another kit')
        self.assertEqual(self.one().run(), 0)
        self.assertFalse(made.exists())


if __name__ == '__main__':
    support.unittest.main()
