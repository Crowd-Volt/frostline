"""swb/advice.py: the sentence below a build that stopped, which says what to do next"""
import argparse
import contextlib
import io
import json
import os
import plistlib
import shutil
import socket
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


class AFileThatIsNotThere(Told):
    def test_who_speaks_of_it(self):
        self.file('repo/README.md', '# App\n\nRun `sh scripts/keys.sh` first: it writes Keys.swift.\n')
        self.file('repo/scripts/keys.sh', 'echo > App/Keys.swift\n')
        self.file('repo/App/Uses.swift', '// Keys.swift\n')
        self.file('repo/node_modules/x/README.md', 'Keys.swift')
        self.assertEqual(self.gone('App/Keys.swift'), 'App/Keys.swift is not in the project. These places in the project speak of it: README.md:3, scripts/keys.sh:1. Do what they say, then build again')

    def test_nobody_speaks_of_it(self):
        self.assertEqual(self.gone('App/A.swift', 'App/B.swift'), 'App/A.swift, B.swift are not in the project. No page and no script of the project says where it comes from: ask its author')
        self.assertIn('App/A.swift, Tests/B.swift are', self.gone('App/A.swift', 'Tests/B.swift'))

    def test_a_file_beside_it_shows_what_belongs_into_it(self):
        self.file('repo/App/Keys.swift.example')
        self.assertIn('Beside it lies Keys.swift.example, which shows what belongs into it: copy it to Keys.swift and put your own values in', self.gone('App/Keys.swift'))
        self.file('repo/App/KeysExampleView.swift')                 # a file of the app
        (self.top / 'App/Keys.swift.example').unlink()
        self.assertNotIn('Beside it lies KeysView', self.gone('App/Key.swift'))

    def test_the_script_of_a_scheme_writes_it(self):
        text = '<Scheme><BuildAction>%s</BuildAction></Scheme>'
        place = 'repo/App/App.xcodeproj/xcshareddata/xcschemes/%s.xcscheme'
        self.file(place % 'One', text % '<PreActions>MyKeys.swift</PreActions><BuildActionEntries>Keys.swift</BuildActionEntries>')
        self.assertIn('No page and no script', self.gone('App/Keys.swift'))
        self.file(place % 'Broken', '<PreActions>Keys.swift</PreActions>'[:-3])
        self.file(place % 'Start', '<Scheme><BuildAction/><LaunchAction><PreActions>Keys.swift</PreActions></LaunchAction></Scheme>')
        self.assertIn('No page and no script', self.gone('App/Keys.swift'), 'a script before the start of the app is none before a build')
        self.file(place % 'Two of them', text % '<PreActions>&gt; Keys.swift&#10;</PreActions>')
        self.assertEqual(self.gone('App/Keys.swift'), "App/Keys.swift is not in the project. The scheme Two of them has a script that speaks of it and runs before a build: --scheme 'Two of them' builds by that scheme")
        self.file(place % 'Another', text % '<PreActions>&gt; Keys.swift&#10;</PreActions>')
        ran = 'the pre-action "Write (it)" of the scheme Two of them\n' + (said := self.gone_line('App/Keys.swift'))
        self.assertEqual(self.told(said, ran), 'App/Keys.swift is not in the project. The scheme Two of them has a script that speaks of it. It ran before this build and did not write the file: what it said stands in the log')

    @unittest.skipUnless(shutil.which('git'), 'there is no Git')
    def test_a_file_that_git_leaves_out(self):
        shutil.rmtree(self.top / '.git')
        self.run_tool('git', 'init', '-q', self.top)
        self.file('repo/.gitignore', '*.log\nKeys.swift\n')
        self.assertIn('App/Keys.swift is not in the project: .gitignore leaves Keys.swift out. ', self.gone('App/Keys.swift'))
        self.file('repo/.gitignore', '*.swift\n!Keys.swift\n')     # the last line that fits counts
        self.assertIn('App/Keys.swift is not in the project. ', self.gone('App/Keys.swift'))
        self.file('repo/.gitignore', '')
        self.run_tool('git', '-C', self.top, 'config', 'core.excludesFile', self.file('own/ignore', 'Keys.swift\n'))
        self.assertIn('App/Keys.swift is not in the project. ', self.gone('App/Keys.swift'), 'a list of the person, which the author does not have')

    def test_a_file_of_a_package_or_outside_of_the_repository(self):
        for path in ('App/Pods/One/a.m', 'node_modules/x/a.m', '../elsewhere/a.swift'):
            self.assertEqual(self.gone(path), '', path)
        self.file('repo/App/There.swift')
        self.assertEqual(self.gone('App/There.swift'), '')

    def test_of_a_library_the_whole_folder_is_named(self):
        self.file('repo/docs/BUILDING.md', 'Run make core\nto get Core.xcframework.\n')
        said = "error: There is no XCFramework found at '%s'. (in target 'App' from project 'App')" % (self.top / 'App/Frameworks/Core.xcframework')
        self.assertEqual(self.told(said), 'App/Frameworks/Core.xcframework is not in the project. These places in the project speak of it: docs/BUILDING.md:2. Do what they say, then build again')

    def test_a_folder_that_a_script_beside_it_fills(self):
        """a package whose ready-made libraries are fetched by a script of the project"""
        self.file('repo/README.md', 'It speaks with core-sdk.\n')
        self.file('repo/Packages/Core/install.sh', '#!/bin/sh\n# fills .sdk\nunzip -d .sdk core-sdk.zip\n')
        said = "error: local binary target 'tester' at '%s' does not contain a binary artifact." % (self.top / 'Packages/Core/.sdk/5.3/core-sdk/tester.xcframework')
        self.assertEqual(self.told(said), 'Packages/Core/.sdk/5.3/core-sdk/tester.xcframework is not in the project. These places in the project speak of it: Packages/Core/install.sh:3, README.md:1. '
                         'Do what they say, then build again')

    def test_a_folder_whose_name_is_a_plain_word(self):
        self.file('repo/README.md', 'It has Models and Resources for all, see Shared.\n')
        self.assertIn('No page and no script', self.gone('App/Shared/Resources/keys.json'))
        self.file('repo/fill.sh', 'mkdir -p out\ncp -R out App/Shared/\n')
        self.assertIn('speak of it: fill.sh:2. ', self.gone('App/Shared/Resources/keys.json'))
        self.file('repo/fill.sh', 'cp out/* ./Shared/Resources\n')
        self.assertIn('speak of it: fill.sh:1. ', self.gone('App/Shared/Resources/keys.json'))

    def test_a_missing_folder_whose_name_is_a_plain_word(self):
        self.file('repo/README.md', '# App\n\nThe Themes are nice.\n')
        self.assertIn('ask its author', self.gone('App/Themes'))
        self.file('repo/README.md', '# App\n\nThe Themes are nice.\nFetch App/Themes first.\n')
        self.assertIn('README.md:4', self.gone('App/Themes'))

    def test_a_script_in_the_language_of_the_app(self):
        self.file('repo/App/lib/progress.dart', "import 'made/progress.g.dart';\n")
        self.assertIn('ask its author', self.gone('App/lib/made/progress.g.dart'))
        self.file('repo/App/tool/progress.dart', "// see lib\nfinal out = File('lib/made/progress.g.dart');\n")
        self.assertIn('speak of it: App/tool/progress.dart:2. Do', self.gone('App/lib/made/progress.g.dart'))

    def test_it_lies_in_another_place(self):
        self.file('repo/App/Sources/App-Bridging-Header.h')
        self.assertEqual(self.gone('Shared/App-Bridging-Header.h'), 'Shared/App-Bridging-Header.h is not in the project. A file of that name lies in App/Sources. If that is the one, the path in the project '
                         'is wrong, for Xcode too')
        self.file('repo/Other/App-Bridging-Header.h')               # which of the two?
        self.assertIn('ask its author', self.gone('Shared/App-Bridging-Header.h'))
        # Somebody says where it comes from: then the other file only has the same name.
        self.file('repo/App/lib/progress.dart')
        self.file('repo/tool/make.dart', 'writes lib/made/progress.dart\n')
        self.assertIn('speak of it: tool/make.dart:1. Do', self.gone('App/lib/made/progress.dart'))

    @unittest.skipIf(os.geteuid() == 0, 'root can read everything')
    def test_what_this_account_cannot_read(self):
        """a database of another account in a folder of the repository, for instance"""
        for name in ('data/x.md', 'secret.md'):
            self.file('repo/' + name, 'Keys.swift')
        self.file('repo/README.md', 'Keys.swift')
        for closed in (self.top / 'data', self.top / 'secret.md'):
            mode = closed.stat().st_mode
            closed.chmod(0)
            self.addCleanup(closed.chmod, mode)
        with socket.socket(socket.AF_UNIX) as listens:              # the socket of a server that somebody started there
            listens.bind(str(self.top / 'server'))
        self.assertIn('speak of it: README.md:1. ', self.gone('App/Keys.swift'))

    def test_a_library_that_gradle_makes(self):
        said = "error: local binary target 'Shared' at '%s' does not contain a binary artifact." % (self.top / 'App/Sources/Shared.xcframework')
        self.file('repo/README.md', 'Shared is what both apps have.\n')
        self.file('repo/shared/build.gradle.kts', 'kotlin {\n    // the XCFramework Shared\n}\n')
        self.assertIn('README.md:1', self.told(said))                  # Gradle builds the app for Android alone
        self.file('repo/gradle/libs.versions.toml', 'kmp = { id = "org.jetbrains.kotlin.multiplatform" }\n')
        self.assertRegex(self.told(said), r'^App/Sources/Shared\.xcframework is not in the project\. Gradle makes it out of Kotlin \(shared/build\.gradle\.kts\), in a step that runs on a Mac alone\. .* embedAndSignAppleFrameworkForXcode: ')
        self.assertNotIn('Kotlin', self.told(said.replace('Shared', 'Player')))      # no file for Gradle speaks of that one

    def test_a_settings_file(self):
        self.file('repo/.gitignore', 'App/Signing.xcconfig\n')
        self.file('repo/App/Signing.xcconfig.template')
        said = "%s/App/App.xcodeproj: error: Unable to open base configuration reference file '%s'." % (self.top, self.top / 'App/Signing.xcconfig')
        self.assertIn('Beside it lies Signing.xcconfig.template, ', self.told(said))

    def test_pages_are_read_in_order_and_links_are_not_followed(self):
        for name in ('zz.md', 'docs/README.md', 'CONTRIBUTING.md', 'a/b/c/d/deep.md'):
            self.file('repo/' + name, 'Keys.swift')
        (self.top / 'link.md').symlink_to(self.file('beside.md', 'Keys.swift'))
        self.file('repo/picture.txt', b'\0Keys.swift')
        self.assertIn('speak of it: CONTRIBUTING.md:1, docs/README.md:1, zz.md:1. ', self.gone('App/Keys.swift'))


