"""The kit's `pod` and what it changes for CocoaPods (swb/pods/mac.rb). The tests with Ruby are left out where there is none."""
import json
import os
import shutil
import sys
import tarfile

from support import ROOT, Case, load, unittest

sys.path.insert(0, str(ROOT / 'swb'))                         # refused.py lies in a folder below it
MAC, RUBY = ROOT / 'swb/pods/mac.rb', shutil.which('ruby')


class Command(Case):
    def test_what_pod_finds(self):
        kit = self.kit()
        shutil.copy(ROOT / 'toolchain/pod', kit / 'bin/pod')
        self.assertIn('has no CocoaPods; run toolchain/setup.sh again', self.run_tool(kit / 'bin/pod', 'install', code=1).stderr)
        self.stand_in(kit / 'cocoapods/bin/pod')
        # The Ruby of the machine is called by its path. For the test the line starts a program that says its environment.
        text = (kit / 'bin/pod').read_text()
        self.assertEqual(text.count('exec /usr/bin/ruby '), 1)
        (kit / 'bin/pod').write_text(text.replace('exec /usr/bin/ruby ', 'exec env -0 #'))
        env = dict(one.partition('=')[::2] for one in self.run_tool(kit / 'bin/pod', env={'RUBYOPT': '-W0', 'NODE_OPTIONS': '--inspect', 'BASH_ENV': 'mine', 'XDG_CACHE_HOME': '/c', 'CP_CACHE_DIR': ''}).stdout.split('\0'))
        self.assertEqual(env['PATH'].split(':')[:2], [str(kit / 'swb/script-bin'), str(kit / 'swb/bin')])
        self.assertEqual(env['RUBYOPT'], '-r%s -W0' % (kit / 'swb/pods/mac.rb'))
        self.assertEqual(env['NODE_OPTIONS'], '--require=%s --inspect' % (kit / 'swb/pods/expo-scan.js'))
        self.assertEqual((env['CP_CACHE_DIR'], env['FL_BASH_ENV'], env['GEM_PATH']), ('/c/CocoaPods', 'mine', str(kit / 'cocoapods')))
        self.assertTrue(os.path.isfile(env['CONFIG_SITE']))
        self.assertEqual((env['COCOAPODS_DISABLE_STATS'], env['FL_IPHONE_SDK']), ('true', 'simulator'))

    def test_programs_that_bash_calls_by_their_path(self):
        self.stand_in(self.dir / 'tools/xcrun', 'print("the kit\'s")')
        before = self.file('before.bash', 'before=yes\n')
        env = {'PATH': '%s:%s' % (self.dir / 'tools', os.environ['PATH']), 'BASH_ENV': str(ROOT / 'swb/pods/mac.bash'), 'FL_BASH_ENV': str(before)}
        if not os.path.exists('/usr/bin/xcrun'):
            self.assertEqual(self.run_tool('bash', '-c', '/usr/bin/xcrun --find clang; echo $before', env=env).stdout, "the kit's\nyes\n")
        for path, name in load('swb/packages.py').MAC_TOOLS.items():       # in a file that a phase starts, as in the phase itself
            if not os.path.exists(path):
                self.stand_in(self.dir / 'tools' / name, 'import sys\nprint(%r, *sys.argv[1:])' % name)
                with self.subTest(path):
                    self.assertEqual(self.run_tool('bash', '-c', 'said=$(%s "a b" 2>/dev/null || true); echo "$said"' % path, env=env).stdout, name + ' a b\n')
        env['FL_BASH_ENV'] = env['BASH_ENV']                       # a build that a script of a build starts
        self.assertEqual(self.run_tool('bash', '-c', 'echo once', env=env).stdout, 'once\n')


