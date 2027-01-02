"""swb/xcproj.py: a project in the newer format of Xcode 27, project.xcproj. The example counter is there twice, in both formats, and has to come out the same: the
newer file is what `xcodebuild -convert-project xcproj` of Xcode 27.3 made of the older one."""
import contextlib
import io
import json
import shutil
import sys

from support import ROOT, Case, load, unittest
from test_project import ProjectCase

sys.path.insert(0, str(ROOT / 'swb'))
import pbx                          # noqa: E402    imported and not loaded: a second copy has an error class of its own, and the other tests would not know it
import xcproj                       # noqa: E402

converter = load('swb/project.py')


def without_identifiers(objects):
    """What swift-build reads of a project, with every identifier replaced by the name of what it stands for"""
    project = next(one['contents'] for one in objects if one['type'] == 'project')
    targets = [one['contents'] for one in objects if one['type'] == 'target']
    names, waiting = {one['guid']: 'target ' + one['name'] for one in targets}, [project['groupTree']]
    while waiting:
        one = waiting.pop()
        names[one['guid']] = 'file %s %s' % (one.get('sourceTree'), one.get('path') or one.get('name'))
        waiting += one.get('children', [])

    def configurations(owner):
        return {one['name']: (one['buildSettings'], names.get(one.get('baseConfigurationFileReference'))) for one in owner['buildConfigurations']}

    def phase(one):
        files = sorted((names.get(file.get('fileReference') or file.get('targetReference'), str(file.get('targetReference'))), {key: value for key, value in file.items() if 'uid' not in key and 'Reference' not in key})
                       for file in one['buildFiles'])
        return {**{key: value for key, value in one.items() if key not in ('guid', 'buildFiles', 'originalObjectID')}, 'files': files}
    return {'project': {**{key: project[key] for key in ('projectDirectory', 'projectName', 'defaultConfigurationName', 'developmentRegion')}, 'regions': sorted(project['knownRegions'])},
            'settings': configurations(project), 'files': sorted(names.values()),
            'targets': {one['name']: {'settings': configurations(one), 'phases': [phase(each) for each in one['buildPhases']], 'needs': [each['name'] for each in one['dependencies']],
                                      'makes': one['productReference']['name'], 'kind': one['productTypeIdentifier'], 'language': one.get('predominantSourceCodeLanguage')} for one in targets}}


class Groups(ProjectCase):
    def test_a_file_that_stands_in_several_groups(self):
        objects = {'Z': {'isa': 'PBXGroup', 'path': 'watch', 'sourceTree': '<group>', 'children': ['F']}, 'A': {'isa': 'PBXGroup', 'path': 'app', 'sourceTree': '<group>', 'children': ['F', 'F', 'E']},
                   'E': {'isa': 'PBXFileReference', 'path': 'b.txt', 'sourceTree': '<group>'}, 'F': {'isa': 'PBXFileReference', 'name': 'Info.plist', 'path': 'Info.plist', 'sourceTree': '<group>'},
                   '0': {'isa': 'PBXGroup', 'path': 'no group holds this one', 'sourceTree': '<group>', 'children': ['F']}}
        for groups, where in ((['A', 'Z'], 'app'), (['Z', 'A'], 'watch')):
            tree, _, said = self.converted(objects, groups=groups)
            self.assertEqual([one['path'] for one in tree['groupTree']['children'] if 'F' in [each['guid'] for each in one['children']]], [where], 'the engine takes each name once')
            self.assertEqual(sum(len(one['children']) for one in tree['groupTree']['children']), 2)
            self.assertEqual(pbx.Project(str(self.dir / 'App.xcodeproj')).path_of('F'), str(self.dir / where / 'Info.plist'), 'the same place as in the tree')
            self.assertEqual(said.count('Info.plist'), 1, said)