class APackageThatIsNotThere(Told):
    def package(self, path):
        return self.told('error: the package %s is not there' % (self.dir / path))

    def test_beside_the_repository(self):
        wanted = 'The package CoreKit has to lie in %s/CoreKit, outside of this repository. It is a project of its own: put it there first. ' % self.dir
        self.assertEqual(self.package('CoreKit'), wanted + 'No page and no script of the project says where it comes from: ask its author')
        self.file('repo/README.md', '# App\n\n[CoreKit](https://example.com/CoreKit) does the work.\n')
        self.file('repo/.github/workflows/ci.yml', 'steps:\n  - with:\n      path: CoreKit\n')
        self.assertEqual(self.package('CoreKit'), wanted + 'These places in the project speak of it: README.md:3, .github/workflows/ci.yml:3')

    def test_a_name_that_is_a_plain_word_or_written_in_another_way(self):
        self.file('repo/README.md', '# App\n\nThe api is fast.\n')
        self.assertIn('/api, outside of this repository. It is a project of its own: put it there first. No page', self.package('api'))
        self.file('repo/README.md', '# App\n\nThe api is fast.\nClone it to ../api first.\n')
        self.assertIn('speak of it: README.md:4', self.package('api'))
        self.file('repo/README.md', '# App\n\nClone https://example.com/chain-kit.git and rename it.\n')
        self.assertIn('speak of it: README.md:3', self.package('chain_kit'))

    def test_in_the_repository(self):
        self.file('repo/README.md', 'make kit writes kits/CoreKit\n')
        self.assertEqual(self.package('repo/kits/CoreKit'), 'kits/CoreKit is not in the project. These places in the project speak of it: README.md:1. Do what they say, then build again')

    def test_another_repository_that_this_one_points_to(self):
        if not shutil.which('git'):
            self.skipTest('there is no Git')
        shutil.rmtree(self.top / '.git')
        self.run_tool('git', 'init', '-q', self.top)
        monitor = self.stand_in(self.dir / 'monitor')
        self.run_tool('git', '-C', self.top, 'config', 'core.fsmonitor', monitor)
        self.run_tool('git', '-C', self.top, '-c', 'core.fsmonitor=false', 'update-index', '--add', '--cacheinfo', '160000,%s,kits/CoreKit' % ('ab12' * 10))
        (self.top / 'kits/CoreKit').mkdir(parents=True)             # as a clone leaves it
        self.assertEqual(self.package('repo/kits/CoreKit'), 'In kits/CoreKit belongs another repository, at its commit ab12ab12a, and no .gitmodules says which one that is: ask the author of the project')
        self.file('repo/.gitmodules', '[submodule "kit"]\n\tpath = kits/CoreKit\n\turl = https://example.com/CoreKit\n')
        self.assertEqual(self.package('repo/kits/CoreKit'), 'kits/CoreKit is a submodule that is not checked out. `git submodule update --init --recursive` in %s fetches it, then build again' % self.top)
        self.assertFalse(os.path.exists(str(monitor) + '.said'))

    def test_an_empty_folder_in_a_copy_without_git(self):
        shutil.rmtree(self.top / '.git')                            # then the folder of the app is all that is known
        (self.top / 'App/kits/CoreKit').mkdir(parents=True)
        self.assertEqual(self.package('repo/App/kits/CoreKit'), 'kits/CoreKit is an empty folder. No page and no script of the project says where it comes from: ask its author')
        self.file('repo/App/.gitmodules', '[submodule "kit"]\n\tpath = kits/CoreKit\n')
        self.assertEqual(self.package('repo/App/kits/CoreKit'), 'kits/CoreKit is a submodule that is not checked out. This copy of the project has no Git; a clone with `git clone --recursive` fetches it, '
                         'then build again')


