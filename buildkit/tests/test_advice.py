"""swb/advice.py: the sentence below a build that stopped, which says what to do next"""
import argparse
import contextlib
import io
import json
import os
import plistlib
import re
import tempfile
import unittest.mock
from argparse import Namespace

from support import ROOT, Case, load, unittest

advice, listen = load('swb/advice.py'), load('swb/listen.py')
MACH_O = b'\xcf\xfa\xed\xfe' + bytes(28)


def library(*parts):
    """The Info.plist of an XCFramework with PARTS, such as 'ios-arm64' and 'ios-arm64_x86_64-simulator'"""
    return plistlib.dumps({'AvailableLibraries': [{'LibraryIdentifier': one, 'SupportedPlatform': one.split('-')[0], 'SupportedArchitectures': one.split('-')[1].replace('x86_64', 'x86').split('_'),
                                                   **({'SupportedPlatformVariant': 'simulator'} if one.endswith('-simulator') else {})} for one in parts]})


class Told(Case):
    def setUp(self):
        super().setUp()
        self.top = self.dir / 'repo'
        self.file('repo/.git/HEAD', 'ref: refs/heads/main\n')
        self.file('repo/App/App.xcodeproj/project.pbxproj')

    def told(self, said, log=None):
        return advice.after(self.top / 'App', said, said if log is None else log) or ''

    def gone_line(self, *paths):
        return 'error: Build input file%s cannot be found: %s. Did you forget to declare these files as outputs of any script phases?' % (
            's' * (len(paths) > 1), ', '.join("'%s'" % (self.top / one) for one in paths))

    def gone(self, *paths):
        return self.told(self.gone_line(*paths))


class ALibrary(Told):
    def test_without_a_part_for_the_simulator(self):
        place = self.top / 'App/Core.xcframework'
        said = "error: While building for iOS Simulator, no library for this platform was found in '%s'." % place
        self.assertEqual(self.told(said), '', 'nothing is known about a library that cannot be read')
        self.file(place / 'Info.plist', library('ios-arm64', 'ios-x86_64-simulator'))
        self.assertRegex(self.told(said), r'^The library Core.xcframework has no part for a simulator on arm64 \(it has ios-arm64, ios-x86_64-simulator\)\. .*also not on a Mac with a processor of Apple')
        self.file(place / 'Info.plist', library('macos-arm64_x86_64'))
        self.assertRegex(self.told(said), r'^The library Core.xcframework has no part for iOS \(it has macos-arm64_x86_64\), and Xcode stops here too')

    def test_a_pod_whose_library_was_left_out(self):
        self.file('repo/App/Pods/Core/Core.xcframework/Info.plist', library('ios-arm64'))
        self.file('repo/App/Pods/Fine/Fine.xcframework/Info.plist', library('ios-arm64', 'ios-arm64_x86-simulator'))
        said = 'ld64.lld: error: framework not found for -framework Core'
        self.assertIn('The library Core.xcframework has no part for a simulator', self.told(said, "Unable to find matching slice in 'ios-arm64' for the current build architectures\n" + said))
        self.assertNotIn('has no part', self.told(said))
        self.file('repo/App/Pods/Other/Other.xcframework/Info.plist', library('ios-arm64'))
        undefined = 'ld64.lld: error: undefined symbol: _start'     # two could be meant, and nothing says which
        self.assertEqual(self.told(undefined, 'Unable to find matching slice in\n' + undefined), '')

    def test_a_pod_that_leaves_arm64_out(self):
        said = 'ld64.lld: error: framework not found for -framework Core'
        for pods in 'App/Pods', 'App/ios/Pods':
            one = self.file('repo/%s/Target Support Files/Core/Core.debug.xcconfig' % pods, 'EXCLUDED_ARCHS[sdk=iphonesimulator*] = i386\n')
            self.assertIn('is not in the project', self.told(said))
            one.write_text('EXCLUDED_ARCHS[sdk=iphonesimulator*] = arm64\n')
            self.assertRegex(self.told(said), r"^The library Core has no part for a simulator on arm64 \(its podspec leaves that out\)\. So the app cannot be built for one, also not on a Mac")
            one.unlink()

    def test_the_library_of_all_pods(self):
        said = 'ld64.lld: error: framework not found for -framework Pods_App'
        self.assertEqual(self.told(said), '')
        self.file('repo/App/Pods/Target Support Files/Core/Core.debug.xcconfig', 'EXCLUDED_ARCHS[sdk=iphonesimulator*] = i386\n')
        self.file('repo/App/Pods/Target Support Files/Pods-App/Pods-App.debug.xcconfig', 'EXCLUDED_ARCHS[sdk=iphonesimulator*] = arm64\n')
        self.assertEqual(self.told(said), '')
        self.file('repo/App/Pods/Target Support Files/Maps/Maps.debug.xcconfig', 'EXCLUDED_ARCHS[sdk=iphonesimulator*] = arm64\n')
        self.assertRegex(self.told(said), r'^The library Maps has no part for a simulator on arm64 \(its podspec leaves that out\)\. ')

    def test_an_app_that_leaves_arm64_out(self):
        log = "warning: None of the architectures in ARCHS (arm64) are valid. Consider setting ARCHS to $(ARCHS_STANDARD) or updating it to include at least one value from VALID_ARCHS (arm64, x86_64) which is not in EXCLUDED_ARCHS (i386, arm64)."
        self.file('repo/App/Pods/Target Support Files/App.xcconfig', 'EXCLUDED_ARCHS[sdk=iphonesimulator*] = i386 arm64\n')
        self.assertEqual(self.told('error: Run it failed', log), '')
        self.file('repo/plugins/core/ios/core.podspec', "Pod::Spec.new do |s|\n  s.user_target_xcconfig = { 'EXCLUDED_ARCHS[sdk=iphonesimulator*]' => 'i386 arm64' }\nend\n")
        self.assertRegex(self.told('error: Run it failed', log), r'^The project leaves arm64 out for the simulator \(EXCLUDED_ARCHS in plugins/core/ios/core\.podspec:2\), ')
        self.assertEqual(self.told('error: Run it failed'), '')

    def test_that_no_step_makes(self):
        self.file('repo/README.md', 'First sh make-core.sh, which makes libcore.a\n')
        self.assertEqual(self.told('ld64.lld: error: library not found for -lcore'),
                         'The library core is not in the project. These places in the project speak of it: README.md:1. Do what they say, then build again')


