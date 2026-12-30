"""The Swift packages of a project: swb/packages.py, and how a manifest is read as on a Mac: swb/manifest.py. SwiftPM is a stand-in where it is called."""
import contextlib
import io
import json
import os
import sys
import unittest.mock
from pathlib import Path

from support import ROOT, Case, unittest
from test_project import ProjectCase

sys.path.insert(0, str(ROOT / 'swb'))
import manifest                     # noqa: E402
import packages                     # noqa: E402
import project                      # noqa: E402


class VersionRules(unittest.TestCase):
    def test_as_swiftpm_writes_them(self):
        for rule, text in (({'kind': 'upToNextMajorVersion', 'minimumVersion': '1.2'}, 'from: "1.2.0"'), ({'kind': 'upToNextMinorVersion', 'minimumVersion': '3'}, '.upToNextMinor(from: "3.0.0")'),
                           ({'kind': 'exactVersion', 'version': 'v2.0.1'}, 'exact: "2.0.1"'), ({'kind': 'exactVersion', 'version': '2.0-beta.1'}, 'exact: "2.0.0-beta.1"'),
                           ({'kind': 'versionRange', 'minimumVersion': '1.0.0', 'maximumVersion': '2'}, '"1.0.0"..<"2.0.0"'),
                           ({'kind': 'branch', 'branch': 'main'}, 'branch: "main"'), ({'kind': 'revision', 'revision': 'ab12'}, 'revision: "ab12"')):
            with self.subTest(text):
                self.assertEqual(packages.requirement(rule), text)
        with self.assertRaisesRegex(packages.Failed, 'does not know|do not know'):
            packages.requirement({'kind': 'nearest'})

    def test_a_text_cannot_leave_its_quotes(self):
        self.assertEqual(packages.requirement({'kind': 'branch', 'branch': 'a", b: "'}), 'branch: "a\\", b: \\""')

    def test_letters_beyond_ascii_stay_letters(self):
        self.assertEqual(packages.requirement({'kind': 'branch', 'branch': 'été'}), 'branch: "été"')

    def test_a_packages_name(self):
        self.assertEqual([packages.identity(url) for url in ('https://example.com/a/Tools.git', 'git@example.com:a/Tools.GIT', 'https://example.com/a/tools/')], ['tools'] * 3)


def versions(case):
    """A list that gets the content of Package.resolved each time SwiftPM is asked. For the test CASE it is a stand-in that finds no package."""
    asked = []

    class SwiftPM:
        def __init__(self, folder, devroot, locked=False):
            self.folder, self.checkouts = folder, folder / '.build/checkouts'

        def resolve(self):
            (self.folder / '.build').mkdir(exist_ok=True)
            (self.folder / '.build/workspace-state.json').write_text('{"object": {"dependencies": []}}')

        def manifests(self, places):
            return {}

        def write_project(self, sdk, triple):
            asked.append((self.folder / 'Package.resolved').read_text())
            return [{'type': 'workspace', 'signature': 'W', 'contents': {'projects': []}}]
    for patch in (unittest.mock.patch.object(packages, 'SwiftPM', SwiftPM), unittest.mock.patch.object(packages, 'say', lambda *words: None)):
        patch.start()
        case.addCleanup(patch.stop)
    return asked