class TheSameProject(Case):
    def test_counter_in_both_formats(self):
        shutil.copytree(ROOT / 'examples/counter', self.dir / 'counter')
        path = self.dir / 'counter/Counter.xcodeproj'
        old = without_identifiers(self.objects(path))
        (path / 'project.pbxproj').unlink()
        shutil.copy(ROOT / 'tests/counter/project.xcproj', path)
        new = without_identifiers(self.objects(path))
        self.maxDiff = None
        self.assertEqual(set(old['targets']), {'Counter', 'Steps'})
        self.assertEqual({name for each in old['targets']['Counter']['phases'] for name, _ in each['files']} & {'target Steps', 'PACKAGE-PRODUCT:Tally', 'file <group> ContentView.swift'},
                         {'target Steps', 'PACKAGE-PRODUCT:Tally', 'file <group> ContentView.swift'})
        self.assertEqual(new, old)

    def test_counter_put_back_into_the_older_format(self):
        path = self.dir / 'counter/Counter.xcodeproj'
        shutil.copytree(ROOT / 'examples/counter', self.dir / 'counter')
        (path / 'project.pbxproj').unlink()
        shutil.copy(ROOT / 'tests/counter/project.xcproj', path)
        newer, text = self.objects(path), pbx.older(path / 'project.xcproj')
        (path / 'project.xcproj').unlink()
        (path / 'project.pbxproj').write_text(text)
        self.assertEqual(self.objects(path), newer)
        self.assertRegex(text, r'\tobjectVersion = 77;\n(?s:.*)dstSubfolderSpec = 10;', 'CocoaPods 1.16.2 knows no newer version, and no dstSubfolder')

    def objects(self, path):
        one = converter.Converter(str(path))
        return one.objects(one.tree(), {'Tally': 'PACKAGE-PRODUCT:Tally'})