class WhatAScriptMakes(Told):
    def header(self, name, source='App/Git/shim.h'):
        return self.told("%s:3:10: error: '%s' file not found" % (self.top / source, name))

    def test_a_header(self):
        self.file('repo/README.md', '# App\n\nIt uses libgit2.\n')
        self.assertEqual(self.header('git2.h'), 'git2.h, which App/Git/shim.h includes, is not in the project. These places in the project speak of it: README.md:3. Do what they say, then build again')
        self.file('repo/App/scripts/git.sh', '#!/bin/sh\n# builds libgit2 for iOS\n')      # nearer
        self.assertIn('speak of it: App/scripts/git.sh:2. Do', self.header('git2.h'))
        self.file('repo/App/scripts/zim.sh', 'fetch libzim\n')
        self.assertIn('speak of it: App/scripts/zim.sh:1. Do', self.header('zim/archive.h'))
        self.file('repo/THIRD_PARTY_NOTICES.md', 'libavcodec: LGPL\n')
        self.file('repo/App/Licenses/codec.txt', 'libavcodec is free\n')
        self.file('repo/docs/engine.md', 'make engine builds libavcodec\n')
        self.assertIn('speak of it: docs/engine.md:1. Do', self.header('libavcodec/avcodec.h'))

    def test_a_header_of_which_nothing_is_known(self):
        self.assertEqual(self.header('git2.h'), '')
        self.file('repo/README.md', 'libgit2, App-Swift.h, Known.h\n')
        self.file('repo/App/Other/Known.h')                         # it is there: another fault
        self.assertEqual(self.header('Known.h') + self.header('App-Swift.h'), '')
        said = "%s/App/a.c:1:1: error: 'libgit2/git2.h' file not found" % self.top
        self.assertIn('README.md:1', self.told(said))
        self.assertEqual(self.told(said, said + '\nsigning /x/Libgit2.xcframework/ios-arm64-simulator/Libgit2.framework'), '', 'a Mac finds it there')
        self.assertNotIn('README', self.header('git2.h', 'node_modules/git/ios/shim.h') + self.header('git2.h', '../else/shim.h'))

    def test_a_library_that_kotlin_reads(self):
        self.file('repo/README.md', '# App\n\ncore/target is a folder.\n')
        self.file('repo/tools/core.sh', 'cp libcore.a core/target/ios/\n')
        self.assertEqual(self.told("error: Run custom shell script 'Kotlin': Kotlin could not read the headers of the cinterop core of :shared: Could not find 'libcore.a' binary in neither of [%s] (all it said: x.log)"
                                   % (self.top / 'core/target/ios')),
                         'core/target/ios/libcore.a is not in the project. These places in the project speak of it: tools/core.sh:1, README.md:3. Do what they say, then build again')

    def test_a_library_that_a_script_gives_to_xcodebuild(self):
        said = 'error: Link App (arm64) failed:\n  ld64.lld: error: undefined symbol: search_create\n  ld64.lld: error: undefined symbol: search_free'
        self.assertEqual(self.told(said), '')
        self.file('repo/include/Search.h', 'void *search_create (void);\n')
        self.file('repo/scripts/mac.sh', 'xcodebuild -project Mac/Mac.xcodeproj "OTHER_LDFLAGS=$mac"\n')
        self.file('repo/scripts/none.sh', 'xcodebuild -project App/App.xcodeproj\n')
        self.assertIn('OTHER_LDFLAGS: scripts/mac.sh:1. Make', self.told(said))
        self.file('repo/scripts/ios.sh', 'cargo build\nxcodebuild -project App/App.xcodeproj \\\n  "OTHER_LDFLAGS=$lib"\n')
        self.assertEqual(self.told(said), 'search_create is declared in include/Search.h, and no library that the app is linked with has it. The project links one more by a script, with OTHER_LDFLAGS: '
                         'scripts/ios.sh:3. Make that library as the script does, and give it to `flb xcodebuild` in the same way')
        self.assertEqual(self.told('  ld64.lld: error: undefined symbol: _$s3App6SearchV'), '')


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

    def test_a_module_that_needs_a_newer_ios_than_the_app(self):
        said = "/p/App/a.swift:2:8: error: compiling for iOS 12.0, but module 'Deck' has a minimum deployment target of iOS 15.0: /c/Deck.swiftmodule/arm64-apple-ios-simulator.swiftmodule"
        self.assertRegex(self.told(said), r'^The app is made for iOS 12\.0, and Deck for iOS 15\.0 or later\. .* in the Xcode project to 15\.0$')

    def test_a_module_that_needs_a_newer_ios_than_the_person_asked_for(self):
        failure = listen.Fail('the build failed')
        failure.said, failure.log = "/p/App/a.swift:2:8: error: compiling for iOS 26.5, but module 'Deck' has a minimum deployment target of iOS 27.0: /c/Deck.swiftmodule", self.file('log')
        for ios, wanted in (('26.5', r'^Deck is made for iOS 27\.0 or later, so an app that uses it cannot be built with --ios 26\.5$'), ('27.0', 'Raise IPHONEOS_DEPLOYMENT_TARGET'), (None, 'Raise IPHONEOS_DEPLOYMENT_TARGET')):
            self.assertRegex(advice.of(Namespace(options=Namespace(jobs=0, ios=ios), place=self.top, work=self.dir, flutter_app=None), failure), wanted)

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
    def test_what_project_yml_includes(self):
        said = []
        for text in ('include:\n  - path: Made/made.yml\n  - other.yml\nname: App\n', 'include: Made/made.yml\nname: App\n', 'include: [other.yml, Made/made.yml]\n', 'name: App\nsources: [Made/made.yml]\n', 'include:\n  - other.yml\n'):
            self.file('repo/App/other.yml')
            self.file('repo/App/project.yml', text)
            said.append(advice.included(self.top / 'App').partition(' is not')[0])
        self.assertEqual(said, ['. Before that: App/Made/made.yml'] * 3 + [''] * 2)

    def project_yml(self, *lines):
        self.file('repo/App/project.yml', '\n'.join(lines) + '\n')
        return advice.included(self.top / 'App')

    def test_what_project_yml_builds_from(self):
        self.file('repo/README.md', '# App\n\nCopy your own Local.xcconfig first.\nEngineStage comes with `make engine`.\n')
        self.assertEqual(self.project_yml('configFiles:', '  # each has its own', '  Debug: Local.xcconfig', '  Release: "Local.xcconfig"', 'targets: {}'),
                         '. Before that: App/Local.xcconfig is not in the project. These places in the project speak of it: README.md:3. Do what they say, then build again')
        self.file('repo/App/There/A.swift')
        for sources in (['    sources: EngineStage/Made'], ['    sources: [There, EngineStage/Made]'], ['    sources:', '      - There', '      - EngineStage/Made   # by make'],
                        ['    sources:', '    - path: There', '    - path: EngineStage/Made', '      type: folder', '    - EngineStage/More'],
                        ['    sources:', '      - { path: There }', '      - { path: "EngineStage/Made", type: folder }'],
                        ['    sources:', '      - excludes: [Gone]', '        path: EngineStage/Made']):
            with self.subTest(sources):
                self.assertEqual(self.project_yml('targets:', '  App:', *sources, '    info: {path: Made/Info.plist}'),
                                 '. Before that: App/EngineStage is not in the project. These places in the project speak of it: README.md:4. Do what they say, then build again')

    def test_what_project_yml_can_do_without(self):
        for sources in (['      - path: Gone', '        optional: true'], ['      - {path: Gone, optional: true}'], ['      - "*/Gone"'], ['      - ${target_name}/Gone'], ['      - There', '    dependencies:', '      - path: Gone']):
            with self.subTest(sources):
                self.file('repo/App/There/A.swift')
                self.assertEqual(self.project_yml('targets:', '  App:', '    sources:', *sources, 'packages:', '  Kit:', '    path: ../Gone'), '')

    def test_what_project_yml_takes_from_the_environment(self):
        self.file('repo/tests/run.py', '# sets APP_ROOT\n')
        lines = 'targets:', '  App:', '    sources:', '      - path: ${APP_ROOT}/App/Classes'
        self.assertEqual(self.project_yml(*lines), '. Before that: project.yml takes APP_ROOT from the environment, and nobody has set it. These places in the project speak of it: tests/run.py:1. '
                         'Do what they say, then build again')
        with unittest.mock.patch.dict(os.environ, APP_ROOT=str(self.top)):
            self.assertEqual(self.project_yml(*lines), '')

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


class Git(Told):
    def test_a_repository_starts_no_program_of_its_own(self):
        """Git asks a file system monitor that the repository's own settings name"""
        shutil.rmtree(self.top / '.git')
        if not shutil.which('git'):
            self.skipTest('there is no Git')
        self.run_tool('git', 'init', '-q', self.top)
        monitor = self.stand_in(self.dir / 'monitor')
        self.run_tool('git', '-C', self.top, 'config', 'core.fsmonitor', monitor)
        self.file('repo/.gitignore', 'Keys.swift\n')
        self.assertIn('.gitignore leaves', self.gone('App/Keys.swift'))
        self.assertFalse(os.path.exists(str(monitor) + '.said'))


if __name__ == '__main__':
    unittest.main()