class ANetwork(Told):
    def test_that_is_not_there(self):
        for said, host in (("fatal: unable to access 'https://example.com/a/kit.git/': Could not resolve host: example.com", 'example.com'), ('Got socket error trying to find package async at https://pub.dev.', 'pub.dev'),
                           ("Failed host lookup: 'pub.dev' (OS Error: x)", 'pub.dev'), ('> java.net.UnknownHostException: repo.example.org', 'repo.example.org'), ('npm error getaddrinfo ENOTFOUND registry.example.org', 'registry.example.org'),
                           ('Failed to open TCP connection to pods.example.com:443 (getaddrinfo: Temporary failure in name resolution)', 'pods.example.com')):
            with self.subTest(said):
                self.assertRegex(self.told(said), r'^This machine did not find %s on the network\. If it has no network, `flb fetch \S+/repo/App` ' % re.escape(host))
        self.assertEqual(self.told('error: another', 'warning: Could not resolve host: example.com'), '', 'the build got over that')


class AProgram(Told):
    def test_for_a_mac(self):
        self.file('repo/App/bin/gen', MACH_O)
        said = 'error: Run script failed:\n  /c/Script-1.sh: line 3: bin/gen: cannot execute binary file: Exec format error'
        self.assertRegex(self.told(said), r'^A script of the project starts bin/gen, which is a program for the Mac and cannot run on Linux\. For now, build this app .* on a Mac')
        self.file('repo/App/bin/gen', b'MZ')
        self.assertEqual(self.told(said), '')

    def test_that_is_missing(self):
        for said, want in (('  /c/Script-9A.sh: line 2: swiftgen: command not found', 'A script of the build calls swiftgen, which is not on the PATH of this machine. Install it, then build again'),
                           ('  tools/gen.sh: 3: jq: not found', 'A script of the build (gen.sh) calls jq,'), ('make.sh: line 28: brew: command not found', 'A script of the build (make.sh) installs programs with brew, as on a Mac'),
                           ('  sh: 3: cargo: not found', ''), ('the page was not found', ''), ('error: package x: not found on the server', ''),
                           ('error: Core.framework: not found', ''), ('fatal: repository: not found', ''), ('/bin/sh: 1: jq: not found', 'A script of the build calls jq,'), ('swiftgen: command not found', 'A script of the build calls swiftgen,')):
            told = self.told('error: Run it failed:\n' + said)
            self.assertTrue(told.startswith(want) if want else told == '', (said, told))