class AskedFor(ProjectCase):
    REMOTE = {'isa': 'XCRemoteSwiftPackageReference', 'repositoryURL': 'https://example.com/a/Tools.git', 'requirement': {'kind': 'upToNextMajorVersion', 'minimumVersion': '1.0.0'}}

    def asked(self, objects, **named):
        one = project.Converter(str(self.project(objects, **named)))
        with contextlib.redirect_stderr(io.StringIO()):
            one.tree()
            return packages.asked_for([one])

    def test_packages_and_what_is_used_of_them(self):
        self.file('Local/Package.swift')
        found, uses = self.asked({'P': {'packageReferences': ['A', 'B']}, 'A': self.REMOTE, 'B': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Local'},
                                  'U': {'isa': 'XCSwiftPackageProductDependency', 'package': 'A', 'productName': 'Tools'}, 'V': {'isa': 'XCSwiftPackageProductDependency', 'productName': 'Mine'},
                                  'W': {'isa': 'XCSwiftPackageProductDependency', 'package': 'A', 'productName': 'plugin:Check'},
                                  'X': {'isa': 'PBXFrameworksBuildPhase', 'files': ['F']}, 'F': {'isa': 'PBXBuildFile', 'productRef': 'V'}},
                                 target={'packageProductDependencies': ['U', 'W'], 'buildPhases': ['X']})
        self.assertEqual(found, {'tools': ('.package(url: "https://example.com/a/Tools.git", from: "1.0.0")', None), 'local': ('.package(path: "%s")' % (self.dir / 'Local'), str(self.dir / 'Local'))})
        self.assertEqual(uses, {('Tools', 'tools'), ('Mine', None)})

    def test_traits_that_the_project_asks_for(self):
        self.file('Local/Package.swift')
        found, _ = self.asked({'P': {'packageReferences': ['A', 'B']}, 'A': {**self.REMOTE, 'traits': ['default', 'Loud']}, 'B': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Local', 'traits': ['Loud']}})
        lines = [line for line, _ in found.values()]
        self.assertEqual(lines, ['.package(url: "https://example.com/a/Tools.git", from: "1.0.0", traits: ["default", "Loud"])', '.package(path: "%s", traits: ["Loud"])' % (self.dir / 'Local')])
        self.assertEqual([packages.umbrella(some).splitlines()[0] for some in (lines, ['.package(path: "a")'])], ['// swift-tools-version:6.1', '// swift-tools-version:5.9'])

    def test_a_folder_with_an_accent(self):
        self.file('Modèles/Package.swift')
        found, _ = self.asked({'P': {'packageReferences': ['B']}, 'B': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Modèles'}})
        self.assertEqual([line for line, _ in found.values()], ['.package(path: "%s")' % (self.dir / 'Modèles')])

    def test_a_copy_in_the_project_goes_before_the_published_one(self):
        self.file('Tools/Package.swift')
        found, _ = self.asked({'P': {'packageReferences': ['A']}, 'A': self.REMOTE, 'F': {'isa': 'PBXFileReference', 'path': 'Tools', 'sourceTree': '<group>'}}, groups=['F'])
        self.assertEqual(found, {'tools': ('.package(path: "%s")' % (self.dir / 'Tools'), str(self.dir / 'Tools'))})

    def test_a_package_in_a_synchronized_folder(self):
        self.file('App/Core/Package.swift')
        found, _ = self.asked({'S': {'isa': 'PBXFileSystemSynchronizedRootGroup', 'path': 'App', 'sourceTree': '<group>'}}, groups=['S'], target={'fileSystemSynchronizedGroups': ['S']})
        self.assertEqual(list(found), ['core'])

    def test_a_folder_that_only_a_target_names(self):
        self.file('Local/Package.swift')
        found, _ = self.asked({'B': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Local'}, 'U': {'isa': 'XCSwiftPackageProductDependency', 'package': 'B', 'productName': 'Mine'}},
                              target={'packageProductDependencies': ['U']})
        self.assertEqual(list(found), ['local'])

    def test_a_package_that_is_not_there(self):
        with self.assertRaisesRegex(packages.Failed, 'the package .*/Gone is not there'):
            self.asked({'P': {'packageReferences': ['B']}, 'B': {'isa': 'XCLocalSwiftPackageReference', 'relativePath': 'Gone'}})

    def test_the_versions_that_were_kept(self):
        path = self.project()
        one = project.Converter(str(path))
        self.assertIsNone(packages.lock_file(one))
        self.file('Other.xcworkspace/xcshareddata/swiftpm/Package.resolved', 'workspace')
        self.assertEqual(packages.lock_file(one), b'workspace')
        self.file(path / packages.LOCK, 'own')
        self.assertEqual(packages.lock_file(one), b'own')

    def test_the_answer_is_kept_until_the_versions_change(self):
        path, asked = self.project({'P': {'packageReferences': ['A']}, 'A': self.REMOTE}), versions(self)
        for lock, times in (('1', 1), ('1', 1), ('2', 2)):
            self.file(path / packages.LOCK, lock)
            project.convert(str(path), str(self.dir / 'work'), 's', 'd')
            self.assertEqual((len(asked), asked[-1]), (times, lock))

    def test_only_the_versions_of_the_lock_file(self):
        """`xcodebuild -onlyUsePackageVersionsFromResolvedFile`: SwiftPM may take no others, and without a lock file nothing is asked"""
        path, given = str(self.project({'P': {'packageReferences': ['A']}, 'A': self.REMOTE})), []
        with unittest.mock.patch.object(packages, 'SwiftPM', side_effect=lambda *words: given.append(words[2]) or 1 / 0), self.assertRaisesRegex(packages.Failed, 'the project has no such file'):
            project.convert(path, str(self.dir / 'work'), 's', 'd', locked=True)
        self.assertEqual(given, [])
        self.file(path + '/' + packages.LOCK, '1')
        for locked in (True, False):
            with unittest.mock.patch.object(packages, 'SwiftPM', side_effect=lambda *words: given.append(words[2]) or 1 / 0), self.assertRaises(ZeroDivisionError):
                project.convert(path, str(self.dir / 'work'), 's', 'd', locked=locked)
        self.assertEqual(given, [True, False])
        self.stand_in(self.dir / 'swift')
        with unittest.mock.patch.object(packages, 'SWIFT', str(self.dir / 'swift')):
            for locked in given:
                packages.SwiftPM(self.dir, 'd', locked).resolve()
        self.assertEqual(['--force-resolved-versions' in words for words in self.said(self.dir / 'swift')], given)


class AsXcodeHasThem(Case):
    """SwiftPM's project, changed to what Xcode has"""

    def shaped(self, *targets, own=(), root='Tools'):
        folder = self.dir / root
        contents = [dict({'guid': 'T%d' % at, 'name': 'T%d' % at}, **one) for at, one in enumerate(targets)]
        objects = [{'type': 'workspace', 'signature': 'W', 'contents': {'projects': ['P', 'A', 'U']}},
                   {'type': 'project', 'signature': 'P', 'contents': {'guid': 'PACKAGE:a', 'path': str(folder / 'Package.swift'), 'targets': ['S%d' % at for at in range(len(contents))]}},
                   {'type': 'project', 'signature': 'A', 'contents': {'guid': 'AGGREGATE', 'targets': []}},
                   {'type': 'project', 'signature': 'U', 'contents': {'guid': 'PACKAGE:u', 'path': str(self.dir / 'umbrella/Package.swift'), 'targets': []}},
                   *({'type': 'target', 'signature': 'S%d' % at, 'contents': one} for at, one in enumerate(contents))]
        made, self.products = packages.shaped(objects, self.dir / 'umbrella', {str(self.dir / name) for name in own})
        self.made = made
        return [one['contents'] for one in made if one['type'] == 'target']

    @staticmethod
    def settings(**settings):
        return [{'name': 'Debug', 'buildSettings': settings}]

    def test_our_own_package_is_taken_out_and_signatures_follow_the_content(self):
        self.shaped({})
        self.assertEqual([one['contents']['guid'] for one in self.made], ['PACKAGE:a', 'T0'])
        before = [one['signature'] for one in self.made]
        self.assertEqual(self.made[0]['contents']['targets'], [before[1]])
        self.shaped({'name': 'New'})
        self.assertTrue(all(a != b for a, b in zip(before, (one['signature'] for one in self.made))), 'swift-build would take the old target')

    def test_products(self):
        one, two, framework = self.shaped({'guid': 'PACKAGE-PRODUCT:Tools', 'name': 'Tools-product', 'type': 'packageProduct'},
                                          {'guid': 'PACKAGE-PRODUCT:Tools--1F-dynamic', 'name': 'Toolsdynamic-product', 'productTypeIdentifier': 'com.apple.product-type.framework',
                                           'productReference': {'name': 'x'}, 'buildConfigurations': self.settings(PRODUCT_NAME='Tools', EXECUTABLE_PREFIX='lib')},
                                          {'guid': 'PACKAGE-TARGET:Core', 'name': 'Core', 'productTypeIdentifier': 'org.swift.product-type.common.object', 'productReference': {'name': 'x'},
                                           'buildConfigurations': self.settings(PRODUCT_NAME='$(TARGET_NAME)')})
        self.assertEqual(self.products, {'Tools': 'PACKAGE-PRODUCT:Tools'})
        self.assertEqual((one['name'], two['name'], two['productReference']['name']), ('Tools', 'Tools', 'Tools_-1F_PackageProduct.framework'))
        self.assertEqual(two['buildConfigurations'][0]['buildSettings'], {'PRODUCT_NAME': 'Tools_-1F_PackageProduct'})
        self.assertEqual((framework['productTypeIdentifier'], framework['productReference']['name']), ('com.apple.product-type.objfile', 'Core.o'))

    def test_what_this_machine_said_of_a_library_is_taken_out(self):
        one, = self.shaped({'buildConfigurations': self.settings(OTHER_LDFLAGS=['$(inherited)', '-L/usr/lib/aarch64-linux-gnu', '-lsqlite3', '-L$(SRCROOT)/usr/lib'])})
        self.assertEqual(one['buildConfigurations'][0]['buildSettings']['OTHER_LDFLAGS'], ['$(inherited)', '-lsqlite3', '-L$(SRCROOT)/usr/lib'])

    def test_warnings_are_shown_for_ones_own_packages(self):
        given = {'buildConfigurations': [{'name': 'Debug', 'buildSettings': {'SUPPRESS_WARNINGS': 'YES'}, 'impartedBuildProperties': {'buildSettings': {'SUPPRESS_WARNINGS': 'YES'}}}]}
        for own, left in (((), {'SUPPRESS_WARNINGS': 'YES'}), (('Tools',), {})):
            one, = self.shaped(json.loads(json.dumps(given)), own=own)
            self.assertEqual((one['buildConfigurations'][0]['buildSettings'], one['buildConfigurations'][0]['impartedBuildProperties']['buildSettings']), (left, left))

    def test_the_program_of_a_plugin_is_for_this_machine(self):
        task = {'commandLine': ['$(BUILD_DIR)/Debug/maker', 'a'], 'inputFilePaths': ['$(BUILD_DIR)/Debug/maker', 'a']}
        user, tool, library, other = self.shaped({'customTasks': [task], 'buildConfigurations': self.settings()},
                                                 {'name': 'maker', 'productTypeIdentifier': 'com.apple.product-type.tool', 'dependencies': [{'guid': 'T2'}], 'buildConfigurations': self.settings()},
                                                 {'buildConfigurations': self.settings()}, {'name': 'app', 'productTypeIdentifier': 'com.apple.product-type.tool', 'buildConfigurations': self.settings()})
        self.assertEqual(user['customTasks'][0]['commandLine'][0], '$(BUILD_DIR)/$(CONFIGURATION)-linux/maker')
        self.assertEqual(user['customTasks'][0]['inputFilePaths'], ['$(BUILD_DIR)/$(CONFIGURATION)-linux/maker', 'a'])
        self.assertEqual(tool['productTypeIdentifier'], 'com.apple.product-type.tool.host-build')
        self.assertEqual([one['buildConfigurations'][0]['buildSettings'].get('SUPPORTED_PLATFORMS') for one in (user, tool, library, other)], [None, ['$(HOST_PLATFORM)'], ['$(HOST_PLATFORM)'], None])

    def test_a_plugin_that_calls_a_macs_program_by_its_path(self):
        task = {'commandLine': ['/usr/bin/xcrun', 'momc'], 'inputFilePaths': ['/usr/bin/xcrun', 'a']}
        one, = self.shaped({'customTasks': [task]})
        front = str(packages.KIT / 'swb/bin/xcrun')
        self.assertEqual(one['customTasks'], [{'commandLine': [front, 'momc'], 'inputFilePaths': [front, 'a']}])

    def test_a_macro_that_uses_foundation_without_saying_so(self):
        macro = {'name': 'Macros', 'buildConfigurations': self.settings(SWIFT_IMPLEMENTS_MACROS_FOR_MODULE_NAMES=['Tools'])}
        self.file('Tools/Sources/Macros/a.swift', 'import SwiftSyntax\nlet a = "a b".replacingOccurrences(of: " ", with: "")\n')
        flags = self.shaped(json.loads(json.dumps(macro)))[0]['buildConfigurations'][0]['buildSettings'].get('OTHER_SWIFT_FLAGS')
        self.assertEqual(flags, ['$(inherited)', '-Xfrontend', '-import-module', '-Xfrontend', 'Foundation'])
        self.file('Tools/Sources/Macros/b.swift', 'internal import Foundation\n')
        self.assertNotIn('OTHER_SWIFT_FLAGS', self.shaped(macro)[0]['buildConfigurations'][0]['buildSettings'])


class ForAnOlderIOS(Case):
    """flb build --ios"""
    def test_only_what_is_made_for_a_newer_one_changes(self):
        def one(name, kind, *said):
            return {'type': kind, 'signature': name, 'contents': {'guid': name, 'buildConfigurations': [{'name': 'Debug', 'buildSettings': {'IPHONEOS_DEPLOYMENT_TARGET': value}} for value in said]}}
        made = packages.for_ios([one('A', 'target', '27.0', '26.5', '18.0', '9', '$(RECOMMENDED)')], '26.5')
        self.assertEqual([each['buildSettings']['IPHONEOS_DEPLOYMENT_TARGET'] for each in made[0]['contents']['buildConfigurations']], ['26.5', '26.5', '18.0', '9', '$(RECOMMENDED)'])
        self.assertNotEqual(made[0]['signature'], 'A', 'the engine would take what it has of this name')
        settings = {'IPHONEOS_DEPLOYMENT_TARGET[sdk=iphonesimulator*]': '27.0', 'MACOSX_DEPLOYMENT_TARGET': '27.0'}
        packages.lower(settings, '26.5')
        self.assertEqual(settings, {'IPHONEOS_DEPLOYMENT_TARGET[sdk=iphonesimulator*]': '26.5', 'MACOSX_DEPLOYMENT_TARGET': '27.0'})

    def test_which_version_is_newer(self):
        self.assertEqual([packages.newer(said, '26.5') for said in ('27.0', '26.10', '26.5', '26', '9.3', '$(X)', None, '')], [True, True] + [False] * 6)


class Listing(Case):
    def test_what_asks_swiftpm_again(self):
        self.file('p/Package.swift', 'a')
        self.file('p/Sources/a.swift', 'a')
        before = packages.listing(self.dir / 'p')
        self.file('p/Sources/a.swift', 'an edit')
        self.file('p/.build/x')
        self.assertEqual(packages.listing(self.dir / 'p'), before)
        for name in ('p/Sources/b.swift', 'p/Package@swift-6.0.swift', 'p/Package.resolved'):
            self.file(name, 'x')
            self.assertNotEqual(packages.listing(self.dir / 'p'), before, name)
            before = packages.listing(self.dir / 'p')


class AskingSwiftPM(Case):
    def swiftpm(self, does):
        (self.dir / 'umbrella').mkdir()
        swift = self.stand_in(self.dir / 'swift', does)
        for patch in (unittest.mock.patch.object(packages, 'SWIFT', str(swift)), unittest.mock.patch.dict('os.environ', {'XDG_CACHE_HOME': str(self.dir / 'cache')})):
            patch.start()
            self.addCleanup(patch.stop)
        return packages.SwiftPM(self.dir / 'umbrella', str(self.dir / 'devroot')), swift

    def test_the_reason_is_named(self):
        one, swift = self.swiftpm('print("Fetching a"); print("error: no versions of a match", file=sys.stderr); sys.exit(1)')
        with self.assertRaisesRegex(packages.Failed, 'could not be resolved: no versions of a match'):
            one.resolve()
        self.assertEqual(len(self.said(swift)), 1)

    def test_each_reason_once_and_with_what_git_said(self):
        """as SwiftPM 6.4 says it when a server does not have the commit that Package.resolved names"""
        said = ("Fetching https://example.org/a\nCreating working copy for https://example.org/a\nerror: 'a': Couldn't check out revision 'abc':\n    fatal: reference is not a tree: abc\n"
                "Creating working copy for https://example.org/b\n    not about that\nerror: 'b': no\nerror: 'a': Couldn't check out revision 'abc':\n    fatal: reference is not a tree: abc\n")
        one, _ = self.swiftpm('print(%r, file=sys.stderr); sys.exit(1)' % said)
        with self.assertRaises(packages.Failed) as failure:
            one.resolve()
        log = self.dir / 'umbrella/resolve.log'
        self.assertEqual(str(failure.exception), "the packages of the project could not be resolved: 'a': Couldn't check out revision 'abc': fatal: reference is not a tree: abc\nerror: 'b': no\n"
                         'all that SwiftPM said about it: %s' % log)
        self.assertEqual((log.read_text().strip(), log.stat().st_mode & 0o777), (said.strip(), 0o600))

    def test_a_manifest_that_does_not_compile(self):
        """as SwiftPM 6.4 says it: the command, and below it the compiler's words"""
        said = ("error: 'a': Invalid manifest (compiled with: [\"/kit/swiftc\", \"-o\", \"/tmp/a-manifest\"])\n/p/a/Package.swift:12:9: error: type 'SwiftSetting' has no member 'x'\n"
                " 9 | let a = 1\n12 |   .x\n   |    `- error: type 'SwiftSetting' has no member 'x'\nerror: 'b': Invalid manifest (compiled with: [\"/kit/swiftc\"])\n"
                "b/Package.swift:4: Fatal error: set FOO\n\n*** Program crashed\n")
        one, _ = self.swiftpm('print(%r, file=sys.stderr); sys.exit(1)' % said)
        with self.assertRaises(packages.Failed) as failure:
            one.resolve()
        self.assertEqual(str(failure.exception).splitlines()[:-1], ["the packages of the project could not be resolved: 'a': Invalid manifest", "/p/a/Package.swift:12:9: error: type 'SwiftSetting' has no member 'x'",
                                                               "error: 'b': Invalid manifest", 'b/Package.swift:4: Fatal error: set FOO'])

    def test_versions_that_exclude_each_other(self):
        """as SwiftPM 6.4 says it: the first line names only what the project asks for, and those below it the reason"""
        said = ("error: Dependencies could not be resolved because no versions of 'b' match the requirement 1.0.1..<2.0.0 and root depends on 'b' 1.0.0..<2.0.0.\n'b' 1.0.0 cannot be used because 'b' 1.0.0 depends on 'c' 2.0.0.\n"
                "root depends on 'c' 1.0.0.\nno versions of 'c' match both.\nFetched d\n'd' is something else\n")
        one, _ = self.swiftpm('print(%r, file=sys.stderr); sys.exit(1)' % said)
        with self.assertRaises(packages.Failed) as failure:
            one.resolve()
        self.assertTrue(str(failure.exception).splitlines()[0].endswith("root depends on 'b' 1.0.0..<2.0.0. 'b' 1.0.0 cannot be used because 'b' 1.0.0 depends on 'c' 2.0.0. root depends on 'c' 1.0.0. no versions of 'c' match both."), failure.exception)

    def test_a_list_of_packages_that_exclude_each_other(self):
        """as SwiftPM 6.4 says that no version of a package has what a target wants"""
        said = ("Computing version for https://example.org/a\nerror: exhausted attempts to resolve the dependencies graph, with the following dependencies unresolved:\n"
                "* 'cards' at https://example.org/cards\n* 'deck' at https://example.org/deck\nFetching https://example.org/a\n")
        one, _ = self.swiftpm('print(%r, file=sys.stderr); sys.exit(1)' % said)
        with self.assertRaises(packages.Failed) as failure:
            one.resolve()
        self.assertIn("unresolved: * 'cards' at https://example.org/cards * 'deck' at https://example.org/deck\nall that", str(failure.exception))

    def test_whose_manifest_it_is(self):
        """A manifest that is read out of a repository has the name /Package.swift there, whoever it belongs to"""
        said = ("error: Invalid manifest (compiled with: [\"/kit/swiftc\"])\n/Package.swift:4:8: error: only for a Mac\n4 | #error(\"only for a Mac\")\n"
                "  |        `- error: only for a Mac\n5 | let package = Package(name: \"Cards\") in https://example.org/cards\n")
        one, _ = self.swiftpm('print(%r, file=sys.stderr); sys.exit(1)' % said)
        with self.assertRaises(packages.Failed) as failure:
            one.resolve()
        self.assertIn('\n/Package.swift:4:8: error: only for a Mac (in https://example.org/cards)\n', str(failure.exception))

    def test_a_failure_without_a_reason(self):
        one, _ = self.swiftpm('print("Fetching a"); sys.exit(7)')
        with self.assertRaisesRegex(packages.Failed, r'could not be resolved: SwiftPM ended with status 7, see \S+/resolve.log\n'):
            one.resolve()
        self.assertEqual((self.dir / 'umbrella/resolve.log').read_text(), 'Fetching a\n')

    def test_a_public_package_by_an_address_that_wants_a_key(self):
        one, swift = self.swiftpm('''
import os
number = int(os.environ.get('GIT_CONFIG_COUNT') or 0)
given = {os.environ['GIT_CONFIG_VALUE_%d' % at]: os.environ['GIT_CONFIG_KEY_%d' % at] for at in range(number)}
if given.get('git@%s:' % 'github.com') != 'url.https://github.com/.insteadOf' or given.get('mine') != 'kept':
    print('error: git@%s: Permission denied (publickey).' % 'github.com', file=sys.stderr); sys.exit(1)
''')
        one.env.update(GIT_CONFIG_COUNT='1', GIT_CONFIG_KEY_0='kept', GIT_CONFIG_VALUE_0='mine')
        one.resolve()
        self.assertEqual(len(self.said(swift)), 2)

    def test_a_private_package_without_a_key(self):
        one, swift = self.swiftpm('''
import os
print('error: could not read Username' if 'GIT_CONFIG_COUNT' in os.environ else 'error: Permission denied (publickey)', file=sys.stderr); sys.exit(1)
''')
        with self.assertRaisesRegex(packages.Failed, r'could not be resolved: Permission denied \(publickey\)'):
            one.resolve()
        self.assertEqual(len(self.said(swift)), 2)

    def test_a_manifest_read_as_on_a_mac_stays_out_of_the_shared_cache(self):
        one, swift = self.swiftpm('')
        one.resolve()
        words, = self.said(swift)
        self.assertEqual(words[words.index('--manifest-cache') + 1], 'local')

    def test_the_build_is_ended_when_the_project_is_written(self):
        one, swift = self.swiftpm('''
import os, time
os.makedirs(%r + '/umbrella/.build')
json.dump([1], open(%r + '/umbrella/.build/manifest.pif', 'w'))
time.sleep(600)
''' % (str(self.dir), str(self.dir)))
        self.assertEqual(one.write_project('/sdk', 'arm64-apple-ios-simulator'), [1])

    def test_a_package_that_cannot_be_written_down(self):
        one, _ = self.swiftpm('print("error: a target is missing"); sys.exit(1)')
        with self.assertRaisesRegex(packages.Failed, 'a target is missing'):
            one.write_project('/sdk', 'arm64-apple-ios-simulator')


class Manifests(Case):
    def read(self, text, made):
        self.assertEqual(manifest.as_on_a_mac(text), made)

    def test_questions_about_the_machine(self):
        self.read('#if os(Linux)\nlet a = 1\n#elseif os(macOS) || canImport(Glibc)\nlet a = 2\n#endif\n', '#if false\nlet a = 1\n#elseif true || false\nlet a = 2\n#endif\n')
        self.read('#if !canImport(CryptoKit) // os(Linux)\n#endif\n', '#if !true // os(Linux)\n#endif\n')
        self.read('#if swift(>=6.0) && canImport(Mine)\n#endif\n', '#if swift(>=6.0) && canImport(Mine)\n#endif\n')

    def test_comments_and_texts_stay(self):
        for text in ('/*\n#if os(Linux)\n/* nested */\n#endif\n*/\n', 'let a = """\n#if os(Linux)\nimport Darwin\n"""\n', 'let a = #"""\n#if os(Linux)\n"""\n#if os(Linux)\n"""#\n', '// import AppKit\n'):
            with self.subTest(text):
                self.read(text, text)

    def test_imports(self):
        self.read('import PackageDescription\nimport Foundation\nimport AppKit\nimport Darwin\n', 'import PackageDescription\nimport Foundation\n// not on this machine: import AppKit\nimport Glibc\n')
        self.read('import func Darwin.exit\n', 'import func Glibc.exit\n')

    def test_the_library_that_an_address_lies_in(self):
        """A manifest can look for Xcode by it. Linux's C library keeps the function from Swift; here it finds nothing."""
        text = 'import Foundation\nvar info = Dl_info()\nlet found = dladdr(#dsohandle, &info) != 0'
        self.read(text, text + '\n' + manifest.NO_DLADDR)
        self.read('#if canImport(AppKit)\nimport AppKit\n#endif\n' + text, '#if true\n// not on this machine: import AppKit\n#endif\n' + text + '\n' + manifest.NO_DLADDR)
        for text in ('// dladdr(a, &b)\n', 'let a = "dladdr(a, &b)"\n', 'func dladdr(_ a: Int) {}\nlet a = dladdr(1)\n'):
            with self.subTest(text):
                self.read(text, text)

    def test_a_block_about_the_c_library_keeps_its_answer(self):
        text = '#if canImport(Darwin)\nimport Darwin\n#else\nimport Glibc\n#endif\n'
        self.read(text, text)
        self.read('#if canImport(Darwin)\nimport Darwin\nlet mac = true\n#endif\n', '#if true\nimport Glibc\nlet mac = true\n#endif\n')

    def test_the_compiler_gets_the_changed_text_and_the_right_name(self):
        kit = self.kit()
        swiftc = self.stand_in(kit / 'swift/usr/bin/swiftc')
        path, out = self.file('Package.swift', '#if os(Linux)\n#endif\n'), self.dir / 'out/manifest'
        out.parent.mkdir()
        self.run_tool(kit / 'swb/manifest-swiftc', '-Xcc', 'x.swift', path, '-o', out)
        words, = self.said(swiftc)
        self.assertEqual(words[:7], ['-Xfrontend', '-import-module', '-Xfrontend', 'Foundation', '-Xcc', 'x.swift', str(out) + '.as-on-a-mac.swift'])
        self.assertEqual(Path(words[6]).read_text(), '#sourceLocation(file: "%s", line: 1)\n#if false\n#endif\n' % path)
        self.assertEqual(path.read_text(), '#if os(Linux)\n#endif\n', 'the package was changed')
        path.write_text('let a = 1\n')
        self.run_tool(kit / 'swb/manifest-swiftc', path, '-o', out)
        self.assertEqual(self.said(swiftc)[1][4], str(path))

    def test_a_folder_in_other_capitals(self):
        """As on a Mac's disk. What is added behind the manifest was tried with SwiftPM itself."""
        kit = self.kit()
        swiftc = self.stand_in(kit / 'swift/usr/bin/swiftc')
        out = self.dir / 'out/manifest'
        out.parent.mkdir()
        for name in ('One/ios/sources/a.swift', 'One/Sources/Core/a.swift', 'Two/Sources/core/a.swift', 'Both/Sources/core/a.swift', 'Both/Sources/CORE/a.swift', 'Both/Sources/Right/a.swift', 'Three/tests/ThreeTests/a.swift'):
            self.file(name)
        text = 'import PackageDescription\nlet package = Package(name: "P", targets: [%s])\n'
        for folder, targets, added in (('One', '.target(name: "Core"), .target(name: "App", path: "ios/Sources")', True), ('One', '.target(name: "Core", path: "ios/sources")', False),
                                       ('One', '.target(name: "Core"), .target(name: "Gone", path: "ios/Nothing")', False), ('One', '.target(name: "Core", path: "/IOS/sources")', False),
                                       ('Two', '.target(\n  name: "Core")', True), ('Both', '.target(name: "Core")', False), ('Both', '.target(name: "Right")', False),
                                       ('Three', '.testTarget(name: "ThreeTests")', True)):
            with self.subTest(folder=folder, targets=targets):
                path = self.file(folder + '/Package.swift', text % targets)
                # SwiftPM gives a manifest on the disk by a list of names too, as one out of a repository
                listed = self.file('tmp/list.yaml', json.dumps({'roots': [{'type': 'file', 'name': str(path), 'external-contents': str(self.file('tmp/1234', text % targets))}]}))
                self.run_tool(kit / 'swb/manifest-swiftc', '-vfsoverlay', listed, path, '-o', out)
                given = Path(next(word for word in self.said(swiftc)[-1] if word.endswith('.swift')))
                self.assertEqual(given != path, added)
                if added:
                    self.assertTrue(given.read_text().startswith('#sourceLocation(file: "%s", line: 1)\n%s\n#sourceLocation(file: "flb"' % (path, text % targets)))
                    self.assertTrue(given.read_text().endswith('})("%s")\n' % path.parent))
        self.file('Two/Package.swift', 'func f() {}\n.target(name: "Core")\n')     # one that names it otherwise is left alone
        self.run_tool(kit / 'swb/manifest-swiftc', self.dir / 'Two/Package.swift', '-o', out)
        self.assertIn(str(self.dir / 'Two/Package.swift'), self.said(swiftc)[-1])

    def test_a_manifest_out_of_a_repository(self):
        """SwiftPM gives it a name that is on no disk, and a list of where its text is"""
        kit, out = self.kit(), self.dir / 'out/manifest'
        swiftc = self.stand_in(kit / 'swift/usr/bin/swiftc')
        out.parent.mkdir()
        text = self.file('tmp/1234', '#if os(Linux)\n#error("only for a Mac")\n#endif\n')
        name = '/none/Package.swift'
        listed = self.file('tmp/list.yaml', json.dumps({'version': 0, 'case-sensitive': False, 'roots': [{'type': 'file', 'name': name, 'external-contents': str(text)}, {'type': 'directory', 'name': '/x', 'contents': []}]}))
        self.run_tool(kit / 'swb/manifest-swiftc', '-vfsoverlay', listed, name, '-o', out)
        words, = self.said(swiftc)
        self.assertEqual(words[4:7], ['-vfsoverlay', str(listed), str(out) + '.as-on-a-mac.swift'])
        self.assertEqual(Path(words[6]).read_text(), '#sourceLocation(file: "%s", line: 1)\n#if false\n#error("only for a Mac")\n#endif\n' % name)
        text.write_text('let a = 1\n')
        self.run_tool(kit / 'swb/manifest-swiftc', '-vfsoverlay', listed, name, '-o', out)
        self.assertEqual(self.said(swiftc)[1][6], name)

    def test_what_a_package_asks_of_the_system_that_it_is_built_for(self):
        """The macros and plugins of a package are built for this machine, and SwiftPM answers these questions about them"""
        text = 'let a = Package(targets: [.macro(name: "M", swiftSettings: [.define("X", .when(platforms: [.linux]))], linkerSettings: [.linkedLibrary("m", .when(platforms: [.linux, .android]))])])\n'
        self.read(text, text)


if __name__ == '__main__':
    os.environ.pop('BKIT_JOBS', None)
    unittest.main()
