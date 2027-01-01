"""Workspaces, and what CocoaPods writes: swb/workspace.py, swb/scripts.py, bin/keep-times and the commands of a Mac in swb/script-bin."""
import contextlib
import io
import os
import shutil
import sys
import time

import test_packages
from support import ROOT, Case, unittest
from test_project import FRAMEWORK, ProjectCase, phases

sys.path.insert(0, str(ROOT / 'swb'))
import packages                     # noqa: E402
import pbx                          # noqa: E402
import platforms                    # noqa: E402
import project                      # noqa: E402
import scripts                      # noqa: E402
import workspace                    # noqa: E402

LIBRARY = 'com.apple.product-type.library.static'


class Workspaces(ProjectCase):
    def workspace(self, *lines, name='App'):
        self.file('%s.xcworkspace/contents.xcworkspacedata' % name, '<?xml version="1.0" encoding="UTF-8"?>\n<Workspace version="1.0">%s</Workspace>' % ''.join(lines))
        return str(self.dir / (name + '.xcworkspace'))

    def convert(self, path):
        """({name: project}, {(project, name): target}, what was said)"""
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            objects, _ = project.convert(path, str(self.dir / 'packages'), str(self.dir / 'sdk'), str(self.dir / 'devroot'))
        by_signature = {one['signature']: one['contents'] for one in objects}
        projects = [by_signature[name] for name in objects[0]['contents']['projects']]
        return {one['projectName']: one for one in projects}, {(one['projectName'], target['name']): target for one in projects for target in map(by_signature.get, one['targets'])}, said.getvalue()

    def test_where_the_members_lie(self):
        path = self.workspace('<FileRef location="group:App.xcodeproj"/>', '<Group location="container:Libraries" name="Libraries"><FileRef location="group:One/One.xcodeproj"/>',
                              '<Group location="group:Deep"><FileRef location="group:Two.xcodeproj"/><FileRef location="container:Three.xcodeproj"/></Group></Group>', '<FileRef location="absolute:/x/Four.xcodeproj"/>')
        self.assertEqual([one.removeprefix(str(self.dir) + '/') for one in workspace.members(path)],
                         ['App.xcodeproj', 'Libraries/One/One.xcodeproj', 'Libraries/Deep/Two.xcodeproj', 'Three.xcodeproj', '/x/Four.xcodeproj'])

    def test_the_workspace_inside_of_a_project(self):
        own = self.project()
        self.file(own / 'project.xcworkspace/contents.xcworkspacedata', '<Workspace version="1.0"><FileRef location="self:"/></Workspace>')
        self.assertEqual(workspace.projects(str(own / 'project.xcworkspace')), [str(own)])

    def test_a_project_that_is_not_there_is_said_and_the_others_are_built(self):
        self.project()
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertEqual(workspace.projects(self.workspace('<FileRef location="group:Gone.xcodeproj"/>', '<FileRef location="group:App.xcodeproj"/>')), [str(self.dir / 'App.xcodeproj')])
        self.assertIn('Gone.xcodeproj, which is not there', said.getvalue())
        with self.assertRaisesRegex(pbx.NotAProject, 'holds no Xcode project'), contextlib.redirect_stderr(said):
            workspace.projects(self.workspace('<FileRef location="group:Gone.xcodeproj"/>'))
        for text in ('', '<Workspace>'):
            self.file('App.xcworkspace/contents.xcworkspacedata', text)
            with self.assertRaisesRegex(pbx.NotAProject, 'is no Xcode workspace'):
                workspace.members(str(self.dir / 'App.xcworkspace'))

    def test_all_projects_are_built_together(self):
        self.project()
        self.project({'T': {'name': 'Pods-App', 'productType': LIBRARY}}, name='Pods/Pods')
        projects, targets, _ = self.convert(self.workspace('<FileRef location="group:App.xcodeproj"/>', '<FileRef location="group:Pods/Pods.xcodeproj"/>'))
        self.assertEqual(list(projects), ['App', 'Pods'])
        self.assertEqual(list(targets), [('App', 'App'), ('Pods', 'Pods-App')])
        self.assertEqual(project.applications(str(self.dir / 'App.xcworkspace')), ['App'])

    def test_projects_with_the_same_identifiers(self):
        """They were made as copies of the first. Every identifier stands for one object, and each project's references still meet its own."""
        file = {'A': {'isa': 'PBXFileReference', 'path': 'a.m', 'sourceTree': '<group>'}, 'B': {'isa': 'PBXBuildFile', 'fileRef': 'A'}, 'S': {'isa': 'PBXSourcesBuildPhase', 'files': ['B']},
                'D': {'isa': 'PBXTargetDependency', 'target': 'U'}, 'U': {'isa': 'PBXNativeTarget', 'name': 'Kit', 'productType': FRAMEWORK, 'buildConfigurationList': 'TL'}}
        names = ('One', 'Two', 'Three')
        for name in names:
            self.project({**file, 'P': {'targets': ['T', 'U']}, 'T': {'name': name}}, target={'buildPhases': ['S'], 'dependencies': ['D'], 'name': name}, name=name, groups=['A'])
        projects, targets, _ = self.convert(self.workspace(*('<FileRef location="group:%s.xcodeproj"/>' % name for name in names)))
        self.assertEqual(targets['One', 'One']['guid'], 'T')
        each = [workspace.defined([projects[name], targets[name, name], targets[name, 'Kit']]) for name in names]
        self.assertEqual(len(set().union(*each)), sum(map(len, each)))
        for name in names:
            self.assertEqual(targets[name, name]['dependencies'][0]['guid'], targets[name, 'Kit']['guid'])
            self.assertIn(phases(targets[name, name])['sources']['buildFiles'][0]['fileReference'], workspace.defined(projects[name]['groupTree']))

    def test_the_packages_and_versions_of_the_workspace(self):
        self.project()
        self.file('Core/Package.swift')
        path = self.workspace('<FileRef location="group:App.xcodeproj"/>', '<FileRef location="group:Core"/>', '<FileRef location="group:notes"/>')
        self.file(self.dir / 'App.xcworkspace' / workspace.LOCK, 'the workspace')
        self.file('App.xcodeproj/' + packages.LOCK, 'the project')
        asked = []
        with unittest.mock.patch.object(packages, 'resolve', lambda projects, work, sdk, devroot, lock, triple, locked: asked.append((packages.asked_for(projects)[0], lock, triple)) or ([], {})):
            self.convert(path)
            project.convert(str(self.dir / 'App.xcodeproj'), 'w', 's', 'd', platform=platforms.IPHONE)
        self.assertEqual(asked[0], ({'core': ('.package(path: "%s")' % (self.dir / 'Core'), str(self.dir / 'Core'))}, b'the workspace', 'arm64-apple-ios-simulator'))
        self.assertEqual(asked[1], ({}, b'the project', 'arm64-apple-ios'))

    def test_the_packages_are_asked_for_again_when_the_workspace_has_other_versions(self):
        self.project({'P': {'packageReferences': ['A']}, 'A': test_packages.AskedFor.REMOTE})
        path, asked = self.workspace('<FileRef location="group:App.xcodeproj"/>'), test_packages.versions(self)
        for lock, times in (('1', 1), ('1', 1), ('2', 2)):
            self.file(path + '/' + workspace.LOCK, lock)
            self.convert(path)
            self.assertEqual((len(asked), asked[-1]), (times, lock))


