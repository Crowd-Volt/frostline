"""swb/not_there.py: what the project names and does not have, and who speaks of it"""
import os
import shutil
import socket
import unittest.mock

from support import load, unittest
from test_advice import Told

not_there = load('swb/not_there.py')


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


class BeforeXcodeGenHasRun(Told):
    def test_what_project_yml_includes(self):
        said = []
        for text in ('include:\n  - path: Made/made.yml\n  - other.yml\nname: App\n', 'include: Made/made.yml\nname: App\n', 'include: [other.yml, Made/made.yml]\n', 'name: App\nsources: [Made/made.yml]\n', 'include:\n  - other.yml\n'):
            self.file('repo/App/other.yml')
            self.file('repo/App/project.yml', text)
            said.append(not_there.included(self.top / 'App').partition(' is not')[0])
        self.assertEqual(said, ['. Before that: App/Made/made.yml'] * 3 + [''] * 2)

    def project_yml(self, *lines):
        self.file('repo/App/project.yml', '\n'.join(lines) + '\n')
        return not_there.included(self.top / 'App')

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

    def test_a_script_that_sets_it_and_runs_xcodegen_is_the_way(self):
        lines = 'targets:', '  App:', '    settings:', '      PRODUCT_BUNDLE_IDENTIFIER: ${APP_BUNDLE_ID}'
        self.assertEqual(self.project_yml(*lines), '', 'it may be a setting of the Xcode project')
        script = self.file('repo/App/tools/make.sh', '#!/bin/bash\n# xcodegen generate, with our names\nexport APP_BUNDLE_ID="${APP_BUNDLE_ID:-com.example.app}"\n')
        self.assertEqual(self.project_yml(*lines), '', 'this one does not run XcodeGen')
        script.write_text(script.read_text() + 'command -v xcodegen >/dev/null || exit 1\n  xcodegen generate --quiet\n')
        said = '. Before that: project.yml takes APP_BUNDLE_ID from the environment, and nobody has set it. App/tools/make.sh sets it and runs XcodeGen: run that one instead'
        self.assertEqual(self.project_yml(*lines), said)
        self.assertEqual(self.project_yml('targets:', '  App:', '    sources:', '      - path: ${APP_BUNDLE_ID}/Classes'), said)
        with unittest.mock.patch.dict(os.environ, APP_BUNDLE_ID='a.b'):
            self.assertEqual(self.project_yml(*lines), '')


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