class Npm(Case):
    """swb/pods/npm.py and expo-scan.js: what Expo's packages have for Linux too"""
    LINUX = b'\x7fELF' + bytes(14) + b'\xb7\x00'

    def setUp(self):
        super().setUp()
        self.npm = load('swb/pods/npm.py')

    def packages(self, version='2.0'):
        """an app with the package of the plugin and the one with its program for Linux"""
        self.file('app/node_modules/macros/package.json', json.dumps({'version': '2.0', 'optionalDependencies': {'@x/macros-win32-x64': '2.0', '@x/macros-linux-arm64': '2.0'}}))
        self.file('app/node_modules/macros/apple/Plugin', b'\xcf\xfa\xed\xfe' + bytes(16))
        self.file('app/node_modules/@x/macros-linux-arm64/package.json', json.dumps({'version': version}))
        return self.file('app/node_modules/@x/macros-linux-arm64/Plugin', self.LINUX)

    def test_a_macro_plugin_for_a_mac_gives_way_to_the_one_for_linux(self):
        found, pods, build = self.packages(), self.dir / 'app/ios/Pods', None
        line = 'OTHER_SWIFT_FLAGS = $(inherited) %s"%s/macros/apple/Plugin#Plugin" -DX\n'
        for name, flag in (('One', '-load-plugin-executable '), ('Two', '-Xfrontend -load-plugin-executable -Xfrontend ')):
            for place in (str(self.dir / 'app/node_modules'), '${PODS_ROOT}/../../node_modules'):
                with self.subTest(name, place=place):
                    file = self.file('app/ios/Pods/Target Support Files/%s/%s.debug.xcconfig' % (name, name), line % (flag, place))
                    self.assertEqual(self.npm.macro_plugins(pods, build), [])
                    self.assertEqual(file.read_text(), 'OTHER_SWIFT_FLAGS = $(inherited) %s"%s#Plugin" -DX\n' % (flag, found))
                    self.assertEqual(self.npm.macro_plugins(pods, build), [], 'the second time there is nothing to do')

    def test_a_program_for_another_linux(self):
        package = json.loads((self.packages().parents[2] / 'macros/package.json').read_text())
        package['optionalDependencies'] = {'@x/macros-linux-arm64-musl': '2.0', **package['optionalDependencies']}
        self.file('app/node_modules/macros/package.json', json.dumps(package))
        self.file('app/node_modules/@x/macros-linux-arm64-musl/package.json', '{"version": "2.0"}')
        self.file('app/node_modules/@x/macros-linux-arm64-musl/Plugin', self.LINUX)
        self.assertEqual(self.npm.for_linux(self.dir / 'app/node_modules/macros/apple/Plugin'), self.dir / 'app/node_modules/@x/macros-linux-arm64/Plugin')

    def test_a_macro_plugin_that_has_none_for_linux(self):
        self.packages(version='1.0')
        plugin = self.dir / 'app/node_modules/macros/apple/Plugin'
        text = 'OTHER_SWIFT_FLAGS = -load-plugin-executable "%s#Plugin"\n' % plugin
        file = self.file('app/ios/Pods/Target Support Files/One/One.debug.xcconfig', text)
        self.assertEqual(self.npm.macro_plugins(self.dir / 'app/ios/Pods', None), [str(plugin)])
        self.assertEqual(file.read_text(), text)

    def test_a_macro_plugin_that_has_only_its_source(self):
        asked, pods = [], self.dir / 'app/ios/Pods'
        plugin = self.file('app/node_modules/macros/apple/Plugin-tool', 'for a Mac')
        self.file('app/node_modules/macros/package.json', '{"version": "1.0"}')
        file = self.file('app/ios/Pods/Target Support Files/One/One.debug.xcconfig', 'A = -load-plugin-executable "%s#Plugin"\n' % plugin)
        self.file('app/node_modules/macros/apple/Package.swift', '.macro(\n  name: "Plugin",')
        self.assertEqual(self.npm.macro_plugins(pods, None), [str(plugin)], 'without Package.resolved its packages could be any version')
        self.file('app/node_modules/macros/apple/Package.resolved')
        self.file('app/node_modules/macros/another/Package.resolved')
        self.file('app/node_modules/macros/another/Package.swift', '.macro(name: "Another")')
        self.assertIsNone(self.npm.source_of(plugin.with_name('Third'), 'Third'), 'other macros')
        self.assertEqual(self.npm.macro_plugins(pods, lambda *one: asked.append(one) or '/made/Plugin'), [])
        self.assertEqual((asked, file.read_text()), ([(plugin.parent, 'Plugin')], 'A = -load-plugin-executable "/made/Plugin#Plugin"\n'))

    def test_the_options_for_node(self):
        self.assertEqual(self.npm.node_options(None), '--require "%s"' % (ROOT / 'swb/pods/expo-scan.js'))
        self.assertTrue(self.npm.node_options('--import file:///a.mjs').endswith('.js" --import file:/$()/$()/a.mjs'), 'two slashes begin a comment in an .xcconfig')

    @unittest.skipUnless(shutil.which('node'), 'needs Node')
    def test_expos_search_runs_on_linux(self):
        text = """async function scanNativeModulesAsync(searchResults, platform) {
    // The scanner is a macOS binary.
    if (process.platform !== 'darwin') {
        return null;
    }
    return searchResults;
}
async function other() { if (process.platform !== 'darwin') { return null; } return 1; }
Promise.all([scanNativeModulesAsync(7), other()]).then((all) => console.log(JSON.stringify(all)));
"""
        for name, wanted in (('expo-modules-autolinking/build/platforms/apple/apple.js', '[7,null]'), ('another/build/platforms/apple/apple.js', '[null,null]')):
            with self.subTest(name):
                self.assertEqual(self.run_tool('node', '--require', ROOT / 'swb/pods/expo-scan.js', self.file('node_modules/' + name, text)).stdout.strip(), wanted)