class PackageProducts(ProjectCase):
    def linked(self, kind, phase=None):
        one = project.Converter(str(self.project({
            'T': {'productType': kind, 'packageProductDependencies': ['D1', 'D2', 'D3'], 'buildPhases': ['F'] if phase is not None else []},
            'F': {'isa': 'PBXFrameworksBuildPhase', 'files': phase or []}, 'B': {'isa': 'PBXBuildFile', 'productRef': 'D2'},
            **{'D%d' % number: {'isa': 'XCSwiftPackageProductDependency', 'productName': name} for number, name in enumerate(('One', 'Two', 'Three'), 1)}})))
        target = {each['type']: each for each in one.objects(one.tree(), {'One': 'P:1', 'Two': 'P:2', 'Three': 'P:3'})}['target']['contents']
        self.assertEqual([each['guid'] for each in target['dependencies']], ['P:1', 'P:2', 'P:3'])
        return [each['targetReference'] for each in phases(target)['frameworks']['buildFiles']]

    def test_a_product_that_is_only_a_dependency_is_linked(self):
        self.assertEqual(self.linked(LIBRARY), ['P:3', 'P:2', 'P:1'])
        self.assertEqual(self.linked(project.APPLICATION, ['B']), ['P:2', 'P:3', 'P:1'])