class AGenerator(Told):
    def test_a_grammar_without_its_program(self):
        for step, file, program, package in (('Yacc', 'Words.y', 'yacc', 'bison'), ('Lex', 'My Words.l', 'lex', 'flex'), ('Yacc', 'Words.y', '/opt/x/byacc', 'bison')):
            told = self.told("error: %s %s: unable to spawn process '%s' (No such file or directory)" % (step, file, program))
            self.assertEqual(told, '%s turns %s into C, and is not on the PATH of this machine. `sudo apt install %s` brings it; then build again. If the app does not need %s, take it out of its target in Xcode'
                             % (program.rpartition('/')[2], file, package, file))

    def test_mig_is_not_for_linux(self):
        heard = listen.Listener().hear(json.dumps({'kind': 'error', 'message': "The command `/kit/mig -version` failed to launch. /kit/mig is not an executable file."}))
        self.assertEqual(heard, (True, "error: there is no program 'mig' on this machine"))
        self.assertRegex(self.told(heard[1]), r'^mig turns the \.defs files of the project into C\. It comes with Xcode alone.*If the app does not need them, take them out of its target in Xcode$')
        self.file('repo/App/words.defs')
        self.assertRegex(self.told(heard[1]), r'^mig turns words\.defs into C\. .* If the app does not need words\.defs, take it out')


class AScriptOfAScheme(Told):
    def test_what_it_lacks_and_how_to_do_without_it(self):
        said = 'error: the pre-action "Make the keys" of the scheme App ended with status 127, so the whole has failed, as with Xcode\n  /w/actions/pre-0.sh: line 1: mint: command not found'
        log = self.file('build.log', said)
        for command, way in (('build', '--target NAME builds a target without the scripts of the scheme'), ('test', '`flb test --no-scripts` tests without the scripts of the scheme'),
                             ('xcodebuild', 'With -target in the place of -scheme xcodebuild runs no script of a scheme')):
            failure = listen.Fail('the build failed')
            failure.said, failure.log = said, log
            project = argparse.Namespace(options=argparse.Namespace(command=command, jobs=0), flutter_app=None, place=self.top)
            self.assertEqual(advice.of(project, failure), 'A script of the build calls mint, which is not on the PATH of this machine. Install it, then build again. ' + way)
            failure.said = said.split('\n')[0]
            self.assertEqual(advice.of(project, failure), way)