class Repairs(Case):
    """swb/pods/repairs.py: statements that this compiler does not take"""
    def setUp(self):
        super().setUp()
        self.all = load('swb/pods/repairs.py')
        self.lock = self.file('App/ios/Podfile.lock', 'PODS:\n  - RNScreens (4.16.0)\n\nEXTERNAL SOURCES:\n  ExpoModulesCore:\n    :path: "../node_modules/expo-modules-core"\n  "RNScreens":\n'
                              '    :path: "../node_modules/react-native-screens"\n  ExpoModulesJSI:\n    :path: ../node_modules/expo-modules-jsi/apple\n\nSPEC CHECKSUMS:\n  RNScreens: 0\n')
        self.folder = {'fmt': 'App/ios/Pods/fmt', 'RNScreens': 'App/node_modules/react-native-screens', 'ExpoModulesCore': 'App/node_modules/expo-modules-core', 'ExpoModulesJSI': 'App/node_modules/expo-modules-jsi/apple'}

    def repair(self):
        return self.all.repair(self.dir / 'App/ios')

    def version(self, one, number='110002'):
        return '#define FMT_VERSION %s\n' % number if one.pod == 'fmt' else ''

    def test_each_statement_once(self):
        for one in self.all.REPAIRS:
            with self.subTest(one.pod):
                before = b'before \xff\r\n' + self.version(one).encode()
                path = self.file('%s/%s' % (self.folder[one.pod], one.file), before + one.old.encode() + b'after\n')
                other = self.file('another/' + one.file, one.old)
                path.chmod(0o444)                                  # as CocoaPods leaves them on request
                kept = self.dir / 'store'
                kept.hardlink_to(path)
                said = self.repair()
                self.assertEqual((len(said), str(path) in said[0], 'warning' in said[0]), (1, True, False))
                self.assertEqual(path.read_bytes(), before + one.new.encode() + b'after\n')
                self.assertEqual((path.stat().st_mode & 0o777, sorted(child.name for child in path.parent.iterdir())), (0o444, [path.name]))
                self.assertIn(one.old.encode(), kept.read_bytes(), 'the store of pnpm keeps its file')
                self.assertEqual(other.read_text(), one.old)
                self.assertEqual(self.repair(), [], 'the second time there is nothing to do')
                kept.unlink()

    def test_another_form_is_left_and_named(self):
        for one in self.all.REPAIRS:
            old = self.version(one) + one.old
            for text in (old.replace('\n', '\r\n'), old + one.old):
                with self.subTest(one.pod, text=text[:60]):
                    path = self.file('%s/%s' % (self.folder[one.pod], one.file), text)
                    self.assertRegex(self.repair()[0], 'in a form that flb does not know.* A newer version of the package')
                    self.assertEqual(path.read_bytes().decode(), text)
                    path.unlink()

    def test_versions_that_need_none(self):
        fmt = self.all.REPAIRS[0]                                  # 11.1 to 12.1 have the same lines and compile; and one that its user has mended
        for pod, text in (*(('fmt', self.version(fmt, number) + fmt.old) for number in ('110100', '110200', '120100')), ('fmt', self.version(fmt) + fmt.old.replace('if FMT_USE_CONSTEVAL', 'if 0')), ('RNScreens', 'static const NSNumber *const DEFAULT_TITLE_FONT_SIZE = @17;\n'),
                          ('ExpoModulesCore', 'switch consume result {\ncase .failure(let error):\n}\n'), ('ExpoModulesJSI', 'let setterPointer = setter\nset == nil ? nil : setterPointer\n')):
            self.file('%s/%s' % (self.folder[pod], next(one.file for one in self.all.REPAIRS if one.pod == pod)), text)
            self.assertEqual(self.repair(), [], text)
        self.lock.unlink()
        self.assertEqual(self.repair(), [])

    @unittest.skipIf(os.geteuid() == 0, 'root can write everywhere')
    def test_a_folder_that_cannot_be_written(self):
        one = self.all.REPAIRS[0]
        path = self.file('%s/%s' % (self.folder[one.pod], one.file), self.version(one) + one.old)
        path.parent.chmod(0o555)
        self.addCleanup(path.parent.chmod, 0o755)
        self.assertIn('cannot be replaced: Permission denied', self.repair()[0])
        self.assertEqual(path.read_text(), self.version(one) + one.old)