class Reading(Case):
    def project(self, **what):
        path = self.dir / 'App.xcodeproj'
        self.file(path / 'project.xcproj', json.dumps(what))
        return path

    def read(self, **what):
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            one = pbx.Project(str(self.project(**what)))
        self.said_there = said.getvalue()
        return one

    def named(self, one, isa, **facts):
        return next(value for value in one.o.values() if value['isa'] == isa and all(value.get(key) == fact for key, fact in facts.items()))

    def test_json_as_a_person_writes_it(self):
        """Xcode reads JSON5: comments, a comma before a bracket, names without quotes, strings in single ones"""
        self.assertEqual(xcproj.json_load('{ "a": [ "x,]", 1, ], "b": { "c": "}", }, "q": "say \\"hi\\", ]" , }'), {'a': ['x,]', 1], 'b': {'c': '}'}, 'q': 'say "hi", ]'})
        self.assertEqual(xcproj.json_load('// first {\n{ a: "https://example.com/*b*/", /* one\ntwo */ \'it\\\'s "so"\': [true, null, /* last */ ], // end }\n}'), {'a': 'https://example.com/*b*/', 'it\'s "so"': [True, None]})
        for text, said in (('{\n"a": 1,\n/* open', 'line 3: '), ('{\n"a": "open', "line 2: "), ('{// one\n/* two\n*/ "a" 1}', 'line 3 ')):
            with self.subTest(text), self.assertRaisesRegex(ValueError, said):
                xcproj.json_load(text)

    def test_files_and_groups(self):
        one = self.read(targets=[{'name': 'App', 'product-type': 'application', 'build-phases': ['compile-sources', 'resources']}], files=[
            {'kind': 'group', 'path': 'Views', 'children': [
                {'path': 'List.swift', 'target-membership': ['App/compile-sources']}, {'path': '<PROJECT>/Old.m', 'target-membership': [{'build-phase': 'App/compile-sources', 'arguments': '-w', 'platforms': ['ios']}]},
                {'kind': 'variant-group', 'name': 'Main.storyboard', 'target-membership': ['App/resources'], 'children': [{'path': 'Base.lproj/Main.storyboard'}, {'path': 'de.lproj/Main.strings'}]},
                {'kind': 'version-group', 'path': 'Shop.xcdatamodeld', 'type': 'wrapper.xcdatamodel', 'current-version': 'B.xcdatamodel', 'children': [{'path': 'A.xcdatamodel'}, {'path': 'B.xcdatamodel'}]}]}])
        places = {value['path']: one.path_of(name) for name, value in one.o.items() if value['isa'] == 'PBXFileReference'}
        self.assertEqual((places['List.swift'], places['Old.m']), (str(self.dir / 'Views/List.swift'), str(self.dir / 'Old.m')))
        self.assertEqual([one.o[name]['name'] for name in self.named(one, 'PBXVariantGroup')['children']], ['Base', 'de'])
        self.assertEqual(one.o[self.named(one, 'XCVersionGroup')['currentVersion']]['path'], 'B.xcdatamodel')
        files = [one.o[name] for name in self.named(one, 'PBXSourcesBuildPhase')['files']]
        self.assertEqual([(one.o[file['fileRef']]['path'], file.get('settings'), file.get('platformFilter')) for file in files], [('List.swift', None, None), ('Old.m', {'COMPILER_FLAGS': '-w'}, 'ios')])
        self.assertEqual(self.said_there, '')

    def test_settings_of_one_configuration(self):
        one = self.read(configurations=['Debug', 'Release'], targets=[{'name': 'App', 'product-type': 'application', 'build-settings': {
            'A[config=Debug]': 'x', 'B': 'plain', 'B[config=Debug]': 'other', 'C[config=Debug][sdk=iphonesimulator*]': ['$(inherited)', 'y'], 'D[sdk=iphonesimulator*]': 'z',
            'E[sdk=iphoneos*][config=Release][arch=arm64]': 'e', 'F[config=Staging]': 'of none that there is'}}])
        found = [one.o[name]['buildSettings'] for name in one.o[one.o[one.root['targets'][0]]['buildConfigurationList']]['buildConfigurations']]
        self.assertEqual(found, [{'A': 'x', 'B': 'plain', 'C[sdk=iphonesimulator*]': ['$(inherited)', 'y'], 'D[sdk=iphonesimulator*]': 'z', 'F[config=Staging]': 'of none that there is'},
                                 {'B': 'plain', 'D[sdk=iphonesimulator*]': 'z', 'E[sdk=iphoneos*][arch=arm64]': 'e', 'F[config=Staging]': 'of none that there is'}])
        with self.assertRaisesRegex(pbx.NotAProject, 'project: the setting VERSION is 6.0, which these tools do not know'):
            self.read(configurations=['Debug'], **{'build-settings': {'VERSION': 6.0}})

    def test_which_of_several_lines_for_one_setting_holds(self):
        """Xcode 27.3 was asked with each pair in both orders (xcodebuild -showBuildSettings, for the simulator): a line with a configuration alone loses against the plain one"""
        plain, exact, pattern, sdk = '', '[config=Debug]', '[config=*Debug]', '[sdk=iphonesimulator*]'
        word = {plain: 'plain', exact: 'exact', pattern: 'pattern', sdk: 'sdk', exact + sdk: 'both', sdk + exact: 'both'}
        asked = ((plain, exact, 'plain', 'plain', 'plain'), (plain, pattern, 'plain', 'plain', 'plain'), (exact, pattern, 'pattern', 'pattern', None), (plain, pattern, exact, 'plain', 'plain', 'plain'),
                 (exact, sdk, 'sdk', 'sdk', 'sdk'), (plain, exact + sdk, 'both', 'plain', 'plain'), (exact, exact + sdk, 'both', None, None), (pattern, 'pattern', 'pattern', None),
                 (sdk, plain, exact, 'sdk', 'sdk', 'sdk'), (sdk + exact, exact, plain, 'both', 'plain', 'plain'))
        for *lines, debug, staging, release in asked:
            for order in (lines, lines[::-1]):
                with self.subTest(order):
                    one = self.read(configurations=['Debug', 'StagingDebug', 'Release'], targets=[{'name': 'App', 'product-type': 'application', 'build-settings': {'J' + line: word[line] for line in order}}])
                    found = [one.o[name]['buildSettings'] for name in one.o[one.o[one.root['targets'][0]]['buildConfigurationList']]['buildConfigurations']]
                    self.assertEqual([each.get('J' + sdk, each.get('J')) for each in found], [debug, staging, release])
                    self.assertFalse([key for each in found for key in each if 'config=' in key])

    def test_files_of_settings(self):
        """They are named by the groups and the last name of the file, as Xcode's navigator shows them, and not by the path"""
        files = [{'path': 'Config/Shared.xcconfig'}, {'kind': 'group', 'path': 'Pods', 'children': [{'path': 'Target Support Files/App/App.debug.xcconfig'}]}, {'kind': 'folder', 'path': 'More'}]
        one = self.read(files=files, configurations=[{'name': 'Debug', 'file': 'Shared.xcconfig'}, 'Release'],
                        targets=[{'name': 'App', 'product-type': 'application', 'specialized-configurations': [{'name': 'Debug', 'file': 'Pods/App.debug.xcconfig'}, {'name': 'Release', 'file': {'anchor': 'More', 'relative-path': 'In/App.xcconfig'}}]}])

        def bases(owner):
            return [one.o[name] for name in one.o[owner['buildConfigurationList']]['buildConfigurations']]
        debug, release = bases(one.root)
        self.assertEqual((one.path_of(debug['baseConfigurationReference']), 'baseConfigurationReference' in release), (str(self.dir / 'Config/Shared.xcconfig'), False))
        debug, release = bases(one.o[one.root['targets'][0]])
        self.assertEqual(one.path_of(debug['baseConfigurationReference']), str(self.dir / 'Pods/Target Support Files/App/App.debug.xcconfig'))
        self.assertEqual((one.path_of(release['baseConfigurationReferenceAnchor']), release['baseConfigurationReferenceRelativePath']), (str(self.dir / 'More'), 'In/App.xcconfig'))
        with self.assertRaisesRegex(pbx.NotAProject, 'project, configuration Debug: "Config/Shared.xcconfig" is no file of the project'):
            self.read(files=files, configurations=[{'name': 'Debug', 'file': 'Config/Shared.xcconfig'}])

    def test_a_script_is_a_string_or_its_lines(self):
        for script in ('one\ntwo\n', ['one', 'two', '']):
            one = self.read(targets=[{'name': 'App', 'product-type': 'application', 'build-phases': [{'kind': 'script', 'name': 'Say', 'script': script}],
                                      'build-rules': [{'processor': 'com.apple.compilers.proxy.script', 'file-patterns': '*.words', 'script': script}]}])
            self.assertEqual((self.named(one, 'PBXShellScriptBuildPhase')['shellScript'], self.named(one, 'PBXBuildRule')['script']), ('one\ntwo\n', 'one\ntwo\n'))

    def test_packages(self):
        rules = {'up-to-next-major-version': '1.2.0', 'up-to-next-minor-version': '1.2.0', 'version-range': '1.0.0..<1.4.0', 'version': '1.2.3', 'branch': 'main', 'revision': 'abc'}
        one = self.read(packages=[{'kind': 'remote', 'repository': 'https://example.com/%s.git' % name, 'version': {name: value}} for name, value in rules.items()] + [{'kind': 'local', 'path': 'Kit'}],
                        targets=[{'name': 'App', 'product-type': 'application', 'build-phases': ['frameworks'], 'package-product-members': [
                            {'package': 'Branch', 'product-name': 'Lamp', 'build-phase': {'build-phase': 'frameworks'}}, {'product-name': 'Kit'}]}])
        packages = load('swb/packages.py')
        self.assertEqual([packages.requirement(one.o[name]['requirement']) for name in one.root['packageReferences'][:-1]],
                         ['from: "1.2.0"', '.upToNextMinor(from: "1.2.0")', '"1.0.0"..<"1.4.0"', 'exact: "1.2.3"', 'branch: "main"', 'revision: "abc"'])
        app = one.o[one.root['targets'][0]]
        self.assertEqual([one.o[name]['productName'] for name in app['packageProductDependencies']], ['Lamp', 'Kit'])
        self.assertEqual(one.o[self.named(one, 'XCSwiftPackageProductDependency', productName='Lamp')['package']]['repositoryURL'], 'https://example.com/branch.git')
        self.assertEqual(len(self.named(one, 'PBXFrameworksBuildPhase')['files']), 1, 'Kit is only needed, and in no phase')

    def test_a_target_needs_a_package_only(self):
        """A plugin, or a product that is built before the target and not linked"""
        one = self.read(packages=[{'kind': 'remote', 'repository': 'https://example.com/Tools', 'version': {'version-range-min': '1.0.0', 'version-range-max': '2.0.0'}}], targets=[{
            'name': 'App', 'product-type': 'application', 'dependencies': [{'kind': 'package', 'package': 'tools', 'product-name': 'Lint', 'product-type': 'build-tool-plugin'},
                                                                           {'kind': 'package', 'package': 'tools', 'product-name': 'Kit', 'platforms': ['ios']}]}])
        app = one.o[one.root['targets'][0]]
        needs = [one.o[name] for name in app['dependencies']]
        self.assertEqual([(one.o[each['productRef']]['productName'], each.get('platformFilter')) for each in needs], [('plugin:Lint', None), ('Kit', 'ios')])
        self.assertNotIn('packageProductDependencies', app)
        self.assertEqual(one.o[one.root['packageReferences'][0]]['requirement'], {'kind': 'versionRange', 'minimumVersion': '1.0.0', 'maximumVersion': '2.0.0'})

    def test_names_of_two_files(self):
        """A name that two things have, or one with a slash in it, is written in another way"""
        files = [{'path': 'A/Same.xcconfig', 'id': 'F1'}, {'path': 'B/Same.xcconfig', 'id': 'F2'}, {'kind': 'group', 'name': 'iOS/Mac', 'children': [{'path': 'C.xcconfig'}]}]

        def read(file):
            one = self.read(files=files, configurations=[{'name': 'Debug', 'file': file}])
            return one.path_of(self.named(one, 'XCBuildConfiguration')['baseConfigurationReference'])
        self.assertEqual([read(file) for file in ('id:F2', [{'name': 'iOS/Mac'}, 'C.xcconfig'], [{'name': 'iOS/Mac'}, '..', 'id:F1'][:1] + ['.', 'C.xcconfig'])], [str(self.dir / name) for name in ('B/Same.xcconfig', 'C.xcconfig', 'C.xcconfig')])
        with self.assertRaisesRegex(pbx.NotAProject, 'project, configuration Debug: "Same.xcconfig" is the name of 2 things in the project'):
            read('Same.xcconfig')

    def test_places_of_files(self):
        one = self.read(files=[{'path': '<USER:MY\\>ROOT>/x/a.h'}, {'path': '\\<b>.h'}, {'path': '<SDK>/usr/lib/libz.tbd'}, {'path': '/opt/c.h'}])
        self.assertEqual([(file['sourceTree'], file['path'], file.get('name')) for file in (one.o[name] for name in one.o[one.root['mainGroup']]['children'])],
                         [('MY>ROOT', 'x/a.h', 'a.h'), ('<group>', '<b>.h', None), ('SDKROOT', 'usr/lib/libz.tbd', 'libz.tbd'), ('<absolute>', '/opt/c.h', 'c.h')])

    def test_what_is_said_of_a_file_in_a_phase(self):
        phases = [{'kind': 'copy', 'id': 'P1', 'name': 'Same', 'bundle-base-path': 'root'}, {'kind': 'copy', 'id': 'P2', 'name': 'Same', 'bundle-base-path': 'frameworks-directory', 'scope': 'install'}, 'headers', {'kind': 'copy', 'relative-path': '/tmp'}]
        one = self.read(targets=[{'name': 'Kit', 'product-type': 'framework', 'build-phases': phases}], files=[
            {'path': 'A.framework', 'target-membership': [{'build-phase': 'id:P2', 'code-sign-on-copy': True, 'header-preservation': 'remove-on-copy'}, {'build-phase': 'id:P1', 'id': 'B1'}, 'Kit/copy']},
            {'path': 'a.h', 'target-membership': [{'build-phase': 'Kit/headers', 'header-role': 'private', 'asset-tags': ['one'], 'platforms': ['ios', 'macos']}]}, {'path': 'b.defs', 'target-membership': [
                {'build-phase': 'Kit/headers', 'mach-interface-generation': 'both', 'code-generation': 'skip', 'is-weak': True}]}])
        found = [(one.o[name], [one.o[file] for file in one.o[name]['files']]) for name in one.o[one.root['targets'][0]]['buildPhases']]
        self.assertEqual([(phase.get('dstSubfolder'), phase.get('dstPath'), phase['runOnlyForDeploymentPostprocessing']) for phase, _ in found], [('Wrapper', '', '0'), ('Frameworks', '', '1'), (None, None, '0'), ('None', '/tmp', '0')])
        self.assertEqual([[(file.get('settings'), file.get('platformFilters')) for file in files] for _, files in found], [
            [(None, None)], [({'ATTRIBUTES': ['CodeSignOnCopy', 'RemoveHeadersOnCopy']}, None)], [({'ATTRIBUTES': ['Private'], 'ASSET_TAGS': ['one']}, ['ios', 'macos']), ({'ATTRIBUTES': ['Weak', 'Client', 'Server', 'no_codegen']}, None)], [(None, None)]])
        self.assertIn('B1', one.o)
        for member, said in (('Kit/copy/Same', '"Kit/copy/Same" is the name of 2 build phases'), ({'build-phase': 'Kit/headers', 'header-role': 'secret'}, 'a.h: "header-role" is "secret", which')):
            with self.subTest(said), self.assertRaisesRegex(pbx.NotAProject, said):
                self.read(targets=[{'name': 'Kit', 'product-type': 'framework', 'build-phases': phases}], files=[{'path': 'a.h', 'target-membership': [member]}])

    def test_a_synchronized_folder(self):
        one = self.read(targets=[{'name': 'App', 'product-type': 'application', 'build-phases': [{'kind': 'copy', 'name': 'Embed', 'bundle-base-path': 'frameworks-directory'}]}, {'name': 'Kit', 'product-type': 'framework'}], files=[
            {'kind': 'folder', 'path': 'App', 'target-membership': ['App'], 'file-types': {'model': 'file'}, 'opaque-folders': ['Web'], 'membership-exceptions': [
                {'target': 'App', 'exclusions': ['Info.plist'], 'compiler-flags': {'b.m': '-w'}, 'platforms': {'c.swift': ['ios']}, 'attributes': {'a.h': {'header-role': 'public'}}}, {'target': 'Kit', 'inclusions': ['k.swift'], 'public-headers': ['k.h']},
                {'build-phase': 'App/copy/Embed', 'inclusions': ['B.framework'], 'attributes': {'B.framework': {'code-sign-on-copy': True}}}]}])
        app, kit = one.root['targets']
        folder = self.named(one, 'PBXFileSystemSynchronizedRootGroup')
        self.assertEqual((folder['explicitFileTypes'], folder['explicitFolders'], one.path_of(one.o[app]['fileSystemSynchronizedGroups'][0]), 'fileSystemSynchronizedGroups' in one.o[kit]), ({'model': 'file'}, ['Web'], str(self.dir / 'App'), False))
        self.assertEqual([one.o[name] for name in folder['exceptions']], [
            {'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': app, 'membershipExceptions': ['Info.plist'], 'additionalCompilerFlagsByRelativePath': {'b.m': '-w'}, 'platformFiltersByRelativePath': {'c.swift': ['ios']},
             'attributesByRelativePath': {'a.h': ['Public']}},
            {'isa': 'PBXFileSystemSynchronizedBuildFileExceptionSet', 'target': kit, 'membershipExceptions': ['k.swift'], 'publicHeaders': ['k.h']},
            {'isa': 'PBXFileSystemSynchronizedGroupBuildPhaseMembershipExceptionSet', 'buildPhase': one.o[app]['buildPhases'][0], 'membershipExceptions': ['B.framework'], 'attributesByRelativePath': {'B.framework': ['CodeSignOnCopy']}}])

    def test_another_project_in_this_one(self):
        inner = self.dir / 'Kit/Kit.xcodeproj/project.xcproj'
        self.file(inner, json.dumps({'configurations': ['Debug'], 'files': [{'kind': 'group', 'name': 'Products', 'children': [{'path': '<PRODUCTS>/Kit.framework', 'id': 'KITPRODUCT', 'type': 'wrapper.framework'}]}],
                                     'targets': [{'name': 'Kit', 'id': 'KITTARGET', 'product-type': 'framework', 'product': 'Products/Kit.framework'}]}))
        self.project(configurations=['Debug'], files=[{'kind': 'group', 'name': 'Others', 'children': [{'path': 'Kit/Kit.xcodeproj'}]}], targets=[
            {'name': 'App', 'product-type': 'application', 'build-phases': ['frameworks'], 'dependencies': [{'kind': 'remoteTarget', 'project': 'Others/Kit.xcodeproj', 'target': 'Kit', 'target-id': 'KITTARGET', 'platforms': ['ios']}]}],
            **{'imported-products': [{'name': 'Kit.framework', 'project': 'Others/Kit.xcodeproj', 'target': 'Kit', 'product-id': 'KITPRODUCT', 'type': 'wrapper.framework', 'target-membership': [{'build-phase': 'App/frameworks', 'is-weak': True}]}]})
        one = converter.Converter(str(self.dir / 'App.xcodeproj'))
        app = next(each['contents'] for each in one.objects(one.tree(), {}) if each['type'] == 'target')
        self.assertEqual([(need['guid'], need['name'], need['platformFilters']) for need in app['dependencies']], [('KITTARGET', 'Kit', [{'platform': 'ios', 'environment': ''}])])
        self.assertEqual([(file['targetReference'], file['shouldLinkWeakly']) for phase in app['buildPhases'] for file in phase['buildFiles']], [('KITTARGET', 'true')])

    def test_targets_of_every_kind(self):
        one = self.read(files=[{'path': '<PRODUCTS>/App.app', 'id': 'MADE'}], targets=[
            {'name': 'App', 'id': 'APP', 'full-product-type': 'com.apple.product-type.application', 'product': 'id:MADE', 'legacy-provisioning-style': 'manual', 'legacy-team-id': 'ABCDE12345', 'last-swift-migration': '27.0.1', 'build-rules': [
                {'processor': 'com.apple.compilers.proxy.script', 'file-patterns': '*.raw', 'input-file-lists': ['a'], 'output-file-lists': ['b'], 'dependency-file': 'c.d', 'run-once-per-architecture': False, 'script': 'true'}]},
            {'name': 'Tests', 'id': 'TESTS', 'product-type': 'bundle.unit-test', 'test-host-target': 'App'}, {'name': 'All', 'id': 'ALL', 'kind': 'aggregate', 'dependencies': ['App', {'target': 'Tests', 'platforms': ['ios']}, {'target': 'Tests', 'platforms': ['macos']}]},
            {'name': 'Make', 'id': 'MAKE', 'kind': 'external-build-system', 'build-tool-path': '/usr/bin/make', 'build-tool-arguments': 'all', 'build-tool-working-directory': 'src', 'pass-build-settings-in-environment': False}])
        self.assertEqual((one.o['APP']['productReference'], one.root['attributes']['TargetAttributes']), ('MADE', {'APP': {'LastSwiftMigration': '2701', 'DevelopmentTeam': 'ABCDE12345', 'ProvisioningStyle': 'Manual'}, 'TESTS': {'TestTargetID': 'APP'}}))
        self.assertEqual({key: value for key, value in self.named(one, 'PBXBuildRule').items() if key != 'isa'}, {'compilerSpec': 'com.apple.compilers.proxy.script', 'fileType': 'pattern.proxy', 'filePatterns': '*.raw', 'script': 'true',
                         'inputFileListPaths': ['a'], 'outputFileListPaths': ['b'], 'dependencyFile': 'c.d', 'runOncePerArchitecture': '0'})
        self.assertEqual([(one.o[name]['target'], one.o[name].get('platformFilter')) for name in one.o['ALL']['dependencies']], [('APP', None), ('TESTS', 'ios'), ('TESTS', 'macos')])
        self.assertEqual({key: value for key, value in one.o['MAKE'].items() if key.startswith(('build', 'pass')) and key not in ('buildPhases', 'buildConfigurationList')},
                         {'buildToolPath': '/usr/bin/make', 'buildArgumentsString': 'all', 'buildWorkingDirectory': 'src', 'passBuildSettingsInEnvironment': '0'})

    def test_a_mistake_is_named_with_its_place(self):
        app = {'name': 'App', 'product-type': 'application'}
        for what, said in (({'targets': [], 'files': [{'path': 'a.swift', 'target-membership': ['App/compile-sources']}]}, 'a.swift: "App/compile-sources" is no build phase of a target'),
                           ({'targets': [{**app, 'dependencies': ['Kit']}]}, 'target App: dependency on "Kit", not a target of the project'),
                           ({'targets': [{**app, 'build-phases': [{'kind': 'copy', 'bundle-base-path': 'moon'}]}]}, 'target App: "copy destination" is "moon", which'),
                           ({'targets': [{**app, 'build-rules': [{'processor': 'com.apple.compilers.proxy.script'}]}]}, 'target App: the build rule null has no "file-type"'),
                           ({'required-capabilities': ['glow in the dark']}, 'needs a newer version of these tools, one with support for glow in the dark'),
                           ({'files': [{'path': '<MOON>/a.swift'}]}, 'a.swift: the path "<MOON>/a.swift" begins at a place that'), ({'files': [{'path': 'a', 'id': 'A1'}, {'path': 'b', 'id': 'A1'}]}, 'two things have the identifier A1'),
                           ({'targets': [app], 'files': [{'kind': 'folder', 'path': 'F', 'membership-exceptions': [{'target': 'App', 'inclusions': ['a'], 'exclusions': ['b']}]}]}, 'F: an exception set has inclusions and exclusions'),
                           ({'targets': [app, app]}, 'two targets are called App'), ({'targets': [{**app, 'build-phases': [{'kind': 'script', 'script': {'file': 'a.sh'}}]}]}, 'a build phase of App: "script" is {"file":"a.sh"}, which'),
                           ({'files': [{'path': ['a', 'b']}]}, '"path" is ["a","b"], which these tools do not know'), ({'files': [{'kind': 'box', 'name': 'Views'}]}, 'Views: "kind" is "box", which'),
                           ({'packages': [{'kind': 'remote', 'repository': 'https://example.com/a', 'version': {'newest': True}}]}, 'https://example.com/a has the version rule {"newest":true}')):
            with self.subTest(said), self.assertRaisesRegex(pbx.NotAProject, r'App\.xcodeproj/project\.xcproj is no Xcode project: ') as failure:
                self.read(**what)
            self.assertIn(said, str(failure.exception))
        for text in ('', '[]', '{"a": NaN}', '{"files": [', '[' * 100000):
            (self.dir / 'App.xcodeproj/project.xcproj').write_text(text)
            with self.subTest(text[:9]), self.assertRaisesRegex(pbx.NotAProject, r'project\.xcproj is no Xcode project: '):
                pbx.Project(str(self.dir / 'App.xcodeproj'))

    def test_groups_in_groups_without_end(self):
        node = {'path': 'a.swift'}
        for _ in range(xcproj.MAX_DEPTH + 2):
            node = {'kind': 'group', 'name': 'g', 'children': [node]}
        with self.assertRaisesRegex(pbx.NotAProject, 'nested more than'):
            self.read(files=[node])

    def test_words_that_nobody_here_knows_are_said(self):
        one = self.read(files=[{'kind': 'group', 'name': 'Views', 'children': []}], targets=[{'name': 'App', 'product-type': 'application', 'sparkle': 1, 'dependencies': [{'target': 'App', 'glow': 1}]}], moon=2)
        self.assertEqual([name for _, name, _, _ in one.targets()], ['App'])
        self.assertIn('does without them: "moon" (the project), "sparkle" (a target App), "glow" (a dependency of App)\n', self.said_there)

    def test_the_older_format_is_written(self):
        value = {'a b': 'x', 'http': 'a//b', 'list': ['$(inherited)', '', 'é "so" \\\\ \\n', {}], 'plain': 'a/b_c.1'}
        text = pbx.written(value)
        self.assertEqual((pbx.parse(text), 'plain = a/b_c.1;' in text, 'http = "a//b";' in text), (value, True, True))

    def test_what_the_older_format_does_not_have(self):
        path = self.project(targets=[{'name': 'Kit', 'product-type': 'framework', 'build-phases': [{'kind': 'copy', 'bundle-base-path': 'headers-directory'}]}])
        with self.assertRaisesRegex(pbx.NotAProject, 'the older format has no copy phase that copies to Headers'):
            pbx.older(path / 'project.xcproj')

    def test_the_older_file_goes_first(self):
        path = self.project(targets=[])
        shutil.copy(ROOT / 'examples/counter/Counter.xcodeproj/project.pbxproj', path)
        said = io.StringIO()
        with contextlib.redirect_stderr(said):
            self.assertEqual(len(pbx.Project(str(path)).targets()), 2)
        self.assertIn('holds project.pbxproj and project.xcproj; the first one is read', said.getvalue())


if __name__ == '__main__':
    unittest.main()