class Scripts(ProjectCase):
    def test_a_phase_that_is_one_script(self):
        self.assertEqual(scripts.for_linux('"${PODS_ROOT}/Pods-App/Pods-App-frameworks.sh"\n', '[CP] Embed Pods Frameworks'), 'sh "${PODS_ROOT}/Pods-App/Pods-App-frameworks.sh"\n')
        self.assertEqual(scripts.for_linux('"${A}/a.sh" && "${A}/b.sh"', 'x'), '"${A}/a.sh" && "${A}/b.sh"')

    def test_a_linter_that_a_pod_brings_for_a_mac(self):
        for text in ('"${PODS_ROOT}/SwiftLint/swiftlint" --fix\n', 'if [ -x "$PODS_ROOT/SwiftLint/swiftlint" ]; then "$PODS_ROOT/SwiftLint/swiftlint"; fi; mac-linter\n',
                     './Pods/SwiftFormat/CommandLineTool/swiftformat "$SRCROOT"\n', 'cd "$SRCROOT" && Pods/SwiftLint/swiftlint lint\n', '"${SRCROOT}/ios/Pods/SwiftLint/swiftlint"\n'):
            with self.subTest(text):
                made = scripts.for_linux(text, 'Lint')
                self.assertNotIn('Pods', made.replace('SRCROOT', ''))
                self.assertIn('did nothing here', self.run_tool('bash', '-c', made, env={'PATH': '%s:%s' % (ROOT / 'swb/bin', os.environ['PATH']), 'SRCROOT': str(self.dir)}).stdout)
        for text in ('swiftlint', '"${PODS_ROOT}/SwiftGen/bin/swiftgen"', 'MyPods/SwiftLint/swiftlint'):
            self.assertEqual(scripts.for_linux(text, 'x'), text)

    def test_a_phase_that_sends_symbols_to_crashlytics(self):
        for text in ('"${PODS_ROOT}/FirebaseCrashlytics/run"\n', '"${BUILD_DIR%/Build/*}/SourcePackages/checkouts/firebase-ios-sdk/Crashlytics/run"\n', '"${PODS_ROOT}/Fabric/run" 0a1b 2c3d\n',
                     './Fabric.framework/run 0a1b 2c3d\n', 'if [ "$CONFIGURATION" != "x" ]; then\n  $PODS_ROOT/FirebaseCrashlytics/upload-symbols -gsp "$SRCROOT/a.plist" -p ios "$DSYM"\nfi\n',
                     'PATH="$PATH:$HOME/.pub-cache/bin"\nflutterfire upload-crashlytics-symbols --upload-symbols-script-path="$PODS_ROOT/FirebaseCrashlytics/upload-symbols" --platform=ios\n'):
            with self.subTest(text):
                made = scripts.for_linux(text, 'Upload')
                self.assertIn('did nothing here', self.run_tool('bash', '-c', made, env={'PATH': '%s:%s' % (ROOT / 'swb/bin', os.environ['PATH']), 'SRCROOT': str(self.dir)}).stdout)
        for text in ('"$SRCROOT/Crashlytics/run-all"', 'echo Crashlytics', 'flutterfire bundle-service-file --platform=ios', '"$SRCROOT/MyCrashlytics/run"', 'run'):
            self.assertEqual(scripts.for_linux(text, 'x'), text)

    def test_the_command_sh(self):
        for text, wanted in (
                ('/bin/cp -R -X a b', 'cp -R -X a b'), ('echo /bin/cp', 'echo /bin/cp'),
                *((text, text) for text in ('cp() {\n  /bin/cp "$@"\n}', 'function cp {\n  /bin/cp -f "$@"\n}')),              # it would call itself
                ('/bin/sh x.sh', 'sh x.sh'), ('  A=1 /bin/sh x.sh; /bin/sh y', '  A=1 sh x.sh; sh y'), ('if /bin/sh x; then /bin/sh y; fi', 'if sh x; then sh y; fi'), ('a=$(/bin/sh x)', 'a=$(sh x)'),
                ('/bin/sh "`"$NODE" -p "a + \'/x.sh\'"`" b', 'sh "`"$NODE" -p "a + \'/x.sh\'"`" b'), ('ls | /bin/sh', 'ls | sh'),
                # not the command
                ('echo /bin/sh', 'echo /bin/sh'), ('echo "; /bin/sh x"', 'echo "; /bin/sh x"'), ("x '\n/bin/sh' y", "x '\nsh' y"), ('# /bin/sh x', '# /bin/sh x'), ('SHELL=/bin/sh', 'SHELL=/bin/sh'),
                ('/bin/shx y', '/bin/shx y'), ('cat > a <<-\'E\' > b\n/bin/sh x\n\tE\n/bin/sh y', 'cat > a <<-\'E\' > b\n/bin/sh x\n\tE\nsh y'),
                ('cat <<<word\n/bin/sh x', 'cat <<<word\nsh x'),
                ('cat <<A <<B\n/bin/sh 1\nA\n/bin/sh 2\nB\n/bin/sh 3', 'cat <<A <<B\n/bin/sh 1\nA\n/bin/sh 2\nB\nsh 3')):
            with self.subTest(text):
                self.assertEqual(scripts.plain_sh(text), wanted)

    def test_the_shell_of_a_phase(self):
        for shell, runs, text in (('/bin/sh', 'mac-sh', 'sh x'), ('/bin/sh -l', 'mac-sh -l', 'sh x'), ('/bin/bash', 'bash', 'sh x'), ('/usr/bin/python3', 'python3', '/bin/sh x')):
            with self.subTest(shell):
                one = self.phase({'isa': 'PBXShellScriptBuildPhase', 'shellPath': shell, 'shellScript': '/bin/sh x'})
                self.assertEqual((one['shellPath'].rpartition('/')[2], one['scriptContents']), (runs, text))

    def test_sources_that_a_phase_writes_again_keep_their_times(self):
        kit = self.kit()
        made = self.file('App/ios/build/generated/ios/a.h', 'a')
        other = self.file('App/ios/build/generated/ios/b.h', 'b')
        for path in (made, other):
            os.utime(path, (1000, 1000))
        text = scripts.for_linux('printf a > "$PODS_ROOT/../build/generated/ios/a.h"\nprintf c > "$PODS_ROOT/../build/generated/ios/b.h"\nfalse\n', '[CP-User] Generate Specs')
        env = {'PODS_ROOT': str(self.dir / 'App/ios/Pods'), 'PATH': '%s:%s' % (kit / 'swb/bin', os.environ['PATH'])}
        (self.dir / 'App/ios/Pods').mkdir()
        self.run_tool(kit / 'swb/bin/mac-sh', '-c', text, env=env, code=1)          # the status is the script's own
        self.assertEqual(made.stat().st_mtime, 1000)
        self.assertGreater(other.stat().st_mtime, time.time() - 100)
        self.assertEqual(other.read_text(), 'c')


    def test_a_stamp_has_the_time_at_which_it_was_written(self):
        """A phase that waits for the stamp runs only when its time is new, and what it copies is named nowhere."""
        text = 'cp words "$DERIVED_FILE_DIR/words"; touch "$SCRIPT_OUTPUT_FILE_0"\n'
        self.assertEqual(self.phase({'isa': 'PBXShellScriptBuildPhase', 'name': 'Words', 'shellScript': text, 'outputPaths': ['$(DERIVED_FILE_DIR)/words.stamp']})['scriptContents'], text)

    def test_the_module_map_that_cocoapods_writes_again(self):
        """CocoaPods' phase in a pod with Swift lays a module map there and then writes behind it."""
        one = self.phase({'isa': 'PBXShellScriptBuildPhase', 'name': 'Copy generated compatibility header', 'shellScript': 'cp a "$TO/a.modulemap"; echo more >> "$TO/a.modulemap"; echo $RANDOM$RANDOM > "$TO/other"; [ -z "$ENDS" ]\n',
                          'outputPaths': ['$(TO)/a.modulemap', '$(TO)/other']})
        self.file('a', 'module a {}\n')
        made, other, kit = self.dir / 'to/a.modulemap', self.dir / 'to/other', self.kit()
        made.parent.mkdir()
        env = {'TO': str(made.parent), 'SCRIPT_OUTPUT_FILE_COUNT': '2', 'SCRIPT_OUTPUT_FILE_0': str(made), 'SCRIPT_OUTPUT_FILE_1': str(other), 'TMPDIR': str(self.dir / 'temporary'), 'ENDS': '',
               'PATH': '%s:%s' % (kit / 'swb/bin', os.environ['PATH'])}
        (self.dir / 'temporary').mkdir()
        def phase(ends='', **more):
            return self.run_tool(kit / 'swb/bin/mac-sh', '-c', one['scriptContents'], env={**env, 'ENDS': ends, **more}, cwd=self.dir, code=1 if ends else 0)
        self.assertNotIn('keep-times', phase(PATH=os.environ['PATH']).stderr)      # nothing is there yet, so nobody is asked
        for ends in ('', 'badly'):
            os.utime(made, (1000, 1000))
            os.utime(other, (1000, 1000))
            phase(ends)
            self.assertEqual((made.read_text(), made.stat().st_mtime), ('module a {}\nmore\n', 1000))
            self.assertGreater(other.stat().st_mtime, 1000)
        self.file('a', 'module b {}\n')
        phase()
        self.assertGreater(made.stat().st_mtime, 1000)
        self.assertEqual(os.listdir(self.dir / 'temporary'), [])

    def test_the_framework_that_expo_builds_in_its_package_outlives_an_install(self):
        """`yarn add` puts the package back as it came. A stand-in for Expo's script builds when the sum beside the framework is another one, and stops badly when the source says so."""
        kit, package = self.kit(), self.dir / 'node_modules/expo-modules-jsi/apple'
        made = package / 'Products/ExpoModulesJSI.xcframework/ios-simulator'
        source = self.file(package / 'source', 'one')
        self.file(package / 'scripts/build-xcframework.sh', """cd "$PODS_TARGET_SRCROOT"; slice=Products/ExpoModulesJSI.xcframework/ios-simulator
            [ "$(cat $slice/.build-hash 2>/dev/null)" = "$(cat source)" ] && exit
            rm -rf $slice; mkdir -p $slice/A.framework/Headers; cp source "$slice/A.framework/Headers/a file.h"; ln -s Headers $slice/A.framework/link; [ "$(cat source)" != bad ] || exit 3; cp source $slice/.build-hash""")
        phase = self.phase({'isa': 'PBXShellScriptBuildPhase', 'name': '[CP-User] Build ExpoModulesJSI xcframework', 'shellScript': '"${PODS_TARGET_SRCROOT}/scripts/build-xcframework.sh"'})['scriptContents']
        env = {'PODS_TARGET_SRCROOT': str(package), 'TARGET_TEMP_DIR': str(self.dir / 'build of a pod'), 'PATH': '%s:%s' % (kit / 'swb/bin', os.environ['PATH'])}

        def build(code=0):
            self.assertEqual(self.run_tool(kit / 'swb/bin/mac-sh', '-c', phase, env=env, code=code).stderr, '')
            return (made / 'A.framework/Headers/a file.h').read_text()
        self.assertEqual(build(), 'one')
        header, kept = made / 'A.framework/Headers/a file.h', self.dir / 'build of a pod/kept-framework/ios-simulator/A.framework/Headers/a file.h'
        os.utime(kept, (1000, 1000))
        for stub in False, True:
            shutil.rmtree(package / 'Products')
            if stub:                                            # what `pod install` lays there when it finds nothing
                self.file(made / '.build-hash'), self.file(made / 'A.framework/A')
            self.assertEqual(build(), 'one')
            self.assertEqual((header.stat().st_mtime, os.readlink(made / 'A.framework/link'), os.listdir(made.parent)), (1000, 'Headers', ['ios-simulator']), 'it was built again')
        source.write_text('two')
        self.assertEqual(build(), 'two')
        os.utime(kept, (2000, 2000))
        shutil.rmtree(package / 'Products')
        self.assertEqual((build(), header.stat().st_mtime), ('two', 2000), 'the newer one is not the one that is kept')
        shutil.rmtree(package / 'Products')
        source.write_text('three')
        self.assertEqual(build(), 'three', 'the kept one is old')
        source.write_text('bad')
        build(3)
        source.write_text('three')
        self.assertEqual((build(), (made / '.build-hash').read_text()), ('three', 'three'), 'half of one is never kept')