@unittest.skipUnless(RUBY, 'needs Ruby')
class Refused(Case):
    """CocoaPods says that a pod needs a newer iOS and not which one"""
    SAID = ('Analyzing dependencies\n[!] CocoaPods could not find compatible versions for pod "work_one":\n  In Podfile:\n    work_one (from `.symlinks/plugins/work_one/ios`)\n\n'
            'Specs satisfying the `work_one (from `.symlinks/plugins/work_one/ios`)` dependency were found, but they required a higher minimum deployment target.\n')

    def advice(self, said=SAID):
        return load('swb/pods/refused.py').advice(self.dir / 'ios', said)

    def test_an_empty_podfile_in_a_flutter_app(self):
        said = '[!] Could not automatically select an Xcode workspace.\n\n[!] The Podfile does not contain any dependencies.\n'
        podfile = self.file('ios/Podfile', '\n')
        self.assertIsNone(self.advice(said), 'not an app of Flutter')
        self.file('pubspec.yaml', 'name: app\n')
        self.assertRegex(self.advice(said), r"^\S+/ios/Podfile is empty, so no plug-in of Flutter gets into the app\. Delete it: the next build writes Flutter's own$")
        podfile.write_text("target 'Runner' do\nend\n")
        self.assertIsNone(self.advice(said))

    def test_the_ios_that_a_pod_needs(self):
        spec = self.dir / 'ios/.symlinks/plugins/work_one/ios/work_one.podspec'
        for line, wants in (("s.platform = :ios, '14.0'", '14.0'), ('s.ios.deployment_target = "15.1"', '15.1')):
            self.file(spec, 'Pod::Spec.new do |s|\n  %s\nend\n' % line)
            self.assertRegex(self.advice(), r"^work_one needs iOS %s, .*`platform :ios, '%s'` in \S+/ios/Podfile, and IPHONEOS_DEPLOYMENT_TARGET " % (wants, wants))

    def test_a_pod_whose_specification_is_not_here(self):
        for said in (self.SAID, 'Specs satisfying the `Cards (~> 5.0)` dependency were found, but they required a higher minimum deployment target.'):
            self.assertRegex(self.advice(said), r"^(work_one|Cards) needs a newer iOS, .*`platform :ios, 'X\.Y'`")

    def test_a_project_in_the_newer_format(self):
        said = "Analyzing dependencies\n[!] The plist file at path `%s/My App.xcodeproj/project.pbxproj` doesn't exist.\n" % self.dir
        self.assertIsNone(self.advice(said))
        self.file('My App.xcodeproj/project.xcproj')
        self.assertIn("`flb xcodebuild -project '%s/My App.xcodeproj' -convert-project pbxproj` puts the older one in its place" % self.dir, self.advice(said))

    def test_other_words_stay_alone(self):
        self.assertIsNone(self.advice('[!] No `Podfile` found in the project directory.'))
        self.assertIsNone(self.advice(''))

    def test_a_plugin_of_cocoapods(self):
        said = '[!] Your Podfile requires that the plugin `cocoapods-x` be installed. Please install it and try installation again.\n'
        self.assertRegex(self.advice(said), r"^This puts the plugin into the CocoaPods of these tools: GEM_HOME=\S+/cocoapods gem install --no-document cocoapods-x\n.*ruby-dev")

    def test_a_download_that_is_another_file_today(self):
        said = 'Installing boost (1.76.0)\n\n[!] Error installing boost\nVerification checksum was incorrect, expected a, got b\n'
        self.assertRegex(self.advice(said), r'^The address in the podspec of boost gives another file today .* on a Mac too\. ')

    def test_a_podfile_that_is_wrong(self):
        for said in ('\n[!] Invalid `Podfile` file: syntax error, unexpected end-of-input\n\tuse_frameworks!\n', '[!] Invalid `Podfile` file: /p/ios/Podfile:3: syntax error, unexpected end\n'):
            self.assertRegex(self.advice(said), '^The Podfile itself is wrong there, and CocoaPods refuses it on a Mac too')
        self.assertIsNone(self.advice('[!] Invalid `Podfile` file: set FOO first.\n'))

    def test_a_framework_in_kotlin(self):
        self.assertRegex(self.advice("[!] Invalid `shared.podspec` file:\n\n    'pod install' should be executed after\n            ./gradlew :shared:generateDummyFramework\n"), "^This pod is a module in Kotlin, .* :path => '../shared', then build again$")

    def test_no_network(self):
        self.assertRegex(self.advice("Cloning into '/tmp/d1'...\nfatal: unable to access 'https://example.com/kit.git/': Could not resolve host: example.com\n"), r'^This machine did not find example\.com on the network\. ')

    def test_a_target_that_the_project_does_not_have(self):
        self.assertRegex(self.advice('[!] Unable to find a target named `iosApp` in project `Music.xcodeproj`, did find `Music`.\n'),
                         r'^The Podfile names the target iosApp, and Music\.xcodeproj does not have it, but Music\. .* into \S+/ios/Podfile, then build again$')
        self.assertRegex(self.advice('[!] Unable to find a target named `iosApp` in project `Music.xcodeproj`\n'), r'does not have it\. CocoaPods refuses')

    def test_a_version_that_the_lock_file_holds(self):
        said = '[!] CocoaPods could not find compatible versions for pod "Fire/Core":\n  In snapshot (Podfile.lock):\n    Fire/Core (= 11.0.0)\n\n  In Podfile:\n    fire (from `x`) was resolved to 4.0.0, which depends on\n      Fire/Core (= 12.0.0)\n\n'
        self.assertRegex(self.advice(said + '\nYou have either:\n * changed the constraints of dependency `Fire/Core` inside your development pod `fire`.\n   You should run `pod update Fire/Core` to apply changes you\'ve made.\n'),
                         r'^Podfile\.lock holds a pod in a version .*: cd \S+/ios && \S+/bin/pod update Fire/Core$')
        self.assertIsNone(self.advice(said), 'CocoaPods names no way out')

    def test_a_folder_without_a_project(self):
        said = "[!] Could not automatically select an Xcode project. Specify one in your Podfile like so:\n\n    project 'path/to/Project.xcodeproj'\n"
        self.file('ios/Podfile')
        self.assertRegex(self.advice(said), r'^There is no Xcode project in \S+/ios\. No page and no script')
        self.file('package.json', '{"dependencies": {"expo": "1"}}')
        self.assertRegex(self.advice(said), r'^There is no Xcode project in \S+/ios\. `npx expo prebuild --platform ios --clean` in \S+ deletes that folder and makes it anew')
        self.file('ios/One.xcodeproj/a')                        # there are several, and CocoaPods wants to know which
        self.assertIsNone(self.advice(said))

    def test_a_script_of_a_pod_that_calls_a_program(self):
        self.assertRegex(self.advice('build_lib.sh: line 28: brew: command not found\nmake: *** [all] Error 127\n'), r'^A script of the build \(build_lib.sh\) installs programs with brew')

    def after(self, said, log):
        return load('swb/pods/refused.py').after(self.dir / 'ios', said, log)

    def test_the_settings_of_the_pods_that_the_app_does_not_get(self):
        said, log = 'error: The sandbox is not in sync with the Podfile.lock.', 'diff: /Podfile.lock: No such file or directory\n'
        warned = ('[!] CocoaPods did not set the base configuration of your project because your project already has a custom config set. In order for CocoaPods integration to work at all, please either set the '
                  'base configurations of the target `R` to `Target Support Files/Pods-R/Pods-R.debug.xcconfig` or include the `Target Support Files/Pods-R/Pods-R.debug.xcconfig` in your build configuration (`Flutter/Debug.xcconfig`).\n')
        self.assertRegex(self.after(said, warned + log), r'in \S+/ios/Flutter/Debug\.xcconfig\. Write this line .*: #include\? "Pods/Target Support Files/Pods-R/Pods-R\.debug\.xcconfig"$')
        for told in ((said, log), (said, warned), ('error: other', warned + log)):
            self.assertIsNone(self.after(*told))

    def test_a_node_of_another_machine(self):
        self.file('ios/.xcode.env.local', 'export NODE_BINARY=/none/bin/node\n')
        said = 'error: Script-1.sh: line 9: /none/bin/node: No such file or directory'
        self.assertRegex(self.after(said, said), r'^\S+/ios/\.xcode\.env\.local names a Node that is not on this machine, /none/bin/node\. .*delete it')
        self.assertIsNone(self.after('error: other', 'error: other'))
        self.file('ios/.xcode.env.local', 'export NODE_BINARY="%s"\n' % self.file('node'))
        self.assertIsNone(self.after(said, said + str(self.dir / 'node')))