class CodeThatDoesNotFit(Told):
    def test_a_method_for_a_newer_ios_than_the_apps(self):
        said = "%s:3:10: error: protocol 'UIThingDelegate' requires 'thing(_:at:)' to be available in iOS 12.0 and newer"
        way = r'^%s is made for iOS 12\.0, and what UIThingDelegate asks for has to be there in each iOS from that one on\. Xcode 27 builds for no iOS before 15\.0 at all\. %s$'
        for name, mark, wanted in (('App/A.swift', 'iOS 13.0, *', (r'The app', r'Raise IPHONEOS_DEPLOYMENT_TARGET \(iOS Deployment Target\) in the Xcode project to 15\.0')),
                                   ('App/B.swift', 'iOS 17.0, *', (r'The app', r'Raise .* in the Xcode project to 17\.0, which the method itself asks for')),
                                   ('App/Pods/Kit/C.swift', 'iOS 13.0, *', ('Kit', r'A newer version of it may be right; or raise IPHONEOS_DEPLOYMENT_TARGET of the pods in the Podfile \(post_install\) to 15\.0')),
                                   ('dd/checkouts/kit/D.swift', 'iOS 13.0, *', ('kit', 'A newer version of it may be right'))):
            path = self.file('repo/' + name, 'extension Page: UIThingDelegate {\n    @available(%s)\n    func thing(_ a: A, at b: B) {}\n}\n' % mark)
            self.assertRegex(self.told(said % path), way % wanted)
        self.assertRegex(self.told((said % (self.dir / 'repo/App/B.swift')).replace('12.0', '16.0')), r'made for iOS 16\.0, .* from that one on\. Xcode 27 stops here too\. Raise .* to 17\.0, which')

    def test_a_type_that_the_sdk_got_later(self):
        said, note = "/p/%s/A.swift:5:19: error: 'Document' is ambiguous for type lookup in this context", '{"data":"%s\\n5 | }\\n\\nSwiftUI.Document:4:17: note: found this candidate\\n2 | '
        self.assertEqual(self.told(said % 'App', note % (said % 'App')), 'SwiftUI has a type Document of its own in this SDK, and the file means another one of that name. Xcode 27 stops here too. '
                         'Write the name of the module before it, MODULE.Document, or import that one alone: import class MODULE.Document')
        self.assertIn('The file is one of Mast: a newer version of it may be right', self.told(said % 'checkouts/Mast', note % (said % 'checkouts/Mast')))
        self.assertEqual(self.told(said % 'App', said % 'App' + '\\n/p/One.swift:4:17: note: found this candidate'), '', 'two of the project')

    def test_what_only_an_older_ios_has(self):
        """The words are clang's. It says them only when the app is made for that iOS or a newer one: for an older one the same line is a warning."""
        said = "/p/App/a.m:3:4: error: 'UIThing' is unavailable: obsoleted in iOS %s - use the other one"
        self.assertEqual(self.told(said % '27.0'), 'Only an app that is made for an iOS before 27.0 can use UIThing, in Xcode too. `--ios 26.5` compiles this one for that iOS and changes nothing in the project. '
                         'If the linker then does not find UIThing, the SDK has lost it, and the code has to do without it')
        self.assertRegex(self.told(said % '26.0'), r'^Only an app that is made for an iOS before 26\.0 can use UIThing, in Xcode too\. Set IPHONEOS_DEPLOYMENT_TARGET .* to an older one, or do without it$')

    def test_a_part_of_a_storyboard_that_is_not_known(self):
        self.assertRegex(self.told('/p/M.xcdatamodeld/M.xcdatamodel: error: the model has odd things, which these tools do not compile yet'), r'^The compiler for data models .* please report this line\. For now, build')
        self.assertEqual(self.told('error: Compile data model M.xcdatamodeld: A.b must have a defined type [2]'), '', 'a mistake in the model')
        self.assertRegex(self.told('error: Compile XIB file A.xib: /p/App/A.xib: unsupported <paragraphStyle> attribute firstLineHeadIndent'), r'^The compiler for storyboards .* please report this line\. For now, build')
        for said in ('the content mode TopLeft is unknown', 'the named color Ink has no fallback in the document', "<segue> connections aren't supported yet", 'symbolic constraint variations are not supported',
                     "<arView> isn't a view SweetPad's ibtool compiles yet"):
            self.assertIn('does not know that part of the file yet', self.told('error: Compile XIB file A.xib: /p/App/A.xib: ' + said), said)
        self.assertEqual(self.told('error: Compile XIB file A.xib: /p/App/A.xib: the outlet x names nothing'), '')

    def test_what_only_a_newer_ios_has(self):
        self.assertRegex(self.told("/p/App/a.swift:3:4: error: 'topBarPinnedTrailing' is only available in iOS 27.0 or newer"), r'what only iOS 27\.0 has, so it cannot be built for an older one\. ')

    def test_what_only_a_newer_ios_has_in_a_package(self):
        said = "/p/node_modules/@org/menu/ios/a.swift:3:4: error: 'subtitle' is only available in iOS 16.0 or newer"
        self.assertRegex(self.told(said), r'^@org/menu uses at this place what only iOS 16\.0 has, .* Raise the iOS of the app to 16\.0, in the Podfile .* Or a newer version of @org/menu may ask first$')
        self.assertRegex(self.told(said.replace('node_modules/@org', 'checkouts')), r'Xcode 27 stops here too\. A newer version of menu may ask first$')
        self.assertRegex(self.told(said + "\n/p/App/a.swift:3:4: error: 'topBar' is only available in iOS 27.0 or newer"), r'only iOS 27\.0 has')

    def test_what_no_app_for_ios_may_call(self):
        said = "/p/App/a.m:3:4: error: 'system' is unavailable: not available on iOS"
        self.assertEqual(self.told(said), 'a.m calls system, which the SDK forbids to every app for iOS. Xcode stops here too. The code has to do without it')
        self.assertRegex(self.told(said.replace('App', 'Pods/Shell')), r'^Shell calls system, .* A newer version of Shell may do without it$')

    def test_an_app_without_an_identifier(self):
        said = 'error: Sign My App.app failed:\n  Error: bundle Info.plist does not define CFBundleIdentifier: /c/dd/Products/My App.app/Info.plist'
        self.assertEqual(self.told(said), '')
        self.file('repo/App/App.xcodeproj/project.pbxproj', 'PRODUCT_BUNDLE_IDENTIFIER = "";\n')
        self.assertRegex(self.told(said), r'^My App\.app has no identifier, .* is empty in App\.xcodeproj: set one for the target, such as com\.example\.myapp, then build again$')

    def test_an_app_whose_settings_file_each_person_makes(self):
        said = 'Error: bundle Info.plist does not define CFBundleIdentifier: /c/dd/Products/My App.app/Info.plist'
        self.file('repo/App/App.xcodeproj/project.pbxproj', '''// !$*UTF8*$!
{ objects = {
  P = { isa = PBXProject; mainGroup = G; buildConfigurationList = PL; targets = (O, T); };
  G = { isa = PBXGroup; sourceTree = "<group>"; children = (S); };
  S = { isa = PBXFileSystemSynchronizedRootGroup; path = Config; sourceTree = "<group>"; };
  PL = { isa = XCConfigurationList; buildConfigurations = (PC); }; PC = { isa = XCBuildConfiguration; name = Debug; buildSettings = {}; };
  O = { isa = PBXNativeTarget; name = "TV App"; buildConfigurationList = OL; }; T = { isa = PBXNativeTarget; name = "My App"; buildConfigurationList = TL; };
  OL = { isa = XCConfigurationList; buildConfigurations = (OC); }; TL = { isa = XCConfigurationList; buildConfigurations = (TC); };
  OC = { isa = XCBuildConfiguration; name = Debug; buildSettings = {}; baseConfigurationReferenceAnchor = S; baseConfigurationReferenceRelativePath = TV.xcconfig; };
  TC = { isa = XCBuildConfiguration; name = Debug; buildSettings = {}; baseConfigurationReferenceAnchor = S; baseConfigurationReferenceRelativePath = Own.xcconfig; };
}; rootObject = P; }''')
        self.file('repo/App/Config/Own-example.xcconfig', 'PRODUCT_BUNDLE_IDENTIFIER =\n')
        self.assertRegex(self.told(said), r'^App/Config/Own\.xcconfig is not in the project\. Beside it lies Own-example\.xcconfig, .* copy it to Own\.xcconfig and put your own values in$')
        self.file('repo/App/Config/Own.xcconfig', 'PRODUCT_BUNDLE_IDENTIFIER =\n')
        self.assertEqual(self.told(said), '')

    def test_a_product_without_a_name(self):
        said = "error: Multiple commands produce '/c/dd/Build/Products/Debug-iphonesimulator/%s.app'"
        self.assertRegex(self.told(said % ''), r'^The target has no PRODUCT_NAME .*PRODUCT_NAME = \$\(TARGET_NAME\), then build again$')
        self.assertEqual(self.told(said % 'App'), '')

    def test_a_program_of_a_build_plug_in_for_the_mac_alone(self):
        said = 'error: Tool \u2018Info\u2019 is not supported on the target platform\nerror: build planning stopped due to build-tool plugin failures'
        self.assertRegex(self.told(said), r'^A build plug-in of a package runs the program Info, which its author made for the Mac alone\. .*frostline up APP')

    def test_cmake_that_shall_write_a_project_for_xcode(self):
        said = 'error: Run custom shell script \'Run Script\' failed:\n  CMake Error: Could not create named generator Xcode\n'
        self.assertRegex(self.told(said), r'^A script of the build asks CMake for a project for Xcode, which CMake makes on a Mac alone\. .*frostline up APP')
        self.assertEqual(self.told(said.replace('generator Xcode', 'generator Ninja')), '')

    def test_a_flag_that_was_never_one(self):
        said, log = "error: Compile a.cc (arm64): unsupported option '-G' for target 'arm64-apple-ios10.0-simulator'", 'clang -w -GCC_WARN_INHIBIT_ALL_WARNINGS -c a.cc'
        self.assertRegex(self.told(said, log), r'^The pod BoringSSL-GRPC gives the compiler the flag -GCC_WARN_INHIBIT_ALL_WARNINGS, .* Xcode 16 and later stop there too\. .*newer gRPC')
        self.assertEqual(self.told(said), '')

    def test_a_rule_of_the_cpp_library_that_is_newer_than_the_code(self):
        said = "/r/App/Packages/db-2.1/src/Tag.hpp:55:8: error: 'is_integral' cannot be specialized: Users are not allowed to specialize this standard library entity"
        self.assertRegex(self.told(said), r'^Tag\.hpp writes its own std::is_integral, and the C\+\+ library of this SDK forbids that: Xcode 27 stops here too\. ')

    def test_a_file_that_a_script_or_the_linker_reads(self):
        self.file('repo/README.md', 'Create a `local.properties` file with your keys.\n')
        self.assertRegex(self.told("error: Run custom shell script 'Compile Kotlin': %s/local.properties (No such file or directory)" % self.top), r'^local\.properties is not in the project\. .*README\.md:1\.')
        self.assertRegex(self.told("App.xcodeproj: error: No such file or directory: '%s/App/smb/build/libsmb2.a'" % self.top), r'^App/smb/build/libsmb2\.a is not in the project')
        self.assertEqual(self.told("App.xcodeproj: error: No such file or directory: '/c/dd/libsmb2.a'"), '')

    def test_a_file_in_rust_that_each_person_makes(self):
        said = "/r/App/Pods/SEVERE: error: couldn't read `src/secrets.rs`: No such file or directory (os error 2)"
        self.file('repo/other/Cargo.toml')
        self.assertEqual(self.told(said), '')
        self.file('repo/rust/Cargo.toml')
        self.file('repo/rust/src/secrets.rs.example')
        self.assertRegex(self.told(said), r'^rust/src/secrets\.rs is not in the project\. Beside it lies secrets\.rs\.example, ')

    def test_an_app_of_swift_playgrounds(self):
        path = self.file('Play/Package.swift', '// swift-tools-version: 5.9\nimport PackageDescription\n')
        self.assertEqual(advice.unread(path.parent), 'Swift could not read %s' % path)
        path.write_text(path.read_text() + 'import AppleProductTypes\n')
        self.assertRegex(advice.unread(path.parent), r'\nThis is an app of Swift Playgrounds: .* They build an Xcode project with the same sources$')

    def test_a_module_that_needs_a_newer_ios_than_the_app(self):
        said = "/p/App/a.swift:2:8: error: compiling for iOS 12.0, but module 'Deck' has a minimum deployment target of iOS 15.0: /c/Deck.swiftmodule/arm64-apple-ios-simulator.swiftmodule"
        self.assertRegex(self.told(said), r'^The app is made for iOS 12\.0, and Deck for iOS 15\.0 or later\. .* in the Xcode project to 15\.0$')

    def test_a_module_that_needs_a_newer_ios_than_the_person_asked_for(self):
        failure = listen.Fail('the build failed')
        failure.said, failure.log = "/p/App/a.swift:2:8: error: compiling for iOS 26.5, but module 'Deck' has a minimum deployment target of iOS 27.0: /c/Deck.swiftmodule", self.file('log')
        for ios, wanted in (('26.5', r'^Deck is made for iOS 27\.0 or later, so an app that uses it cannot be built with --ios 26\.5$'), ('27.0', 'Raise IPHONEOS_DEPLOYMENT_TARGET'), (None, 'Raise IPHONEOS_DEPLOYMENT_TARGET')):
            self.assertRegex(advice.of(Namespace(options=Namespace(jobs=0, ios=ios), place=self.top, work=self.dir, flutter_app=None), failure), wanted)

    def test_a_type_in_a_file_that_the_project_does_not_have(self):
        said = "%s/App/App/Main.swift:2:8: error: cannot find 'Tunnel' in scope\n%s/App/App/Main.swift:9:8: error: cannot find type 'Tunnel' in scope" % (self.top, self.top)
        project = 'repo/App/App.xcodeproj/project.pbxproj'
        self.file(project, 'path = Main.swift;')
        self.assertEqual(self.told(said), '')                       # nobody declares it
        self.file('repo/App/App/Tunnel.swift', 'import Foundation\n\n@objc public final class Tunnel: NSObject {\n}\n')
        self.file('repo/.old/App/Tunnel.swift', 'class Tunnel {}\n')
        self.assertEqual(self.told(said), 'Tunnel is declared in App/App/Tunnel.swift, and the Xcode project does not have that file. Xcode stops here too. Add it to the target that uses it, then build again')
        for text in ('path = Main.swift; path = Tunnel.swift;', 'path = Main.swift; isa = PBXFileSystemSynchronizedRootGroup;'):
            self.file(project, text)
            self.assertEqual(self.told(said), '')
        self.file(project, 'path = Main.swift;')
        self.file('repo/App/Package.swift')                         # the type of a package that the app does not use
        self.assertEqual(self.told(said), '')

    def test_a_type_in_a_preview(self):
        code = self.file('repo/App/a.swift', 'struct A: View {\n}\n#Preview("One", traits: .x) {\n    struct Host: View {\n        @State var on = true\n        var body: some View { Card(on: $on) }\n    }\n'
                         '    return Host()\n}\nstruct B {\n    func f() { g($on) }\n}\n')
        said = "%s:%d:9: error: cannot find '$on' in scope"
        self.assertRegex(self.told(said % (code, 6)), r'^a\.swift:6 stands in a #Preview, .* Move the type out of the #Preview, ')
        self.assertEqual(self.told(said % (code, 11)), '')
        self.assertEqual(self.told(said % ('/p/gone.swift', 6)), '')

    def test_versions_that_exclude_each_other(self):
        """as SwiftPM 6.4 says it, on one line (packages.reasons)"""
        whole = ("error: the packages of the project could not be resolved: Dependencies could not be resolved because root depends on 'left' 1.0.0..<2.0.0 and root depends on 'right' 1.0.0..<2.0.0. "
                 "'right' is incompatible with 'left' because 'left' 1.0.0 depends on 'log' 1.0.0..<2.0.0 and no versions of 'left' match the requirement 1.0.1..<2.0.0. "
                 "'right' >= 1.0.0 practically depends on 'log' 2.0.0..<3.0.0 because no versions of 'right' match the requirement 1.0.1..<2.0.0 and 'right' 1.0.0 depends on 'log' 2.0.0..<3.0.0.")
        short = "error: Dependencies could not be resolved because %s depends on 'log' %s and 'two' depends on 'log' %s."
        wanted = 'No version of log fits both %s and %s, on a Mac neither. The project has to take another version of %s'
        for said, one, two, which in ((whole, 'left', 'right', 'one of the two'), (short % ("'one'", '1.0.0..<2.0.0', '2.0.0..<3.0.0'), 'one', 'two', 'one of the two'), (short % ("'one'", '2.0.0', '2.0.1'), 'one', 'two', 'one of the two'),
                                      (short % ('root', '3.1.0', '2.0.0..<3.0.0'), 'the project', 'two', 'log or of two')):
            self.assertEqual(self.told(said), wanted % (one, two, which))
        lines = whole.replace(". '", ".\n'")
        self.assertEqual(self.told(lines.splitlines()[0], lines), wanted % ('left', 'right', 'one of the two'), 'an app that is a package: only the first line is shown')
        for who, one, two in (('one', '1.0.0..<2.0.0', '1.5.0..<2.0.0'), ('one', '2.0.0', '2.0.0'), ('one', '1.0.0..<2.0.0', '2.0.0-beta.1'), ('two', '1.0.0', '2.0.0')):
            self.assertEqual(self.told(short % ("'%s'" % who, one, two)), '', 'these fit, or nobody here knows, or it is two versions of one package')

    def test_errors_in_one_package_only(self):
        one, two, own = ('%s:1:2: error: no such type' % path for path in ('/c/checkouts/Cards/a.swift', '/p/App/Pods/Deck/b.m', '/p/App/c.swift'))
        self.assertIn('The errors stand in the code of Cards, which the project only uses. If Xcode builds the project, this is a fault of these tools', self.told('\n'.join([one, one])))
        self.assertIn('in the code of @x/y,', self.told('/p/node_modules/@x/y/a.mm:1:2: error: no'))
        for said in ('\n'.join([one, two]), '\n'.join([one, own]), own, 'error: something else'):
            self.assertEqual(self.told(said), '', said)