class CommandsOfAMac(Case):
    def test_cp(self):
        tool = ROOT / 'swb/script-bin/cp'
        self.file('from/a')
        (self.dir / 'to').mkdir()
        self.run_tool(tool, '-R', '-X', 'from/', 'to', cwd=self.dir)
        self.assertEqual(sorted(os.listdir(self.dir / 'to')), ['a'])
        self.run_tool(tool, '-RX', 'from', 'to', cwd=self.dir)
        self.assertEqual(sorted(os.listdir(self.dir / 'to')), ['a', 'from'])
        self.assertIn('nothing', self.run_tool(tool, 'nothing', 'to', cwd=self.dir, code=1).stderr)

    def test_cp_by_its_path_in_a_file_of_bash(self):
        """as script_phases.sh of React Native 0.81 has it"""
        self.file('from/a')
        script = self.file('phase.sh', '#!/bin/bash\nmkdir to && /bin/cp -R -X from/. to || exit 1\n')
        env = {'BASH_ENV': str(ROOT / 'swb/pods/mac.bash'), 'PATH': '%s:%s' % (ROOT / 'swb/script-bin', os.environ['PATH'])}
        self.run_tool('bash', script, cwd=self.dir, env=env)
        self.assertEqual(os.listdir(self.dir / 'to'), ['a'])
        wraps = self.file('wraps.sh', 'cp() {\n  /bin/cp "$@"\n}\ncp from/a b\n')          # a cp of the script's own
        self.run_tool('bash', wraps, cwd=self.dir, env=env)
        self.assertTrue((self.dir / 'b').is_file())

    def test_a_mac_program_by_its_path_in_a_file_that_a_phase_runs(self):
        """A phase that is only the path of a script goes to `sh`, as `sh FILE` does. Its echo and its errors stay those of a Mac's sh"""
        env = {'BASH_ENV': str(ROOT / 'swb/pods/mac.bash'), 'PATH': '%s:%s' % (ROOT / 'swb/bin', os.environ['PATH'])}
        for first, said in (('#!/bin/sh', 'a\nb'), ('#!/usr/bin/env bash', 'a\\nb'), ('set -u', 'a\nb')):
            with self.subTest(first):
                info = self.file('Info.plist', '<plist version="1.0"><dict><key>One</key><string>1</string></dict></plist>')
                script = self.file('stamp.sh', first + '\nset -e\necho "a\\nb"\n/usr/libexec/PlistBuddy -c "Set :One $1" Info.plist\n')
                self.assertEqual(self.run_tool(ROOT / 'swb/bin/mac-sh', script, '2', cwd=self.dir, env=env).stdout, said + '\n')
                self.assertIn('<string>2</string>', info.read_text())
        self.assertEqual(self.run_tool(ROOT / 'swb/bin/mac-sh', self.file('ends.sh', 'set -e\na=$(false; echo on)\necho "$a"\n'), cwd=self.dir, env=env, code=1).stdout, '')

    def test_cut(self):
        for words, wanted in ((['-d', '-', '-f', '1', '-f', '3'], 'a-c'), (['-d-', '-f1', '-f3'], 'a-c'), (['-d', '-', '-f', '2'], 'b'), (['-c', '1-3'], 'a-b')):
            self.file('x', 'a-b-c\n')
            with self.subTest(words):
                self.assertEqual(self.run_tool(ROOT / 'swb/script-bin/cut', *words, self.dir / 'x').stdout, wanted + '\n')

    def test_lipo_takes_processors_out(self):
        """LLVM's lipo is a stand-in here, and a file is the list of its processors."""
        kit = self.kit()
        self.stand_in(kit / 'llvm23/bin/llvm-lipo', """
words = sys.argv[1:]
if '-archs' in words: print(open(words[0]).read())
elif '-thin' in words: open(words[4], 'w').write(words[2] if words[2] in open(words[0]).read().split() else sys.exit(1))
elif '-create' in words: open(words[-1], 'w').write(' '.join(open(one).read() for one in words[1:-2]))""")
        for gone, left in (('x86_64', 'arm64 arm64e'), ('arm64e x86_64', 'arm64')):
            path = self.file('App.app/Frameworks/One', 'x86_64 arm64 arm64e')
            self.run_tool(kit / 'swb/bin/lipo', *(word for one in gone.split() for word in ('-remove', one)), '-output', path, path)
            self.assertEqual((path.read_text(), os.listdir(path.parent)), (left, ['One']))
        for gone in ('arm64', 'x86_64'):                        # nothing would be left; it is not there
            self.assertIn('lipo: error', self.run_tool(kit / 'swb/bin/lipo', '-remove', gone, path, '-output', path, code=1).stderr)
        self.assertEqual(path.read_text(), 'arm64')
        self.run_tool(kit / 'swb/bin/lipo', '-info', path)
        self.assertEqual(self.said(kit / 'llvm23/bin/llvm-lipo')[-1], ['-info', str(path)])

    def test_make_and_sh(self):
        kit = self.kit()
        self.file('Makefile', 'all:\n\t@set -o pipefail; cat <<< "x"\n')
        self.assertEqual(self.run_tool(kit / 'swb/script-bin/make', '-s', cwd=self.dir).stdout, 'x\n')
        self.assertEqual(self.run_tool(kit / 'swb/script-bin/sh', '-c', 'a=(1 2); echo "${a[1]}\\t"').stdout, '2\t\n')

    def test_command_and_type_as_programs(self):
        kit = self.kit()
        self.assertEqual(self.run_tool(kit / 'swb/script-bin/command', '-v', 'sh', env={'PATH': '/usr/bin:/bin'}).stdout, '/usr/bin/sh\n')
        self.assertEqual(self.run_tool(kit / 'swb/script-bin/command', '-v', 'no-such-program', code=1).stdout, '')
        self.assertIn('sh is /usr/bin/sh', self.run_tool(kit / 'swb/script-bin/type', '-a', 'sh', env={'PATH': '/usr/bin:/bin'}).stdout)

    def test_xcodebuild_says_its_version(self):
        kit = self.kit()
        self.file(kit / 'sdks.txt', '27.2=2720:27B52\n27.3=2730:27C47\n')
        self.assertEqual(self.run_tool(kit / 'swb/bin/xcodebuild', '-version').stdout, 'Xcode 27.3\nBuild version 27C47\n')

    def test_xcodebuild_says_where_the_sdk_is(self):
        """In both orders: CMake's files for iOS ask for the path in one and for the version in the other"""
        kit = self.kit()
        def ask(*words, code=0): return self.run_tool(kit / 'swb/bin/xcodebuild', *words, code=code)
        path = ask('-version', '-sdk', 'iphonesimulator', 'Path').stdout.strip()
        self.assertEqual(path, os.path.realpath(self.run_tool(kit / 'swb/bin/xcrun', '--show-sdk-path').stdout.strip()))
        self.assertEqual(ask('-sdk', path, '-version', 'SDKVersion').stdout, '27.3\n')
        self.assertIn('cannot be located', ask('-version', '-sdk', 'iphoneos', 'Path', code=1).stderr)
        self.assertIn('Path, PlatformPath', ask('-version', '-sdk', 'iphonesimulator', 'Colour', code=64).stderr)

    def test_simctl_is_frostline(self):
        kit = self.kit()
        phone = self.stand_in(self.dir / 'bin/frostline')
        env = {'PATH': '%s:/usr/bin:/bin' % phone.parent}
        for words, asked in ((['list', 'devices'], ['list', 'devices']), (['runtime', 'match', 'list', '-j'], ['runtime', 'match', 'list', '-j', '--sdk-version', '27.3']), (['runtime', '-h'], ['runtime', '-h'])):
            self.run_tool(kit / 'swb/bin/xcrun', 'simctl', *words, env=env)
            self.assertEqual(self.said(phone)[-1], ['simctl', *asked], 'only these tools know which SDK they build with')
        phone.unlink()
        self.assertIn('Frostline is not installed', self.run_tool(kit / 'swb/bin/xcrun', 'simctl', 'list', env=env, code=72).stderr)

    def test_the_folder_for_the_path(self):
        """A tool that knows nothing of flb calls xcodebuild and xcrun by their names"""
        kit = self.kit()
        flb = self.stand_in(kit / 'bin/flb')
        env = {'PATH': '%s:/usr/bin:/bin' % (kit / 'swb/on-path')}
        self.run_tool('/bin/sh', '-c', 'xcodebuild -scheme "My App" test; xcrun xcodebuild -version', env=env)
        self.assertEqual(self.said(flb), [['xcodebuild', '-scheme', 'My App', 'test'], ['xcodebuild', '-version']])
        self.assertEqual(self.run_tool('/bin/sh', '-c', 'xcrun --show-sdk-version', env=env).stdout, '27.3\n')
        self.assertEqual(self.run_tool('/bin/sh', '-c', 'xcrun xcresulttool version', env=env).stdout.split()[:3], ['xcresulttool', 'version', '23021'])

    @unittest.skipUnless(shutil.which('ruby'), 'no Ruby here')
    def test_a_ruby_tool_whose_line_needs_bash(self):
        """fastlane's line begins with `set -o pipefail`, which the sh of Ubuntu does not know"""
        script = self.file('a.rb', """line = 'set -o pipefail; echo "$A"; false | cat'
PTY.spawn({'A' => 'x y'}, line) { |out, _, pid| puts out.gets; puts Process.wait2(pid)[1].exitstatus }
Open3.popen2e(line, chdir: '/') { |_, out, done| out.read; puts done.value.exitstatus }
PTY.spawn('echo', 'set -o pipefail') { |out, _, _| puts out.gets }
PTY.spawn('echo $0') { |out, _, _| puts out.gets }
""")
        done = self.run_tool('ruby', script, env={'RUBYOPT': '-r%s' % (self.kit() / 'swb/on-path/bash.rb')})
        self.assertEqual(done.stdout.replace('\r', '').splitlines(), ['x y', '1', '1', 'set -o pipefail', 'sh'], 'the status of the first in the pipe, and no other line changes')

    def test_xcodebuild_says_what_a_project_holds(self):
        """line by line as Xcode prints it: Flutter's tool reads this"""
        kit, project_file = self.kit(), self.file('app/One.xcodeproj/project.pbxproj', """// !$*UTF8*$!
{ archiveVersion = 1; objectVersion = 56; rootObject = P; objects = {
  P = { isa = PBXProject; buildConfigurationList = L; mainGroup = G; targets = (A, B); };
  G = { isa = PBXGroup; children = (); sourceTree = "<group>"; };
  A = { isa = PBXNativeTarget; name = One; buildConfigurationList = L; productType = "com.apple.product-type.application"; };
  B = { isa = PBXAggregateTarget; name = Two; buildConfigurationList = L; };
  L = { isa = XCConfigurationList; buildConfigurations = (D, R); defaultConfigurationName = Debug; };
  D = { isa = XCBuildConfiguration; name = Debug; buildSettings = { }; };
  R = { isa = XCBuildConfiguration; name = Release; buildSettings = { }; };
}; }""")

        def ask(*words, code=0, cwd=self.dir / 'app'):
            return self.run_tool(kit / 'swb/bin/xcodebuild', *words, cwd=cwd, code=code)
        text = """Information about project "One":
    Targets:
        One
        Two

    Build Configurations:
        Debug
        Release

    If no build configuration is specified and -scheme is not passed then "Debug" is used.

    Schemes:
        %s
"""
        self.assertEqual(ask('-list').stdout.rstrip('\n') + '\n', text % 'One\n        Two')
        self.file('app/One.xcodeproj/xcshareddata/xcschemes/Shared.xcscheme')
        self.assertEqual(ask('-list', '-project', 'app/One.xcodeproj', '-clonedSourcePackagesDirPath', 'x', '-skipPackageUpdates', cwd=self.dir).stdout.rstrip('\n') + '\n', text % 'Shared')
        self.assertEqual(ask('-resolvePackageDependencies', '-skipPackageUpdates').stdout, '')
        self.assertIn('Two.xcodeproj does not exist', ask('-list', '-project', 'Two.xcodeproj', code=66).stderr)            # Flutter reads the status 66 as "no project"
        self.assertIn('holds 0 projects', ask('-list', cwd=self.dir, code=66).stderr)
        self.assertIn('-workspace', ask('-list', '-workspace', 'x', code=65).stderr)
        project_file.write_text('no project')
        self.assertIn('cannot be read', ask('-list', code=65).stderr)

    def test_xcodebuild_builds_a_product_of_a_package(self):
        kit, words = self.kit(), ['build', '-scheme', 'JSI', '-sdk', 'iphonesimulator', '-destination', 'generic/platform=iOS Simulator', '-configuration', 'Debug', '-quiet']
        shutil.copy(ROOT / 'flb', kit / 'bin/flb')
        bkit = self.stand_in(kit / 'bin/bkit', "import os; os.makedirs(sys.argv[4] + '/dd/Build/Products/x'); os.makedirs(sys.argv[4] + '/dd/Build/Intermediates.noindex')")
        self.file('package/Package.swift', 'swiftSettings: [.interoperabilityMode(.Cxx)]')
        def call(*more, code=0): return self.run_tool(kit / 'swb/bin/xcodebuild', *words, *more, cwd=self.dir / 'package', code=code).stderr
        call('-derivedDataPath', self.dir / 'data', 'BUILD_LIBRARY_FOR_DISTRIBUTION=YES', 'OTHER_LDFLAGS=$(inherited) -Xlinker "a b"')
        command, project_file, target, work, config, *settings = self.said(bkit)[0]
        self.assertEqual((command, target, config, settings), ('swb', 'UsesPackage', 'Debug', [
            'BUILD_LIBRARY_FOR_DISTRIBUTION=YES', 'OTHER_LDFLAGS=$(inherited) -Xlinker "a b"', 'OTHER_SWIFT_FLAGS=$(inherited) -enable-experimental-feature AssumeResilientCxxTypes']))
        self.assertTrue((self.dir / 'data/Build/Products/x').is_dir())
        one = project.Converter(project_file)
        found, uses = packages.asked_for([one])
        self.assertEqual((list(found), uses, found['package'][1]), (['package'], {('JSI', 'package')}, str(self.dir / 'package')))
        self.assertEqual([each[1] for each in one.p.targets()], ['UsesPackage'])
        self.assertEqual(one.configurations(one.p.root)[0]['name'], 'Debug')
        # with folders of the caller's own nothing is laid beside them
        shutil.rmtree(self.dir / 'data')
        call('-derivedDataPath', self.dir / 'data', 'SYMROOT=/a', 'OBJROOT=/b')
        self.assertFalse((self.dir / 'data/Build').exists())
        for more in (['archive'], ['-project', 'x'], ['-destination', 'generic/platform=iOS'], ['-sdk', 'iphoneos'], ['-sdk', 'macosx']):
            with self.subTest(more):
                self.assertIn('error: xcodebuild: ', call(*more, code=65))
        self.stand_in(bkit, 'print("a.swift:1:1: error: no such thing"); sys.exit(1)')
        self.assertIn('no such thing', call(code=65))
        # for a real iPhone, as Expo asks for it in a build for one
        words = [*words[:3], '-sdk', 'iphoneos', '-destination', 'generic/platform=iOS']
        self.assertIn('that SDK is not on this machine; setup.sh takes it', call(code=65))
        (kit / 'sdk/iphone').symlink_to(self.sdk('iPhoneOS.sdk', 'iPhoneOS').parent.parent.parent)
        (kit / 'sdk/iphone/SDK').symlink_to(self.sdk('iPhoneOS.sdk', 'iPhoneOS'))
        self.stand_in(bkit, "import os; os.makedirs(sys.argv[4] + '/dd/Build/Products/x', exist_ok=True); os.makedirs(sys.argv[4] + '/dd/Build/Intermediates.noindex', exist_ok=True); print(os.environ['BKIT_SDK'], file=open(sys.argv[0] + '.sdk', 'w'))")
        call('-derivedDataPath', self.dir / 'other')
        with open(str(bkit) + '.sdk') as said:
            self.assertEqual(said.read().strip(), str(kit / 'sdk/iphone/SDK'))
        self.assertIn('in the folder of that package', self.run_tool(kit / 'swb/bin/xcodebuild', *words, code=65, cwd=self.dir).stderr)


if __name__ == '__main__':
    unittest.main()