class Ruby(Case):
    def ruby(self, text, **env):
        """What the Ruby TEXT prints after mac.rb was read, as JSON"""
        return json.loads(self.run_tool(RUBY, '-r', MAC, '-r', 'json', '-e', text, env=env, cwd=self.dir).stdout)

    def test_the_words_for_tar(self):
        text = 'puts BuildkitTar.words(%s).to_json'
        for words, wanted in (("['/usr/bin/tar', 'xzf', 'a.tgz', '-C', 'out', '*.xcframework/Info.plist']", ['/usr/bin/tar', '--wildcards', '-x', '-z', '-f', 'a.tgz', '-C', 'out', '*.xcframework/Info.plist']),
                              ("['/usr/bin/tar', '-xzf', 'a.tgz', '*.h']", ['/usr/bin/tar', '--wildcards', '-xzf', 'a.tgz', '*.h']),
                              ("['/usr/bin/tar', 'xzf', 'a.tgz', '-C', 'out']", None), ("['tar', 'xOzf', 'a.tgz', '*.h']", None), ("['/usr/bin/tar']", None)):
            with self.subTest(words):
                self.assertEqual(self.ruby(text % words), wanted or json.loads(words.replace("'", '"')))

    def test_an_archive_that_was_packed_on_a_mac(self):
        for name in ('Pod-1/a.xcframework/Info.plist', '._Pod-1', 'Pod-1/._x'):
            self.file(name, 'x')
        with tarfile.open(self.dir / 'pod.tgz', 'w:gz') as made:
            for name in ('Pod-1', '._Pod-1'):
                made.add(self.dir / name, name)
        found = self.ruby('''Dir.mkdir('out'); Dir.mkdir('one'); system('tar', 'xzf', 'pod.tgz', '-C', 'out')
            said, status = Open3.capture2e('/usr/bin/tar', 'xzf', 'pod.tgz', '-C', 'one', '*.xcframework/Info.plist')
            puts [Dir.children('out'), Dir.children('out/Pod-1'), said, status.success?, Dir.glob('one/**/*.plist')].to_json''')
        self.assertEqual(found, [['Pod-1'], ['a.xcframework'], '', True, ['one/Pod-1/a.xcframework/Info.plist']])

    def test_a_pattern_that_a_makefile_of_a_pod_gives_to_tar(self):
        for name in ('lib-1/one/a.h', 'lib-1/one/b.c', 'lib-1/two/c.h'):
            self.file(name, 'x')
        with tarfile.open(self.dir / 'lib.tgz', 'w:gz') as made:
            made.add(self.dir / 'lib-1', 'lib-1')
        self.file('Makefile', "all:\n\tmkdir out\n\ttar -xf lib.tgz --strip-components 2 -C out/ 'lib-*/one/*.h'\n\ttar -czf new.tgz out\n\ttar -tzf new.tgz\n")
        found = self.ruby("said = `make -s`; puts [$?.success?, Dir.children('out'), said.split].to_json")
        self.assertEqual(found, [True, ['a.h'], ['out/', 'out/a.h']])

    def test_options_for_tar_that_were_there(self):
        self.assertEqual(self.ruby('puts ENV["TAR_OPTIONS"].to_json', TAR_OPTIONS='--exclude A --exclude B'), '--exclude A --exclude B --wildcards --warning=no-unknown-keyword --exclude=._*')

    def test_what_older_podfiles_ask_of_ruby(self):
        self.assertEqual(self.ruby('puts [File.exists?("."), Dir.exists?("nothing"), Object.new =~ /x/, "x" =~ /x/].to_json'), [True, False, None, 0])

    def test_a_project_file_is_made_beside_the_old_one(self):
        """The gem Atomos, here a stand-in with the method that says where, takes /tmp, and out of a folder that is mounted twice nothing can be moved to another one"""
        text = 'module Atomos; end; module Atomos; def self.default_tmpdir_for_file(file, folder) = "/tmp"; end; puts [nil, "/own"].map { |one| Atomos.default_tmpdir_for_file("/a/App.xcodeproj/project.pbxproj", one) }.to_json'
        self.assertEqual(self.ruby(text), ['/a/App.xcodeproj', '/own'])

    def test_a_target_for_tests_that_the_project_does_not_have(self):
        """CocoaPods' own classes are stand-ins again, with the methods that are called."""
        text = '''Definition = Struct.new(:name, :parent, :children, :non_inherited_dependencies) { def root? = parent.nil? }
            module Pod
              class Podfile
                module DSL
                  def target(name, options = nil)
                    before = current_target_definition
                    before.children << (@now = Definition.new(name, before, [], []))
                    yield if block_given?
                    @now = before
                  end
                  def pod(name) = @now.non_inherited_dependencies << name
                end
                include DSL
                def current_target_definition = @now ||= Definition.new('Pods', nil, [], [])
              end
            end
            one = Pod::Podfile.new
            one.target('Tests') { }
            one.target('Runner') { one.pod('a'); one.target('Tests') { %s } }
            puts one.current_target_definition.children.map { |each| [each.name, each.children.map(&:name)] }.to_json'''
        for name, inside, left in (('Tests', '', []), ('Others', '', ['Tests']), ('Tests', "one.pod('b')", ['Tests']), ('Tests', "one.target('More')", ['Tests'])):
            with self.subTest(name, inside=inside):
                self.assertEqual(self.ruby(text % inside, FL_PODS_WITHOUT=name), [['Tests', []], ['Runner', left]])

    def test_the_list_of_all_pods(self):
        """Podfile and Lockfile stand here for CocoaPods' own, with the same methods. A module that has a method `name` of its own is in between."""
        text = '''module Odd; def self.name(a) = raise; end
            module Pod
              module YAMLHelper; def self.sorted_array(a) = a.sort; end
              class Podfile; module DSL; def source(a) = (@all ||= []) << a; end; include DSL; end
              class Lockfile; class << self; def lock(a) = generate_spec_repos(a); private def generate_spec_repos(a) = a; end; end
            end
            podfile = Pod::Podfile.new; all = nil
            %s.each { |one| all = podfile.source(one) }
            puts [all, Pod::Lockfile.lock({ 'trunk' => %%w[b a], 'https://x/own.git' => ['c'] })].to_json'''
        for name in ('https://github.com/CocoaPods/Specs.git', 'https://github.com/cocoapods/specs/'):
            self.assertEqual(self.ruby(text % json.dumps([name, 'https://x/own.git'])),
                             [['https://cdn.cocoapods.org/', 'https://x/own.git'], {'https://x/own.git': ['c'], name: ['a', 'b']}])
        self.assertEqual(self.ruby(text % '["https://cdn.cocoapods.org/"]'), [['https://cdn.cocoapods.org/'], {'trunk': ['b', 'a'], 'https://x/own.git': ['c']}])


if __name__ == '__main__':
    unittest.main()