class WhatABuildSaid(Case):
    """swb/listen.py, which keeps it"""
    def test_what_the_linker_says(self):
        """The engine has an event for it that only says that it failed; the reasons stand in what the step printed"""
        start = {'kind': 'taskStarted', 'id': 1, 'executionDescription': 'Link App'}
        event = {'kind': 'error', 'locationContext': {'taskID': 1}, 'message': 'Linker command failed with exit code 1 (use -v to see invocation)'}
        said = 'ld64.lld: warning: old\n' + ''.join('ld64.lld: error: undefined symbol: _f%d\n>>> referenced by a.o\n' % n for n in range(7)) + 'clang: error: linker command failed with exit code 1\n' + 'x\n' * 20
        out, end = {'kind': 'taskOutput', 'taskID': 1, 'data': said}, {'kind': 'taskComplete', 'id': 1, 'result': 'failed'}
        one = listen.Listener()
        (bad, text), = (said for said in map(one.hear, map(json.dumps, (start, event, out, end))) if said)
        self.assertTrue(bad)
        self.assertEqual(text.splitlines()[:3] + text.splitlines()[-2:],
                         ['error: Link App failed:', '  ld64.lld: error: undefined symbol: _f0', '  >>> referenced by a.o', '  >>> referenced by a.o', '  ... and 2 more'])
        self.assertEqual(len(text.splitlines()), 12)

    def test_a_failure_knows_its_errors(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(listen.Fail) as told:
            listen.run(['sh', '-c', 'echo "a.m: warning: old"; echo "a.m: error: no"; exit 1'], self.dir / 'log')
        for one in (told.exception, told.exception.more('Do this')):
            self.assertEqual((one.said, one.log), ('a.m: error: no', self.dir / 'log'))
        self.assertEqual(str(one), str(told.exception) + '\nDo this')
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(listen.Fail) as told:      # nothing in it looks like an error
            listen.run(['sh', '-c', 'echo "gen: jq: command not found"; exit 1'], self.dir / 'log')
        self.assertEqual(told.exception.said, 'gen: jq: command not found')

    def test_a_machine_without_memory(self):
        """Linux counts the programs that it ended for it, and one of them can be a compiler that says nothing"""
        for counted, wanted in (([3, 4], True), ([3, 3], False)):
            with tempfile.TemporaryDirectory() as folder, contextlib.redirect_stderr(io.StringIO()), unittest.mock.patch.object(listen, 'ended_for_memory', side_effect=counted), self.assertRaises(listen.Fail) as told:
                listen.run(['sh', '-c', 'echo "a.m: error: no"; exit 1'], folder + '/log')
            self.assertEqual((told.exception.memory, told.exception.said, str(told.exception.log)), (wanted, 'a.m: error: no', folder + '/log'))
            self.assertEqual((told.exception.more('Do this').memory, str(told.exception.more('Do this')).endswith('\nDo this')), (wanted, True))
        self.assertIsInstance(listen.ended_for_memory(), int)

    def test_whose_programs_are_counted(self):
        """The machine's number has those of other people and of other containers in it"""
        with tempfile.TemporaryDirectory() as folder:
            counted = lambda: listen.ended_for_memory(folder + '/proc', folder + '/groups')
            self.assertEqual(counted(), 0)
            for path, text, wanted in (('proc/vmstat', 'pgfault 9\noom_kill 40\n', 40), ('proc/self/cgroup', '1:cpu:/x\n0::/user/shell/build\n', 40), ('groups/memory.events', 'oom 9\noom_kill 30\n', 30),
                                       ('groups/user/shell/memory.events', 'low 0\noom 5\noom_kill 2\noom_group_kill 1\n', 2), ('groups/user/shell/build/memory.events', 'oom_kill 0\n', 0),
                                       ('proc/self/cgroup', '0::/\n', 30)):
                os.makedirs(os.path.dirname('%s/%s' % (folder, path)), exist_ok=True)
                with open('%s/%s' % (folder, path), 'w') as out:
                    out.write(text)
                self.assertEqual(counted(), wanted, path)

    def test_a_tool_that_the_engine_asks_for_its_version(self):
        """It reads the version of Core ML's compiler out of the file, and without one it says something about that"""
        said = b'\n'.join(one for one in (ROOT / 'swb/bin/not-yet').read_bytes().splitlines() if b'@(#)' in one)
        self.assertRegex(said, rb'@\(#\)PROGRAM:\S+  PROJECT:\S+-\d+$')


class OutsideOfABuild(Told):
    def test_code_that_metro_cannot_read(self):
        answer = {'error': 'cold-bundle', 'message': 'Metro answered 500 for the bundle: TransformError: node_modules/@x/screens/src/a.ts: /p/node_modules/@x/screens/src/a.ts: Unknown prop type'}
        self.assertRegex(advice.for_metro(answer, True), r'the package @x/screens\. .*`npx expo install --fix`')
        self.assertRegex(advice.for_metro(answer, False), r'the package @x/screens\. .*Take one that was made for it$')
        self.assertEqual([advice.for_metro(one, True) for one in ({'error': 'no-phone', 'message': answer['message']}, {'error': 'cold-bundle', 'message': 'TransformError: App.tsx: no'}, {'error': 'cold-bundle'})], [''] * 3)

    def test_memory(self):
        failure = listen.Fail('the build failed')
        failure.said, failure.log, failure.memory = 'a.sh: line 1: jq: command not found', self.file('log'), True
        for jobs in 0, 1:                                       # whatever else was said: without memory a build says many things
            self.assertEqual(advice.of(Namespace(options=Namespace(jobs=jobs, ios=None), place=self.top), failure), advice.memory(jobs))
        self.assertIn('--jobs 1 lets one compiler run at a time', advice.memory(0))
        self.assertIn('needs more than there is', advice.memory(1))


if __name__ == '__main__':
    unittest.main()
